/* CPAS low-SVS-D1 on the PJZ110 .402 device tree. The real-time clock
 * uses CRM VCD 8, not the PHY's VCD 7. camcc-sun selects PLL0 EVEN / 3.
 * Never change CAMNOC while another driver owns an input or a writer. */
struct dc_fabric {
	unsigned gcc, gates, stage;
	bool voted;
};
static const uint32_t dc_gcc_axi[] = { GCC_CAMERA_HF_AXI_CBCR, GCC_CAMERA_SF_AXI_CBCR };
static const uint32_t dc_rt_axi[] = { CAMCC_CAMNOC_AXI_RT_CBCR, CAMCC_CAMNOC_RT_IFE_LITE_CBCR };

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
	uint32_t request = 0x60000000u | 200u;
	if (!cam_native_crm_vote(CAM_CRM_RT_SW, CAM_CRM_RT_IRQ, request | (1u << 31), request, request))
		return false;
	for (unsigned i = 0; i < 2; ++i) {
		f->stage = 5 + i;
		if (reg_rd(camcc_base, dc_rt_axi[i]) & 1u) return false;
		f->gates = i + 1;
		if (!cbcr_enable(camcc_base, dc_rt_axi[i], true) ||
		    (reg_rd(camcc_base, dc_rt_axi[i]) & 0x80000001u) != 1u) return false;
	}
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
	while (f->gates) {
		uint32_t off = dc_rt_axi[f->gates - 1], v = reg_rd(camcc_base, off);
		if (v == UINT32_MAX) return false;
		reg_wr(camcc_base, off, v & ~1u);
		if (!cam_poll(camcc_base, off, 0x80000001u, 0x80000000u, 5000u)) return false;
		f->gates--;
	}
	if (f->voted) {
		/* A BCM zero-rate command must still carry valid and commit. */
		if (!cam_native_crm_vote(CAM_CRM_RT_SW, CAM_CRM_RT_IRQ, 0xe0000000u, 0x60000000u, 0x60000000u))
			return false;
		reg_wr(cam_crm_base, CAM_CRM_RT_IRQ + 8, 0);
		uint32_t cfg = reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CFG_RCGR);
		printf("dodge: CSI AXI released cfg %#x ack %#x\n", cfg, reg_rd(cam_crm_base, CAM_CRM_RT_IRQ));
		if (reg_rd(cam_crm_base, CAM_CRM_RT_IRQ + 8) || reg_rd(cam_crm_base, CAM_CRM_RT_IRQ) ||
		    (cfg & CAM_RCG_FIELDS & ~1u) != 0x100000) return false;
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
