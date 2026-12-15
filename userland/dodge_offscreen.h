/* E0: deterministic BGRA8 fixtures for the existing Metal backend and the
 * A830 command path. Coordinates are texels; row strides below are words. */
#ifndef DODGE_OFFSCREEN_H
#define DODGE_OFFSCREEN_H

#include <stdint.h>

struct dodge_image_case {
	unsigned width, height, stride;
};

static const struct dodge_image_case dodge_images[] = {
	{64, 64, 64}, {1440, 3168, 1440}, {1440, 3168, 1472},
};
enum { DODGE_PATCH = 32, DODGE_GUARD = 16, DODGE_RECTS = 3 };
#define DODGE_POISON 0xa55aa55au

struct dodge_rect {
	unsigned sx, sy, dx, dy, width, height;
};

static inline void
dodge_rects(struct dodge_image_case image, unsigned generation, struct dodge_rect *rect)
{
	/* Move the first footprint between generations: the clear must
	 * remove the previous patch, including on either side of the seam. */
	unsigned x = image.width / 2, y = image.height / 2;
	rect[0] = (struct dodge_rect){3, 5, x - 13, y - 9 - 12 * generation, 25, 17};
	rect[1] = (struct dodge_rect){15, 9, x - 3, y - 5, 13, 9};
	rect[2] = (struct dodge_rect){24, 27, image.width - 7, image.height - 5, 7, 5};
}

static inline uint32_t
dodge_texel(unsigned x, unsigned y, unsigned generation)
{
	return 0xff000000u | ((1 + x + generation * 64) << 16) | ((y + 1) << 8) | (x ^ y);
}

static inline uint32_t
dodge_expected(struct dodge_image_case image, unsigned generation, unsigned x, unsigned y)
{
	/* Analytic oracle, independent of the encoder's order and rectangle list. */
	if (x >= image.width - 7 && y >= image.height - 5)
		return dodge_texel(x + 31 - image.width, y + 32 - image.height, generation);
	unsigned cx = image.width / 2, cy = image.height / 2;
	if (x >= cx - 3 && x < cx + 10 && y >= cy - 5 && y < cy + 4)
		return dodge_texel(x + 18 - cx, y + 14 - cy, generation);
	unsigned top = cy - (generation ? 21 : 9);
	if (x >= cx - 13 && x < cx + 12 && y >= top && y < top + 17)
		return dodge_texel(x + 16 - cx, y + 5 - top, generation);
	return generation ? 0xff0000ffu : 0xffff0000u;
}

struct dodge_diff {
	unsigned pixels, guards, x, y;
	uint32_t want, got;
};

static inline struct dodge_diff
dodge_compare(struct dodge_image_case image, unsigned generation, const uint32_t *storage)
{
	struct dodge_diff result = {0};
	const uint32_t *pixels = storage + DODGE_GUARD;
	for (unsigned i = 0; i < DODGE_GUARD; i++) {
		result.guards += storage[i] != DODGE_POISON;
		result.guards += pixels[image.stride * image.height + i] != DODGE_POISON;
	}
	for (unsigned y = 0; y < image.height; y++) {
		for (unsigned x = 0; x < image.width; x++) {
			uint32_t want = dodge_expected(image, generation, x, y);
			if (pixels[x] == want) continue;
			if (result.pixels++ == 0) {
				result.x = x;
				result.y = y;
				result.want = want;
				result.got = pixels[x];
			}
		}
		for (unsigned x = image.width; x < image.stride; x++)
			result.guards += pixels[x] != DODGE_POISON;
		pixels += image.stride;
	}
	return result;
}

#endif
