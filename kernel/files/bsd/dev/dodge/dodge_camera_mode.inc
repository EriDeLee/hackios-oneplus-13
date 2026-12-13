/* PJZ110 5D0D main sensor. The helper holds only the original .402
 * initialization and mode 7 transactions. No lens, EEPROM or stream-on. */
extern const uint8_t *annibale_image_file(const char *, const char *, uint64_t *, int *);

enum { DC_PROGRAM_SIZE = 1695, DC_GROUPS = 77 + 140 };

static const uint8_t *
dc_program(void)
{
	static const uint8_t expected[SHA256_DIGEST_LENGTH] = {
		0x33, 0xfa, 0x4d, 0xb6, 0xff, 0xc3, 0x59, 0x51,
		0xd3, 0x22, 0xb0, 0x61, 0xbb, 0xf9, 0x31, 0x3c,
		0x95, 0x66, 0x76, 0x36, 0x85, 0x3b, 0x02, 0x4e,
		0xac, 0x98, 0x25, 0x76, 0x0d, 0xd3, 0x2a, 0xb7
	};
	uint64_t bytes = 0;
	int disk = -1;
	const uint8_t *p = annibale_image_file("fw", "dodgemain-402-mode7.bin", &bytes, &disk);
	if (!p || disk != 1 || bytes != DC_PROGRAM_SIZE) return NULL;
	uint8_t digest[SHA256_DIGEST_LENGTH];
	SHA256_CTX sha;
	SHA256_Init(&sha);
	SHA256_Update(&sha, p, DC_PROGRAM_SIZE);
	SHA256_Final(digest, &sha);
	if (memcmp(digest, expected, sizeof(expected))) return NULL;
	unsigned off = 0;
	for (unsigned i = 0; i < DC_GROUPS; i++) {
		if (off + 4 > DC_PROGRAM_SIZE) return NULL;
		unsigned reg = (p[off] << 8) | p[off + 1], n = (p[off + 2] << 8) | p[off + 3];
		if (reg <= 0x100 || !n || n > 388 || reg + n > 65536 ||
		    off + 4 + n > DC_PROGRAM_SIZE || (i >= 77 && n != 1)) return NULL;
		off += 4 + n;
	}
	return off == DC_PROGRAM_SIZE ? p : NULL;
}

static bool
dc_standby(const uint8_t *p)
{
	uint8_t stream = 0xff, lanes = 0xff;
	if (!od_i2c_read_bytes(115, 116, 0x1a, 0x100, &stream, 1) || stream) return false;
	for (unsigned i = 0; i < DC_GROUPS; i++) {
		unsigned n = (p[2] << 8) | p[3];
		if (!od_i2c_start(115, 116)) return false;
		bool ok = od_i2c_tx_byte(115, 116, 0x34) &&
		    od_i2c_tx_byte(115, 116, p[0]) && od_i2c_tx_byte(115, 116, p[1]);
		for (unsigned j = 0; ok && j < n; j++) ok = od_i2c_tx_byte(115, 116, p[4 + j]);
		od_i2c_stop(115, 116);
		if (!ok) {
			printf("dodge: camera mode 7 NACK at group %u\n", i);
			return false;
		}
		p += 4 + n;
	}
	uint16_t width = 0, height = 0, bits = 0, frame = 0, line = 0, clk = 0;
	bool read_ok = od_i2c_read16_reg16(115, 116, 0x1a, 0x034c, &width) &&
	    od_i2c_read16_reg16(115, 116, 0x1a, 0x034e, &height) &&
	    od_i2c_read16_reg16(115, 116, 0x1a, 0x0112, &bits) &&
	    od_i2c_read16_reg16(115, 116, 0x1a, 0x0340, &frame) &&
	    od_i2c_read16_reg16(115, 116, 0x1a, 0x0342, &line) &&
	    od_i2c_read16_reg16(115, 116, 0x1a, 0x0136, &clk) &&
	    od_i2c_read_bytes(115, 116, 0x1a, 0x0114, &lanes, 1) &&
	    od_i2c_read_bytes(115, 116, 0x1a, 0x0100, &stream, 1);
	printf("dodge: camera mode 7 read %u %ux%u bits %#x frame %u line %u clk %#x lanes %#x stream %#x\n",
	    (unsigned)read_ok, (unsigned)width, (unsigned)height, (unsigned)bits, (unsigned)frame,
	    (unsigned)line, (unsigned)clk, (unsigned)lanes, (unsigned)stream);
	return read_ok && width == 1984 && height == 1488 && bits == 0xa0a && frame == 2380 &&
	    line == 14976 && clk == 0x1333 && lanes == 2 && !stream;
}

/* Sample the receiver gates while Titan is on. .402 camcc-sun.ko:
 * CSI5PHYTIMER_CBCR 0x100bc, CSIPHY5_CBCR 0x100c0. There is no
 * permission to read a powered-down CSIPHY or any camera context bank. */
static void
dc_receiver_state(void)
{
	printf("dodge: camera RX gates AHB %#x CSID %#x IFE %#x CPHY %#x timer5 %#x PHY5 %#x\n",
	    reg_rd(camcc_base, CAMCC_IFE_LITE_AHB_CBCR), reg_rd(camcc_base, CAMCC_IFE_LITE_CSID_CBCR),
	    reg_rd(camcc_base, CAMCC_IFE_LITE_CBCR), reg_rd(camcc_base, CAMCC_IFE_LITE_CPHY_RX_CBCR),
	    reg_rd(camcc_base, 0x100bc), reg_rd(camcc_base, 0x100c0));
	printf("dodge: camera RX roots PLL0 %#x fast %#x slow %#x CSID %#x IFE %#x RX %#x timer5 %#x\n",
	    reg_rd(camcc_base, 0), reg_rd(camcc_base, CAMCC_FAST_AHB_CFG_RCGR),
	    reg_rd(camcc_base, CAMCC_SLOW_AHB_CFG_RCGR), reg_rd(camcc_base, CAMCC_IFE_LITE_CSID_CFG_RCGR),
	    reg_rd(camcc_base, CAMCC_IFE_LITE_CFG_RCGR), reg_rd(camcc_base, 0x1106c), reg_rd(camcc_base, 0x100a8));
}

static void
dc_receiver_route(void)
{
	vm_offset_t base = ml_io_map(APPS_SMMU_PHYS, APPS_SMMU_SIZE);
	if (!base) return;
	unsigned hits = 0, slot = 0;
	uint32_t match = 0, route = 0;
	annibale_apps_smmu_lock();
	if (reg_rd(base, 0x20) == 0x4c017e84 && reg_rd(base, 0x24) == 0x60000053) {
		for (unsigned i = 0; i < 132; i++) {
			uint32_t smr = reg_rd(base, 0x800 + 4 * i);
			if (!(smr >> 31) || ((smr ^ 0x1c00u) & 0x7fffu & ~(smr >> 16))) continue;
			hits++;
			slot = i;
			match = smr;
			route = reg_rd(base, 0xc00 + 4 * i);
		}
	}
	annibale_apps_smmu_unlock();
	printf("dodge: camera IFE SID 0x1c00 matches %u slot %u SMR %#x route %#x\n", hits, slot, match, route);
}
