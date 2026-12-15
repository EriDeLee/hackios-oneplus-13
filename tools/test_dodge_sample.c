/* Software sample path built from the uploaded texels and mesh. Test the
 * independent analytic comparison, including stale views and bad guards. */
#include "../userland/dodge_sample_oracle.h"
#include "../userland/dodge_indices.h"
#include <stdio.h>

static float pos[4 * DODGE_VERTICES], uv[2 * DODGE_VERTICES], ramp[8 * 8 * 4];
static uint16_t short_indices[DODGE_ELEMENTS];
static uint32_t long_indices[DODGE_ELEMENTS], storage[1472 * 3168 * 2 + 2 * DODGE_GUARD];

static int
geometry(unsigned gen, bool wide)
{
	dodge_mesh(pos, uv, wide ? (void *)long_indices : (void *)short_indices, gen, wide);
	unsigned lo, hi;
	dodge_index_range((const uint8_t *)(wide ? (void *)long_indices : (void *)short_indices),
	                  DODGE_ELEMENTS, wide ? 4 : 2, &lo, &hi);
	if (lo || hi != DODGE_VERTICES - 1) return 1;
	for (unsigned i = 0; i < DODGE_ELEMENTS; i += 3) {
		const uint32_t a = wide ? long_indices[i] : short_indices[i];
		const uint32_t b = wide ? long_indices[i + 1] : short_indices[i + 1];
		const uint32_t c = wide ? long_indices[i + 2] : short_indices[i + 2];
		unsigned cell = i / 6, start = cell + cell / DODGE_GRID;
		if ((i % 6 == 0 && (a != start || b != start + 1 || c != start + DODGE_GRID + 1)) ||
		    (i % 6 != 0 && (a != start + DODGE_GRID + 1 || b != start + 1 || c != a + 1))) return 2;
	}
	for (unsigned i = 0; i < DODGE_VERTICES; i++) {
		double x = (pos[i * 4] + 1.0) * .5, y = (pos[i * 4 + 1] + 1.0) * .5;
		if (pos[i * 4 + 2] || pos[i * 4 + 3] != 1 ||
		    __builtin_fabs(x * 60 - i % 61) > 0.00001 || __builtin_fabs(y * 60 - i / 61) > 0.00001 ||
		    __builtin_fabs(uv[i * 2] - (gen ? 1 - x : x)) > 0.00001 ||
		    __builtin_fabs(uv[i * 2 + 1] - y) > 0.00001) return 3;
	}
	return 0;
}

static double
texel(int x, int y, int c)
{
	if (x < 0) x = 0;
	if (x > 7) x = 7;
	if (y < 0) y = 0;
	if (y > 7) y = 7;
	return ramp[4 * (8 * y + x) + c];
}

static unsigned
channel(double u, double v, unsigned ch, unsigned gen)
{
	if (!gen) return (unsigned)(texel((int)(8 * u), (int)(8 * v), ch) * 255 + .5);
	/* Simulate an eight-bit filter weight, including edge clamp. */
	unsigned x = (unsigned)((8 * u + .5) * 256 + .5);
	unsigned y = (unsigned)((8 * v + .5) * 256 + .5);
	int ix = (int)(x >> 8) - 1, iy = (int)(y >> 8) - 1;
	double a = (x & 255) / 256., b = (y & 255) / 256.;
	double top = texel(ix, iy, ch) * (1 - a) + texel(ix + 1, iy, ch) * a;
	double bottom = texel(ix, iy + 1, ch) * (1 - a) + texel(ix + 1, iy + 1, ch) * a;
	return (unsigned)((top * (1 - b) + bottom * b) * 255 + .5);
}

static int
sample(struct dodge_image_case image, unsigned gen, unsigned target)
{
	unsigned stride = image.stride * (target == 1 ? 2 : 1), n = stride * image.height;
	uint32_t *out = storage + DODGE_GUARD;
	for (unsigned i = 0; i < n + 2 * DODGE_GUARD; i++) storage[i] = DODGE_POISON;
	for (unsigned y = 0; y < image.height; y++) {
		uint32_t *row = out + y * stride;
		for (unsigned x = 0; x < image.width; x++) {
			if (target == 1) {
				row[2 * x] = 0x38003400u;
				row[2 * x + 1] = 0x3c003a00u;
				continue;
			}
			row[x] = target == 2 ? 0xff00ff00u : target ? 0xff000000u : 0xffffffffu;
			if (x < 3 + 4 * gen || x + 5 >= image.width || y < 5 || y + 7 >= image.height) continue;
			double fx = (x + .5) / image.width, fy = (y + .5) / image.height;
			double u = uv[0] * (1 - fx) + uv[DODGE_GRID * 2] * fx;
			double v = uv[1] * fy + uv[2 * DODGE_VERTICES - 1] * (1 - fy);
			unsigned c[4];
			for (unsigned j = 0; j < 4; j++) c[j] = channel(u, v, j, gen);
			for (unsigned j = 0; j < 4; j++) {
				if (target == 2 && j) continue;
				unsigned shift = (j == 3 ? 3 : 2 - j) * 8;
				unsigned dst = (row[x] >> shift) & 255;
				unsigned value = c[j] + (target ? 0 : dst * (255 - c[3]) / 255);
				row[x] = (row[x] & ~(255u << shift)) | (value << shift);
			}
		}
	}
	struct dodge_diff good = dodge_sample_compare(image, gen, target, storage);
	if (good.pixels || good.guards) return 4;
	/* Edge clear, red/blue confusion, a masked-out channel, and padding. */
	out[0] ^= 1;
	out[10 * stride + 16] ^= 0x00330055u;
	out[12 * stride + 20] ^= target == 1 ? 2 : 0x1000u;
	out[stride - 1] = out[n] = 0;
	struct dodge_diff bad = dodge_sample_compare(image, gen, target, storage);
	if (bad.pixels != 3 || bad.guards != 2 || bad.x || bad.y) return 5;
	if (target != 1 && dodge_sample_compare(image, gen ^ 1, target, storage).pixels < n / 3) return 6;
	return 0;
}

int main(void)
{
	for (unsigned g = 0; g < 2; g++) {
		dodge_quad(pos, uv, g);
		const unsigned corners[] = {0, 1, 2, 2, 1, 3};
		for (unsigned j = 0; j < 6; j++) {
			unsigned u = corners[j] % 2, v = corners[j] / 2;
			if (pos[4*j] != (u ? 1 : -1) || pos[4*j+1] != (v ? 1 : -1) ||
			    pos[4*j+2] || pos[4*j+3] != 1 || uv[2*j] != (g ^ u) || uv[2*j+1] != v) return 7;
		}
		int rc = geometry(g, false);
		if (rc) return rc;
		rc = geometry(g, true);
		if (rc) return rc;
		dodge_ramp(ramp, g);
		for (unsigned i = 0; i < 4; i++) {
			rc = sample((struct dodge_image_case){64, 64, 80}, g, i);
			if (!rc) rc = sample(dodge_images[2], g, i);
			if (rc) return rc;
		}
	}
	puts("A830 E1 oracle: 16 mesh, sampling, blending, mask and padding cases passed");
	return 0;
}
