/*
 * PJZ110, DPU 12.0. The device tree and the loader's EFI maps both reserve
 * [0xfc800000,0xff300000) for splash. A 5760-byte stride times 3168 rows
 * does NOT fit in the 12 MiB interval used by the K90 boot graphics.
 * Keep the inherited timing, format, scaling, mixers and DSI commands.
 * Only relocate verified linear RGB sources on one controller.
 *
 * Included by MiniFramebufferFlip.inc after flip_look(). CTL_FETCH_PIPE_ACTIVE
 * and CTL_PIPE_ACTIVE use fetch_tbl[], not CTL_FLUSH bits (Linux dpu_hw_ctl.c).
 */
static bool flip_taken(uint32_t limit_us, bool may_sleep);
static void flip_point(int which);

static struct {
	uint32_t intfs;
	uint32_t use_tear;
	uint32_t before[3];
	unsigned target;
	bool pending, use_mdp;
} dodge_flip;

static uint32_t
dodge_counter(unsigned n)
{
	/* Only after the boot-slot test proves this counter advances once per
	 * triggered transfer and stays still between transfers on INTF1. */
	if (n == 1 && dodge_flip.use_mdp) return flip_rd(FLIP_INTF(1) + FLIP_INTF_MDP_FRAMES);
	return dodge_flip.use_tear & (1u << n) ?
	    flip_rd(FLIP_INTF(n) + FLIP_INTF_TEAR_COUNT) >> 16 :
	    flip_rd(FLIP_INTF(n) + FLIP_INTF_FRAME_COUNT);
}

/* Sample after CTL_FLUSH. A cleared flush bit alone does not establish
 * that the old slot is no longer the display's source. */
static void
dodge_begin_flip(int which)
{
	if (!dodge_flip.intfs) return;
	for (unsigned n = 1; n <= 2; n++) {
		if (dodge_flip.intfs & (1u << n)) dodge_flip.before[n] = dodge_counter(n);
	}
	dodge_flip.target = (unsigned)which;
	dodge_flip.pending = true;
}

static bool
dodge_sources_match(void)
{
	uint64_t pa = flip.pa[dodge_flip.target];
	for (unsigned p = 0; p < FLIP_PIPES; p++) {
		if ((flip.pipes & (1u << p)) &&
		    flip_rd(FLIP_MDP + flipPipe[p].base + FLIP_SSPP_SRC0_ADDR) != pa + flip.offset[p]) return false;
	}
	return true;
}

static bool
dodge_flip_latched(void)
{
	if (!dodge_flip.pending) return true;
	for (unsigned n = 1; n <= 2; n++) {
		if ((dodge_flip.intfs & (1u << n)) && dodge_counter(n) == dodge_flip.before[n]) return false;
	}
	if (!dodge_sources_match()) return false;
	dodge_flip.pending = false;
	loader_set_scanout_pa(flip.pa[dodge_flip.target]);
	return true;
}

/* Select one full-width source or two contiguous, full-height halves. The
 * second half may be addressed by SRC_XY, by a byte offset, or both. */
static bool
dodge_sources(uint32_t active, uint64_t fb, uint32_t bytes)
{
	if (!active || (active & ~0x000f003fu)) return false;
	uint32_t covered = 0, format = 0, pipes = 0, flush = FLIP_CTL_FLUSH_CTL;
	for (unsigned p = 0; p < FLIP_PIPES; p++) {
		uint32_t bit = 1u << (p < 4 ? p + 16 : p - 4);
		if (!(active & bit)) continue;
		uint32_t base = FLIP_MDP + flipPipe[p].base;
		uint32_t addr = flip_rd(base + FLIP_SSPP_SRC0_ADDR);
		uint32_t size = flip_rd(base + FLIP_SSPP_SRC_SIZE);
		uint32_t src = flip_rd(base + FLIP_SSPP_SRC_XY);
		uint32_t dst = flip_rd(base + FLIP_SSPP_OUT_XY);
		uint32_t fmt = flip_rd(base + FLIP_SSPP_SRC_FORMAT);
		uint32_t width = size & 0xffffu;
		if (addr < fb || addr >= fb + bytes || (addr & 3u) || (size >> 16) != 3168 ||
		    size != flip_rd(base + FLIP_SSPP_OUT_SIZE) || src >= 1440 || dst >= 1440 ||
		    (addr - fb) + 4u * src != 4u * dst ||
		    (flip_rd(base + FLIP_SSPP_YSTRIDE0) & 0xffffu) != 5760 ||
		    (fmt >> 30) != 0 || ((fmt >> 9) & 3u) != 3u ||
		    (fmt & ((1u << 22) | (3u << 19) | (1u << 11))) || (pipes && fmt != format)) return false;
		uint32_t half = (width == 1440 && dst == 0) ? 3u :
		    (width == 720 && dst == 0) ? 1u : (width == 720 && dst == 720) ? 2u : 0u;
		if (!half || (covered & half)) return false;
		covered |= half;
		format = fmt;
		pipes |= 1u << p;
		flush |= flipPipe[p].flush;
		flip.offset[p] = (uint32_t)(addr - fb);
	}
	if (covered != 3u) return false;
	flip.pipes = pipes;
	flip.flush = flush;
	return true;
}

static bool
dodge_configure_display_buffers(uint64_t fb, uint8_t *base, uint32_t bytes, uint32_t rows)
{
	if ((gFlip != 1 && gFlip != 2) || !base || fb != FLIP_SPLASH_PHYS ||
	    rows != 3168 || bytes != 5760u * 3168u) return false;
	uint64_t second = (fb + bytes + 0xfffffull) & ~0xfffffull;
	if (second != 0xfda00000ull || second + bytes > FLIP_SPLASH_PHYS + FLIP_SPLASH_SIZE) return false;
	for (uint64_t page = second; page < second + bytes; page += PAGE_SIZE) {
		if (pmap_valid_address(page)) return false;
	}
	if (!flip_clocks() || (flip.mdss = ml_io_map(FLIP_MDSS_PHYS, FLIP_MDSS_SIZE)) == 0) return false;
	if (flip_rd(FLIP_MDP) != 0xc0000000u) {
		IOLog("dodge: unexpected DPU %08x\n", flip_rd(FLIP_MDP));
		return false;
	}
	uint32_t frames[3] = {}, tear[3] = {};
	uint32_t intfs = 0, ctl = 0;
	for (unsigned c = 0; c < 6; c++) {
		uint32_t mask = flip_rd(FLIP_CTL(c) + FLIP_CTL_INTF_ACTIVE);
		if (!mask) continue;
		if (intfs || (mask & ~6u)) {
			IOLog("dodge: ambiguous display route ctl%u intf %#x\n", c, mask);
			return false;
		}
		intfs = mask;
		ctl = c;
	}
	if (!intfs) return false;
	uint32_t control = FLIP_CTL(ctl);
	uint32_t fetch = flip_rd(control + FLIP_CTL_FETCH_ACTIVE);
	uint32_t active = flip_rd(control + 0x12c); /* CTL_PIPE_ACTIVE */
	IOLog("dodge: scanout ctl%u intf %#x fetch %#x active %#x\n", ctl, intfs, fetch, active);
	for (unsigned n = 1; n <= 2; n++) {
		if (!(intfs & (1u << n))) continue;
		frames[n] = flip_rd(FLIP_INTF(n) + FLIP_INTF_FRAME_COUNT);
		tear[n] = flip_rd(FLIP_INTF(n) + FLIP_INTF_TEAR_COUNT) >> 16;
	}
	flip_look(fb); /* includes 200 ms of counter observation */
	uint32_t use_tear = 0;
	for (unsigned n = 1; n <= 2; n++) {
		if (!(intfs & (1u << n))) continue;
		uint32_t count = flip_rd(FLIP_INTF(n) + FLIP_INTF_FRAME_COUNT) - frames[n];
		if (!count) {
			count = ((flip_rd(FLIP_INTF(n) + FLIP_INTF_TEAR_COUNT) >> 16) - tear[n]) & 0xffffu;
			use_tear |= 1u << n;
		}
		if (!count || count > 120) return false;
	}
	if ((active && fetch && active != fetch) ||
	    flip_rd(control + FLIP_CTL_INTF_ACTIVE) != intfs ||
	    flip_rd(control + FLIP_CTL_FETCH_ACTIVE) != fetch || flip_rd(control + 0x12c) != active ||
	    flip_rd(control + FLIP_CTL_FLUSH) != 0 || !dodge_sources(fetch ? fetch : active, fb, bytes)) {
		IOLog("dodge: inherited scanout does not match the native frame\n");
		return false;
	}
	IOLog("dodge: scanout verified pipes %#x TE %#x slot B %#llx mode %u\n",
	    flip.pipes, use_tear, second, gFlip);
	if (gFlip == 1) return false; /* observation only; no source address or flush writes */
	uint8_t *offscreen = (uint8_t *)ml_io_map_wcomb((vm_offset_t)second, bytes);
	if (!offscreen) return false;
	flip.ctl = ctl;
	flip.intf = (intfs & 2u) ? 1 : 2;
	flip.pa[0] = fb;
	flip.pa[1] = second;
	flip.va[0] = base;
	flip.va[1] = offscreen;
	flip.bytes = flip.slot_bytes = bytes;
	flip.rows = rows;
	dodge_flip.intfs = intfs;
	dodge_flip.use_tear = use_tear;
	/* Prove the inherited address latches before ever pointing at B. */
	flip_point(0);
	if (!flip_taken(50000, true)) {
		dodge_flip = {};
		flip.va[1] = NULL;
		flip.bytes = flip.slot_bytes = 0;
		IOLog("dodge: boot frame did not latch; keeping slot A\n");
		return false;
	}
	flip.stale0 = 0;
	flip.stale1 = (int32_t)rows;
	flip.band0 = INT32_MAX;
	flip.band1 = INT32_MIN;
	flip.ready = true;
	IOLog("dodge: native double buffer active %#llx / %#llx\n", fb, second);
	return true;
}
