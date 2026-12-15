/* fLock protects the direct transaction. The reaper owns the display hold
 * from START to the last line, independently of SwapEnd's queue credit.
 * A command-mode panel retains the pixels after that, not the DDR pages. */
static bool
dd_eligible(const uint8_t *swap, MiniIOSurface *s, const DodgeFrameStamp &stamp)
{
	if (!s || !stamp.fence || !s->memory || s->client || s->backing || s->useParent ||
	    s->info.offset || s->info.prohibitUseCount || s->info.protectionOptions ||
	    s->info.sliceCount > 1 || s->info.elementWidth != 1 || s->info.elementHeight != 1 ||
	    s->info.bytesPerElement != 4 || s->info.planeCount || s->info.width != 1440 ||
	    s->info.height != 3168 || s->info.pixelFormat != FOURCC('B', 'G', 'R', 'A') ||
	    (s->info.bytesPerRow != 5760 && s->info.bytesPerRow != 5888) ||
	    s->info.allocSize < s->info.bytesPerRow * 3168 ||
	    s->memory->getCapacity() < PAGE_SIZE + s->info.bytesPerRow * 3168 ||
	    s->kpixels != (uint8_t *)s->memory->getBytesNoCopy() + PAGE_SIZE ||
	    !swapWord(swap, SWAP_ID) || swapWord(swap, SWAP_SURFACE(0)) != s->sid ||
	    !(swapWord(swap, SWAP_LAYERS_SET) & 1) || (swapWord(swap, SWAP_LAYERS_CLEARED) & 1)) return false;
	for (unsigned i = 1; i < SWAP_LAYERS; i++) if (swapWord(swap, SWAP_SURFACE(i))) return false;
	const uint32_t bounds[4] = {0, 0, 1440, 3168};
	return !memcmp(swap + SWAP_SOURCE(0), bounds, sizeof(bounds)) &&
	    !memcmp(swap + SWAP_DEST(0), bounds, sizeof(bounds));
}

/* Opt-in, bounded direct-frame trace. The demand-mode hardware counter
 * stops between transfers, so timing must come from the completion clock.
 * Only the reaper records batches, after releasing the scanout hold. */
static TUNABLE(uint32_t, gDodgeTimeline, "dodge_timing", 0);
static TUNABLE(uint32_t, gDodgeGpuTimeline, "gpu_tl", 0);
extern "C" uint64_t annibale_cpufreq_touched(void);

static void
dd_timeline(uint64_t at, uint32_t swap, bool flush)
{
	static uint64_t sample[16];
	static uint32_t count, first, last, batch;
	/* A 10-minute 120 Hz run needs 4,500 full batches, plus partial
	 * batches at idle boundaries. Memory use stays at sixteen stamps. */
	if (gDodgeTimeline != 1 || batch >= 8192) return;
	if (at) {
		if (!count) first = swap;
		last = swap;
		sample[count++] = micros(at);
	}
	if (!count || (!flush && count < 16)) return;
	char line[224];
	int used = snprintf(line, sizeof(line), "dodge: shown %u %u %u %u %llu", ++batch,
	    first, last, count, (unsigned long long)sample[0]);
	for (unsigned i = 1; i < count && used > 0 && (size_t)used < sizeof(line); i++) {
		int n = snprintf(line + used, sizeof(line) - (size_t)used, " %llu",
		    (unsigned long long)(sample[i] - sample[i - 1]));
		if (n <= 0) { used = -1; break; }
		used += n;
	}
	count = 0;
	/* IOLog emitted the characters of batch 1499 interleaved with a
	 * SpringBoard diagnostic on R43. Append the whole line atomically. */
	if (used > 0 && (size_t)used < sizeof(line)) annibale_tl("%s\n", line);
}

static void
dd_trace_frame(uint32_t swap, uint64_t at, uint64_t submitted, uint64_t entered,
    uint64_t ready, uint64_t launched, uint64_t touch, uint32_t sid, DodgeFrameStamp stamp)
{
	static uint64_t previous;
	static unsigned reported;
	dd_timeline(at, swap, false);
	/* Absolute times, not a sum of stalls: work on the next surface can
	 * start before the previous transfer completes. No touch coordinates. */
	/* R52 hit 512 records partway through the second of three scenes.
	 * Cover the later contacts as well, including the first frame after
	 * a long down-to-swap wait. Keep output bounded even on a stalled UI. */
	/* Include a single missed 120 Hz beat, not just two or more. */
	if (previous && at > previous && micros(at - previous) >= 12000 && touch &&
	    touch <= at && micros(at - touch) < 350000 && reported < 8192) {
		reported++;
		/* The fence we actually waited for, not the most recent GPU job
		 * when this thread wakes up. The surface may be reused by then. */
		if (gDodgeGpuTimeline == 1)
			annibale_tl("dodge: source %u %llu %u %u %u\n", swap,
			    (unsigned long long)micros(at), sid, stamp.seed, stamp.fence);
		annibale_tl("dodge: stages %u %llu %llu %llu %llu %llu %llu %llu\n", swap,
		    (unsigned long long)micros(previous), (unsigned long long)micros(submitted),
		    (unsigned long long)micros(entered), (unsigned long long)micros(ready),
		    (unsigned long long)micros(launched), (unsigned long long)micros(at),
		    (unsigned long long)micros(touch));
	}
	previous = at;
}

/* The reaper sleeps on a separate event from the presenter. It never
 * touches fSwapLock or takes a surface reference while holding fLock. */
void
IOMobileFramebuffer::dodgeReaper(void *arg, wait_result_t result __unused)
{
	auto fb = (IOMobileFramebuffer *)arg;
	IOLockLock(fb->fLock);
	for (;;) {
		while (!dodge_scan.pending) IOLockSleep(fb->fLock, &dodge_scan.pending, THREAD_UNINT);
		MiniIOSurface *s = dodge_scan.source;
		uint32_t addr = DD_BASE + DD_SLOT * dodge_scan.slot;
		bool taken = dd_complete(addr, dodge_scan.stride, true);
		bool stable = __atomic_load_n(&s->drawn, __ATOMIC_ACQUIRE) == dodge_scan.stamp.fence &&
		    __atomic_load_n(&s->shared()->seed, __ATOMIC_ACQUIRE) == dodge_scan.stamp.seed;
		if (taken && stable) {
			flip_note_taken();
			flip.pending_swap = dodge_scan.swap;
			fb->noteLatch(flip.taken);
			flip.flips++;
			dodge_scan.confirmed++;
			dodge_scan.cost += flip.taken - dodge_scan.began;
			dodge_scan.last_sid = s->sid;
			dodge_scan.last_fence = dodge_scan.stamp.fence;
			dodge_scan.last_seed = dodge_scan.stamp.seed;
		} else {
			dodge_scan.failed_tx++;
			dodge_scan.failed = true;
			IOLog("dodge: direct stopped swap %u taken %u stable %u delta %u idle %u fsr %#x\n",
			    dodge_scan.swap, (unsigned)taken, (unsigned)stable, dodge_counter(1) - dodge_scan.before,
			    (unsigned)dd_quiet(), dd_read(dodge_scan.cb + 0x58));
			/* Uncertain START: quarantine the hold and the wired pages until
			 * completion. Don't move on to another START or a live unmap. */
			while (!taken && (!dd_quiet() || dodge_counter(1) == dodge_scan.before)) {
				IOLockUnlock(fb->fLock);
				IOSleep(25);
				IOLockLock(fb->fLock);
			}
		}
		MiniIOSurfaceEndScan(s);
		uint64_t completed = taken && stable ? flip.taken : 0;
		uint32_t swap = dodge_scan.swap;
		uint32_t sid = dodge_scan.last_sid;
		DodgeFrameStamp stamp = dodge_scan.stamp;
		uint64_t submitted = dodge_scan.submitted, entered = dodge_scan.entered;
		uint64_t ready = dodge_scan.ready, launched = dodge_scan.began;
		uint64_t input = gDodgeTimeline == 1 ? annibale_cpufreq_touched() : 0;
		dodge_scan.source = NULL;
		dodge_scan.pending = false;
		IOLockWakeup(fb->fLock, &dodge_scan.pending, false);
		IOLockUnlock(fb->fLock);
		MiniIOSurfaceReleaseDisplay(s);
		if (completed && gDodgeTimeline == 1)
			dd_trace_frame(swap, completed, submitted, entered, ready, launched, input, sid, stamp);
		IOLockLock(fb->fLock);
		if (!dodge_scan.pending && dodge_scan.onscreen && !dodge_scan.failed) {
			/* Loader #23 can see splash only. Update it after motion stops,
			 * never per frame. Descriptors remain wired even after release. */
			AbsoluteTime when;
			/* One 18 MiB write into splash on a short gesture pause can
			 * delay the first returning frame. Coalesce until touch settles. */
			uint64_t touch = annibale_cpufreq_touched(), now = mach_absolute_time();
			bool recent = touch && touch <= now && micros(now - touch) < 350000;
			clock_interval_to_deadline(recent ? 240 : 65, kMillisecondScale, &when);
			if (IOLockSleepDeadline(fb->fLock, &dodge_scan.pending, when, THREAD_UNINT) == THREAD_TIMED_OUT &&
			    !dodge_scan.pending && dodge_scan.onscreen && dd_quiet()) {
				dd_mirror();
				IOLockUnlock(fb->fLock);
				dd_timeline(0, 0, true);
				IOLockLock(fb->fLock);
			}
		}
	}
}

/* true: handled here (including identical submissions); false: use R14.
 * A held frame is handed off by clearing just the presenter's pointer. */
bool
IOMobileFramebuffer::dodgePresent(const uint8_t *swap, MiniIOSurface **sources, const DodgeFrameStamp &stamp)
{
	MiniIOSurface *s = sources[0];
	if (!dodge_scan.armed || dodge_scan.failed || fIsland.h || fWidth != 1440 || fHeight != 3168 ||
	    !dodge_refresh.triggered || !dd_eligible(swap, s, stamp)) return false;
	if (flip.pending) {
		if (!flip_taken(40000, true)) return false;
		flip.pending = false;
		noteLatch(mach_absolute_time());
	}
	if (!dodge_dsi_idle(9000) || !dd_quiet() || dodge_flip.pending) return false;
	if (dodge_scan.onscreen && dodge_scan.last_sid == s->sid && dodge_scan.last_fence == stamp.fence &&
	    dodge_scan.last_seed == stamp.seed && dodge_scan.memory[dodge_scan.slot] == s->memory) {
		dodge_scan.repeats++;
		return true;
	}
	if (!dodge_scan.switched) {
		annibale_apps_smmu_lock();
		bool ok = dd_switch(true);
		annibale_apps_smmu_unlock();
		if (!ok) {
			dodge_scan.failed = true;
			return false;
		}
	}
	if (!dd_route() || dd_ttbr() != dodge_scan.root || dd_fault()) {
		dodge_scan.failed = true;
		return false;
	}
	int slot = dd_bind(s, s->info.bytesPerRow * 3168);
	if (slot < 0 || !dd_quiet() || !MiniIOSurfaceBeginScan(s, stamp)) {
		dodge_scan.failed |= slot < 0;
		return false;
	}
	dodge_scan.slot = (unsigned)slot;
	dodge_scan.stride = s->info.bytesPerRow;
	dodge_scan.swap = swapWord(swap, SWAP_ID);
	dodge_scan.stamp = stamp;
	dodge_scan.source = s;
	dodge_scan.began = mach_absolute_time();
	dodge_scan.onscreen = dodge_scan.pending = true;
	dodge_refresh.launched_idle = false;
	sources[0] = NULL;
	dd_point(DD_BASE + DD_SLOT * dodge_scan.slot, dodge_scan.stride);
	IOLockWakeup(fLock, &dodge_scan.pending, false);
	return true;
}

static void
dd_report(void)
{
	if (!dodge_scan.armed) return;
	uint32_t count = dodge_scan.confirmed;
	IOLog("dodge: direct %u confirmed %u reused %u mapped %u repeats %u copy %u failed, avg TX %llu us\n",
	    count, dodge_scan.cached, dodge_scan.bound, dodge_scan.repeats, dodge_scan.misses,
	    dodge_scan.failed_tx, (unsigned long long)(count ? micros(dodge_scan.cost) / count : 0));
	dodge_scan.confirmed = dodge_scan.cached = dodge_scan.bound = dodge_scan.repeats = 0;
	dodge_scan.misses = dodge_scan.failed_tx = 0;
	dodge_scan.cost = 0;
}
