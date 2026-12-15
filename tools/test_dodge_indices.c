#include "../userland/dodge_indices.h"
#include <stdio.h>

static uint8_t bytes[4 * 21600 + 64];
static uint32_t seed = 0xa830;

static int
trial(unsigned width, unsigned n, unsigned unaligned, unsigned mode)
{
   uint8_t *src = bytes + unaligned;
   unsigned lo = UINT32_MAX, hi = 0;
   unsigned restart = width == 2 ? UINT16_MAX : UINT32_MAX;
   memset(src, 0, n * width + 32);
   for (unsigned i = 0; i < n; i++) {
      seed = seed * 1664525u + 1013904223u;
      unsigned v = mode == 0 ? restart : mode == 1 ? 0 : mode == 2 ? restart - 1 :
         mode == 3 ? (i & 1 ? 7 : restart) : i % 13 == 0 ? restart : (seed ^ (seed >> 16)) & restart;
      if (i == n / 2 && mode == 5) v = 1;
      if (i + 1 == n && mode == 6) v = restart - 1;
      for (unsigned b = 0; b < width; b++) src[i * width + b] = (uint8_t)(v >> (8 * b));
      if (v == restart) continue;
      if (v < lo) lo = v;
      if (v > hi) hi = v;
   }
   if (lo == UINT32_MAX) lo = 0;
   unsigned got_lo, got_hi;
   dodge_index_range(src, n, width, &got_lo, &got_hi);
   return got_lo != lo || got_hi != hi;
}

int main(void)
{
   static const unsigned meshes[] = {511, 512, 513, 8639, 8640, 8641, 21599, 21600};
   for (unsigned width = 2; width <= 4; width += 2) {
      for (unsigned offset = 0; offset < 16; offset++) {
         for (unsigned mode = 0; mode < 7; mode++) {
            for (unsigned n = 0; n < 129; n++)
               if (trial(width, n, offset, mode)) return 1;
            for (unsigned i = 0; i < sizeof(meshes) / sizeof(meshes[0]); i++)
               if (trial(width, meshes[i], offset, mode)) return 2;
         }
      }
   }
   puts("A830 index bounds: 30688 restart, alignment, remainder and mesh cases passed");
   return 0;
}
