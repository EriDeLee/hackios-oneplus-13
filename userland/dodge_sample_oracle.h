/* E1: sample an 8x8 premultiplied ramp through an indexed mesh. The
 * oracle evaluates the same field directly at output pixel centres; it
 * never consults the geometry or texture data sent to Metal. */
#ifndef DODGE_SAMPLE_ORACLE_H
#define DODGE_SAMPLE_ORACLE_H

#include "dodge_offscreen.h"
#include <stdbool.h>
#include <stddef.h>

enum { DODGE_GRID = 60, DODGE_VERTICES = 61 * 61, DODGE_ELEMENTS = 6 * 60 * 60 };

static inline void
dodge_quad(float *pos, float *uv, unsigned gen)
{
	const unsigned order[] = {0, 1, 2, 2, 1, 3};
	for (unsigned i = 0; i < 6; i++) {
		float u = order[i] & 1, v = order[i] >> 1;
		*pos++ = 2 * u - 1; *pos++ = 2 * v - 1;
		*pos++ = 0; *pos++ = 1;
		*uv++ = gen ? 1 - u : u; *uv++ = v;
	}
}

static inline void
dodge_ramp(float *texels, unsigned gen)
{
	for (unsigned y = 0; y < 8; y++) {
		for (unsigned x = 0; x < 8; x++) {
			*texels++ = (8 + 12 * x + 9 * gen) / 255.0f;
			*texels++ = (10 + 13 * y) / 255.0f;
			*texels++ = (6 + 7 * (x + y)) / 255.0f;
			*texels++ = 128 / 255.0f;
		}
	}
}

static inline void
dodge_mesh(float *pos, float *uv, void *indices, unsigned gen, bool wide)
{
	for (unsigned y = 0; y <= DODGE_GRID; y++) {
		for (unsigned x = 0; x <= DODGE_GRID; x++) {
			float u = (float)x / DODGE_GRID, v = (float)y / DODGE_GRID;
			*pos++ = 2 * u - 1; *pos++ = 2 * v - 1;
			*pos++ = 0; *pos++ = 1;
			*uv++ = gen ? 1 - u : u; *uv++ = v;
		}
	}
	unsigned n = 0;
	for (unsigned y = 0; y < DODGE_GRID; y++) {
		for (unsigned x = 0; x < DODGE_GRID; x++) {
			unsigned a = y * (DODGE_GRID + 1) + x, c = a + DODGE_GRID + 1;
			unsigned cell[] = {a, a + 1, c, c, a + 1, c + 1};
			for (unsigned i = 0; i < 6; i++, n++) {
				if (wide) ((uint32_t *)indices)[n] = cell[i];
				else ((uint16_t *)indices)[n] = (uint16_t)cell[i];
			}
		}
	}
}

static inline double
dodge_axis(unsigned i, unsigned size, bool linear)
{
	double p = (i + 0.5) * 8.0 / size;
	if (!linear) return (unsigned)p;
	return p < 0.5 ? 0 : p > 7.5 ? 7 : p - 0.5;
}

static inline uint32_t
dodge_sample_expected(struct dodge_image_case image, unsigned gen, unsigned target, unsigned x, unsigned y)
{
	/* The second pass moves the left scissor edge. The exposed stripe
	 * must contain the clear, never the first pass's samples. */
	if (x < 3 + gen * 4 || x >= image.width - 5 || y < 5 || y >= image.height - 7)
		return target == 0 ? 0xffffffffu : target == 2 ? 0xff00ff00u : 0xff000000u;
	double u = dodge_axis(gen ? image.width - 1 - x : x, image.width, gen);
	double v = dodge_axis(image.height - 1 - y, image.height, gen);
	unsigned r = (unsigned)(8.5 + 9 * gen + 12 * u);
	unsigned g = (unsigned)(10.5 + 13 * v);
	unsigned b = (unsigned)(6.5 + 7 * (u + v));
	if (target == 2) return 0xff00ff00u | (r << 16);
	if (target == 0) return 0xff000000u | ((127 + r) << 16) | ((127 + g) << 8) | (127 + b);
	return 0x80000000u | (r << 16) | (g << 8) | b;
}

static inline bool
dodge_sample_matches(uint32_t got, uint32_t want, unsigned target, unsigned gen, bool inside)
{
	if (got == want) return true;
	if (!gen || !inside || target == 1 || (got >> 24) != (want >> 24)) return false;
	if (target == 2 && (got & 0xffff) != (want & 0xffff)) return false;
	for (unsigned shift = 0; shift <= 16; shift += 8) {
		unsigned a = (got >> shift) & 255u, b = (want >> shift) & 255u;
		if (a > b + 1 || b > a + 1) return false;
	}
	return true;
}

static inline struct dodge_diff
dodge_sample_compare(struct dodge_image_case image, unsigned gen, unsigned target, const uint32_t *storage)
{
	struct dodge_diff result = {0};
	const uint32_t *base = storage + DODGE_GUARD;
	unsigned words = target == 1 ? 2 : 1;
	for (unsigned i = 0; i < DODGE_GUARD; i++) {
		result.guards += storage[i] != DODGE_POISON;
		result.guards += base[image.stride * image.height * words + i] != DODGE_POISON;
	}
	for (unsigned y = 0; y < image.height; y++, base += image.stride * words) {
		for (unsigned x = 0; x < image.width; x++) {
			bool inside = x >= 3 + 4 * gen && x < image.width - 5 && y >= 5 && y < image.height - 7;
			uint32_t got = base[x * words], want;
			if (target == 1) {
				/* Exact little-endian FP16 0.25, 0.5, 0.75, 1.0. */
				want = 0x38003400u;
				if (got == want) {
					want = 0x3c003a00u;
					got = base[x * words + 1];
				}
			} else {
				want = dodge_sample_expected(image, gen, target, x, y);
			}
			if (dodge_sample_matches(got, want, target, gen, inside)) continue;
			if (result.pixels++ == 0) {
				result.x = x; result.y = y; result.want = want; result.got = got;
			}
		}
		for (unsigned i = image.width * words; i < image.stride * words; i++)
			result.guards += base[i] != DODGE_POISON;
	}
	return result;
}
#endif
