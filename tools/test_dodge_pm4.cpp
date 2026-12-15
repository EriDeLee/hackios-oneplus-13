/* Known A830 triangle layouts, odd parity, element/byte bounds and guards. */
#include <stdint.h>
#include <stdio.h>
#include "../userland/dodge_pm4.h"

static unsigned
odd(unsigned x)
{
   unsigned parity = 0;
   for (; x; x &= x - 1) parity ^= 1;
   return parity;
}

static uint32_t seed = 830;
static unsigned
next_value()
{
   seed = seed * 1664525u + 1013904223u;
   return seed ^ (seed >> 16);
}

static bool
rejected(unsigned cap, unsigned start, unsigned count, unsigned width, dodge_index_span s)
{
   uint32_t buf[10];
   for (auto &v : buf) v = 0xa55a1234u;
   if (dodge_pm4_triangles(buf + 1, cap, start, count, width, s)) return false;
   for (auto v : buf) if (v != 0xa55a1234u) return false;
   return true;
}

int main()
{
   const unsigned widths[] = {0, 2, 4};
   for (unsigned width : widths) {
      for (unsigned i = 0; i < 65536; i++) {
         unsigned count = i == 0 ? 6 : i == 1 ? 8640 : i == 2 ? 21600 : 3 * (1 + next_value() % 32768);
         unsigned first = next_value() % 65536;
         unsigned offset = width * (next_value() % 32768);
         unsigned limit = first + count + (next_value() % 257);
         unsigned length = offset + width * limit + (width ? next_value() % width : 0);
         dodge_index_span span = {};
         if (width) span = {0x12ffffc000ull, (length + 16383u) & ~16383u, length, offset};
         uint32_t out[10];
         for (auto &v : out) v = 0xa55a1234u;
         unsigned n = dodge_pm4_triangles(out + 1, 8, first, count, width, span);
         if (n != (width ? 8u : 4u) || out[0] != 0xa55a1234u || out[n+1] != out[0]) return 1;
         if ((out[1] >> 28) != 7 || ((out[1] >> 16) & 127) != 56 || (out[1] & 0x3fff) != n-1 ||
             !odd(out[1] & 0xffff) || !odd((out[1] >> 16) & 255)) return 2;
         if (out[2] != (width == 2 ? 0x504u : width == 4 ? 0x904u : 0x184u) ||
             out[3] != 1 || out[4] != count) return 3;
         if (width && (out[5] != first || ((uint64_t)out[7] << 32 | out[6]) != span.address + offset ||
                       out[8] != limit)) return 4;
         if (!rejected(n-1, first, count, width, span) || !rejected(8, first, count-1, width, span) ||
             !rejected(8, UINT32_MAX, count, width, span)) return 5;
         if (width && !rejected(8, limit - count + 1, count, width, span)) return 6;
      }
   }
   if (!rejected(8, 0, 3, 2, {UINT64_MAX - 3, 6, 6, 0}) ||
       !rejected(8, 0, 3, 4, {4096, 16, 16, 2}) ||
       !rejected(8, 0, 3, 2, {4096, 16, 17, 0}) ||
       !rejected(8, 0, 3, 2, {4096, 16, 16, 18}) ||
       !rejected(8, 0, 3, 1, {4096, 16, 16, 0}) ||
       !rejected(8, 0, 3, 0, {4096, 16, 16, 0}) ||
       !rejected(8, 0, 0, 0, {}) || dodge_pm4_triangles(nullptr, 8, 0, 3, 0, {})) return 7;
   puts("A830: 196608 direct packets, bounds, parity, address carry and guards passed");
   return 0;
}
