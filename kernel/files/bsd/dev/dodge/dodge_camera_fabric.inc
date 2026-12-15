/* CPAS low-SVS-D1 on the PJZ110 .402 device tree. The real-time clock
 * uses CRM VCD 8, not the PHY's VCD 7. camcc-sun selects PLL0 EVEN / 3.
 * Never change CAMNOC while another driver owns an input or a writer. */
struct dc_fabric {
	unsigned gcc, gates, stage;
	bool voted;
};
static const uint32_t dc_gcc_axi[] = { GCC_CAMERA_HF_AXI_CBCR, GCC_CAMERA_SF_AXI_CBCR };
static const uint32_t dc_rt_axi[] = { CAMCC_CAMNOC_AXI_RT_CBCR, CAMCC_CAMNOC_RT_IFE_LITE_CBCR };

/* camcc-sun.c:1659-1693: AXI_RT uses clk_branch2_crm_ops, with no
 * software enable/disable. The child IFE_LITE uses clk_branch2_ops.
 * The CRM may keep a PLL selector in CFG at CP0 after the gate stops. */
static bool
dc_rt_check(bool up)
{
	const unsigned vcd = CAM_CRM_C + 8 * CAM_CRM_VCD_STRIDE;
	uint32_t level = 0, branch = 0, cmd = 0, cfg = 0;
	bool ok = false;
	for (unsigned tries = 0; tries < 500; ++tries) {
		level = reg_rd(cam_crm_base, vcd + 0x6c);
		branch = reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CBCR);
		cmd = reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CMD_RCGR);
		cfg = reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CFG_RCGR);
		if (level == UINT32_MAX || branch == UINT32_MAX || cmd == UINT32_MAX || cfg == UINT32_MAX)
			break;
		bool on = !(branch & (1u << 31)) || ((branch >> 28) & 7u) == 2;
		bool off = (branch & 0x80000001u) == 0x80000000u;
		if (up) {
			ok = on && !(cmd & 0x80000001u) && (cfg & CAM_RCG_FIELDS) == 0x100205u;
		} else {
			ok = off && !(cmd & 1u) && !level;
		}
		if (ok) break;
		delay_for_interval(10, NSEC_PER_USEC);
	}
	printf("dodge: CSI RT state v2 %u level %#x cmd %#x cfg %#x gate %#x lut %#x/%#x status %#x ok %u\n",
	    (unsigned)up, level, cmd, cfg, branch, reg_rd(cam_crm_base, vcd + 0x150),
	    reg_rd(cam_crm_base, vcd + 0x150 + CAM_CRM_LEVEL_STRIDE),
	    reg_rd(cam_crm_base, CAM_CRM_RT_SW + 12), (unsigned)ok);
	return ok;
}

static bool
dc_rt_up(struct dc_fabric *f)
{
	f->stage = 1;
	if (!cam_native_idle() || cam_crm_failed ||
	    reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CFG_RCGR) != 0x100000 ||
	    reg_rd(cam_crm_base, CAM_CRM_RT_IRQ) || reg_rd(cam_crm_base, CAM_CRM_RT_IRQ + 8)) return false;
	for (unsigned i = 0; i < 3; ++i)
		if (reg_rd(cam_crm_base, CAM_CRM_RT_SW + 4 * i)) return false;
	for (unsigned i = 0; i < 2; ++i) {
		uint32_t v = reg_rd(gcc_base, dc_gcc_axi[i]);
		uint32_t r = reg_rd(camcc_base, dc_rt_axi[i]);
		printf("dodge: CSI AXI prior %u gcc %#x rt %#x\n", i, v, r);
		if ((v & 1) || r != 0x88000000u) return false;
	}
	/* gcc-sun marks both as HALT_SKIP, HWCG bit 1. Check only the
	 * software vote here; check both real downstream gates below. */
	for (unsigned i = 0; i < 2; ++i) {
		f->stage = 2 + i;
		uint32_t v = reg_rd(gcc_base, dc_gcc_axi[i]);
		if (v & 1u) return false;
		f->gcc = i + 1;
		reg_wr(gcc_base, dc_gcc_axi[i], v | 1u);
		if ((reg_rd(gcc_base, dc_gcc_axi[i]) & 3u) != ((v & 2u) | 1u)) return false;
	}
	f->stage = 4;
	f->voted = true;
	/* .402 crm_send_cmd applies RESP_REQ to all three SW states. */
	uint32_t request = 0xe0000000u | 200u;
	if (!cam_native_crm_vote(CAM_CRM_RT_SW, CAM_CRM_RT_IRQ, request, request, request))
		return false;
	f->stage = 5;
	if (!dc_rt_check(true)) return false;
	f->stage = 6;
	if (reg_rd(camcc_base, dc_rt_axi[1]) & 1u) return false;
	f->gates = 1;
	if (!cbcr_enable(camcc_base, dc_rt_axi[1], true) ||
	    (reg_rd(camcc_base, dc_rt_axi[1]) & 0x80000001u) != 1u) return false;
	f->stage = 7;
	uint32_t cfg = reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CFG_RCGR);
	printf("dodge: CSI AXI active cfg %#x rt %#x lite %#x WM0 %#x FIFO %#x cache %#x\n", cfg,
	    reg_rd(camcc_base, dc_rt_axi[0]), reg_rd(camcc_base, dc_rt_axi[1]),
	    reg_rd(csid_lite_base, CAM980_WM_CFG), reg_rd(csid_lite_base, CAM980_WM_FIFO),
	    reg_rd(csid_lite_base, CAM980_WM_CACHE));
	return (cfg & CAM_RCG_FIELDS) == 0x100205 && cam_native_idle();
}

static bool
dc_rt_down(struct dc_fabric *f)
{
	if (f->gates) {
		uint32_t off = dc_rt_axi[1], v = reg_rd(camcc_base, off);
		if (v == UINT32_MAX) return false;
		reg_wr(camcc_base, off, v & ~1u);
		if (!cam_poll(camcc_base, off, 0x80000001u, 0x80000000u, 5000u)) return false;
		f->gates = 0;
	}
	if (f->voted) {
		/* A BCM zero-rate command must still carry valid and commit. */
		if (!cam_native_crm_vote(CAM_CRM_RT_SW, CAM_CRM_RT_IRQ, 0xe0000000u, 0xe0000000u, 0xe0000000u))
			return false;
		reg_wr(cam_crm_base, CAM_CRM_RT_IRQ + 8, 0);
		if (!dc_rt_check(false) || reg_rd(cam_crm_base, CAM_CRM_RT_IRQ + 8) ||
		    reg_rd(cam_crm_base, CAM_CRM_RT_IRQ)) return false;
		f->voted = false;
	}
	while (f->gcc) {
		uint32_t off = dc_gcc_axi[f->gcc - 1], v = reg_rd(gcc_base, off);
		if (v == UINT32_MAX) return false;
		reg_wr(gcc_base, off, v & ~1u);
		if (reg_rd(gcc_base, off) & 1u) return false;
		f->gcc--;
	}
	return true;
}
