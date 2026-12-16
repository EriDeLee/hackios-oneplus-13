/* .402 5D0D primary sensor identification, independent of the K90 ISP.
 * Two reads of 0016 over SDA1/SCL1. Use GPIO open drain for this
 * transaction: no shared Titan reset, queue writes or capture DMA. */
#include "dodge_camera_probe.inc"
#include "dodge_camera_mode.inc"
#include "dodge_camera_receiver.inc"
#include "dodge_camera_burst.inc"
#include "dodge_camera_rail.h"
#include "dodge_camera_link.inc"
#include "dodge_camera_fabric.inc"
#include "dodge_camera_dma.inc"
#include "dodge_camera_writer.inc"

/* The four AO clock enables at the end of cam_cc_sun_probe in the
 * original .402 vendor_boot. No resets or PLL programming are needed. */
static const uint32_t dc_ao[] = { CAMCC_DRV_AHB_CBCR, CAMCC_DRV_XO_CBCR, CAMCC_XO_CBCR, CAMCC_SLEEP_CBCR };
struct dodge_cam_board {
	vm_offset_t core, owner, obs, out[2];
	uint32_t apid[DCAM_COUNT + 2], gpio[3], io[3];
	uint8_t saved[2][6];
	uint32_t ao[4], ao_changes;
	uint32_t ahb, xo, cam_ahb, vote, cfg, cmd, clock, sleep_clock, sleep_cmd, sleep_cfg;
	bool pins, mclk, branch, sleep_owned, sleep_root, b14_vote_only, titan_owned;
	const uint8_t *program;
	const uint8_t *phy_program;
	bool mode_ok;
	struct dc_rx rx;
	uint32_t phy_votes, burst;
	bool burst_ok;
	struct dc_burst_result observed;
};
static const uint8_t dc_regs[] = {0x41, 0x42, 0x45, 0x40, 0x44, 0x46};
static const uint32_t dc_pins[] = {90, 115, 116};

static bool
dc_channel(struct dodge_cam_board *b, unsigned index, unsigned ppid, int gpio)
{
	unsigned n = reg_rd(b->core, 4) & 0x7ffu;
	if (!n || n > 1024) return false;
	for (unsigned i = 0; i < n; i++) {
		uint32_t map = reg_rd(b->core, 0x2000 + 4 * i);
		if (((map >> 8) & 0xfff) != ppid) continue;
		if (gpio >= 0) {
			if (reg_rd(b->owner, 4 * i) & 7) continue;
			b->out[gpio] = ml_io_map(0x0c500000ul + i * 4096ul, 4096);
			if (!b->out[gpio]) return false;
		}
		b->apid[index] = i;
		return true;
	}
	return false;
}

static bool
dc_spmi(vm_offset_t channel, uint8_t off, uint8_t *data, bool write)
{
	uint32_t status = 0;
	annibale_spmi_lock();
	if (write) reg_wr(channel, 0x10, *data);
	reg_wr(channel, 0, (write ? 0u : 13u << 27) | (uint32_t)off << 4);
	for (unsigned i = 0; i < 500; i++) {
		status = reg_rd(channel, 8) & 15;
		if (status) break;
		delay_for_interval(1, NSEC_PER_USEC);
	}
	if (status == 1 && !write) *data = (uint8_t)reg_rd(channel, 0x18);
	annibale_spmi_unlock();
	return status == 1;
}

static bool
dc_read(struct dodge_cam_board *b, unsigned index, uint8_t off, uint8_t *data)
{
	return dc_spmi(b->obs + 32 * b->apid[index], off, data, false);
}

static bool
dc_gpio(struct dodge_cam_board *b, unsigned pin, uint8_t off, uint8_t data)
{
	uint8_t check;
	return dc_spmi(b->out[pin], off, &data, true) &&
	    dc_read(b, pin ? DCAM_VANA : DCAM_PINS, off, &check) && check == data;
}

/* R180 left DCAM_RESET_HIGH pending even though the sensor never
 * streamed. Keep the write and its observer separate: only an ACKed
 * assertion may wait for the PMIC readback. Never repeat a write here. */
static bool
dc_assert_reset(struct dodge_cam_board *b)
{
	uint8_t low = 0, check = 0xff;
	bool ack = dc_spmi(b->out[0], 0x44, &low, true);
	for (unsigned i = 0; ack && i < 4; ++i) {
		if (i) delay_for_interval(40, NSEC_PER_USEC);
		if (dc_read(b, DCAM_PINS, 0x44, &check) && check == 0) {
			printf("dodge: sensor reset v1 1 %u 0\n", i + 1);
			return true;
		}
	}
	printf("dodge: sensor reset v1 %u 0 %#x\n", (unsigned)ack, (unsigned)check);
	return false;
}

static bool
dc_prepare(struct dodge_cam_board *b)
{
	static const uint16_t ids[] = {0x88c, 0x88e, 0x14d, 0xc45, 0xc41, 0xc44, 0xc46};
	b->core = ml_io_map(CAM_SPMI_CORE_PHYS, CAM_SPMI_CORE_SIZE);
	b->owner = ml_io_map(0x0c42d000ul, 0x4000);
	b->obs = ml_io_map(CAM_SPMI_OBSRV_PHYS, 0x8000);
	tlmm_base = ml_io_map(TLMM_PHYS, TLMM_SIZE);
	gcc_base = ml_io_map(GCC_PHYS, GCC_SIZE);
	mclkcc_base = ml_io_map(MCLKCC_PHYS, MCLKCC_SIZE);
	camcc_base = ml_io_map(CAMCC_PHYS, CAMCC_SIZE);
	if (!b->core || !b->owner || !b->obs || !tlmm_base || !gcc_base || !mclkcc_base || !camcc_base ||
	    (reg_rd(b->core, 0) >> 28) != 7) return false;
	for (unsigned i = 0; i < 3; i++) {
		b->gpio[i] = reg_rd(tlmm_base, dc_pins[i] * 4096);
		b->io[i] = reg_rd(tlmm_base, dc_pins[i] * 4096 + 4);
		if (b->gpio[i] == UINT32_MAX || b->io[i] == UINT32_MAX ||
		    (b->gpio[i] & 0x3c) || ((b->gpio[i] & 0x200) && (b->io[i] & 2)) ||
		    (b->gpio[i] & 0x1800) == 0x800) return false;
	}
	bool complete = true;
	for (unsigned i = 0; i <= DCAM_VAF; i++) {
		uint8_t type = 0, status = 0, en = 0;
		bool mapped = dc_channel(b, i, ids[i], i < 2 ? (int)i : -1);
		bool readable = mapped && dc_read(b, i, 4, &type);
		uint32_t address = i < 2 ? 0 : annibale_cmd_db_lookup(dodge_cam_requests[i].rpmh, NULL, NULL);
		printf("dodge: camera supply %u ppid %#x mapped %u apid %u read %u type %#x vrm %#x\n",
		    i, (unsigned)ids[i], mapped ? 1u : 0u, b->apid[i], readable ? 1u : 0u,
		    (unsigned)type, address);
		/* R20: PM8550 L14 has no APPS observer. This 2.8 V rail
		 * belongs to the main module and its EEPROM. The ST FTS bus
		 * is disabled on 5D0D. The stock interface is RPMh only. */
		if (i == DCAM_CUSTOM2 && !mapped && address == 0x41800 && dodge_cam_requests[i].uv == 2800000) {
			b->b14_vote_only = true;
			continue;
		}
		if (!readable || type != (i < 2 ? 0x10 : 4)) {
			complete = false;
			continue;
		}
		if (i < 2) {
			for (unsigned j = 0; j < sizeof(dc_regs); j++)
				if (!dc_read(b, i, dc_regs[j], &b->saved[i][j])) return false;
			if ((b->saved[i][5] & 128) && (b->saved[i][4] & 128)) return false;
		} else {
			if (((address >> 16) & 15) != 4 || !dc_read(b, i, 8, &status) ||
			    !dc_read(b, i, 0x46, &en) || ((status | en) & 128)) {
				printf("dodge: camera shared rail %u not idle\n", i);
				complete = false;
			}
		}
	}
	if (!complete) {
		unsigned n = reg_rd(b->core, 4) & 0x7ff, count = 0;
		/* Only report the arbiter table for the two physical LDO banks.
		 * An unmapped rail never warrants a guessed channel or a vote. */
		for (unsigned i = 0; i < n && i < 1024 && count < 32; i++) {
			uint32_t ppid = (reg_rd(b->core, 0x2000 + 4 * i) >> 8) & 0xfff;
			if ((ppid >= 0x140 && ppid < 0x160) || (ppid >= 0xc40 && ppid < 0xc50)) {
				printf("dodge: camera LDO range ppid %#x apid %u\n", ppid, i);
				count++;
			}
		}
	}
	return complete;
}

static bool
dc_titan_power(struct dodge_cam_board *b, bool on)
{
	/* The stock cam_clk supply is the same domain as CCI0. R28 saw
	 * exactly this cold, software-collapsed state after the four AO
	 * gates. Do not take a running or hardware-managed camera domain. */
	if (!on && !b->titan_owned) return true;
	uint32_t ctl = reg_rd(camcc_base, CAMCC_TITAN_TOP_GDSC);
	uint32_t cfg = reg_rd(camcc_base, CAMCC_TITAN_TOP_CFG_GDSCR);
	if (ctl == UINT32_MAX || cfg == UINT32_MAX || (ctl & 2)) return false;
	if (on && (ctl != 0x0222f801 || cfg != 0x04088000)) return false;
	if (on) b->titan_owned = true;
	/* .402 gdsc-regulator: update only SW_COLLAPSE and wait for
	 * CFG_GDSCR.PWR_UP_COMPLETE or PWR_DN_COMPLETE, respectively. */
	reg_wr(camcc_base, CAMCC_TITAN_TOP_GDSC, on ? ctl & ~1u : ctl | 1u);
	for (unsigned n = 0; n < 2000; n++) {
		delay_for_interval(2, NSEC_PER_USEC);
		cfg = reg_rd(camcc_base, CAMCC_TITAN_TOP_CFG_GDSCR);
		if (cfg == UINT32_MAX || (cfg & 0x18000u) == (on ? 0x10000u : 0x8000u)) break;
	}
	ctl = reg_rd(camcc_base, CAMCC_TITAN_TOP_GDSC);
	bool ok = ctl != UINT32_MAX && cfg != UINT32_MAX &&
	    (ctl & 3u) == (on ? 0u : 1u) && (cfg & 0x18000u) == (on ? 0x10000u : 0x8000u);
	printf("dodge: camera Titan request %u control %#x cfg %#x confirmed %u\n",
	    (unsigned)on, ctl, cfg, (unsigned)ok);
	if (ok && !on) b->titan_owned = false;
	return ok;
}

/* .402 clk-qcom.ko: clk_rcg2_enable first forces the root, waits for
 * ROOT_OFF to clear, then updates CFG. All eight Sun BIST MCLK RCGs
 * carry the HW_CLK_CTRL flag (bit 20). Drop the temporary force before
 * requesting the branch. Restore the saved value with the same handshake. */
static bool
dc_mclk_root(uint32_t cfg, uint32_t original)
{
	uint32_t cmd = reg_rd(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR);
	if (cmd & 1u) return false;
	reg_wr(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR, cmd | 2u);
	bool ready = false;
	for (unsigned i = 0; i < 500; i++) {
		cmd = reg_rd(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR);
		if ((cmd & 0x80000003u) == 2) { ready = true; break; }
		delay_for_interval(1, NSEC_PER_USEC);
	}
	bool changed = ready && cam_native_rcg_write(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR, cfg, 2);
	cmd = reg_rd(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR);
	if (cmd & 1u) return false;
	reg_wr(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR, (cmd & ~2u) | (original & 2u));
	return changed && !((reg_rd(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR) ^ original) & 3u);
}

static enum dodge_cam_claim
dc_claim(void *ctx, enum dodge_cam_resource key, const struct dodge_cam_request *req)
{
	struct dodge_cam_board *b = ctx;
	if (key == DCAM_PINS) {
		if (!dc_prepare(b)) return DCAM_DENIED;
		/* VIN1, bias disabled, drive 2, output, low, enabled. Do not
		 * turn on an inherited high output when changing the direction. */
		const uint8_t setup[] = {1, 5, 2, 1, 0, 128};
		b->pins = true;
		for (unsigned i = 0; i < 2; i++) {
			if (!dc_gpio(b, i, 0x44, 0)) return DCAM_PARTIAL;
			for (unsigned j = 0; j < sizeof(dc_regs); j++)
				if (!dc_gpio(b, i, dc_regs[j], setup[j])) return DCAM_PARTIAL;
		}
		return DCAM_HELD;
	}
	if (key == DCAM_VANA || key == DCAM_RESET_HIGH)
		return dc_gpio(b, key == DCAM_VANA, 0x44, 128) ? DCAM_HELD : DCAM_PARTIAL;
	if (req->rpmh) {
		uint8_t status;
		if (key == DCAM_CUSTOM2 && b->b14_vote_only) {
			if (annibale_cmd_db_lookup(req->rpmh, NULL, NULL) != 0x41800) return DCAM_DENIED;
			if (!annibale_rpmh_regulator(req->rpmh, 2800, true, ANNIBALE_RPMH_MODE_HPM))
				return DCAM_PARTIAL;
			delay_for_interval(500, NSEC_PER_USEC);
			return DCAM_HELD;
		}
		if (!dc_read(b, key, 8, &status) || (status & 128)) return DCAM_DENIED;
		if (!annibale_rpmh_regulator(req->rpmh, req->uv / 1000, true, ANNIBALE_RPMH_MODE_HPM))
			return DCAM_PARTIAL;
		for (unsigned i = 0; i < 100; i++) {
			if (!dc_read(b, key, 8, &status)) return DCAM_PARTIAL;
			if (status & 128) return DCAM_HELD;
			delay_for_interval(20, NSEC_PER_USEC);
		}
		return DCAM_PARTIAL;
	}
	if (key == DCAM_TITAN) {
		/* Like gcc_sun_probe, read back the AHB vote, not its halt
		 * indication: this branch can idle between MMIO accesses. */
		b->ahb = reg_rd(gcc_base, GCC_CAM_BIST_MCLK_AHB_CBCR);
		b->xo = reg_rd(gcc_base, GCC_CAMERA_XO_CBCR);
		b->cam_ahb = reg_rd(gcc_base, GCC_CAMERA_AHB_CBCR);
		b->vote = reg_rd(gcc_base, GCC_APSS_VOTE_1);
		if (b->ahb == UINT32_MAX || b->xo == UINT32_MAX ||
		    b->cam_ahb == UINT32_MAX || b->vote == UINT32_MAX) return DCAM_DENIED;
		b->branch = true;
		reg_wr(gcc_base, GCC_APSS_VOTE_1, b->vote | GCC_VOTE1_CAMERA_BITS);
		bool enabled = (reg_rd(gcc_base, GCC_APSS_VOTE_1) & GCC_VOTE1_CAMERA_BITS) == GCC_VOTE1_CAMERA_BITS &&
		    cbcr_enable(gcc_base, GCC_CAMERA_AHB_CBCR, false) &&
		    cbcr_enable(gcc_base, GCC_CAMERA_XO_CBCR, true) &&
		    cbcr_enable(gcc_base, GCC_CAM_BIST_MCLK_AHB_CBCR, false);
		printf("dodge: camera clocks XO %#x AHB %#x ready %u\n", reg_rd(gcc_base, GCC_CAMERA_XO_CBCR),
		    reg_rd(gcc_base, GCC_CAM_BIST_MCLK_AHB_CBCR), (unsigned)enabled);
		if (!enabled) return DCAM_PARTIAL;
		for (unsigned i = 0; i < sizeof(dc_ao) / sizeof(dc_ao[0]); i++) {
			b->ao[i] = reg_rd(camcc_base, dc_ao[i]);
			if (b->ao[i] == UINT32_MAX) return DCAM_PARTIAL;
			if (!(b->ao[i] & 1)) {
				b->ao_changes |= 1u << i;
				if (!cbcr_enable(camcc_base, dc_ao[i], false)) return DCAM_PARTIAL;
			}
		}
		uint32_t top = reg_rd(camcc_base, CAMCC_TITAN_TOP_GDSC);
		uint32_t state = reg_rd(camcc_base, CAMCC_TITAN_TOP_CFG_GDSCR);
		printf("dodge: camera Titan %#x/%#x AO %#x/%#x/%#x/%#x changed %#x\n", top, state,
		    b->ao[0], b->ao[1], b->ao[2], b->ao[3], b->ao_changes);
		if (top == UINT32_MAX || state == UINT32_MAX || !dc_titan_power(b, true)) return DCAM_PARTIAL;
		/* Sun's CAM_BIST_MCLK_CC_SLEEP_CLK is a critical branch. */
		b->sleep_clock = reg_rd(mclkcc_base, MCLKCC_SLEEP_CBCR);
		b->sleep_cmd = reg_rd(mclkcc_base, MCLKCC_SLEEP_CMD_RCGR);
		b->sleep_cfg = reg_rd(mclkcc_base, MCLKCC_SLEEP_CFG_RCGR);
		printf("dodge: camera sleep cmd %#x cfg %#x branch %#x\n", b->sleep_cmd, b->sleep_cfg, b->sleep_clock);
		if (b->sleep_clock == UINT32_MAX || b->sleep_cfg == UINT32_MAX || (b->sleep_cmd & 1)) return DCAM_PARTIAL;
		if (!(b->sleep_clock & 1)) {
			if (!(b->sleep_cmd & 2)) {
				b->sleep_root = true;
				if (!cam_native_rcg_write(mclkcc_base, MCLKCC_SLEEP_CMD_RCGR,
				    (b->sleep_cfg & ~CAM_RCG_FIELDS) | 1, 2)) return DCAM_PARTIAL;
			}
			b->sleep_owned = true;
			if (!cbcr_enable(mclkcc_base, MCLKCC_SLEEP_CBCR, true)) return DCAM_PARTIAL;
		}
		return DCAM_HELD;
	}
	if (key == DCAM_MCLK) {
		b->cmd = reg_rd(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR);
		b->cfg = reg_rd(mclkcc_base, MCLKCC_MCLK1_CFG_RCGR);
		b->clock = reg_rd(mclkcc_base, MCLKCC_MCLK1_CBCR);
		printf("dodge: camera MCLK1 prior cmd %#x cfg %#x branch %#x sleep %#x\n",
		    b->cmd, b->cfg, b->clock, b->sleep_clock);
		if ((b->cmd & 3) || b->cfg == UINT32_MAX || (b->clock & 1) || req->hz != 19200000)
			return DCAM_DENIED;
		b->mclk = true;
		tlmm_config_pin(90, 1, 0, 1, false, false);
		bool ok = (reg_rd(tlmm_base, 90 * 4096) & 0x3c) == 4 &&
		    dc_mclk_root((b->cfg & ~CAM_RCG_FIELDS) | 0x100001, b->cmd) &&
		    cbcr_enable(mclkcc_base, MCLKCC_MCLK1_CBCR, true);
		/* R23/R24: the root reports running but HALT stays high on
		 * the branch. Check the actual MCLK pin before lifting reset. */
		if (!ok && reg_rd(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR) == 0 &&
		    reg_rd(mclkcc_base, MCLKCC_MCLK1_CFG_RCGR) == 0x100001 &&
		    reg_rd(mclkcc_base, MCLKCC_MCLK1_CBCR) == 0x88000001 &&
		    (reg_rd(tlmm_base, 90 * 4096) & 0x3ff) == 0x44) {
			unsigned changes = 0, high = 0;
			bool last = tlmm_get_in(90);
			for (unsigned i = 0; i < 1024; i++) {
				bool now = tlmm_get_in(90);
				changes += now != last;
				high += now;
				last = now;
			}
			printf("dodge: camera MCLK1 GPIO90 transitions %u high %u of 1024\n", changes, high);
			ok = changes >= 64 && high >= 128 && high <= 896;
		}
		printf("dodge: camera MCLK1 pin %#x cmd %#x cfg %#x branch %#x ready %u\n",
		    reg_rd(tlmm_base, 90 * 4096), reg_rd(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR),
		    reg_rd(mclkcc_base, MCLKCC_MCLK1_CFG_RCGR), reg_rd(mclkcc_base, MCLKCC_MCLK1_CBCR), (unsigned)ok);
		return ok ? DCAM_HELD : DCAM_PARTIAL;
	}
	if (key == DCAM_CCI) {
		for (unsigned i = 1; i <= 2; i++) {
			reg_wr(tlmm_base, dc_pins[i] * 4096 + 4, 0);
			tlmm_config_pin(dc_pins[i], 0, 3, 0, false, false);
		}
		delay_for_interval(50, NSEC_PER_USEC);
		return tlmm_get_in(115) && tlmm_get_in(116) ? DCAM_HELD : DCAM_PARTIAL;
	}
	return DCAM_DENIED;
}

static bool
dc_restore_pin(struct dodge_cam_board *b, unsigned i)
{
	uint32_t off = dc_pins[i] * 4096;
	reg_wr(tlmm_base, off + 4, b->io[i] & 2);
	reg_wr(tlmm_base, off, b->gpio[i]);
	return reg_rd(tlmm_base, off) == b->gpio[i];
}

static bool
dc_release(void *ctx, enum dodge_cam_resource key)
{
	struct dodge_cam_board *b = ctx;
	const struct dodge_cam_request *req = &dodge_cam_requests[key];
	if (req->rpmh) {
		if (key == DCAM_CUSTOM2 && b->b14_vote_only) {
			/* Withdraw the AP vote; leave voltage, mode and other voters alone. */
			return annibale_cmd_db_lookup(req->rpmh, NULL, NULL) == 0x41800 &&
			    annibale_rpmh_regulator(req->rpmh, 0, false, ANNIBALE_RPMH_MODE_NONE);
		}
		/* Only withdraw enable first. RPMh completion and the change at
		 * the PMIC need not be simultaneous. Restore idle voltage after off. */
		bool ok = annibale_rpmh_regulator(req->rpmh, 0, false, ANNIBALE_RPMH_MODE_NONE);
		uint8_t en = 0xff, status = 0xff;
		for (unsigned i = 0; ok && i < 250; i++) {
			if (!dc_read(b, key, 0x46, &en) || !dc_read(b, key, 8, &status)) break;
			if (!((en | status) & 128)) {
				return annibale_rpmh_regulator(req->rpmh, key == DCAM_VAF ? 2800 : req->uv / 1000,
				    false, ANNIBALE_RPMH_MODE_LPM);
			}
			delay_for_interval(40, NSEC_PER_USEC);
		}
		printf("dodge: camera release %u ack %u enable %#x status %#x\n", key, (unsigned)ok, en, status);
		return false;
	}
	if (key == DCAM_RESET_HIGH) return dc_assert_reset(b);
	if (key == DCAM_VANA) return dc_gpio(b, 1, 0x44, 0);
	if (key == DCAM_PINS && b->pins) {
		bool ok = true;
		for (unsigned i = 0; i < 2; i++) {
			ok = dc_gpio(b, i, 0x46, 0) && ok;
			for (unsigned j = 0; j < sizeof(dc_regs); j++)
				ok = dc_gpio(b, i, dc_regs[j], b->saved[i][j]) && ok;
		}
		return ok;
	}
	if (key == DCAM_CCI) {
		bool ok = dc_restore_pin(b, 1);
		return dc_restore_pin(b, 2) && ok;
	}
	if (key == DCAM_MCLK && b->mclk) {
		reg_wr(mclkcc_base, MCLKCC_MCLK1_CBCR, b->clock);
		bool ok = dc_mclk_root(b->cfg, b->cmd);
		return dc_restore_pin(b, 0) && ok && !(reg_rd(mclkcc_base, MCLKCC_MCLK1_CBCR) & 1);
	}
	if (key == DCAM_TITAN && b->branch) {
		bool ok = true;
		if (!dc_rx_release(&b->rx)) return false;
		if (b->sleep_owned) {
			reg_wr(mclkcc_base, MCLKCC_SLEEP_CBCR, b->sleep_clock);
			ok = !(reg_rd(mclkcc_base, MCLKCC_SLEEP_CBCR) & 1u);
		}
		if (b->sleep_root) ok = cam_native_rcg_write(mclkcc_base, MCLKCC_SLEEP_CMD_RCGR,
		    b->sleep_cfg, b->sleep_cmd) && ok;
		if (!dc_titan_power(b, false)) return false;
		for (unsigned n = sizeof(dc_ao) / sizeof(dc_ao[0]); n; n--) {
			unsigned i = n - 1;
			if (!(b->ao_changes & (1u << i))) continue;
			uint32_t before = reg_rd(camcc_base, dc_ao[i]);
			if (before == UINT32_MAX) { ok = false; continue; }
			reg_wr(camcc_base, dc_ao[i], before & ~1u);
			if (reg_rd(camcc_base, dc_ao[i]) & 1u) ok = false;
		}
		reg_wr(gcc_base, GCC_CAM_BIST_MCLK_AHB_CBCR, b->ahb);
		reg_wr(gcc_base, GCC_CAMERA_XO_CBCR, b->xo);
		reg_wr(gcc_base, GCC_CAMERA_AHB_CBCR, b->cam_ahb);
		uint32_t votes = reg_rd(gcc_base, GCC_APSS_VOTE_1);
		if (votes == UINT32_MAX) return false;
		reg_wr(gcc_base, GCC_APSS_VOTE_1, (votes & ~GCC_VOTE1_CAMERA_BITS) | (b->vote & GCC_VOTE1_CAMERA_BITS));
		return ok && !((reg_rd(gcc_base, GCC_CAM_BIST_MCLK_AHB_CBCR) ^ b->ahb) & 1) &&
		    !((reg_rd(gcc_base, GCC_APSS_VOTE_1) ^ b->vote) & GCC_VOTE1_CAMERA_BITS) &&
		    !((reg_rd(gcc_base, GCC_CAMERA_AHB_CBCR) ^ b->cam_ahb) & 1) &&
		    !((reg_rd(gcc_base, GCC_CAMERA_XO_CBCR) ^ b->xo) & 1);
	}
	return false;
}

static void
dc_delay(void *ctx __unused, uint32_t us)
{
	delay_for_interval(us, NSEC_PER_USEC);
}

static bool
dc_burst_get(uint16_t reg, uint8_t *out)
{
	return od_i2c_read_bytes(115, 116, 0x1a, reg, out, 1);
}

static bool
dc_burst_set(uint16_t reg, uint8_t value)
{
	return od_i2c_write_bytes(115, 116, 0x1a, (uint8_t)(reg >> 8), (uint8_t)reg, value, 3);
}

static void
dc_burst_wait(unsigned us)
{
	delay_for_interval(us, NSEC_PER_USEC);
}

static enum dc_phy_condition
dc_phy_observe(struct dodge_cam_board *b, unsigned i, struct dc_phy_state *s)
{
	unsigned index = DCAM_COUNT + i;
	uint8_t end_status, end_enable;
	if (!dc_read(b, index, 4, &s->type) || s->type != 4 ||
	    !dc_read(b, index, 8, &s->status) || !dc_read(b, index, 0x46, &s->enable) ||
	    !dc_read(b, index, 0x40, &s->low) || !dc_read(b, index, 0x41, &s->high) ||
	    !dc_read(b, index, 0x45, &s->mode) || !dc_read(b, index, 8, &end_status) ||
	    !dc_read(b, index, 0x46, &end_enable) || s->status != end_status || s->enable != end_enable)
		return DC_PHY_UNKNOWN;
	return dc_phy_check(&dc_phy_rails[i], s);
}

static void
dc_shutdown_path(struct dc_rx *rx, struct dc_writer *w, struct dc_dma *m, struct dc_link *l, struct dc_fabric *f)
{
	if (rx->blocked) return;
	/* DMA retains its backing on an uncertain fence. No register
	 * accesses to the receiver or PHY after AXI shutdown. */
	if (!dc_writer_drain(w) || !dc_dma_down(m) || !dc_link_restore(l, w->drained) ||
	    !dc_rt_down(f) || !dc_link_down(l)) rx->blocked = true;
	printf("dodge: CSI shutdown v2 %u %u %u %u %u %u %u\n", (unsigned)w->drained,
	    (unsigned)m->translated, (unsigned)l->csid, (unsigned)l->phy_owned,
	    f->channels, l->gates, (unsigned)rx->blocked);
}

static bool
dc_supply_check(struct dodge_cam_board *b, enum dc_phy_condition initial[2])
{
	for (unsigned i = 0; i < 2; ++i) {
		const struct dc_phy_rail *r = &dc_phy_rails[i];
		uint32_t vrm = annibale_cmd_db_lookup(r->name, NULL, NULL);
		struct dc_phy_state s = {0};
		bool mapped = vrm == r->vrm && dc_channel(b, DCAM_COUNT + i, r->ppid, -1);
		initial[i] = mapped ? dc_phy_observe(b, i, &s) : DC_PHY_UNKNOWN;
		printf("dodge: PHY5 supply v2 %u ppid %#x vrm %#x map %u type %#x status %#x enable %#x mv %u mode %#x state %u\n",
		    i, r->ppid, vrm, (unsigned)mapped, (unsigned)s.type, (unsigned)s.status, (unsigned)s.enable,
		    (unsigned)s.low | (unsigned)s.high << 8, (unsigned)s.mode, (unsigned)initial[i]);
	}
	return initial[0] && initial[1] && cam_native_idle();
}

/* Use the same cold-start sequence for one or two buffers. The two
 * extra WM status registers are checked only with the functional clocks
 * running, and before any receiver reset, mapping or address submission. */
static bool
dc_link_inputs(struct dodge_cam_board *b)
{
	struct dc_phy_state state;
	bool idle = dc_extra_idle();
	bool first = idle && dc_phy_observe(b, 0, &state) == DC_PHY_POWERED;
	bool second = first && dc_phy_observe(b, 1, &state) == DC_PHY_POWERED;
	printf("dodge: PHY5 inputs v1 %u %u %u\n", (unsigned)idle, (unsigned)first, (unsigned)second);
	return second;
}

static void
dc_burst_probe(struct dodge_cam_board *b)
{
	enum dc_phy_condition initial[2];
	if (!dc_supply_check(b, initial) || b->burst < 2) return;
	if (b->burst >= 3) {
		/* The two powered high-performance supplies were independently
		 * confirmed twice in R143/R145. No vote or down-transition here. */
		if (initial[0] != DC_PHY_POWERED || initial[1] != DC_PHY_POWERED || !b->phy_program) return;
		struct dc_link link = {0};
		struct dc_fabric fabric = {0};
		struct dc_dma dma = {0};
		struct dc_writer writer = {0};
		struct dc_phy_state state;
		bool ready = dc_link_up(&link);
		bool packets = false, bus = false, mapped = false, image = false;
		if (ready && b->burst >= 4 && dc_link_inputs(b)) {
			if (b->burst == 4) packets = dc_link_packets(&link, b->phy_program, &b->observed);
			if (b->burst >= 5 && dc_csi_cold(&link, true))
				bus = dc_rt_up(&fabric) && dc_csi_cold(&link, false);
			if (bus && b->burst >= 6) mapped = dc_dma_up(&dma);
			if (mapped && b->burst == 7 && dc_link_program(&link, b->phy_program) &&
			    dc_phy_observe(b, 0, &state) == DC_PHY_POWERED &&
			    dc_phy_observe(b, 1, &state) == DC_PHY_POWERED && dc_writer_prepare(&writer, &dma))
				image = dc_writer_capture(&writer, &b->observed);
		}
		if (b->observed.attempted && !b->observed.stopped) {
			if (!dc_assert_reset(b)) b->rx.blocked = true;
			dc_burst_wait(1000);
		}
		dc_shutdown_path(&b->rx, &writer, &dma, &link, &fabric);
		if (b->burst >= 5) printf("dodge: CSI fabric v1 %u %u %u %u %u %u\n", fabric.stage,
		    (unsigned)bus, fabric.gates, (unsigned)fabric.voted, fabric.gcc, (unsigned)b->rx.blocked);
		if (b->burst == 7) {
			image = image && !b->rx.blocked && dc_writer_pixels(&writer, &dma);
			printf("dodge: IFE single v1 %u %u %u %u %u %u\n", writer.step, (unsigned)writer.submitted,
			    (unsigned)writer.completed, (unsigned)writer.drained, (unsigned)b->rx.blocked, (unsigned)image);
		}
		b->burst_ok = ready && !b->rx.blocked && (b->burst == 3 || (b->burst == 4 && packets) ||
		    (b->burst == 5 && bus) || (b->burst == 6 && mapped && !(dma.fsr & CAM_SMMU_FSR_FAULT)) ||
		    (b->burst == 7 && image));
		printf("dodge: PHY5 link v1 %u %u %u %u %u %u %u %u %u %u\n",
		    b->burst, link.step, link.level, (unsigned)ready, (unsigned)packets, link.gates, link.roots,
		    (unsigned)link.crm, (unsigned)b->rx.blocked, (unsigned)b->burst_ok);
		return;
	}
	for (unsigned i = 0; i < 2; ++i) {
		struct dc_phy_state s;
		const struct dc_phy_rail *r = &dc_phy_rails[i];
		if (dc_phy_observe(b, i, &s) != initial[i]) return;
		if (initial[i] == DC_PHY_POWERED) continue;
		b->phy_votes |= 1u << i;
		if (!annibale_rpmh_regulator(r->name, r->min_mv, true, ANNIBALE_RPMH_MODE_HPM)) return;
		dc_burst_wait(500);
		if (dc_phy_observe(b, i, &s) != DC_PHY_POWERED) return;
	}
	struct dc_phy_state s;
	if (dc_phy_observe(b, 0, &s) == DC_PHY_POWERED && dc_phy_observe(b, 1, &s) == DC_PHY_POWERED &&
	    cam_native_idle()) b->burst_ok = dc_burst_run(&b->observed);
}

/* The ordinary power-down path has now asserted reset and removed the
 * sensor rails, even when a sensor stop acknowledgement was lost. */
static void
dc_burst_release(struct dodge_cam_board *b)
{
	for (unsigned n = 2; n; --n) {
		unsigned i = n - 1;
		if (!(b->phy_votes & (1u << i))) continue;
		const struct dc_phy_rail *r = &dc_phy_rails[i];
		if (!annibale_rpmh_regulator(r->name, 0, false, ANNIBALE_RPMH_MODE_NONE)) continue;
		for (unsigned retry = 0; retry < 250; ++retry) {
			uint8_t status, en;
			if (!dc_read(b, DCAM_COUNT + i, 8, &status) ||
			    !dc_read(b, DCAM_COUNT + i, 0x46, &en)) break;
			if (!((status | en) & 128)) {
				if (annibale_rpmh_regulator(r->name, r->min_mv, false, ANNIBALE_RPMH_MODE_LPM))
					b->phy_votes &= ~(1u << i);
				break;
			}
			dc_burst_wait(40);
		}
	}
}

static enum dodge_cam_status
dc_id(void *ctx, struct dodge_cam_result *r)
{
	struct dodge_cam_board *b = ctx;
	uint16_t repeat;
	if (!od_i2c_read16_reg16(115, 116, 0x1a, 0x0016, &r->chip) ||
	    !od_i2c_read16_reg16(115, 116, 0x1a, 0x0016, &repeat) || repeat != r->chip) return DCAM_IO;
	if (r->chip != 0x9186) return DCAM_DIFFERENT;
	if (b->program && b->titan_owned) {
		dc_receiver_state();
		b->mode_ok = dc_standby(b->program);
		if (b->mode_ok && b->rx.requested) {
			dc_rx_identify(&b->rx);
			if (b->rx.identified && b->burst) dc_burst_probe(b);
			if (!dc_rx_release(&b->rx)) printf("dodge: camera RX clocks still held\n");
		}
	}
	return DCAM_MATCH;
}

#include "dodge_camera_video.inc"
#include "dodge_camera_preview.inc"

static void
dodge_camera_identify(void)
{
	struct dodge_cam_board board = {0};
	struct dodge_cam_result r;
	uint32_t mode = 0;
	if (PE_parse_boot_argn("dodge_camera_mode", &mode, sizeof(mode))) {
		if (mode != 7 || !(board.program = dc_program())) {
			printf("dodge: camera mode rejected before power\n");
			return;
		}
		dc_receiver_route();
		uint32_t rx = 0;
		board.rx.requested = PE_parse_boot_argn("dodge_camera_rx", &rx, sizeof(rx)) && rx == 1;
		if (PE_parse_boot_argn("dodge_burst", &board.burst, sizeof(board.burst)) &&
		    (!board.rx.requested || board.burst < 1 || board.burst > 9)) return;
		if (board.burst >= 3 && !(board.phy_program = dc_phy_program())) {
			printf("dodge: invalid PHY5 program before power\n");
			return;
		}
	}
	if (board.burst == 8) {
		struct dc_video *v = &dc_session;
		bool captured = dc_video_begin(v, board.program, board.phy_program);
		for (unsigned i = 0; captured && i < 8; ++i)
			captured = dc_video_take(v, i < 7, NULL) && dc_video_return(v);
		bool end = dc_video_end(v);
		printf("dodge: video check v1 %u %llu %u %u %u\n", v->frames,
		    (unsigned long long)(v->stamp - v->first), (unsigned)captured, (unsigned)end,
		    (unsigned)dc_board_held);
		return;
	}
	bool preview = board.burst == 9;
	if (preview) {
		uint32_t cam = 0;
		if (!PE_parse_boot_argn("cam", &cam, sizeof(cam)) || cam != 5) return;
		/* Only identify in standby at boot. No open or enumeration may
		 * implicitly arm the image writer or start the sensor. */
		board.burst = 0;
	}
	const struct dodge_cam_ops ops = {&board, dc_claim, dc_release, dc_delay, NULL, NULL, dc_id};
	dc_board_held = true;
	bool ok = dodge_camera_probe_main(&ops, &r);
	if (board.phy_votes && (board.observed.stopped || !(r.pending & (1u << DCAM_RESET_HIGH)) ||
	    !(r.pending & (1u << DCAM_VDIG)))) dc_burst_release(&board);
	ok = ok && !board.phy_votes;
	dc_board_held = r.pending || board.phy_votes || board.rx.blocked || cam_smmu_sync_failed ||
	    cam_smmu_slot != 0xffu || cam_native_reset_failed;
	printf("dodge: main camera GPIO115/116 id %#x status %u step %u pending %#x verified %u\n",
	    r.chip, (unsigned)r.status, (unsigned)r.failed_at, r.pending, ok ? 1u : 0u);
	if (mode) printf("dodge: camera standby verified %u pending %#x\n",
	    (unsigned)(ok && board.mode_ok), r.pending);
	if (board.rx.requested) printf("dodge: camera receiver verified %u pending %#x\n",
	    (unsigned)(ok && board.mode_ok && board.rx.identified), r.pending);
	if (preview && ok && board.mode_ok && board.rx.identified) dc_publish(board.program, board.phy_program);
	if (board.burst) {
		struct dc_burst_result *s = &board.observed;
		printf("dodge: sensor burst v1 %u %u %u %u %u %u %u %u %u %u %u %#x %#x\n",
		    board.burst, (unsigned)s->attempted, (unsigned)s->active, (unsigned)s->stopped,
		    s->samples, s->changes, (unsigned)s->before, (unsigned)s->first, (unsigned)s->last,
		    (unsigned)s->after, (unsigned)(ok && board.burst_ok && !board.phy_votes), r.pending, board.phy_votes);
	}
}
