/* One isolated offscreen draw at a time, serialized by AIR's context
 * lock. No state survives device destruction, or crosses a context. */
#ifndef DODGE_PM4_TRIAL_H
#define DODGE_PM4_TRIAL_H

#include <stdbool.h>
#include <stdint.h>

enum {
   DODGE_PAIR_END = 0, DODGE_PAIR_CHECK = 1, DODGE_PAIR_MESA = 2, DODGE_PAIR_NATIVE = 3,
   DODGE_PAIR_SHAPES = 6, DODGE_PAIR_ROUNDS = 4
};

struct dodge_pm4_trial {
   unsigned mode, shape, checked, result;
};

/* In each size: a full-screen quad, then the same full-screen mesh with
 * 16- and 32-bit elements. The indexed buffer begins at byte 64. */
static inline unsigned
dodge_pair_width(unsigned shape)
{
   return (shape % 3) * 2;
}

static inline bool
dodge_pair_command(struct dodge_pm4_trial *t, unsigned mode, unsigned shape)
{
   if (mode == DODGE_PAIR_END) {
      bool ok = t->mode && t->shape == shape && t->result == t->mode;
      if (ok && t->mode == DODGE_PAIR_CHECK) t->checked = shape + 1;
      if (!ok) t->checked = 0;
      t->mode = t->result = 0;
      return ok;
   }
   if (t->mode || mode > DODGE_PAIR_NATIVE || shape >= DODGE_PAIR_SHAPES ||
       (mode != DODGE_PAIR_CHECK && t->checked != shape + 1)) {
      t->checked = t->mode = t->result = 0;
      return false;
   }
   if (mode == DODGE_PAIR_CHECK) t->checked = 0;
   t->mode = mode;
   t->shape = shape;
   return true;
}

static inline bool
dodge_pair_geometry(unsigned shape, unsigned w, unsigned h, unsigned width,
                    uint32_t start, uint32_t count, uint32_t lo, uint32_t hi)
{
   if (shape >= DODGE_PAIR_SHAPES || width != dodge_pair_width(shape) ||
       w != (shape < 3 ? 64u : 1440u) || h != (shape < 3 ? 64u : 3168u))
      return false;
   return width ? (start == 64 / width && count == 21600 && !lo && hi == 3720)
                : (!start && count == 6 && !lo && hi == 5);
}

#endif
