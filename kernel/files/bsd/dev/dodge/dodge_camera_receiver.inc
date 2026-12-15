/* PJZ110 .402: access the lite receiver's identity registers only while
 * the verified Titan transaction owns its domain. No streaming, resets,
 * buffer addresses or changes to the camera translation route. */
static const uint32_t dc_rx_roots[] = {
	CAMCC_FAST_AHB_CMD_RCGR, CAMCC_SLOW_AHB_CMD_RCGR,
	CAMCC_IFE_LITE_CMD_RCGR, CAMCC_IFE_LITE_CSID_CMD_RCGR
};
static const uint32_t dc_rx_gates[] = {
	CAMCC_CPAS_AHB_CBCR, CAMCC_CPAS_FAST_AHB_CBCR, CAMCC_CORE_AHB_CBCR,
	CAMCC_IFE_LITE_AHB_CBCR, CAMCC_IFE_LITE_CBCR, CAMCC_IFE_LITE_CSID_CBCR
};
enum {
	DC_RX_ROOTS = sizeof(dc_rx_roots) / sizeof(dc_rx_roots[0]),
	DC_RX_GATES = sizeof(dc_rx_gates) / sizeof(dc_rx_gates[0])
};

struct dc_rx {
	uint32_t cfg[DC_RX_ROOTS], cmd[DC_RX_ROOTS], changed, enabled;
	bool requested, identified, blocked;
};

static bool
dc_rx_release(struct dc_rx *r)
{
	if (r->blocked) return false;
	for (unsigned i = DC_RX_GATES; i; i--) {
		uint32_t bit = 1u << (i - 1), off = dc_rx_gates[i - 1];
		if (!(r->enabled & bit)) continue;
		uint32_t state = reg_rd(camcc_base, off);
		if (state == UINT32_MAX) return false;
		reg_wr(camcc_base, off, state & ~1u);
		if (off == CAMCC_CORE_AHB_CBCR) delay_for_interval(10, NSEC_PER_USEC);
		if (reg_rd(camcc_base, off) & 1u) return false;
		r->enabled &= ~bit;
	}
	while (r->changed) {
		unsigned i = r->changed - 1;
		uint32_t off = dc_rx_roots[i];
		if (!cam_native_rcg_write(camcc_base, off, r->cfg[i], r->cmd[i]) ||
		    ((reg_rd(camcc_base, off) ^ r->cmd[i]) & 3u)) return false;
		r->changed--;
	}
	return true;
}

static void
dc_rx_identify(struct dc_rx *r)
{
	/* R30: no camera PLL, receiver branches stopped, roots parked on XO.
	 * Require the same state. Never retime an inherited receiver. */
	if (reg_rd(camcc_base, 0) != 0x100 ||
	    !(reg_rd(camcc_base, CAMCC_TITAN_TOP_GDSC) & GDSC_PWR_ON) ||
	    (reg_rd(camcc_base, CAMCC_TITAN_TOP_CFG_GDSCR) & 0x18000u) != 0x10000u) return;
	for (unsigned i = 0; i < DC_RX_GATES; i++) {
		uint32_t v = reg_rd(camcc_base, dc_rx_gates[i]);
		/* .402 camcc-sun.ko: CORE_AHB alone has halt_check=2.
		 * clk_branch_toggle waits 10 us after either transition and
		 * checks no HALT bit. R31 saw 0x08000000 with enable clear.
		 * Still reject a pre-existing software vote on this branch. */
		if (dc_rx_gates[i] == CAMCC_CORE_AHB_CBCR && v == 0x08000000u) continue;
		if (v == UINT32_MAX || (v & 0x80000001u) != 0x80000000u) {
			printf("dodge: camera RX occupied gate %#x value %#x\n", dc_rx_gates[i], v);
			return;
		}
	}
	for (unsigned i = 0; i < DC_RX_ROOTS; i++) {
		r->cmd[i] = reg_rd(camcc_base, dc_rx_roots[i]);
		r->cfg[i] = reg_rd(camcc_base, dc_rx_roots[i] + 4);
		if ((r->cmd[i] & 3u) || r->cfg[i] != 0x100000) {
			printf("dodge: camera RX occupied root %#x cmd %#x cfg %#x\n",
			    dc_rx_roots[i], r->cmd[i], r->cfg[i]);
			return;
		}
	}
	/* The .402 node names say ad6c000, but both stock reg properties
	 * begin at ad6d000. Access neither version before its clocks run. */
	if (!csid_lite_base) csid_lite_base = ml_io_map(CSID_LITE0_PHYS, CSID_LITE0_SIZE);
	if (!csid_lite_base) return;
	for (unsigned i = 0; i < DC_RX_ROOTS; i++) {
		r->changed = i + 1;
		if (!cam_native_rcg_write(camcc_base, dc_rx_roots[i], 0x100001, 2u) ||
		    !cam_poll(camcc_base, dc_rx_roots[i], 0x80000003u, 2u, 5000u)) {
			printf("dodge: camera RX clock %#x not ready\n", dc_rx_roots[i]);
			return;
		}
	}
	for (unsigned i = 0; i < DC_RX_GATES; i++) {
		uint32_t off = dc_rx_gates[i];
		uint32_t before = reg_rd(camcc_base, off);
		if (before & 1u) return;
		r->enabled |= 1u << i;
		if (off == CAMCC_CORE_AHB_CBCR) {
			/* R32: the core branch reads 0x08000000 both before and
			 * after the request. cbcr_enable(false) still requires an
			 * echoed bit 0. The stock delay-only branch does not. */
			reg_wr(camcc_base, off, before | 1u);
			delay_for_interval(10, NSEC_PER_USEC);
			uint32_t after = reg_rd(camcc_base, off);
			printf("dodge: camera RX core AHB %#x -> %#x\n", before, after);
			if ((after & 0x80000001u) == 1u) continue;
			if (before != 0x08000000u || after != before ||
			    (reg_rd(camcc_base, CAMCC_SLOW_AHB_CMD_RCGR) & 0x80000003u) != 2u ||
			    (reg_rd(camcc_base, CAMCC_CPAS_AHB_CBCR) & 0x80000001u) != 1u) return;
			continue;
		}
		if (!cbcr_enable(camcc_base, off, true) ||
		    (reg_rd(camcc_base, off) & 0x80000001u) != 1u) {
			printf("dodge: camera RX halted gate %#x value %#x\n", off, reg_rd(camcc_base, off));
			return;
		}
	}
	/* Recheck every functional clock immediately before the first read.
	 * The core vote alone is never evidence that the receiver is usable. */
	for (unsigned i = 0; i < DC_RX_GATES; i++) {
		if (dc_rx_gates[i] != CAMCC_CORE_AHB_CBCR &&
		    (reg_rd(camcc_base, dc_rx_gates[i]) & 0x80000001u) != 1u) return;
	}
	uint32_t csid = reg_rd(csid_lite_base, CSID_HW_VERSION);
	uint32_t ife = reg_rd(csid_lite_base, VFE_LITE_SUB_HW_VERSION);
	r->identified = csid == 0x30000004u && ife == 0x20050000u && cam_native_idle();
	printf("dodge: camera RX CSID %#x IFE %#x idle %u\n", csid, ife, (unsigned)r->identified);
}
