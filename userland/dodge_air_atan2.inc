/* AIR fast_atan2.f32 for the poster's scalar fragments. Fold all octants
 * onto [0,1] before division, so the polynomial never needs a second rcp.
 * Positive IEEE-754 bit patterns sort by magnitude, with NaNs above inf. */
static nir_def *
dodge_fast_atan2(nir_builder *b, nir_def *y, nir_def *x)
{
   uint32_t saved = b->fp_math_ctrl;
   b->fp_math_ctrl = nir_fp_no_fast_math;
   nir_def *ax = nir_iand_imm(b, x, 0x7fffffffu);
   nir_def *ay = nir_iand_imm(b, y, 0x7fffffffu);
   nir_def *hi = nir_umax(b, ax, ay);
   nir_def *lo = nir_umin(b, ax, ay);
   /* Even the smallest nonzero binary32 value scales to 2^-125.
    * Above 2^100 scale down instead, keeping the reciprocal normal. */
   nir_def *scale = nir_bcsel(b, nir_ult_imm(b, hi, 0x71800000u),
                              nir_imm_float(b, 0x1p24), nir_imm_float(b, 0x1p-4));
   nir_def *u = nir_fmul(b, nir_fmul(b, lo, scale), nir_frcp(b, nir_fmul(b, hi, scale)));
   nir_def *t = nir_fmul(b, u, u);
   nir_def *t3 = nir_fmul(b, nir_fmul(b, t, t), t);

   /* Interpolate (atan(sqrt(t))/sqrt(t) - 1)/t at the nine nodes
    * (1 + cos(pi*(k+1/2)/9))/2. Three independent quadratic chains
    * meet at t^3. Keep the linear term exact for small positive ratios. */
   const double c[] = {
      -0.333333317331, 0.199997393298, -0.142785687481,
       0.110337641148, -0.086568804287, 0.062501694421,
      -0.035871538961, 0.013507771415, -0.002386997313,
   };
   nir_def *q[3];
   for (unsigned i = 0; i < 3; i++) {
      nir_def *a = nir_ffma(b, nir_imm_float(b, c[3*i+2]), t, nir_imm_float(b, c[3*i+1]));
      q[i] = nir_ffma(b, a, t, nir_imm_float(b, c[3*i]));
   }
   nir_def *p = nir_ffma(b, nir_ffma(b, q[2], t3, q[1]), t3, q[0]);
   nir_def *angle = nir_ffma(b, nir_fmul(b, u, t), p, u);
   /* Coincident magnitudes include both infinities and all four origins.
    * Use the signs of x and y as bits, including at negative zero. */
   nir_def *zero = nir_imm_float(b, 0.0);
   nir_def *equal = nir_bcsel(b, nir_ieq_imm(b, hi, 0), zero, nir_imm_float(b, M_PI * 0.25));
   angle = nir_bcsel(b, nir_ieq(b, hi, lo), equal, angle);
   nir_def *steep = nir_ult(b, ax, ay);
   nir_def *base = nir_bcsel(b, nir_ilt_imm(b, x, 0), nir_imm_float(b, M_PI), zero);
   base = nir_bcsel(b, steep, nir_imm_float(b, M_PI * 0.5), base);
   nir_def *side = nir_bcsel(b, steep, nir_imm_float(b, -1.0), nir_imm_float(b, 1.0));
   side = nir_ixor(b, side, nir_iand_imm(b, x, 0x80000000u));
   nir_def *result = nir_ior(b, nir_ffma(b, angle, side, base), nir_iand_imm(b, y, 0x80000000u));
   result = nir_bcsel(b, nir_ult_imm(b, hi, 0x7f800001u), result, nir_imm_int(b, 0x7fc00000));
   b->fp_math_ctrl = saved;
   return result;
}
