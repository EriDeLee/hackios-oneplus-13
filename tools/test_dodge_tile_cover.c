/* Compare against an independent full pixel grid, including inclusive
 * scissors on the row or column right next to a tile boundary. */
#include <stdbool.h>
#include "../userland/dodge_tile_cover.h"

static unsigned state = 5760;
static unsigned pick(unsigned limit)
{
   state = 1664525u * state + 1013904223u;
   return (state >> 8) % limit;
}

int main(void)
{
   struct dodge_tile_cover seam = {0};
   dodge_cover_add(&seam, 1440, 3168, 719, 1055, 720, 1056);
   if (dodge_tile_outside(&seam, 1, 0, 0, 720, 1056) ||
       dodge_tile_outside(&seam, 1, 720, 1056, 720, 1056) ||
       !dodge_tile_outside(&seam, 1, 0, 2112, 720, 1056) ||
       dodge_tile_outside(&seam, 2, 0, 2112, 720, 1056)) return 1;
   dodge_cover_add(&seam, 1440, 3168, 10, 10, 0, 0);
   if (dodge_tile_outside(&seam, 2, 0, 2112, 720, 1056)) return 2;
   unsigned omitted = 0;
   for (unsigned trial = 0; trial < 65536; trial++) {
      enum { W = 31, H = 33 };
      unsigned char grid[H][W] = {0};
      struct dodge_tile_cover box = {0};
      unsigned n = 1 + pick(6);
      for (unsigned d = 0; d < n; d++) {
         unsigned x = pick(W), y = pick(H);
         unsigned right = x + pick(W - x), bottom = y + pick(H - y);
         dodge_cover_add(&box, W, H, x, y, right, bottom);
         for (unsigned j = y; j <= bottom; j++)
            for (unsigned i = x; i <= right; i++) grid[j][i] = 1;
      }
      for (unsigned j = 0; j < H; j += 11) {
         for (unsigned i = 0; i < W; i += 8) {
            unsigned w = i + 8 > W ? W - i : 8;
            if (!dodge_tile_outside(&box, n, i, j, w, 11)) continue;
            omitted++;
            for (unsigned y = j; y < j + 11; y++)
               for (unsigned x = i; x < i + w; x++)
                  if (grid[y][x]) return 3;
         }
      }
   }
   return omitted > 65536 ? 0 : 4;
}
