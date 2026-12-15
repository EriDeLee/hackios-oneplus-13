/* Host simulation of the E0 command order, including intentionally bad images. */
#include "../userland/dodge_offscreen.h"

static uint32_t data[1472 * 3168 + 2 * DODGE_GUARD];

static int
verify(struct dodge_image_case image, unsigned gen)
{
	uint32_t *out = data + DODGE_GUARD;
	unsigned n = image.stride * image.height;
	if (image.stride < image.width || n > 1472 * 3168) return 1;
	for (unsigned i = 0; i < n + 2 * DODGE_GUARD; i++) data[i] = DODGE_POISON;
	for (unsigned y = 0; y < image.height; y++)
		for (unsigned x = 0; x < image.width; x++)
			out[y * image.stride + x] = gen ? 0xff0000ffu : 0xffff0000u;
	struct dodge_rect rect[DODGE_RECTS];
	dodge_rects(image, gen, rect);
	for (unsigned i = 0; i < DODGE_RECTS; i++) {
		struct dodge_rect r = rect[i];
		if (r.sx + r.width > DODGE_PATCH || r.sy + r.height > DODGE_PATCH ||
		    r.dx + r.width > image.width || r.dy + r.height > image.height) return 2;
		for (unsigned y = 0; y < r.height; y++)
			for (unsigned x = 0; x < r.width; x++)
				out[(r.dy + y) * image.stride + r.dx + x] = dodge_texel(r.sx + x, r.sy + y, gen);
	}
	struct dodge_diff clean = dodge_compare(image, gen, data);
	if (clean.pixels || clean.guards) return 3;
	if (dodge_compare(image, gen ^ 1, data).pixels != image.width * image.height) return 4;
	/* Wrong channel, first copy winning at the overlap, last pixel missing. */
	out[0] ^= 0x00ff00ffu;
	out[rect[1].dy * image.stride + rect[1].dx] = dodge_texel(13, 9 + 12 * gen, gen);
	out[n - image.stride + image.width - 1] = DODGE_POISON;
	data[0] = out[n] = 0;
	if (image.stride > image.width) out[image.width] = 0;
	struct dodge_diff bad = dodge_compare(image, gen, data);
	if (bad.pixels != 3 || bad.x || bad.y || bad.guards != 2u + (image.stride > image.width)) return 5;
	return 0;
}

int
main(void)
{
	for (unsigned i = 0; i < sizeof(dodge_images) / sizeof(dodge_images[0]); i++) {
		for (unsigned gen = 0; gen < 2; gen++) {
			int error = verify(dodge_images[i], gen);
			if (error) return error;
		}
	}
	return 0;
}
