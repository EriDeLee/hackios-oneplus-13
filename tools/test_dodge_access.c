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

static void
fetch_op(uint64_t gen, unsigned flags, bool single_color, bool single_sample)
{
   dodge_begin(&plan);
   dodge_use(&plan, gen, native, flags);
   dodge_fetch_mark(&plan, gen, single_color, single_sample);
   dodge_end(&plan);
}

static void
pair(uint64_t gen)
{
   op(gen, DODGE_WRITE | DODGE_CLEAR);
   op(gen, DODGE_READ);
   op(gen + 1, DODGE_WRITE | DODGE_CLEAR);
}

static int
follow(void)
{
   const uint64_t base = (1ull << 36) + 10;
   plan = (struct dodge_access){0};
   for (unsigned i = 0; i < 8; i++) pair(base + 2 * i);
   dodge_ended(&plan, base + 14);
   dodge_close_window(&plan);
   CHECK(plan.total.pairs == 8 && plan.follow.pending == 7 && plan.follow.released == 1);
   /* A release stamp after the first later use must not hide a read.
    * A different generation in the same atomic slot is not evidence. */
   op(base, DODGE_READ);
   dodge_ended(&plan, base);
   op(base + 2, DODGE_WRITE | DODGE_CLEAR);
   op(base + 4, DODGE_WRITE);
   dodge_ended(&plan, base + 6);
   dodge_view_created(&plan, base + 8);
   dodge_ended(&plan, base + 8);
   dodge_ended(&plan, base + 10 + 256);
   op(base + 12, DODGE_READ | DODGE_WRITE | DODGE_CLEAR);
   dodge_close_window(&plan);
   CHECK(plan.follow.read == 2 && plan.follow.clear == 1 && plan.follow.write == 1);
   CHECK(plan.follow.released == 2 && plan.follow.unknown == 1 && plan.follow.pending == 1);
   CHECK(plan.follow.read_bytes == 2 * native.bytes && plan.follow.released_bytes == 2 * native.bytes);
   dodge_begin(&plan);
   dodge_close_window(&plan);
   CHECK(!plan.follow.pending && plan.follow.unknown == 2);
   plan = (struct dodge_access){0};
   pair(1);
   dodge_view_created(&plan, 1);
   dodge_close_window(&plan);
   CHECK(!plan.total.pairs);
   for (unsigned i = 0; i < 3; i++) {
      for (unsigned j = 0; j < 32; j++) pair(base + 64 * i + 2 * j);
      dodge_close_window(&plan);
   }
   CHECK(plan.follow.pending == 64 && plan.follow.overflow == 32);
   for (unsigned i = 0; i < 64; i++) {
      if (i & 1) op(base + i * 2, DODGE_READ);
      else if (i % 4 == 0) dodge_ended(&plan, base + i * 2);
   }
   dodge_close_window(&plan);
   CHECK(plan.follow.pending == 16 && plan.follow.read == 32 && plan.follow.released == 16);
   for (unsigned i = 2; i < 64; i += 4) op(base + i * 2, DODGE_WRITE | DODGE_CLEAR);
   dodge_close_window(&plan);
   CHECK(!plan.follow.pending && plan.follow.clear == 16 && plan.total.pairs == 96);
   return 0;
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

   plan = (struct dodge_access){0};
   fetch_op(11, DODGE_READ, true, true);
   op(11, DODGE_WRITE);
   fetch_op(11, DODGE_READ | DODGE_WRITE, true, true);
   op(12, DODGE_WRITE | DODGE_CLEAR);
   fetch_op(12, DODGE_READ, true, true);
   dodge_close_window(&plan);
   CHECK(plan.total.fetch_draws == 3 && plan.total.fetch_single_color == 3 &&
         plan.total.fetch_single_sample == 3);
   CHECK(plan.total.fetch_first_load == 1 && plan.total.fetch_after_clear == 1 &&
         plan.total.fetch_same_op == 1 && plan.total.fetch_after_write == 2);
   plan = (struct dodge_access){0};
   pair(1);
   dodge_close_window(&plan);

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
   int status = follow();
   if (status) return status;
   puts("A830 observation: 65536 histories, generation, alias, next-use and overflow checks passed");
   return 0;
}
