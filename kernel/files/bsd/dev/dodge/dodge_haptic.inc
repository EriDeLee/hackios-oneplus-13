/* Included in annibale_haptic.c. Reuse the shared, locked SPMI transport
 * and exact PPID discovery, never the other board's motor configuration. */
#include <sys/errno.h>
#include "dodge_haptic.h"

_Static_assert(ANNIBALE_AUDIO_RATE == DH_RATE, "actuator sample rate");
_Static_assert(HAP_DRIVER == 0x7f0 && HAP_PATTERN == 0x7f1 && HAP_BOOST == 0x7f2,
    "PJZ110 PMIH010X");

static struct dh_device dh_hw;
static struct dh_pcm dh_input;
static struct dh_voice dh_voice_log[32];
static unsigned dh_voices;
static uint32_t dh_mode, dh_events;
static unsigned dh_partial_waits, dh_partial_timeouts;
static uint64_t dh_supply_us, dh_last_pcm, dh_rest_until, dh_frames;
static bool dh_online;

static bool
dh_read(uint16_t reg, uint8_t *data, unsigned len)
{
	if (!len || len > 2 || reg < 0xf000 || reg > 0xf2ff || (reg & 255) + len > 256) return false;
	return spmi_read16_once(0x700u | (reg >> 8), reg, data, len) == NULL;
}

static bool
dh_write(uint16_t reg, const uint8_t *data, unsigned len)
{
	if (dh_mode < 2 || (len != 1 && !(len == 2 && reg == 0xf05c))) return false;
	switch (reg) {
	case 0xf046: case 0xf048: case 0xf049: case 0xf04b: case 0xf04c: case 0xf05c:
	case 0xf063: case 0xf067: case 0xf06f: case 0xf072: case 0xf126: case 0xf14a:
		return spmi_write16_once(0x700u | (reg >> 8), reg, data, len) == NULL;
	default:
		return false;
	}
}

static void
dh_delay(unsigned us)
{
	if (leaving) spin_us(us);
	else delay_for_interval(us, NSEC_PER_USEC);
}

/* Only an already validated report from the board's existing ADSP bridge
 * extends the power lease. A broken link expires without a second poller. */
void dodge_haptic_supply(bool ready);
void
dodge_haptic_supply(bool ready)
{
	if (dh_mode < 2) return;
	lck_spin_lock(&stream_lock);
	dh_supply_us = ready ? now_us() : 0;
	lck_spin_unlock(&stream_lock);
	if (dh_mode == 2) thread_wakeup((event_t)&dh_input);
}

static bool
dh_supply_ok(uint64_t now)
{
	return dh_supply_us && now >= dh_supply_us && now - dh_supply_us < 8000000;
}

static int
dh_open(__unused dev_t dev, __unused int flags, __unused int type, __unused struct proc *p)
{
	lck_spin_lock(&stream_lock);
	bool online = dh_online;
	lck_spin_unlock(&stream_lock);
	return online ? 0 : ENXIO;
}

static int
dh_close(__unused dev_t dev, __unused int flags, __unused int type, __unused struct proc *p)
{
	return 0;
}

/* Only signed mono PCM from the actuator interface. Never interpret short
 * binary writes as commands, and never issue bus traffic on an audio thread. */
static int
dh_audio_write(__unused dev_t dev, struct uio *uio, __unused int flags)
{
	int16_t pcm[256];
	user_ssize_t left = uio_resid(uio);
	if (left < 0 || left > 8192 || (left & 1)) return EINVAL;
	while (left) {
		int bytes = left > (user_ssize_t)sizeof(pcm) ? (int)sizeof(pcm) : (int)left;
		int err = uiomove((caddr_t)pcm, bytes, uio);
		if (err) return err;
		left -= bytes;
		bool voiced = false;
		for (int i = 0; i < bytes / 2; ++i) {
			if (pcm[i] > DH_SILENCE || pcm[i] < -DH_SILENCE) { voiced = true; break; }
		}
		lck_spin_lock(&stream_lock);
		uint64_t now = now_us();
		bool online = dh_online;
		bool wake = false;
		bool supplied = dh_supply_ok(now);
		if (online && voiced)
			dh_note_voice(dh_voice_log, &dh_voices, 32, now, supplied, now < dh_rest_until);
		if (online && supplied && now >= dh_rest_until) {
			if (dh_last_pcm && now - dh_last_pcm > 32000) {
				dh_input.used = 0;
				dh_input.peak = dh_input.fraction = 0;
			}
			dh_pcm_push(&dh_input, pcm, (unsigned)bytes / 2);
			dh_last_pcm = now;
			dh_frames += (unsigned)bytes / 2;
			wake = dh_input.used || dh_input.peak > DH_SILENCE;
		}
		lck_spin_unlock(&stream_lock);
		if (!online) return ENXIO;
		if (wake) thread_wakeup((event_t)&dh_input);
	}
	return 0;
}

static const struct cdevsw dh_cdev = {
	.d_open = dh_open, .d_close = dh_close, .d_read = eno_rdwrt, .d_write = dh_audio_write,
	.d_ioctl = eno_ioctl, .d_stop = eno_stop, .d_reset = eno_reset, .d_select = eno_select,
	.d_mmap = eno_mmap, .d_strategy = eno_strat, .d_type = 0
};

static bool
dh_publish(void)
{
	extern void MiniAHSFirmwareReadyNotifierStart(void);
	int major = cdevsw_add(-1, &dh_cdev);
	if (major < 0) return false;
	lck_spin_lock(&stream_lock);
	dh_online = true;
	lck_spin_unlock(&stream_lock);
	if (devfs_make_node(makedev(major, 0), DEVFS_CHAR, UID_ROOT, GID_WHEEL, 0666, "annibale-haptic") == NULL) {
		lck_spin_lock(&stream_lock);
		dh_online = false;
		lck_spin_unlock(&stream_lock);
		return false;
	}
	MiniAHSFirmwareReadyNotifierStart();
	say("dodge: haptic PCM ready %u Hz %u us %u mV cap %u\n",
	    (unsigned)DH_RATE, (unsigned)DH_DRIVE_US, (unsigned)DH_VMAX_MV, (unsigned)DH_LIMIT);
	return true;
}

/* One low-level diagnostic, or the next voiced part of an iOS write.
 * Install the wait before checking the queue, so a producer cannot lose
 * the only wakeup when a short tap ends midway through a period. */
static uint8_t
dh_next(bool first)
{
	uint64_t began = now_us(), deadline = 0;
	do {
		if (first && dh_mode == 2) {
			assert_wait_timeout((event_t)&dh_input, THREAD_INTERRUPTIBLE, 1000, NSEC_PER_MSEC);
		} else if (first && deadline) {
			uint64_t at = now_us();
			assert_wait_timeout((event_t)&dh_input, THREAD_INTERRUPTIBLE,
			    deadline > at ? (uint32_t)(deadline - at) : 1, NSEC_PER_USEC);
		} else if (first) {
			assert_wait((event_t)&dh_input, THREAD_INTERRUPTIBLE);
		}
		lck_spin_lock(&stream_lock);
		uint64_t now = now_us();
		bool power_ok = dh_supply_ok(now);
		bool partial = dh_input.peak > DH_SILENCE;
		if (partial && now - dh_last_pcm >= 11000) {
			dh_emit(&dh_input);
			dh_input.fraction = 0;
			partial = false;
		}
		uint8_t amp = 0;
		if (dh_mode == 2) {
			if (power_ok) amp = 64;
		} else if (!power_ok || now < dh_rest_until || now - dh_last_pcm > 32000) {
			dh_input.used = 0;
			dh_input.peak = dh_input.fraction = 0;
			partial = false;
		} else {
			amp = dh_take(&dh_input);
		}
		bool queued = dh_input.used != 0;
		uint64_t flush = partial ? dh_last_pcm + 11000 : 0;
		lck_spin_unlock(&stream_lock);
		if (!first) return amp;
		bool timed_out = dh_mode == 2 && now - began >= 60000000;
		/* A partial period needs either the next PCM block or one
		 * deadline, not a millisecond poll. Re-arm before rechecking
		 * under the lock if a producer moved the deadline. */
		if (amp || queued || timed_out || flush != deadline) {
			clear_wait(current_thread(), THREAD_AWAKENED);
			if (timed_out) return 0;
			if (amp) return amp;
			if (queued) delay_for_interval(1, NSEC_PER_MSEC);
		} else {
			wait_result_t result = thread_block(THREAD_CONTINUE_NULL);
			if (deadline) {
				dh_partial_waits++;
				dh_partial_timeouts += result == THREAD_TIMED_OUT;
			}
		}
		deadline = flush;
	} while (!leaving);
	return 0;
}

static bool
dh_restored(struct dh_identity *tail)
{
	return dh_identify(tail) && dh_idle(tail) && tail->enabled == dh_hw.original_en &&
	    tail->play == dh_hw.original_play;
}

static bool
dh_play(uint8_t first)
{
	bool ok = dh_begin(&dh_hw, first);
	uint64_t began = now_us();
	unsigned cycles = 0;
	uint8_t peak = first;
	unsigned limit = dh_mode == 2 ? 2 : DH_CYCLES;
	while (ok && cycles < limit && !leaving) {
		cycles++;
		uint64_t now = now_us(), due = began + cycles * DH_DRIVE_US;
		if (now < due) dh_delay((unsigned)(due - now));
		if (cycles == limit || now_us() >= began + limit * DH_DRIVE_US) break;
		uint8_t next = dh_next(false);
		if (!next) break;
		if (next > peak) peak = next;
		ok = dh_amplitude(&dh_hw, next);
	}
	bool restored = dh_release(&dh_hw);
	uint64_t end = now_us();
	struct dh_identity tail = {0};
	bool verified = restored && dh_restored(&tail);
	if (dh_events < 32 || !verified) {
		if (dh_mode == 3)
			say("dodge: haptic timing v1 %u %llu %llu\n", dh_events + 1,
			    (unsigned long long)began, (unsigned long long)end);
		say("dodge: haptic stop v2 %u %u %u %#x %#x %u %u %#x %#x %u\n",
		    dh_events + 1, (unsigned)dh_hw.stop_ack, dh_hw.stop_polls,
		    (unsigned)dh_hw.stop_power, (unsigned)dh_hw.stop_fault, (unsigned)dh_hw.emergency,
		    dh_hw.count, (unsigned)tail.enabled, (unsigned)tail.play, (unsigned)verified);
	}
	/* Never serve a second event after a failed stop. Give the supply a
	 * cycle to settle and restore pending controls here, not at shutdown. */
	if (!restored) {
		dh_delay(DH_DRIVE_US);
		bool retried = dh_release(&dh_hw);
		say("dodge: haptic cleanup v2 %u %u %u\n", (unsigned)retried, dh_hw.count,
		    (unsigned)(retried && dh_restored(&tail)));
	}
	lck_spin_lock(&stream_lock);
	if (cycles == limit || !ok || !verified) {
		dh_input.peak = dh_input.fraction = dh_input.used = 0;
		dh_rest_until = end + 60000;
	}
	unsigned dropped = dh_input.dropped;
	lck_spin_unlock(&stream_lock);
	dh_events++;
	if (dh_events <= 32 || !ok || !restored)
		say("dodge: haptic burst v1 %u %u %u %u %llu %u %u %u\n",
		    dh_mode, dh_events, cycles, (unsigned)peak, (unsigned long long)(end - began),
		    (unsigned)ok, (unsigned)restored, dropped);
	return ok && verified;
}

static void
dh_thread(__unused void *parameter, __unused wait_result_t result)
{
	arb_core = ml_io_map(ARB_CORE_PHYS, ARB_CORE_SIZE);
	arb_cnfg = ml_io_map(ARB_CNFG_PHYS, ARB_CNFG_SIZE);
	arb_obsrvr = ml_io_map(ARB_OBSRV_PHYS, ARB_OBSRV_SIZE);
	struct dh_identity id = {0};
	bool mapped = arb_core && arb_cnfg && arb_obsrvr &&
	    rd(arb_core + ARB_VERSION) == 0x70020000u && (rd(arb_core + ARB_FEATURES) & 0x7ff) == 896 &&
	    find_peripherals();
	bool read_ok = mapped && dh_identify(&id);
	bool idle = read_ok && dh_idle(&id);
	say("dodge: haptic PMIH010X v1 %u map %u read %u rev %u %u %u hw %#x en %#x play %#x power %#x fault %#x follow %#x regulator %#x idle %u\n",
	    dh_mode, (unsigned)mapped, (unsigned)read_ok, (unsigned)id.driver, (unsigned)id.pattern, (unsigned)id.boost,
	    (unsigned)id.hw, (unsigned)id.enabled, (unsigned)id.play, (unsigned)id.power,
	    (unsigned)id.fault, (unsigned)id.follow, (unsigned)id.regulator, (unsigned)idle);
	if (idle && dh_mode >= 2 && (dh_mode == 2 || dh_publish())) {
		do {
			uint8_t amp = dh_next(true);
			if (!amp || leaving || !dh_play(amp)) break;
		} while (dh_mode == 3 && !leaving);
		lck_spin_lock(&stream_lock);
		dh_online = false;
		lck_spin_unlock(&stream_lock);
	}
	say("dodge: haptic end %u events %u pending %u\n", dh_mode, dh_events, dh_hw.count);
	thread_terminate(current_thread());
}

static void
dh_init(void)
{
	thread_t thread;
	uint32_t requested = 0, battery = 0;
	if (dh_mode || !PE_parse_boot_argn("dodge_haptic", &requested, sizeof(requested)) ||
	    !requested || requested > 3 ||
	    !PE_parse_boot_argn("batt_dsp", &battery, sizeof(battery)) || battery != 4) return;
	dh_mode = requested;
	if (kernel_thread_start(dh_thread, NULL, &thread) == KERN_SUCCESS) thread_deallocate(thread);
}

static void
dh_quiesce(void)
{
	if (!dh_mode) return;
	leaving = true;
	bool ok = dh_release(&dh_hw);
	/* Other CPUs have stopped. Keep formatting off the audio thread. */
	for (unsigned i = 0; i < dh_voices && i < 32; ++i) {
		const struct dh_voice *v = &dh_voice_log[i];
		say("dodge: haptic input v1 %u %llu %llu %u %u %u %u\n", i + 1,
		    (unsigned long long)v->first, (unsigned long long)v->last,
		    v->active, v->accepted, v->unpowered, v->resting);
	}
	if (dh_mode == 3)
		say("dodge: haptic wait v1 %u %u\n", dh_partial_waits, dh_partial_timeouts);
	say("dodge: haptic exit v1 %u %u %llu %u %u\n", dh_mode, dh_events,
	    (unsigned long long)dh_frames, (unsigned)ok, dh_hw.count);
}
