#include <stdio.h>
#include "../userland/dodge_access.h"

#define CHECK(x) do { if (!(x)) return __LINE__; } while (0)

static struct dodge_access plan;
static const struct dodge_shape native = {37470208, 1440, 3168, 115, 5};

static void
op(uint64_t gen, unsigned flags)
{
   dodge_begin(&plan);
   dodge_use(&plan, gen, native, flags);
   dodge_end(&plan);
}

int main(void)
{
   /* Two views and two stages in a draw still refer to one storage root.
    * Use generations that would collide under 32-bit truncation. */
   const uint64_t key = (1ull << 32) + 1;
   const unsigned clear = DODGE_WRITE | DODGE_CLEAR;
   op(1, clear);
   dodge_begin(&plan);
   dodge_use(&plan, 1, native, DODGE_READ);
   dodge_use(&plan, 1, native, DODGE_READ);
   dodge_use(&plan, 0, native, DODGE_WRITE);
   dodge_end(&plan);
   op(key, clear);
   op(key, DODGE_READ | DODGE_WRITE);
   op(key, DODGE_WRITE);
   dodge_close_window(&plan);
   CHECK(plan.total.pairs == 1 && plan.total.paired_bytes == native.bytes);
   CHECK(plan.total.raw == 2 && plan.total.waw == 2 && plan.total.war == 1);
   CHECK(plan.total.roots == 2 && plan.total.operations == 5);
   CHECK(plan.total.reads == 2 && plan.total.writes == 4);
   CHECK(plan.total.bytes == 2 * native.bytes);

   /* Same operation, later reuse of the old input, alias, partial clear,
    * unequal shape, or a flush in between: none is a disjoint pair. */
   for (unsigned mode = 0; mode < 12; mode++) {
      struct dodge_shape b = native;
      if (mode == 4) b.format++;
      if (mode == 5) b.width++;
      if (mode == 6) b.height++;
      if (mode == 7) b.bind++;
      if (mode == 8) b.bytes++;
      if (mode != 11) op(1, clear);
      dodge_begin(&plan);
      dodge_use(&plan, 1, native, DODGE_READ | (mode == 2 ? DODGE_ALIAS : 0));
      if (mode != 0) {
         dodge_end(&plan);
         if (mode == 9) dodge_close_window(&plan);
         dodge_begin(&plan);
      }
      dodge_use(&plan, key, b, mode == 3 ? DODGE_WRITE : clear);
      if (mode == 10) dodge_use(&plan, key, b, DODGE_READ);
      dodge_end(&plan);
      if (mode == 1) op(1, DODGE_READ);
      dodge_close_window(&plan);
      CHECK(plan.total.pairs == 1 && !plan.total.incomplete);
   }

   /* Failed encode or overflow loses a window, never contributes half a
    * sequence. Fill a complete window above 4 GiB, then reuse all slots. */
   unsigned before = plan.total.roots;
   dodge_begin(&plan);
   dodge_use(&plan, 1, native, clear);
   dodge_close_window(&plan);
   for (unsigned i = 1; i <= DODGE_ROOTS + 1; i++) op(i, clear);
   dodge_close_window(&plan);
   op(1, clear);
   dodge_begin(&plan);
   struct dodge_shape extra = native;
   extra.bytes++;
   dodge_use(&plan, 1, extra, DODGE_READ);
   dodge_end(&plan);
   dodge_close_window(&plan);
   CHECK(plan.total.incomplete == 3 && plan.total.roots == before);
   extra.bytes = 96ull << 20;
   dodge_begin(&plan);
   for (unsigned i = 1; i <= DODGE_ROOTS; i++) dodge_use(&plan, i, extra, DODGE_WRITE);
   dodge_end(&plan);
   dodge_close_window(&plan);
   CHECK(plan.total.bytes > (6ull << 30) && plan.total.roots == before + DODGE_ROOTS);

   /* Exhaust all eight-operation access histories on one root against
    * the adjacent nonempty transitions; split read/write declarations. */
   for (unsigned word = 0; word < 65536; word++) {
      plan.total = (struct dodge_counts){0};
      unsigned previous = 0, raw = 0, war = 0, waw = 0;
      for (unsigned i = 0; i < 8; i++) {
         unsigned a = (word >> (i * 2)) & 3;
         dodge_begin(&plan);
         dodge_use(&plan, key, native, a & DODGE_READ);
         dodge_use(&plan, key, native, a & DODGE_WRITE);
         dodge_end(&plan);
         if (!a) continue;
         if (previous >= 2 && a != 2) raw++;
         if (previous && previous != 2 && a >= 2) war++;
         if (previous >= 2 && a >= 2) waw++;
         previous = a;
      }
      dodge_close_window(&plan);
      CHECK(plan.total.raw == raw && plan.total.war == war && plan.total.waw == waw);
      CHECK(!plan.total.incomplete && !plan.total.pairs);
   }
   puts("A830 observation: 65536 histories, generation, alias and overflow checks passed");
   return 0;
}
