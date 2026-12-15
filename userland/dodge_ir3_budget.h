/* IR3 may relax its register budget up to the point at which one more
 * register would lose a resident wave. For the A830 graphics stages the
 * 16-wave workgroup limit understates occupancy at low pressure. Do not
 * alter the device table, dispatch limits, spill limit or shader metadata. */
#ifndef DODGE_IR3_BUDGET_H
#define DODGE_IR3_BUDGET_H

static inline unsigned
dodge_graphics_waves(unsigned original, unsigned register_bound, unsigned stack,
                     unsigned stack_size, unsigned fibers, unsigned width, unsigned granularity)
{
   if (original != 16 || register_bound <= original ||
       fibers != 4096 || width != 64 || granularity != 2)
      return original;
   unsigned limit = fibers / width / granularity;
   if (stack && stack_size / stack < limit)
      limit = stack_size / stack;
   if (limit > register_bound)
      limit = register_bound;
   return limit > original ? limit : original;
}
#endif
