#include "../userland/dodge_ir3_budget.h"

/* Enumerate the legal extensions of the measured register pressure, without
 * duplicating the compiler's forward search. A smaller budget is legal only
 * when it prevents a drop in achievable occupancy. */
int main(void)
{
   unsigned changes = 0;
   for (unsigned registers = 1; registers <= 96; registers++) {
      for (unsigned stack = 0; stack <= 128; stack += 2) {
         unsigned cap = stack > 4 ? 128 / stack : 32;
         unsigned by_reg = (96 / registers) * 2;
         unsigned possible = by_reg < cap ? by_reg : cap;
         unsigned old = possible < 16 ? possible : 16;
         unsigned next = dodge_graphics_waves(old, by_reg, stack, 128, 4096, 64, 2);
         if (next != possible || next < old || next > 32) return 1;
         if (old == next) continue;
         unsigned ceiling = 96 / ((next + 1) / 2);
         if (ceiling < registers || ceiling >= 12 ||
             (96 / ceiling) * 2 < next || (96 / (ceiling + 1)) * 2 >= next) return 2;
         changes++;
      }
   }
   if (!changes || dodge_graphics_waves(16, 48, 0, 128, 4096, 128, 2) != 16 ||
       dodge_graphics_waves(16, 48, 0, 128, 2048, 64, 2) != 16 ||
       dodge_graphics_waves(16, 48, 0, 128, 4096, 64, 1) != 16 ||
       dodge_graphics_waves(16, 48, 0, 128, 4096, 64, 2) != 32) return 3;
   return 0;
}
