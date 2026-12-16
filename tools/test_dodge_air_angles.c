/* Evaluate the very same NIR builder sequence in binary32, independently
 * of the target GPU. Check the resulting values against double libm. */
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

#define ARRAY_SIZE(a) (sizeof(a) / sizeof(*(a)))
enum { nir_fp_no_fast_math = 1 };
typedef union { float f; int32_t i; uint32_t u; } nir_def;
typedef struct { unsigned fp_math_ctrl, used; nir_def pool[64]; } nir_builder;

static nir_def *
nir_imm_float(nir_builder *b, float f)
{
	if (b->used >= ARRAY_SIZE(b->pool)) __builtin_trap();
	nir_def *v = &b->pool[b->used++];
	v->f = f;
	return v;
}

static nir_def *
nir_imm_int(nir_builder *b, uint32_t u)
{
	nir_def *v = nir_imm_float(b, 0);
	v->u = u;
	return v;
}

static nir_def *
nir_bcsel(nir_builder *b, nir_def *condition, nir_def *yes, nir_def *no)
{
	(void)b;
	return condition->u ? yes : no;
}

#define nir_fabs(b,x) nir_imm_float(b, fabsf((x)->f))
#define nir_fgt_imm(b,x,k) nir_imm_int(b, (x)->f > (k))
#define nir_ilt_imm(b,x,k) nir_imm_int(b, (x)->i < (k))
#define nir_ult_imm(b,x,k) nir_imm_int(b, (x)->u < (k))
#define nir_iand_imm(b,x,k) nir_imm_int(b, (x)->u & (k))
#define nir_ior(b,x,y) nir_imm_int(b, (x)->u | (y)->u)
#define nir_ixor(b,x,y) nir_imm_int(b, (x)->u ^ (y)->u)
#define nir_ffma(b,x,y,z) nir_imm_float(b, fmaf((x)->f, (y)->f, (z)->f))
#define nir_fmul(b,x,y) nir_imm_float(b, (x)->f * (y)->f)
#define nir_fsqrt(b,x) nir_imm_float(b, sqrtf((x)->f))
#define nir_frcp(b,x) nir_imm_float(b, 1.0f / (x)->f)
#define nir_ult(b,x,y) nir_imm_int(b, (x)->u < (y)->u)
#define nir_ieq(b,x,y) nir_imm_int(b, (x)->u == (y)->u)
#define nir_ieq_imm(b,x,k) nir_imm_int(b, (x)->u == (k))
static nir_def *nir_umin(nir_builder *b, nir_def *x, nir_def *y)
{
	(void)b;
	return x->u < y->u ? x : y;
}
static nir_def *nir_umax(nir_builder *b, nir_def *x, nir_def *y)
{
	(void)b;
	return x->u > y->u ? x : y;
}
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif
#include "../userland/dodge_air_angles.inc"
#include "../userland/dodge_air_atan2.inc"

static unsigned worst[2], worst_poster[2];
static unsigned worst_atan;

static int
check_direction(uint32_t ybits, uint32_t xbits)
{
	nir_builder b;
	b.used = 0;
	b.fp_math_ctrl = 7;
	nir_def y = {.u = ybits}, x = {.u = xbits};
	nir_def got = *dodge_fast_atan2(&b, &y, &x);
	if (b.fp_math_ctrl != 7) return 1;
	if (isnan(x.f) || isnan(y.f)) return !isnan(got.f);
	nir_def want = {.f = (float)atan2((double)y.f, (double)x.f)};
	unsigned ulp = got.u > want.u ? got.u - want.u : want.u - got.u;
	if (ulp > worst_atan) worst_atan = ulp;
	if (ulp > 3 || (ulp && (x.f == 0 || y.f == 0 || isinf(x.f) || isinf(y.f) || fabsf(x.f) == fabsf(y.f)))) {
		fprintf(stderr, "atan2(%a, %a): got %a expected %a\n", y.f, x.f, got.f, want.f);
		return 2;
	}
	return 0;
}

static int
check(uint32_t bits)
{
	for (unsigned i = 0; i < 4; i++) {
		nir_builder b;
		b.used = 0;
		b.fp_math_ctrl = 7;
		nir_def x = {.u = bits | ((i & 1u) << 31)};
		bool cosine = i >= 2;
		nir_def got = *dodge_fast_angle(&b, &x, cosine, false);
		if (b.fp_math_ctrl != 7) return 1;
		unsigned ordinary = b.used;
		b.used = 0;
		nir_def shorter = *dodge_fast_angle(&b, &x, cosine, true);
		/* Exactly one constant and one fused operation removed. */
		if (b.fp_math_ctrl != 7 || b.used + 2 != ordinary) return 1;
		if (bits > 0x3f800000) {
			if (!isnan(got.f) || !isnan(shorter.f)) return 2;
			continue;
		}
		nir_def want = {.f = (float)(cosine ? acos((double)x.f) : asin((double)x.f))};
		unsigned ulp = got.u > want.u ? got.u - want.u : want.u - got.u;
		unsigned trial = shorter.u > want.u ? shorter.u - want.u : want.u - shorter.u;
		unsigned delta = shorter.u > got.u ? shorter.u - got.u : got.u - shorter.u;
		if (trial > worst_poster[cosine]) worst_poster[cosine] = trial;
		if (ulp > worst[cosine]) worst[cosine] = ulp;
		if (ulp > 3 || trial > 2 || delta > 2 || ((bits == 0 || bits == 0x3f800000) && (ulp || trial))) {
			fprintf(stderr, "%s(%a): got %a trial %a expected %a\n",
			    cosine ? "acos" : "asin", x.f, got.f, shorter.f, want.f);
			return 3;
		}
	}
	return 0;
}

int
main(void)
{
	const uint32_t edges[] = {
		0, 1, 2, 0x007fffff, 0x00800000, 0x00800001, 0x3f7fffff, 0x3f800000, 0x3f800001,
		0x717fffff, 0x71800000, 0x71800001, 0x7f7fffff, 0x7f800000, 0x7f800001, 0x7fc00000,
	};
	for (unsigned i = 0; i < ARRAY_SIZE(edges); i++)
		for (unsigned j = 0; j < ARRAY_SIZE(edges); j++)
			for (unsigned k = 0; k < 4; k++)
				if (check_direction(edges[i] | ((k & 1u) << 31), edges[j] | ((k >> 1) << 31))) return 2;
	uint32_t rng = 0xa830;
	for (uint32_t i = 0; i < (1u << 23); i++) {
		/* Every significand across the octant seam, plus unrelated exponents. */
		rng = rng * 1664525u + 1013904223u;
		uint32_t x = rng;
		rng = rng * 1664525u + 1013904223u;
		if (check_direction(x, rng) || check_direction(0x3f000000u + i, 0x3f800000u) ||
		    check_direction(0x3f800000u, 0x3f000000u + i)) return 3;
	}
	printf("AIR poster atan2 host model: max error %u ULP\n", worst_atan);
	/* Exhaust both sides of the reduction boundary through the endpoints.
	 * Below 1/4, sample every 97th positive and negative bit pattern. */
	for (uint32_t x = 0; x < 0x3e800000; x += 97)
		if (check(x)) return 1;
	for (uint32_t x = 0x3e800000; x <= 0x3f800000; x++)
		if (check(x)) return 1;
	const uint32_t outside[] = {0x3f800001, 0x7f7fffff, 0x7f800000, 0x7fc00000, 0x7fa00001};
	for (unsigned i = 0; i < ARRAY_SIZE(outside); i++)
		if (check(outside[i])) return 1;
	printf("AIR angle host model: max error asin %u ULP, acos %u ULP\n", worst[0], worst[1]);
	printf("AIR poster five host model: max error asin %u ULP, acos %u ULP\n", worst_poster[0], worst_poster[1]);
	return 0;
}
