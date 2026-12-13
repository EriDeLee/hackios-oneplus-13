/* Evaluate the very same NIR builder sequence in binary32, independently
 * of the target GPU. Check the resulting values against double libm. */
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

#define ARRAY_SIZE(a) (sizeof(a) / sizeof(*(a)))
enum { nir_fp_no_fast_math = 1 };
typedef union { float f; int32_t i; uint32_t u; } nir_def;
typedef struct { unsigned fp_math_ctrl, used; nir_def pool[48]; } nir_builder;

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
#define nir_ffma(b,x,y,z) nir_imm_float(b, fmaf((x)->f, (y)->f, (z)->f))
#define nir_fmul(b,x,y) nir_imm_float(b, (x)->f * (y)->f)
#define nir_fadd(b,x,y) nir_imm_float(b, (x)->f + (y)->f)
#define nir_fsub(b,x,y) nir_imm_float(b, (x)->f - (y)->f)
#define nir_fsqrt(b,x) nir_imm_float(b, sqrtf((x)->f))
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif
#include "../userland/dodge_air_angles.inc"

static unsigned worst[2];

static int
check(uint32_t bits)
{
	for (unsigned i = 0; i < 4; i++) {
		nir_builder b;
		b.used = 0;
		b.fp_math_ctrl = 7;
		nir_def x = {.u = bits | ((i & 1u) << 31)};
		bool cosine = i >= 2;
		nir_def got = *dodge_fast_angle(&b, &x, cosine);
		if (b.fp_math_ctrl != 7) return 1;
		if (bits > 0x3f800000) {
			if (!isnan(got.f)) return 2;
			continue;
		}
		nir_def want = {.f = (float)(cosine ? acos((double)x.f) : asin((double)x.f))};
		unsigned ulp = got.u > want.u ? got.u - want.u : want.u - got.u;
		if (ulp > worst[cosine]) worst[cosine] = ulp;
		if (ulp > 3 || ((bits == 0 || bits == 0x3f800000) && ulp)) {
			fprintf(stderr, "%s(%a): got %a expected %a\n", cosine ? "acos" : "asin", x.f, got.f, want.f);
			return 3;
		}
	}
	return 0;
}

int
main(void)
{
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
	return 0;
}
