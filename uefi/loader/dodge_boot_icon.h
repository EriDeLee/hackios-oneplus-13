/* White-on-black boot mark only. The menu glyphs keep their small-size filter.
 * A 32-sample mask stretched to 312 px gives the original bilinear edge a
 * ten-pixel fade. Reconstruct a smooth contour, then cover its edge in ~1 px.
 * Use integer arithmetic throughout: the loader uses -mgeneral-regs-only. */
#define DODGE_ICON_SIDE 312

struct dodge_icon_sample {
	int first;
	unsigned weight[4];
};

static struct dodge_icon_sample
dodge_icon_sample_at(int pixel)
{
	/* Pixel centres, with one extra source pixel to keep the phase positive.
	 * Cubic B-spline weights: 64 phases, normalized to a sum of 1024. */
	int pos = (2 * pixel + 1) * 1024 / DODGE_ICON_SIDE + 32;
	unsigned t = (unsigned)pos & 63u, u = 64 - t;
	struct dodge_icon_sample s;
	s.first = (pos >> 6) - 2;
	s.weight[0] = (u * u * u + 768) / 1536;
	s.weight[1] = (4 * 64 * 64 * 64 - (6 * 64 - 3 * t) * t * t + 768) / 1536;
	s.weight[3] = (t * t * t + 768) / 1536;
	s.weight[2] = 1024 - s.weight[0] - s.weight[1] - s.weight[3];
	return s;
}

static void
dodge_draw_boot_icon(int track_y)
{
	int x0 = ((int)SCREEN.width - DODGE_ICON_SIDE) / 2;
	int y0 = track_y - 72 - DODGE_ICON_SIDE;
	for (int y = 0; y < DODGE_ICON_SIDE; y++) {
		struct dodge_icon_sample sy = dodge_icon_sample_at(y);
		for (int x = 0; x < DODGE_ICON_SIDE; x++) {
			struct dodge_icon_sample sx = dodge_icon_sample_at(x);
			unsigned sum = 0;
			for (int j = 0; j < 4; j++) {
				unsigned row = 0;
				for (int i = 0; i < 4; i++) {
					row += sx.weight[i] * ui_icon_cov(ui_icon_apple, sx.first + i, sy.first + j);
				}
				sum += sy.weight[j] * row;
			}
			/* At most 256 * 1024 * 1024. Expand the 116..140 band to 0..256. */
			if (sum > (116u << 20)) {
				unsigned a = (sum - (116u << 20)) / (24u << 12);
				ui_put_px(x0 + x, y0 + y, ui_blend(UI_BG, UI_WHITE, a));
			}
		}
	}
}
