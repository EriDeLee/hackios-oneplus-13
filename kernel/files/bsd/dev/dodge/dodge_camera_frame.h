/* PJZ110 main mode 7. A single WM0 address, 155 plain 128-bit units
 * per row. The trailing 256 bytes of the last mapped page are a guard.
 * Pages before and after the slot have no translation. */
#ifndef DODGE_CAMERA_FRAME_H
#define DODGE_CAMERA_FRAME_H
enum {
	DC_RAW_WIDTH = 1984, DC_RAW_HEIGHT = 1488, DC_RAW_STRIDE = 2480,
	DC_RAW_BYTES = DC_RAW_HEIGHT * DC_RAW_STRIDE,
	DC_RAW_PAGES = (DC_RAW_BYTES + 4095) / 4096,
	DC_RAW_EXTENT = DC_RAW_PAGES * 4096,
	DC_RAW_IOVA = 0x40000000,
	DC_RAW_SLOT = 0x800000,
	DC_RAW_WM = DC_RAW_IOVA >> 8,
	DC_RAW_SHAPE = (DC_RAW_HEIGHT << 16) | (DC_RAW_STRIDE / 16),
	DC_RAW_PATH = (0x2bu << 16) | (2u << 12) | (2u << 8) | (1u << 6),
};
_Static_assert(DC_RAW_STRIDE == DC_RAW_WIDTH * 5 / 4 && !(DC_RAW_STRIDE % 16), "RAW10 stride");
_Static_assert(DC_RAW_EXTENT == 0x385000 && DC_RAW_BYTES == 0x384f00, "mode 7 extent");

static bool
dc_raw_pages(uint64_t pt[][512], const uint64_t *table, uint64_t base, unsigned slots)
{
	if (slots != 1 && slots != 2) return false;
	unsigned bytes = (slots - 1) * DC_RAW_SLOT + DC_RAW_EXTENT, tables = 2 + 2 * slots;
	if (!base || (base & 4095u) || base > (1ull << 36) - bytes) return false;
	for (unsigned i = 0; i < tables; ++i) {
		if (!table[i] || (table[i] & 4095u) || (table[i] >> 36) ||
		    (table[i] >= base && table[i] < base + bytes)) return false;
		for (unsigned j = 0; j < i; ++j) if (table[i] == table[j]) return false;
	}
	for (unsigned i = 0; i < tables; ++i)
		for (unsigned j = 0; j < 512; ++j) pt[i][j] = 0;
	pt[0][DC_RAW_IOVA >> 30] = table[1] | 3;
	for (unsigned slot = 0; slot < slots; ++slot) {
		unsigned leaf = 2 + 2 * slot, index = (slot * DC_RAW_SLOT) >> 21;
		pt[1][index] = table[leaf] | 3;
		pt[1][index + 1] = table[leaf + 1] | 3;
		for (unsigned i = 0; i < DC_RAW_PAGES; ++i) {
			/* Same Normal-NC RW, outer shareable, NX leaf as the .402 radio. */
			pt[leaf + i / 512][i % 512] = (base + slot * DC_RAW_SLOT + 4096u * i) |
			    (3ull << 53) | 0xe43u;
		}
	}
	return true;
}

struct dc_raw_stats {
	uint32_t rows, unchanged, minimum, maximum, mean, tail_errors;
};

static bool
dc_raw_check(const uint8_t *data, struct dc_raw_stats *s)
{
	*s = (struct dc_raw_stats){ .minimum = 1023 };
	uint64_t sum = 0;
	for (unsigned y = 0; y < DC_RAW_HEIGHT; ++y) {
		const uint8_t *row = data + y * DC_RAW_STRIDE;
		unsigned unchanged = 0;
		for (unsigned i = 0; i < DC_RAW_STRIDE; i += 16) {
			unsigned j = 0;
			while (j < 16 && row[i + j] == 0xa5) ++j;
			unchanged += j == 16;
		}
		s->unchanged += unchanged;
		s->rows += !unchanged;
		for (unsigned i = 0; i < DC_RAW_STRIDE; i += 5) {
			for (unsigned j = 0; j < 4; ++j) {
				uint32_t v = ((uint32_t)row[i + j] << 2) | ((row[i + 4] >> (2 * j)) & 3u);
				if (v < s->minimum) s->minimum = v;
				if (v > s->maximum) s->maximum = v;
				sum += v;
			}
		}
	}
	for (unsigned i = DC_RAW_BYTES; i < DC_RAW_EXTENT; ++i)
		s->tail_errors += data[i] != 0xa5;
	s->mean = (uint32_t)(sum / (DC_RAW_WIDTH * DC_RAW_HEIGHT));
	return s->rows == DC_RAW_HEIGHT && !s->tail_errors && s->minimum < s->maximum;
}
#endif
