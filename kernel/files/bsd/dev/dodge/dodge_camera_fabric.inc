/* CPAS low-SVS-D1 on the PJZ110 .402 device tree. The real-time clock
 * uses CRM VCD 8, not the PHY's VCD 7. camcc-sun selects PLL0 EVEN / 3.
 * Never change CAMNOC while another driver owns an input or a writer. */
struct dc_fabric {
	unsigned gcc, gates, stage;
	bool voted, debug_xo;
	unsigned channels;
};
static const uint32_t dc_gcc_axi[] = { GCC_CAMERA_HF_AXI_CBCR, GCC_CAMERA_SF_AXI_CBCR };
static const uint32_t dc_rt_axi[] = { CAMCC_CAMNOC_AXI_RT_CBCR, CAMCC_CAMNOC_RT_IFE_LITE_CBCR };

/* sun-camera.dtsi and cpastop_v980_100.h: RDI0 uses RT1. The SM8750
 * firmware owns the static priority tables for both CAMNOCs. Their
 * configuration lives only for the current cold Titan power cycle. */
static const uint32_t dc_qctrl[] = {0xec, 0xf4};

static bool
dc_qos_read(unsigned phase)
{
	uint32_t lo = reg_rd(camnoc_rt_base, 0x4830), hi = reg_rd(camnoc_rt_base, 0x4834);
	uint32_t urgency = reg_rd(camnoc_rt_base, 0x4838), danger = reg_rd(camnoc_rt_base, 0x4840);
	uint32_t safe = reg_rd(camnoc_rt_base, 0x4848);
	printf("dodge: RT1 QoS v1 %u %#x %#x %#x %#x %#x\n", phase, lo, hi, urgency, danger, safe);
	if (lo == UINT32_MAX || hi == UINT32_MAX || urgency == UINT32_MAX ||
	    danger == UINT32_MAX || safe == UINT32_MAX) return false;
	return !phase || (lo == 0x55544444 && hi == 0x66666665 && urgency == 0x1c40 &&
	    danger == 0xffffff00 && safe == 0xf);
}

static bool
dc_cpas_up(struct dc_fabric *f)
{
	f->stage = 8;
	if ((reg_rd(camcc_base, CAMCC_CPAS_AHB_CBCR) & 0x80000001u) != 1 ||
	    (reg_rd(camcc_base, CAMCC_CPAS_FAST_AHB_CBCR) & 0x80000001u) != 1 ||
	    (reg_rd(camcc_base, CAMCC_TITAN_TOP_CFG_GDSCR) & 0x18000u) != 0x10000u ||
	    (reg_rd(camcc_base, CAMCC_DRV_AHB_CBCR) & 1u) != 1 ||
	    (reg_rd(camcc_base, CAMCC_DRV_XO_CBCR) & 1u) != 1) return false;
	if (!cpas_base) cpas_base = ml_io_map(CAM_CPAS_PHYS, CAM_CPAS_SIZE);
	if (!camnoc_rt_base) camnoc_rt_base = ml_io_map(CAMNOC_RT_PHYS, CAMNOC_RT_SIZE);
	if (!cpas_base || !camnoc_rt_base) return false;
	uint32_t xo = reg_rd(camcc_base, CAMCC_QDSS_DEBUG_XO_CBCR);
	if (xo == UINT32_MAX) return false;
	if (!(xo & 1u)) {
		f->debug_xo = true;
		if (!cbcr_enable(camcc_base, CAMCC_QDSS_DEBUG_XO_CBCR, true)) return false;
	}
	if ((reg_rd(camcc_base, CAMCC_QDSS_DEBUG_XO_CBCR) & 0x80000001u) != 1) return false;
	uint32_t camera = reg_rd(cpas_base, 0), version = reg_rd(cpas_base, 4);
	printf("dodge: CPAS cold v1 %#x %#x nrt %#x xo %#x\n", camera, version,
	    reg_rd(camcc_base, CAMCC_CAMNOC_AXI_NRT_CBCR), xo);
	if (camera != 0x00090800 || version != 0x10000000) return false;

	/* cam_cpas_hw.c:2899 and cam_cpastop_hw.c:1280. Wait first; only
	 * request ON explicitly for a channel that did not acknowledge. */
	for (unsigned i = 0; i < 2; ++i) {
		f->stage = 9 + i;
		uint32_t off = dc_qctrl[i], ctl = reg_rd(cpas_base, off), status = reg_rd(cpas_base, off + 4);
		if (ctl > 1 || status == UINT32_MAX) return false;
		f->channels = i + 1;
		if (!cam_poll(cpas_base, off + 4, 1, 1, 5000))
			reg_wr(cpas_base, off, 1);
		bool ack = cam_poll(cpas_base, off + 4, 1, 1, 5000);
		printf("dodge: CPAS channel v1 %u %#x %#x %#x %#x %u\n", i, ctl, status,
		    reg_rd(cpas_base, off), reg_rd(cpas_base, off + 4), (unsigned)ack);
		if (!ack) return false;
	}
	f->stage = 11;
	if (!dc_qos_read(0)) return false;
	/* qcom_scm_camera_update_camnoc_qos(STATIC, 0, NULL). No caller
	 * table, dynamic override, secure stream or direct QoS writes. */
	uint64_t answer = 0;
	int32_t status = adreno8_scm_call(0x4200180aULL, 0x83, 0, 0, 0, 0, &answer);
	printf("dodge: CPAS static v1 %d %#llx\n", (int)status, (unsigned long long)answer);
	if (status) return false;
	for (unsigned i = 0; i < 2; ++i)
		if (!cam_poll(cpas_base, dc_qctrl[i] + 4, 1, 1, 5000)) return false;
	if (!dc_qos_read(1)) return false;
	f->stage = 12;
	return cam_native_idle();
}

static bool
dc_cpas_down(struct dc_fabric *f)
{
	/* Called only after the writer has drained and mappings are gone.
	 * Keep clocks on if the power controller cannot confirm idle. */
	while (f->channels) {
		unsigned i = f->channels - 1;
		uint32_t off = dc_qctrl[i];
		reg_wr(cpas_base, off, 0);
		bool idle = cam_poll(cpas_base, off + 4, 1, 0, 5000);
		printf("dodge: CPAS stop v1 %u %#x %#x %u\n", i, reg_rd(cpas_base, off),
		    reg_rd(cpas_base, off + 4), (unsigned)idle);
		if (!idle) return false;
		f->channels--;
	}
	if (f->debug_xo) {
		uint32_t v = reg_rd(camcc_base, CAMCC_QDSS_DEBUG_XO_CBCR);
		if (v == UINT32_MAX) return false;
		reg_wr(camcc_base, CAMCC_QDSS_DEBUG_XO_CBCR, v & ~1u);
		if (!cam_poll(camcc_base, CAMCC_QDSS_DEBUG_XO_CBCR, 1, 0, 5000)) return false;
		f->debug_xo = false;
	}
	return true;
}

/* camcc-sun.c:1659-1693: AXI_RT uses clk_branch2_crm_ops, with no
 * software enable/disable. The child IFE_LITE uses clk_branch2_ops.
 * Require the acknowledged vote and both actual clock states. */
static bool
dc_rt_check(bool up)
{
	const unsigned vcd = CAM_CRM_C + 8 * CAM_CRM_VCD_STRIDE;
	uint32_t level = 0, branch = 0, cmd = 0, cfg = 0, status = 0;
	bool ok = false;
	for (unsigned tries = 0; tries < 500; ++tries) {
		level = reg_rd(cam_crm_base, vcd + 0x6c);
		branch = reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CBCR);
		cmd = reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CMD_RCGR);
		cfg = reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CFG_RCGR);
		status = reg_rd(cam_crm_base, CAM_CRM_RT_SW + 12);
		ok = dc_rt_confirm(up, level, branch, cmd, cfg, status);
		if (ok) break;
		delay_for_interval(10, NSEC_PER_USEC);
	}
	printf("dodge: CSI RT state v3 %u level %u raw %#x cmd %#x cfg %#x gate %#x status %#x ok %u\n",
	    (unsigned)up, level & 7u, level, cmd, cfg, branch, status, (unsigned)ok);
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
	return (cfg & CAM_RCG_FIELDS) == 0x100205 && cam_native_idle() && dc_cpas_up(f);
}

static bool
dc_rt_down(struct dc_fabric *f)
{
	if (!dc_cpas_down(f)) return false;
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
