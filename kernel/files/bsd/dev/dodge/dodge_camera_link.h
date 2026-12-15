/* Main sensor mode 7, RAW10, three C-PHY trios on PHY5. Decoder 980-lite
 * inherits the 880-lite CSI2 register layout. No RDI or DMA commands. */
#ifndef DODGE_CAMERA_LINK_H
#define DODGE_CAMERA_LINK_H

enum {
	DC_PHY5_BYTES = (36 + 72) * 16,
	DC_PHY5_SETTLE = 63,
	DC_CSI_RAW10 = 0x2b,
	DC_CSI_ROW_BYTES = 1984 * 5 / 4,
	DC_CSI_RX0 = (1u << 24) | (6u << 20) | (0x210u << 4) | 2u,
	DC_CSI_RX1 = (1u << 6) | 1u,
	DC_CSI_CAPTURE = (DC_CSI_RAW10 << 20) | (DC_CSI_RAW10 << 4) | 5u,
};

static uint32_t
dc_phy_word(const uint8_t *p)
{
	return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

/* Each 16-byte record is (offset, value, delay in us, type). The
 * CDR values are the supplier's defaults, not sweep/test overrides. */
static bool
dc_phy_valid(const uint8_t *p, uint64_t size)
{
	if (!p || size != DC_PHY5_BYTES) return false;
	for (unsigned i = 0; i < 108; ++i, p += 16) {
		uint32_t offset = dc_phy_word(p), local = offset & 0x3ff;
		uint32_t value = dc_phy_word(p + 4), delay = dc_phy_word(p + 8), tag = dc_phy_word(p + 12);
		if (offset >= 0xc00 || (offset & 3) || local < 0x204 || local > 0x310 ||
		    value > 255 || delay > (i < 36 ? 10u : 211u)) return false;
		if (i < 24 && i % 8 == 4) {
			if (tag != 2048 || offset != 0x278 + 0x400 * (i / 8)) return false;
		} else if (i >= 24 && i < 36 && (i % 4) < 2) {
			if (tag != ((i & 1) ? 8u : 4u) ||
			    offset != ((i & 1) ? 0x208u : 0x20cu) + 0x400 * ((i - 24) / 4)) return false;
		} else if (tag != 1) return false;
	}
	return true;
}

static uint32_t
dc_phy_value(const uint8_t *p)
{
	uint32_t tag = dc_phy_word(p + 12);
	return tag == 4 ? DC_PHY5_SETTLE : tag == 8 ? 0 : dc_phy_word(p + 4);
}

struct dc_packet {
	uint32_t count, ecc, crc, header, rx;
};

/* R153: cold 980-lite has lane order 3210, ECC on, no PHY or TPG
 * selected and only TOP.RESET_DONE unmasked. No RX or writer interrupt
 * may be armed, not even bit 0 shared numerically with TOP.RESET_DONE. */
static bool
dc_csi_unrouted(uint32_t cfg0, uint32_t cfg1, uint32_t cap, uint32_t top, uint32_t masks,
    const struct dc_packet *p)
{
	bool cold = cfg0 == 0x32103u && cfg1 == 1 && top == 1;
	return (cold || (!cfg0 && !cfg1 && !top)) && !cap && !masks &&
	    !p->count && !p->ecc && !p->crc && !p->header && !p->rx;
}

static bool
dc_rt_confirm(bool up, uint32_t level, uint32_t branch, uint32_t cmd, uint32_t cfg, uint32_t status)
{
	/* .402 drivers/soc/qcom/crm-v2.c:65,1009: CURR_PER_OL_MASK=7.
	 * R161 saw 0x10 at CP0 with both the root and the branch off. */
	if (level == UINT32_MAX || branch == UINT32_MAX || cmd == UINT32_MAX || cfg == UINT32_MAX)
		return false;
	if (up) return (level & 7u) == 2 && status == 0xe00000c8u &&
	    (branch & 0x80000001u) == 1u && !(cmd & 0x80000003u) && cfg == 0x100205u;
	return !(level & 7u) && status == 0xe0000000u && (branch & 0x80000001u) == 0x80000000u &&
	    (cmd & 0x80000003u) == 0x80000000u && (cfg & ~1u) == 0x100000u;
}

static bool
dc_packets_match(const struct dc_packet *before, const struct dc_packet *after)
{
	/* Capture must be new, on VC0, with one complete RAW10 line's word
	 * count. A sensor counter moving on its own never passes this test. */
	return !before->count && !before->crc && !before->ecc && !before->header &&
	    !((before->rx | after->rx) & 0x019fb800u) &&
	    after->count >= 1488 && after->count < 65536 && !after->crc && !after->ecc &&
	    (after->header & 0x07ffffffu) == ((uint32_t)DC_CSI_RAW10 << 16 | DC_CSI_ROW_BYTES);
}
#endif
