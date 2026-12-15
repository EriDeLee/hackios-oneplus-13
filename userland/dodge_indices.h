/* AIR receives raw bytes, not a typed or necessarily aligned array. Like
 * Mesa's u_vbuf_get_minmax_index_mapped, specialize by element width.
 * All-ones is neutral for unsigned min. Mask it out of max instead of
 * branching around both reductions, so Clang can use NEON on the A830
 * host CPU. Neither results nor upload pointers survive the draw. */
#ifndef DODGE_INDICES_H
#define DODGE_INDICES_H
#include <stdint.h>
#include <stddef.h>
#include <string.h>

static inline void
dodge_index_range(const uint8_t *indices, unsigned count, unsigned index_size,
                  unsigned *min_out, unsigned *max_out)
{
   if (index_size == 2) {
      uint16_t lo = UINT16_MAX, hi = 0;
      for (size_t i = 0; i < count; i++) {
         uint16_t v;
         memcpy(&v, indices + 2 * i, sizeof(v));
         if (v < lo) lo = v;
         if (v == UINT16_MAX) v = 0;
         if (v > hi) hi = v;
      }
      *min_out = lo <= hi ? lo : 0;
      *max_out = hi;
   } else {
      uint32_t lo = UINT32_MAX, hi = 0;
      for (size_t i = 0; i < count; i++) {
         uint32_t v;
         memcpy(&v, indices + 4 * i, sizeof(v));
         if (v < lo) lo = v;
         if (v == UINT32_MAX) v = 0;
         if (v > hi) hi = v;
      }
      *min_out = lo <= hi ? lo : 0;
      *max_out = hi;
   }
}
#endif
