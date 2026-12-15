#include <stdio.h>
#include "../userland/dodge_surface_roles.h"

int main(void)
{
   /* Inputs and outputs of independently recorded command streams may
    * be combined in one MSM submission. Keep both roles in either order. */
   for (unsigned seed = 0; seed < 65536; seed++) {
      struct dodge_surface_roles combined = {0};
      unsigned expected[5] = {0}, count = 0;
      for (unsigned j = 0; j < 8; j++) {
         struct dodge_surface_roles batch = {0};
         unsigned slot = (seed >> (2 * j)) & 3;
         unsigned bits = (j & 1) ? DODGE_SAMPLED : DODGE_STORE | DODGE_CLEARED;
         if (!expected[slot]) count++;
         expected[slot] |= bits;
         dodge_role_add(&batch, slot + 1, 500 - slot, bits);
         dodge_role_merge(&combined, &batch);
      }
      if (combined.incomplete || combined.count != count) return 1;
      unsigned confirmed = 0;
      for (unsigned i = 0; i < count; i++) {
         unsigned k = combined.sid[i] - 1;
         if (k > 3 || combined.flags[i] != expected[k]) return 2;
         if (dodge_role_match(&combined, k + 1, 501 - k)) return 3;
         confirmed |= dodge_role_match(&combined, k + 1, 500 - k);
      }
      if (confirmed != (1u << count) - 1) return 4;
   }
   struct dodge_surface_roles a = {0}, b = {0};
   for (unsigned i = 1; i <= 4; i++) dodge_role_add(&a, i, 10 + i, DODGE_SAMPLED);
   b = a;
   dodge_role_add(&a, 5, 15, DODGE_STORE);
   if (!a.incomplete || a.count != 4) return 5;
   dodge_role_merge(&b, &a);
   if (!b.incomplete) return 6;
   for (unsigned i = 0; i < 2; i++) {
      a = (struct dodge_surface_roles){0};
      dodge_role_add(&a, 51, 1024, DODGE_STORE);
      dodge_role_add(&a, 51 + i, 1025 - i, DODGE_SAMPLED);
      if (!a.incomplete) return 7;
   }
   puts("A830 surface roles: 65536 merge histories, identity and overflow checks passed");
   return 0;
}
