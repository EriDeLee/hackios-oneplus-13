/* Read-only XNUP helper data, same lifetime and disk as the checked sensor
 * program. Never refer to a table or power sequence of a different module. */
#include "dodge_camera_link.h"

static const uint8_t *
dc_phy_program(void)
{
	static const uint8_t expected[SHA256_DIGEST_LENGTH] = {
		0x87,0x6d,0xb4,0x42,0xbe,0xa1,0xf8,0xf6,0x5a,0x39,0xfb,0xe5,0xb2,0x9c,0xcd,0xa0,
		0xb8,0x8b,0x62,0xb5,0x9e,0xae,0x9d,0xe3,0xba,0x95,0x57,0xf1,0x99,0x06,0x6e,0x5a
	};
	uint64_t bytes = 0;
	int disk = -1;
	const uint8_t *p = annibale_image_file("fw", "dodgemain-402-phy5.bin", &bytes, &disk);
	if (disk != 1 || !dc_phy_valid(p, bytes)) return NULL;
	uint8_t digest[SHA256_DIGEST_LENGTH];
	SHA256_CTX ctx;
	SHA256_Init(&ctx);
	SHA256_Update(&ctx, p, DC_PHY5_BYTES);
	SHA256_Final(digest, &ctx);
	return memcmp(digest, expected, sizeof(expected)) ? NULL : p;
}

enum { DC_TIMER5 = 0x100a4, DC_TIMER5_GATE = 0x100bc, DC_PHY5_GATE = 0x100c0 };
static const uint32_t dc_link_rcg[] = { DC_TIMER5, CAMCC_IFE_LITE_CMD_RCGR, CAMCC_IFE_LITE_CSID_CMD_RCGR };
static const uint32_t dc_link_cbcr[] = { DC_TIMER5_GATE, DC_PHY5_GATE, CAMCC_IFE_LITE_CPHY_RX_CBCR };
struct dc_link {
	vm_offset_t phy;
	uint32_t cmd[3], cfg[3], branch[3], irq, top_mask, level, cold0, cold1;
	unsigned roots, gates, step;
	bool pll, crm, phy_owned, csid;
};

static bool
dc_link_up(struct dc_link *l)
{
	l->step = 1;
	if (cam_native_clocks_owned || cam_native_pll_changed || cam_crm_failed || cam_native_reset_failed ||
	    !cam_native_idle() || reg_rd(camcc_base, 0) != 0x100 || reg_rd(camcc_base, 0x1106c) != 0x100000)
		return false;
	if (!cam_crm_base) cam_crm_base = ml_io_map(CAM_CRM_PHYS, CAM_CRM_SIZE);
	if (!cam_crm_base) return false;
	uint32_t enabled = reg_rd(cam_crm_base, CAM_CRM_COMMON + 12);
	uint32_t counts = reg_rd(cam_crm_base, CAM_CRM_COMMON + 4);
	l->step = 2;
	printf("dodge: PHY5 CRM enable %#x counts %#x\n", enabled, counts);
	if (!enabled || enabled == UINT32_MAX || counts == UINT32_MAX ||
	    ((counts >> 8) & 15) <= CAM_CRM_RX_VCD || !((counts >> 20) & 15)) return false;
	l->level = cam_native_rx_level();
	l->irq = reg_rd(cam_crm_base, CAM_CRM_RX_SW + 0x18);
	l->step = 3;
	uint32_t first = CAM_CRM_C + CAM_CRM_RX_VCD * CAM_CRM_VCD_STRIDE + CAM_CRM_LEVEL_STRIDE + 0x150;
	printf("dodge: PHY5 CRM level %u first %#x %#x irq %#x pending %#x\n", l->level,
	    reg_rd(cam_crm_base, first), reg_rd(cam_crm_base, first + 4), l->irq,
	    reg_rd(cam_crm_base, CAM_CRM_RX_SW + 0x10));
	if (!l->level || l->irq > 1 || reg_rd(cam_crm_base, CAM_CRM_RX_SW + 0x10)) return false;
	for (unsigned i = 0; i < 3; ++i) {
		uint32_t vote = reg_rd(cam_crm_base, CAM_CRM_RX_SW + i * 4);
		l->cmd[i] = reg_rd(camcc_base, dc_link_rcg[i]);
		l->cfg[i] = reg_rd(camcc_base, dc_link_rcg[i] + 4);
		l->branch[i] = reg_rd(camcc_base, dc_link_cbcr[i]);
		printf("dodge: PHY5 source %u vote %#x cmd %#x cfg %#x branch %#x\n",
		    i, vote, l->cmd[i], l->cfg[i], l->branch[i]);
		/* The R145 receiver guard already owns the two lite roots at XO.
		 * Never override another active/sleep/wake request or gate. */
		if (vote || l->cmd[i] == UINT32_MAX || (l->cmd[i] & 3) != (i ? 2u : 0u) ||
		    l->cfg[i] != (i ? 0x100001u : 0x100000u) || l->branch[i] != 0x88000000u) return false;
	}
	l->step = 4;
	for (unsigned i = 0; i < sizeof(cam_native_pll_offsets) / sizeof(uint32_t); i++) {
		cam_native_pll_saved[i] = reg_rd(camcc_base, cam_native_pll_offsets[i]);
		if (cam_native_pll_saved[i] == UINT32_MAX) return false;
	}
	if (cam_native_pll_saved[1] || (cam_native_pll_saved[4] & CAM_PLL_VOTE_RUN)) return false;
	l->pll = true;
	if (!cam_native_pll_enable() || (reg_rd(camcc_base, 0) & (CAM_PLL_LOCK | 1u)) != (CAM_PLL_LOCK | 1u))
		return false;
	/* 1.2 GHz PLL0 / 3 for timer5, / 4.5 for IFE and CSID. C-PHY RX is
	 * a shared CRM-managed clock. Use its own LUT and SW DRV0 vote. */
	for (unsigned i = 0; i < 3; ++i) {
		l->step = 5 + i;
		l->roots = i + 1;
		if (!cam_native_rcg_write(camcc_base, dc_link_rcg[i], i ? 0x100108 : 0x100105, 2) ||
		    !cam_poll(camcc_base, dc_link_rcg[i], 0x80000003u, 2u, 5000u)) {
			printf("dodge: PHY5 clock %u stopped cmd %#x cfg %#x\n", i,
			    reg_rd(camcc_base, dc_link_rcg[i]), reg_rd(camcc_base, dc_link_rcg[i] + 4));
			return false;
		}
	}
	l->step = 8;
	l->crm = true;
	if (!cam_native_crm_vote(CAM_CRM_RX_SW, CAM_CRM_RX_SW + 0x10, l->level, l->level, l->level)) return false;
	for (unsigned i = 0; i < 3; ++i) {
		l->step = 9 + i;
		if (reg_rd(camcc_base, dc_link_cbcr[i]) & 1u) return false;
		l->gates = i + 1;
		if (!cbcr_enable(camcc_base, dc_link_cbcr[i], true) ||
		    (reg_rd(camcc_base, dc_link_cbcr[i]) & 0x80000001u) != 1u) return false;
	}
	l->step = 12;
	uint32_t rx = reg_rd(camcc_base, 0x1106c);
	printf("dodge: PHY5 RX active cfg %#x level %u\n", rx, l->level);
	if ((rx & CAM_RCG_FIELDS) != 0x100108 || !cam_native_idle()) return false;
	l->phy = ml_io_map(0x0adb3000ul, 0x2000);
	if (!l->phy) return false;
	uint32_t lanes = reg_rd(l->phy, 0x1014);
	printf("dodge: PHY5 lanes %#x reset %#x refgen %#x\n", lanes,
	    reg_rd(l->phy, 0x1000), reg_rd(l->phy, 0x1184));
	if (lanes != 0) return false;
	l->step = 13;
	l->phy_owned = true;
	reg_wr(l->phy, 0x1000, 1);
	delay_for_interval(1, NSEC_PER_USEC);
	return cam_poll(l->phy, 0x1184u, 128, 128, 10000u);
}

/* R177: the writer's complete CSID reset and empty FIFO were already
 * acknowledged. Restore the receiver before giving up the CPAS path;
 * never issue a second reset with its AXI clock removed. Packet-only
 * probes, or failures before the writer was configured, still need one. */
static bool
dc_link_restore(struct dc_link *l, bool drained)
{
	if (l->csid) {
		if (cam_native_reset_failed || !cam_native_idle()) {
			printf("dodge: CSID restore busy v1 %u %u\n", (unsigned)drained, (unsigned)cam_native_reset_failed);
			return false;
		}
		csid_wr(0x208, 0);
		csid_wr(CAM980_RX_CFG0, 0);
		csid_wr(CAM980_RX_CFG1, 0);
		if (drained) {
			if (cam_capture.reset_status == UINT32_MAX || !(cam_capture.reset_status & 1u) ||
			    reg_rd(csid_lite_base, CAM980_WM_FIFO) || reg_rd(csid_lite_base, CAM980_BUF_MASK) ||
			    reg_rd(csid_lite_base, CAM980_PATH_MASK)) return false;
		} else if (!cam_native_reset(true)) return false;
		csid_wr(CAM980_RX_CFG0, l->cold0);
		csid_wr(CAM980_RX_CFG1, l->cold1);
		csid_wr(CAM980_TOP_MASK, l->top_mask);
		uint32_t cfg0 = reg_rd(csid_lite_base, CAM980_RX_CFG0), cfg1 = reg_rd(csid_lite_base, CAM980_RX_CFG1);
		uint32_t cap = reg_rd(csid_lite_base, 0x208), mask = reg_rd(csid_lite_base, CAM980_RX_MASK);
		uint32_t top = reg_rd(csid_lite_base, CAM980_TOP_MASK);
		bool ok = cfg0 == l->cold0 && cfg1 == l->cold1 && !cap && !mask &&
		    top == l->top_mask && cam_native_idle();
		printf("dodge: CSID restore v1 %u %#x %#x %#x %#x %#x %u\n", (unsigned)drained,
		    cfg0, cfg1, cap, mask, top, (unsigned)ok);
		if (!ok) return false;
		l->csid = false;
	}
	if (l->phy_owned) {
		reg_wr(l->phy, 0x1014, 0);
		reg_wr(l->phy, 0x1000, 1);
		delay_for_interval(1, NSEC_PER_USEC);
		uint32_t lanes = reg_rd(l->phy, 0x1014), reset = reg_rd(l->phy, 0x1000);
		printf("dodge: PHY5 parked v1 %#x %#x\n", lanes, reset);
		if (lanes != 0 || reset != 1) return false;
		l->phy_owned = false;
	}
	return true;
}

static bool
dc_link_down(struct dc_link *l)
{
	if (l->csid || l->phy_owned) return false;
	while (l->gates) {
		unsigned i = l->gates - 1;
		uint32_t v = reg_rd(camcc_base, dc_link_cbcr[i]);
		if (v == UINT32_MAX) return false;
		reg_wr(camcc_base, dc_link_cbcr[i], v & ~1u);
		if (!cam_poll(camcc_base, dc_link_cbcr[i], 0x80000001u, 0x80000000u, 5000u)) {
			printf("dodge: PHY5 gate held v1 %u %#x %#x\n", i, v, reg_rd(camcc_base, dc_link_cbcr[i]));
			return false;
		}
		l->gates--;
	}
	if (l->crm) {
		if (!cam_native_crm_vote(CAM_CRM_RX_SW, CAM_CRM_RX_SW + 0x10, 0, 0, 0)) return false;
		reg_wr(cam_crm_base, CAM_CRM_RX_SW + 0x18, l->irq);
		if (reg_rd(cam_crm_base, CAM_CRM_RX_SW + 0x18) != l->irq) return false;
		l->crm = false;
	}
	while (l->roots) {
		unsigned i = l->roots - 1;
		if (!cam_native_rcg_write(camcc_base, dc_link_rcg[i], l->cfg[i], l->cmd[i])) return false;
		l->roots--;
	}
	if (l->pll && cam_native_pll_changed) {
		uint32_t v = reg_rd(camcc_base, 0);
		if (v == UINT32_MAX) return false;
		reg_wr(camcc_base, 0, v & ~1u);
		reg_wr(camcc_base, 4, 0);
		for (unsigned i = 2; i < sizeof(cam_native_pll_offsets) / sizeof(uint32_t); ++i)
			reg_wr(camcc_base, cam_native_pll_offsets[i], cam_native_pll_saved[i]);
		reg_wr(camcc_base, 4, cam_native_pll_saved[1]);
		reg_wr(camcc_base, 0, cam_native_pll_saved[0]);
		if (!cam_poll(camcc_base, 0, CAM_PLL_LOCK | 5u, 0, 5000u)) return false;
		cam_native_pll_changed = false;
		l->pll = false;
	}
	return !cam_crm_failed && !cam_native_reset_failed;
}

static struct dc_packet
dc_packet_state(void)
{
	return (struct dc_packet){ reg_rd(csid_lite_base, 0x240), reg_rd(csid_lite_base, 0x244),
	    reg_rd(csid_lite_base, 0x248), reg_rd(csid_lite_base, 0x220), reg_rd(csid_lite_base, CAM980_RX_STATUS) };
}

static bool
dc_csi_cold(struct dc_link *l, bool initial)
{
	uint32_t a = reg_rd(csid_lite_base, CAM980_RX_CFG0), b = reg_rd(csid_lite_base, CAM980_RX_CFG1);
	uint32_t cap = reg_rd(csid_lite_base, 0x208);
	uint32_t top = reg_rd(csid_lite_base, CAM980_TOP_MASK), rx = reg_rd(csid_lite_base, CAM980_RX_MASK);
	uint32_t masks = rx | reg_rd(csid_lite_base, CAM980_BUF_MASK) |
	    reg_rd(csid_lite_base, CAM980_PATH_MASK);
	struct dc_packet snap = dc_packet_state();
	bool idle = cam_native_idle();
	printf("dodge: CSI cold v3 %u %u %#x %#x %#x %#x %#x %#x %u %#x %#x %#x %#x\n",
	    (unsigned)initial, (unsigned)idle, a, b, cap, top, rx, masks, snap.count,
	    snap.header, snap.ecc, snap.crc, snap.rx);
	if (initial) {
		printf("dodge: CSI RT gates %#x %#x cfg %#x votes %#x %#x %#x ack %#x irq %#x\n",
		    reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CBCR), reg_rd(camcc_base, CAMCC_CAMNOC_RT_IFE_LITE_CBCR),
		    reg_rd(camcc_base, CAMCC_CAMNOC_AXI_RT_CFG_RCGR), reg_rd(cam_crm_base, CAM_CRM_RT_SW),
		    reg_rd(cam_crm_base, CAM_CRM_RT_SW + 4), reg_rd(cam_crm_base, CAM_CRM_RT_SW + 8),
		    reg_rd(cam_crm_base, CAM_CRM_RT_IRQ), reg_rd(cam_crm_base, CAM_CRM_RT_IRQ + 8));
	}
	if (!idle || !dc_csi_unrouted(a, b, cap, top, masks, &snap)) return false;
	if (initial) {
		l->cold0 = a;
		l->cold1 = b;
		l->top_mask = top;
	}
	return a == l->cold0 && b == l->cold1 && top == l->top_mask;
}

static bool
dc_link_program(struct dc_link *l, const uint8_t *p)
{
	l->step = 14;
	if (!dc_csi_cold(l, true)) return false;
	reg_wr(l->phy, 0x1014, 0x2a);
	reg_wr(l->phy, 0x1084, 0);
	reg_wr(l->phy, 0x108c, 0x0e);
	delay_for_interval(1, NSEC_PER_USEC);
	reg_wr(l->phy, 0x101c, 0x7a);
	reg_wr(l->phy, 0x1018, 1);
	for (unsigned i = 0; i < 108; ++i, p += 16) {
		reg_wr(l->phy, dc_phy_word(p), dc_phy_value(p));
		unsigned us = dc_phy_word(p + 8);
		if (us) delay_for_interval(us, NSEC_PER_USEC);
	}
	delay_for_interval(100, NSEC_PER_USEC);
	reg_wr(l->phy, 0x1000, 0x0e);
	delay_for_interval(3048, NSEC_PER_USEC);
	uint32_t lanes = reg_rd(l->phy, 0x1014), reset = reg_rd(l->phy, 0x1000);
	printf("dodge: PHY5 programmed %#x reset %#x trio %#x %#x %#x\n", lanes, reset,
	    reg_rd(l->phy, 0x358), reg_rd(l->phy, 0x758), reg_rd(l->phy, 0xb58));
	if (lanes != 0x2a || reset != 0x0e || !dc_csi_cold(l, false)) return false;
	l->step = 15;
	/* Like cam_ife_csid_ver2_internal_reset, cut off the input *before*
	 * software reset, only once both samples agree on idle ownership. */
	l->csid = true;
	if (!cam_native_reset(true)) {
		printf("dodge: CSI reset failed %#x\n", cam_capture.reset_status);
		return false;
	}
	if (!cam_native_idle()) return false;
	l->step = 16;
	csid_wr(CAM980_RX_CLEAR, UINT32_MAX);
	csid_wr(CAM980_IRQ_COMMAND, 1);
	csid_wr(CAM980_RX_CFG0, DC_CSI_RX0);
	csid_wr(CAM980_RX_CFG1, DC_CSI_RX1);
	csid_wr(0x208, DC_CSI_CAPTURE);
	uint32_t a = reg_rd(csid_lite_base, CAM980_RX_CFG0), b = reg_rd(csid_lite_base, CAM980_RX_CFG1);
	uint32_t cap = reg_rd(csid_lite_base, 0x208);
	printf("dodge: CSI configured %#x %#x capture %#x\n", a, b, cap);
	if (a != DC_CSI_RX0 || b != DC_CSI_RX1 || cap != DC_CSI_CAPTURE || !cam_native_idle()) return false;
	l->step = 17;
	struct dc_packet before = dc_packet_state();
	printf("dodge: CSI baseline %u %#x %#x %#x %#x\n", before.count, before.header,
	    before.ecc, before.crc, before.rx);
	return !before.count && !before.header && !before.crc && !before.ecc && !before.rx;
}

static bool
dc_link_packets(struct dc_link *l, const uint8_t *p, struct dc_burst_result *s)
{
	if (!dc_link_program(l, p)) return false;
	struct dc_packet before = dc_packet_state();
	if (before.count || before.header || before.crc || before.ecc || before.rx) return false;
	bool sensor = dc_burst_run(s);
	struct dc_packet after = dc_packet_state();
	printf("dodge: CSI detail v1 cphy %#x unmapped %#x footer %#x trio %#x %#x %#x\n",
	    reg_rd(csid_lite_base, 0x22c), reg_rd(csid_lite_base, 0x210), reg_rd(csid_lite_base, 0x228),
	    reg_rd(l->phy, 0x358), reg_rd(l->phy, 0x758), reg_rd(l->phy, 0xb58));
	bool match = sensor && dc_packets_match(&before, &after) && cam_native_idle();
	printf("dodge: CSI packets v1 %u %u %#x %#x %#x %#x %u\n", (unsigned)sensor, after.count,
	    after.header, after.ecc, after.crc, after.rx, (unsigned)match);
	return match;
}
