#include "../userland/dodge_pass_clock.h"
#include <stdio.h>

static int
trial(unsigned seed)
{
   struct dodge_pass_clock c = {0};
   uint64_t start = (1ull << 40) + seed, ns = start;
   uint64_t loads = 0, stores = 0;
   dodge_pass_event(&c, "start_nondraw", 0);
   dodge_pass_event(&c, "start_render_pass", start);
   unsigned tiles = seed % 9;
   for (unsigned i = 0; i < tiles; i++) {
      unsigned load = ((seed + i) * 11) % 377;
      unsigned store = ((seed + 3 * i) * 37) % 401;
      dodge_pass_event(&c, "start_tile_loads", ++ns);
      ns += load;
      dodge_pass_event(&c, "end_tile_loads", ns);
      ns += seed % 1247;
      dodge_pass_event(&c, "start_tile_stores", ns);
      ns += store;
      dodge_pass_event(&c, "end_tile_stores", ns);
      loads += load;
      stores += store;
   }
   if (dodge_pass_complete(&c)) return 1;
   dodge_pass_event(&c, "end_render_pass", ++ns);
   if (!dodge_pass_complete(&c) || c.start != start || c.end != ns ||
       c.loads != loads || c.stores != stores || loads + stores >= ns - start) return 2;
   dodge_pass_event(&c, "start_render_pass", ++ns);
   if (dodge_pass_complete(&c)) return 3;
   return 0;
}

int main(void)
{
   for (unsigned i = 0; i < 65536; i++) {
      int rc = trial(i);
      if (rc) return rc;
   }
   const char *events[] = {"start_render_pass", "start_tile_loads", "end_tile_loads",
                           "start_tile_stores", "end_tile_stores", "end_render_pass"};
   for (unsigned k = 0; k < 6; k++) {
      for (unsigned mode = 0; mode < 4; mode++) {
         struct dodge_pass_clock c = {0};
         for (unsigned i = 0; i < 6; i++) {
            if (i == k && mode == 0) continue;
            if (i == k && mode == 1) dodge_pass_event(&c, events[i], 100 + i);
            uint64_t ts = i != k || mode < 2 ? 100 + i : mode == 2 ? 0 : (i ? 50 : 200);
            dodge_pass_event(&c, events[i], ts);
         }
         if (dodge_pass_complete(&c)) return 4;
      }
   }
   /* The same GPU command position can end a tile and start another.
    * A failed read must not acquire the same semantics. */
   struct dodge_pass_clock same = {0}, lost = {0};
   const uint64_t ns[] = {100, 100, 120, 120, 145, 145};
   for (unsigned i = 0; i < 6; i++) {
      dodge_pass_event(&same, events[i], ns[i]);
      dodge_pass_event(&lost, events[i], i == 3 ? 0 : ns[i]);
   }
   if (!dodge_pass_complete(&same) || same.loads != 20 || same.stores != 25 ||
       dodge_pass_complete(&lost) || lost.invalid != 6) return 5;
   puts("A830 pass clock: 65536 complete passes, repeated positions and missing or reversed timestamps checked");
   return 0;
}
