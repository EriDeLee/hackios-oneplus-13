/* Scalar AIR fast_asin/fast_acos, float32 fragments only. Reduce the
 * argument before taking the square root: 1 - |x| is exact near either
 * endpoint, unlike 1 - x*x. Avoid the general two-input atan2 reduction
 * (two reciprocals, extreme ratios, axes and quadrant corrections). */
static nir_def *
dodge_fast_angle(nir_builder *b, nir_def *x, bool cosine, bool poster_five)
{
   uint32_t saved = b->fp_math_ctrl;
   b->fp_math_ctrl = nir_fp_no_fast_math;
   nir_def *a = nir_fabs(b, x);
   nir_def *edge = nir_fgt_imm(b, a, 0.5);
   nir_def *half = nir_imm_float(b, 0.5);
   nir_def *h = nir_ffma(b, a, nir_imm_float(b, -0.5), half);
   nir_def *t = nir_bcsel(b, edge, h, nir_fmul(b, a, a));
   nir_def *u = nir_bcsel(b, edge, nir_fsqrt(b, h), a);

   /* asin(u) = u + u*t*P(t), t = u^2 in [0, 1/4]. P interpolates
    * (asin(sqrt(t))/sqrt(t) - 1)/t at the six Chebyshev nodes
    * t_k = (1 + cos(pi*(k + 1/2)/6))/8. Use the unrounded square
    * argument on the outer interval. Keep each fused operation. */
   static const double ordinary[] = {
      0.0336908487361, 0.0171492372428, 0.0311006630402, 0.0445994014907,
      0.0750009454370, 0.1666666633743,
   };
   /* Isolated poster trial: degree-four minimax with weight t^(5/4)
    * on the same reduced interval. Remez coefficients rounded once to
    * binary32. One less dependent MAD in each of six chains per loop.
    * Do not shorten this by truncating the ordinary polynomial. */
   static const double shorter[] = {
      0x1.6062b0p-5, 0x1.833d26p-6, 0x1.757edap-5, 0x1.32f632p-4, 0x1.5555f6p-3,
   };
   const double *coefficients = poster_five ? shorter : ordinary;
   unsigned count = poster_five ? ARRAY_SIZE(shorter) : ARRAY_SIZE(ordinary);
   nir_def *p = nir_imm_float(b, coefficients[0]);
   for (unsigned i = 1; i < count; i++)
      p = nir_ffma(b, p, t, nir_imm_float(b, coefficients[i]));
   nir_def *r = nir_ffma(b, nir_fmul(b, u, t), p, u);
   nir_def *half_pi = nir_imm_float(b, M_PI * 0.5);
   nir_def *sign = nir_iand_imm(b, x, 0x80000000u);
   nir_def *result;
   if (cosine) {
      /* x below -1/2: pi-2r; center: pi/2-signed(r); above 1/2: 2r.
       * The offset and multiplier are independent of the polynomial.
       * Scaling by +/-1 or +/-2 is exact over the reduced interval. */
      nir_def *base = nir_bcsel(b, nir_ilt_imm(b, x, 0), nir_imm_float(b, M_PI),
                                nir_imm_float(b, 0.0));
      nir_def *scale = nir_bcsel(b, edge, nir_imm_float(b, 2.0), nir_imm_float(b, -1.0));
      result = nir_ffma(b, r, nir_ixor(b, scale, sign), nir_bcsel(b, edge, base, half_pi));
   } else {
      nir_def *outer = nir_ffma(b, r, nir_imm_float(b, -2.0), half_pi);
      result = nir_ior(b, sign, nir_bcsel(b, edge, outer, r));
   }
   /* The sign bit preserves asin(-0). Classify out-of-domain values,
    * infinities and NaNs before returning to the caller's math mode. */
   result = nir_bcsel(b, nir_ult_imm(b, a, 0x3f800001u), result, nir_imm_int(b, 0x7fc00000));
   b->fp_math_ctrl = saved;
   return result;
}
