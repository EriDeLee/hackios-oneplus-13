/*
 * OnePlus 13, AA569 in command mode. One outstanding transfer, two slots.
 * The producer owns its sources through the last read and the stamp check.
 * Once B is demonstrably scanning, A can be filled while B finishes. Only
 * flip_taken() can confirm B, and A cannot be submitted before TX is idle.
 * Included after the IOMobileFramebuffer declaration. Presenter thread only.
 */
static struct {
	uint64_t acquire, rows, release, tail, longest_rows;
	uint32_t frames, overlapped, fused, missed;
} dodge_pipeline;

static void
dodge_report_pipeline(uint64_t blocked, uint32_t held)
{
	uint32_t n = dodge_pipeline.frames;
	if (!n) return;
	IOLog("dodge: native pipeline %u frames, %u overlapped, %u fused, %u unconfirmed, "
	    "avg us acquire %llu rows %llu release %llu tail %llu, max rows %llu, "
	    "blocked SwapEnd avg %llu us\n",
	    n, dodge_pipeline.overlapped, dodge_pipeline.fused, dodge_pipeline.missed,
	    (unsigned long long)(micros(dodge_pipeline.acquire) / n),
	    (unsigned long long)(micros(dodge_pipeline.rows) / n),
	    (unsigned long long)(micros(dodge_pipeline.release) / n),
	    (unsigned long long)(micros(dodge_pipeline.tail) / n),
	    (unsigned long long)micros(dodge_pipeline.longest_rows),
	    (unsigned long long)(held ? micros(blocked) / held : 0));
	dodge_pipeline = {};
}

/* A successful early observation is deliberately NOT a presentation. Keep
 * pending, pending_swap and both counters intact until the full check. */
static bool
dodge_spare_ready(void)
{
	if (!dodge_refresh.overlap || !dodge_refresh.launched_idle || !flip.pending ||
	    !dodge_flip.pending || !flip.needStart || dodge_flip.use_mdp ||
	    (unsigned)flip.shown > 1 || flip.shown != (int)dodge_flip.target) return false;
	dodge_refresh.launched_idle = false;
	for (unsigned i = 0; i < 9; i++) {
		if (dodge_writer_advancing() && dodge_counter(1) - dodge_flip.before[1] <= 1) {
			/* The loader must read the complete source, never our work slot. */
			loader_set_scanout_pa(flip.pa[flip.shown]);
			return true;
		}
		if (dodge_counter(1) != dodge_flip.before[1] || !dodge_tx_idle()) break;
		IOSleep(1); /* a kickoff still waiting for TE */
	}
	return false;
}

/* Avoid a millisecond sleep over the end of a ~6.9 ms transfer. There is
 * only ~1.4 ms from the last line to the next TE. Bound both kinds of wait. */
static bool
dodge_finish_transfer(uint8_t *target)
{
	unsigned spins = 0, sleeps = 0;
	while (!dodge_tx_idle()) {
		uint32_t line = flip_rd(dodge_write_line);
		if (line >= 2700 && line <= flip.rows && spins < 24) {
			IODelay(40);
			spins++;
		} else if (sleeps < 12) {
			IOSleep(1);
			sleeps++;
		} else {
			return false;
		}
	}
	/* A later automatic refresh must not validate a failed one-shot. On
	 * failure keep the old flip pending for flip_target/the idle watchdog.
	 * Never reuse the prepared pixels after a timeout or a mode change. */
	if (!flip.pending || !dodge_flip.pending || !dodge_refresh.triggered ||
	    target != flip.va[flip.shown ^ 1] || dodge_flip.target != (unsigned)flip.shown ||
	    (flip_rd(dodge_auto_reg) & FLIP_AUTOREFRESH_ENABLE)) return false;
	for (unsigned i = 0; i < 40; i++) {
		if (dodge_counter(1) - dodge_flip.before[1] == 1 && dodge_tx_idle() && flip_taken(0, false)) {
			flip.pending = false;
			return true;
		}
		IODelay(25);
	}
	return false;
}

void
IOMobileFramebuffer::releaseDodgeFrame(MiniIOSurface **surfaces)
{
	for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
		MiniIOSurfaceReleaseDisplay(surfaces[layer]);
		surfaces[layer] = NULL;
	}
	IOLockLock(fSwapLock);
	finishSwapLocked();
	IOLockUnlock(fSwapLock);
}

/* Both a changing source and a failed previous completion invalidate the
 * private copy and its row hashes. Leave the current transfer alone. */
void
IOMobileFramebuffer::discardDodgeFrame(void)
{
	flip.drew = false;
	flip.stale0 = 0;
	flip.stale1 = (int32_t)flip.rows;
	flip.band0 = INT32_MAX;
	flip.band1 = INT32_MIN;
	fRowHashRows = fWholeFrames = fUnhashed = 0;
	fBufferSeq[flip.shown ^ 1] = 0;
	fAllChangedSeq = ++fRowSeq;
	fIslandFresh = false;
	IOLockUnlock(fLock);
	IOLockLock(fSwapLock);
	fStatLost++;
	IOLockUnlock(fSwapLock);
}
