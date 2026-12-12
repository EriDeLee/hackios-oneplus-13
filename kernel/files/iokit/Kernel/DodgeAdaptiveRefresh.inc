/*
 * OnePlus 13 production AA569 P 3 A0019, DSI0 command mode. Included after
 * flip_start(), with the inherited 1440x3168 double buffer already checked.
 * Timing and self-refresh controls: OnePlusOSS SM8750 5660ca564f2f9aadc31e063c327f7efa43acff65,
 * dsi-panel-AA569-P-3-A0019-dsc-cmd.dtsi, wqhd_sdc_60 and wqhd_sdc_120.
 * Both modes use the same PHY, DSC parameters and 6.8 ms transfer time.
 * Only change the frame interval. No panel init, brightness or power commands.
 */
static TUNABLE(uint32_t, gDodgeAdaptiveRefresh, "dodge_adaptive_refresh", 0);

/* The platform and the framebuffer must agree on which boots need the
 * synchronous timing checks, including boots that fall back to 60 Hz. */
bool
DodgeAdaptiveRefreshRequested(void)
{
	return gDodgeAdaptiveRefresh == 1 && platform_is_dodge();
}

static struct {
	uint32_t peak, automatic_hz;    /* demand may support a faster cadence than automatic transfers */
	uint32_t boot_vsync, boot_auto;
	bool mode2, changed, triggered, floor_set, failed, republish;
	uint64_t sample_start, sample_flips;
	uint32_t sample_count;
} dodge_refresh;

static const uint32_t dodge_vsync_reg = FLIP_INTF(1) + FLIP_INTF_TEAR_VSYNC;
static const uint32_t dodge_auto_reg = FLIP_INTF(1) + FLIP_INTF_AUTOREFRESH;

static bool
dodge_dsi_idle(uint32_t limit_us)
{
	for (uint32_t i = 0; i < limit_us; i += 25) {
		if (!(dcs_rd(DSI_STATUS) & (DSI_STATUS_DMA_BUSY | DSI_STATUS_MDP_BUSY))) return true;
		IODelay(25);
	}
	return false;
}

/* Only startup and quiesce use the FIFO. The K90 brightness worker stays off. */
static bool
dodge_send_batch(const uint32_t *words, unsigned count, bool low_power)
{
	if (dodge_refresh.failed || !dcs.dsi || (count != 1 && count != 6 && count != 14) ||
	    !(words[count - (count == 1 ? 1 : 2)] & (1u << 31))) return false;
	struct dcs_regs before, after;
	dcs_snap(&before);
	if (before.tpg || (before.ints & DSI_INT_ERROR) || (before.status & DSI_STATUS_DMA_BUSY)) return false;
	const char *why = dcs_send(words, count, 4u * count, low_power, false);
	dcs_snap(&after);
	if (!why) why = dcs_problem(&before, &after);
	if (!why && after.ack == before.ack) return true;
	dodge_refresh.failed = true;
	dcs.state = DCS_FAILED;
	IOLog("dodge: DSI refresh stopped: %s, ack %#x/%#x\n", why ? why : "panel error", before.ack, after.ack);
	return false;
}

/* One-byte DCS short response. Never identify a panel from stale readback. */
static int
dodge_panel_byte(uint8_t reg)
{
	if (dodge_refresh.failed || (dcs_rd(DSI_INT_CTRL) & DSI_INT_ERROR) || !dodge_dsi_idle(20000)) return -1;
	const uint32_t length = 0x80370001u, read = 0xa0060000u | reg;
	dcs_wr(DSI_RDBK_DATA_CTRL, 1);
	dcs_wr(DSI_RDBK_DATA_CTRL, 0);
	if ((dcs_rd(DSI_RDBK_DATA_CTRL) >> 16) ||
	    !dodge_send_batch(&length, 1, true) || !dodge_send_batch(&read, 1, true)) return -1;
	IODelay(200);
	uint32_t reply = dcs_rd(DSI_RDBK_DATA0);
	if ((dcs_rd(DSI_RDBK_DATA_CTRL) >> 16) != 4 || (reply >> 24) != 0x21 ||
	    (dcs_rd(DSI_TIMEOUT_STATUS) & DSI_TIMEOUT_READ)) return -1;
	return (int)((reply >> 16) & 255);
}

/* Encoded like dsi_ctrl_copy_and_pad_cmd: 0x39 long writes are padded with
 * FF, 0x15 is a short write. All packets through the final page reset share
 * one FIFO transaction. Mode 2 uses the other PWM bank; never change banks.
 */
static bool
dodge_set_timing(bool high)
{
	uint32_t divisor = high ? 0u : 1u;
	uint32_t mode = dodge_refresh.mode2 ? 0x0bu : 0u;
	uint32_t bank = dodge_refresh.mode2 ? 0x8eu : 0x83u;
	const uint32_t words[] = {
		0x40390004u, 0x00a55affu, 0x00150060u | (mode << 8),
		0x40390004u, 0x2da55affu, 0x40390003u, 0xff000000u | (divisor << 8) | bank,
		0x001500f2u | (divisor << 8), 0x40390004u, 0x02a55affu,
		0x40390004u, 0x008001b0u, 0xc0390004u, 0x00a55affu
	};
	return dodge_send_batch(words, 14, false);
}

static bool
dodge_set_self_refresh(bool adaptive)
{
	/* The DDIC's minimum in the absence of new images, not the iOS frame rate. */
	uint32_t bank = dodge_refresh.mode2 ? 0x8eu : 0x83u;
	const uint32_t words[] = {
		0x40390004u, 0x2da55affu, 0x40390003u, 0xff000000u | (adaptive ? 119u << 8 : 0u) | bank,
		0xc0390004u, 0x00a55affu
	};
	return dodge_send_batch(words, 6, false);
}

static uint32_t
dodge_measure_rate(void)
{
	uint64_t begin = micros(mach_absolute_time());
	uint32_t before = dcs_frames();
	/* DPU 12 exposes both panel and MDP frame counters. Log the latter
	 * alongside sampled TE line resets and DSI busy edges. None of those
	 * alone proves the display took a new address. */
	uint32_t mdp = flip_rd(FLIP_INTF(1) + FLIP_INTF_MDP_FRAMES);
	uint32_t line = flip_rd(FLIP_INTF(1) + FLIP_INTF_TEAR_COUNT) & 0xffffu;
	uint32_t busy = dcs_rd(DSI_STATUS) & DSI_STATUS_MDP_BUSY;
	uint32_t resets = 0, starts = 0;
	for (unsigned i = 0; i < 220 && micros(mach_absolute_time()) - begin < 200000; i++) {
		IOSleep(1);
		uint32_t next = flip_rd(FLIP_INTF(1) + FLIP_INTF_TEAR_COUNT) & 0xffffu;
		uint32_t active = dcs_rd(DSI_STATUS) & DSI_STATUS_MDP_BUSY;
		resets += next < line;
		starts += active && !busy;
		line = next;
		busy = active;
	}
	uint32_t frames = dcs_frames() - before;
	uint64_t us = micros(mach_absolute_time()) - begin;
	mdp = flip_rd(FLIP_INTF(1) + FLIP_INTF_MDP_FRAMES) - mdp;
	IOLog("dodge: AA569 counters INTF %u MDP %u TE resets %u DSI starts %u in %llu us\n",
	    frames, mdp, resets, starts, (unsigned long long)us);
	if (us < 180000 || us > 350000 || frames > 48) return 0;
	uint32_t hz = (uint32_t)((frames * 1000000ULL + us / 2) / us);
	IOLog("dodge: INTF1 %u transfers in %llu us, %u Hz\n", frames, (unsigned long long)us, hz);
	if (hz >= 114 && hz <= 126) return 120;
	if (hz >= 54 && hz <= 66) return 60;
	if (hz >= 27 && hz <= 33) return 30;
	return 0;
}

static uint32_t
dodge_stable_rate(void)
{
	uint32_t first = dodge_measure_rate();
	return first && dodge_measure_rate() == first ? first : 0;
}

/* Find the start of a burst, then the idle part of the 60 Hz TE cycle.
 * The stock driver uses 8600 + 700 us, reserving 2000 us before the next TE.
 * Refuse an inherited link that cannot finish the current image in 8.33 ms.
 */
static bool
dodge_switch_window(void)
{
	if (!dodge_dsi_idle(20000)) return false;
	uint64_t begin = micros(mach_absolute_time());
	while (!(dcs_rd(DSI_STATUS) & DSI_STATUS_MDP_BUSY)) {
		if (micros(mach_absolute_time()) - begin >= 20000) return false;
		IODelay(20);
	}
	begin = micros(mach_absolute_time());
	if (!dodge_dsi_idle(8000)) return false;
	uint64_t duration = micros(mach_absolute_time()) - begin;
	IOLog("dodge: AA569 transfer %llu us\n", (unsigned long long)duration);
	if (duration < 1000 || duration > 8000) return false;
	while (micros(mach_absolute_time()) - begin < 9300) IODelay(25);
	return micros(mach_absolute_time()) - begin < 14600 && dodge_dsi_idle(25);
}

static void
dodge_set_vsync_count(uint32_t config)
{
	/* sde_hw_intf_update_tearcheck_vsync_count: disconnect, update, reconnect.
	 * The 19.2 MHz clock divides by 3200 lines and 60/120 frames per second. */
	flip_wr(dodge_vsync_reg, flip_rd(dodge_vsync_reg) & ~FLIP_EXTERNAL_TE);
	flip_wr(dodge_vsync_reg, config);
}

static bool
dodge_restore_automatic(void)
{
	if (!dodge_refresh.triggered) return true;
	flip_wr(dodge_auto_reg, dodge_refresh.boot_auto);
	if (flip_rd(dodge_auto_reg) != dodge_refresh.boot_auto) return false;
	flip.needStart = false;
	dodge_refresh.triggered = false;
	return true;
}

/* Only the presenter's thread submits after initialization. Revert to
 * continuous transfers if a one-shot transfer ever fails to latch. */
static bool
dodge_resume_continuous(void)
{
	if (!dodge_refresh.triggered || !dodge_restore_automatic()) return false;
	__atomic_store_n(&dodge_refresh.peak, dodge_refresh.automatic_hz, __ATOMIC_RELEASE);
	dodge_refresh.republish = true;
	IOLog("dodge: LTPO transfer timeout, restored automatic transfers at %u Hz\n", dodge_refresh.automatic_hz);
	return true;
}

static bool
dodge_restore_timing(void)
{
	if (!dodge_restore_automatic()) return false;
	if (dodge_refresh.failed && (dcs_rd(DSI_TPG_CTRL) ||
	    (dcs_rd(DSI_STATUS) & DSI_STATUS_DMA_BUSY))) return false;
	if (!dodge_refresh.changed && !dodge_refresh.floor_set) return true;
	if (dodge_refresh.failed || !dodge_dsi_idle(20000)) return false;
	if (dodge_refresh.changed) {
		if (!dodge_set_timing(false)) return false;
		dodge_set_vsync_count(dodge_refresh.boot_vsync);
		if (flip_rd(dodge_vsync_reg) != dodge_refresh.boot_vsync) return false;
	} else if (!dodge_set_self_refresh(false)) {
		return false;
	}
	dodge_refresh.floor_set = dodge_refresh.changed = false;
	return true;
}

/* Re-present the boot slot only, before exposing the framebuffer. A write
 * acknowledgement or a fast TE alone does not count as a successful burst. */
static bool
dodge_demand_burst(bool waking)
{
	uint32_t last = dcs_frames();
	uint64_t began = micros(mach_absolute_time());
	for (unsigned i = 0; i < 24; i++) {
		flip_point(0);
		if (!flip_taken(30000, true) || !dodge_dsi_idle(10000)) return false;
		if (micros(mach_absolute_time()) - began > 211000) break;
	}
	uint64_t elapsed = micros(mach_absolute_time()) - began;
	uint32_t frames = dcs_frames() - last;
	if (waking) {
		IOLog("dodge: AA569 wake test %u transfers in %llu us\n", frames, (unsigned long long)elapsed);
	} else {
		IOLog("dodge: AA569 demand test %u transfers in %llu us\n", frames, (unsigned long long)elapsed);
	}
	return frames == 24 && elapsed >= 190000 && elapsed <= 211000;
}

static bool
dodge_enable_self_refresh(void)
{
	/* Stop sending duplicates. Hold the same boot picture throughout the
	 * test. Do not lower the self-refresh floor until CTL_START is proven. */
	uint32_t sync = flip_rd(dodge_vsync_reg);
	if (!dodge_dsi_idle(10000) || flip.pending || dodge_flip.pending) return false;
	dodge_refresh.triggered = true;
	flip_wr(dodge_vsync_reg, sync & ~FLIP_EXTERNAL_TE);
	flip_wr(dodge_auto_reg, dodge_refresh.boot_auto & ~FLIP_AUTOREFRESH_ENABLE);
	bool idle = dodge_dsi_idle(10000);
	flip_wr(dodge_vsync_reg, sync);
	if (!idle || flip_rd(dodge_vsync_reg) != sync || (flip_rd(dodge_auto_reg) & FLIP_AUTOREFRESH_ENABLE)) return false;
	uint32_t stopped = dcs_frames();
	IOSleep(35);
	if (dcs_frames() != stopped) return false;
	flip.needStart = true;
	for (unsigned i = 0; i < 3; i++) {
		flip_point(0);
		if (!flip_taken(30000, true) || !dodge_dsi_idle(10000)) return false;
	}
	if (dcs_frames() - stopped != 3 || !dodge_demand_burst(false) || !dodge_demand_burst(false)) return false;
	if (!dodge_set_self_refresh(true)) return false;
	dodge_refresh.floor_set = true;
	uint32_t last = dcs_frames();
	IOSleep(150);
	if (dcs_frames() != last) return false;
	flip_point(0);
	if (!flip_taken(30000, true) || !dodge_dsi_idle(10000) || dcs_frames() - last != 1) return false;
	if (!dodge_demand_burst(true)) return false;
	IOLog("dodge: LTPO demand transfers verified, requested idle floor 1 Hz\n");
	return true;
}

/* Startup only: a successful register write is not a measured fallback. */
static void
dodge_check_fallback(bool restored)
{
	uint32_t measured = 0;
	if (restored && flip_rd(dodge_auto_reg) == dodge_refresh.boot_auto) {
		IOSleep(50);
		measured = dodge_stable_rate();
	}
	dodge_refresh.peak = measured ? measured : 60;
	IOLog("dodge: AA569 automatic fallback measured %u Hz, registers restored %u\n",
	    measured, (unsigned)restored);
}

static void
dodge_refresh_start(void)
{
	if (!DodgeAdaptiveRefreshRequested()) return;
	dodge_refresh.peak = 60;
	uint32_t scale = 0;
	if (!flip.ready || gFlip != 2 || gDcs || gDim || gDpuScale || gFBIdleProbe ||
	    flip.ctl != 0 || flip.intf != 1 || dodge_flip.intfs != 2 || flip.pipes != 3 ||
	    flip.shown || flip.pending || flip.needStart || flip.rows != 3168 || flip.bytes != 5760u * 3168u ||
	    !PE_parse_boot_argn("dodge_ui_scale", &scale, sizeof(scale)) || scale != 4) {
		IOLog("dodge: adaptive refresh skipped, unexpected display route\n");
		return;
	}
	uint32_t sync = flip_rd(dodge_vsync_reg), repeat = flip_rd(dodge_auto_reg);
	IOLog("dodge: refresh handoff sync %#x auto %#x\n", sync, repeat);
	if ((sync != 0x180064 && sync != 0x180032) || repeat != 0x80000001 ||
	    flip_rd(FLIP_INTF(1)) != 0 || !(flip_rd(FLIP_INTF(1) + 0x284) & 1)) {
		IOLog("dodge: adaptive refresh skipped, unexpected TE configuration\n");
		return;
	}
	dodge_refresh.boot_auto = repeat;
	dodge_refresh.boot_vsync = sync;
	dcs.dsi = ml_io_map(DCS_DSI0_PHYS, DCS_DSI_SIZE);
	if (!dcs.dsi || dcs_rd(DSI_HW_VERSION) != 0x20090000 || (dcs_rd(DSI_CTRL) & 7) != DSI_CTRL_ON ||
	    (dcs_rd(DSI_TRIG_CTRL) & 15) != DSI_TRIG_DMA_SW || dcs_rd(DSI_TPG_CTRL)) {
		IOLog("dodge: adaptive refresh skipped, incompatible DSI0\n");
		return;
	}
	uint32_t initial = dodge_stable_rate();
	if (!initial) return;
	if (initial == 30) {
		dodge_refresh.peak = initial;
		return;
	}
	int power = dodge_panel_byte(0x0a);
	if (power != 0x9c || dodge_panel_byte(0xda) != 0x5e || dodge_panel_byte(0xdb) != 0x76 ||
	    dodge_panel_byte(0xdc) != 0x01) {
		IOLog("dodge: adaptive refresh skipped, AA569 identity unconfirmed\n");
		return;
	}
	int mode = dodge_panel_byte(0x60);
	IOLog("dodge: AA569 confirmed, selector %d, inherited %u Hz\n", mode, initial);
	if (mode != 0 && mode != 0x0b) return;
	dodge_refresh.mode2 = mode == 0x0b;
	if (initial == 60) {
		if (!dodge_switch_window() || !dodge_set_timing(true)) {
			IOLog("dodge: no confirmed AA569 timing switch\n");
			return;
		}
		/* #25 inherited the 120 Hz line clock (50 ticks) but delivered
		 * 60 automatic frames/s both before and after the 120 Hz packet.
		 * Sending the nominal 60 Hz divisor then halved it again to 30.
		 * Only undo a mode change we can establish, including on exit. */
		dodge_refresh.changed = sync != 0x180032;
		if (sync != 0x180032) dodge_set_vsync_count(0x180032);
		IOLog("dodge: AA569 timing sent, awaiting transfer measurements\n");
		IOSleep(50);
	} else if (sync != 0x180032) {
		return;
	}
	uint32_t automatic = flip_rd(dodge_vsync_reg) == 0x180032 ? dodge_stable_rate() : 0;
	bool half_rate = initial == 60 && sync == 0x180032 && automatic == 60;
	if (initial == 60 && automatic == 60 && !half_rate) {
		/* A 100-tick handoff needs its clock back, not another divisor. */
		dodge_refresh.changed = false;
		dodge_set_vsync_count(sync);
		dodge_check_fallback(flip_rd(dodge_vsync_reg) == sync);
		return;
	}
	if (automatic != 120 && !half_rate) {
		dodge_check_fallback(dodge_restore_timing());
		return;
	}
	dodge_refresh.automatic_hz = automatic;
	if (half_rate) {
		IOLog("dodge: AA569 automatic 60 Hz on 50-tick handoff, testing demand without another divisor\n");
	} else if (initial == 60) {
		dodge_refresh.changed = true;
	}
	if (dodge_enable_self_refresh()) {
		dodge_refresh.peak = 120;
	} else {
		bool restored = dodge_restore_automatic();
		if (restored && dodge_refresh.floor_set && !dodge_refresh.failed && dodge_dsi_idle(10000) &&
		    dodge_set_self_refresh(false)) dodge_refresh.floor_set = false;
		IOLog("dodge: LTPO test failed, checking automatic transfers\n");
		dodge_check_fallback(restored);
	}
	if (dodge_refresh.peak == 120) IOLog("dodge: AA569 120 Hz confirmed\n");
}

/* Count confirmed address changes separately from rendered swaps and
 * repeated transfers. The controller does not count the DDIC's idle scans. */
static void
dodge_refresh_stats(void)
{
	if (!dodge_refresh.peak || !flip.ready || flip.intf != 1 || dodge_flip.intfs != 2) return;
	uint64_t now = micros(mach_absolute_time());
	uint32_t count = dcs_frames();
	uint64_t confirmed = flip.flips - (flip.pending && flip.flips ? 1u : 0u);
	uint64_t us = now - dodge_refresh.sample_start;
	if (dodge_refresh.sample_start && us) {
		uint64_t tenths = (confirmed - dodge_refresh.sample_flips) * 10000000ULL / us;
		IOLog("dodge: refresh target %u Hz demand %u, %u transfers, %llu new frames in %llu us, %llu.%llu fps\n",
		    dodge_refresh.peak, (unsigned)dodge_refresh.triggered, count - dodge_refresh.sample_count,
		    (unsigned long long)(confirmed - dodge_refresh.sample_flips), (unsigned long long)us,
		    (unsigned long long)(tenths / 10), (unsigned long long)(tenths % 10));
	}
	dodge_refresh.sample_start = now;
	dodge_refresh.sample_flips = confirmed;
	dodge_refresh.sample_count = count;
}
