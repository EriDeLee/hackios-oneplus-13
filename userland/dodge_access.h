/* Observation only. A row describes one generation of private texture
 * storage between explicit AIR flushes. No references, waits or commands.
 * As in NativeMetal's access summaries, combine reads and writes of the
 * same root before comparing them with an earlier operation. Counts are
 * adjacent-use hazards, not numbers of hardware barriers. */
#ifndef DODGE_ACCESS_H
#define DODGE_ACCESS_H

#include <stdbool.h>
#include <stdint.h>

enum {
   DODGE_READ = 1, DODGE_WRITE = 2, DODGE_CLEAR = 4, DODGE_ALIAS = 8,
   DODGE_ROOTS = 64
};

struct dodge_shape {
   uint64_t bytes;
   uint32_t width, height, format, bind;
};

struct dodge_use {
   uint64_t generation;
   struct dodge_shape shape;
   uint32_t first, last;
   unsigned initial, previous, pending;
   bool alias, paired, wrote;
};

struct dodge_counts {
   unsigned windows, incomplete, operations, roots, reads, writes;
   unsigned raw, war, waw, pairs;
   uint64_t bytes, paired_bytes;
};

struct dodge_access {
   struct dodge_use rows[DODGE_ROOTS];
   uint8_t touched[DODGE_ROOTS];
   unsigned used, count, step;
   bool open, incomplete;
   struct dodge_counts window, total;
   unsigned serial;
   uint64_t since;
   /* Allocation/destruction need not take the context lock. Only these
    * lifetime counters are shared with those threads. */
   uint64_t generations, initialized, still_zero;
};

static inline void
dodge_begin(struct dodge_access *p)
{
   /* A failed bind, nested operation or unsupported path invalidates
    * opportunity counts for this entire window. */
   if (p->open || ++p->step == 0) p->incomplete = true;
   p->open = true;
}

static inline bool
dodge_same_shape(struct dodge_shape a, struct dodge_shape b)
{
   return a.bytes == b.bytes && a.width == b.width && a.height == b.height &&
          a.format == b.format && a.bind == b.bind;
}

static inline void
dodge_use(struct dodge_access *p, uint64_t generation, struct dodge_shape shape, unsigned access)
{
   if (p->incomplete || !generation || !(access & (DODGE_READ | DODGE_WRITE))) return;
   if (!p->open) {
      p->incomplete = true;
      return;
   }
   unsigned i = 0;
   while (i < p->used && p->rows[i].generation != generation) i++;
   if (i == DODGE_ROOTS) {
      p->incomplete = true;
      return;
   }
   struct dodge_use *u = &p->rows[i];
   if (i == p->used) {
      *u = (struct dodge_use){ .generation = generation, .shape = shape, .first = p->step };
      p->used++;
      p->window.bytes += shape.bytes;
   } else if (!dodge_same_shape(u->shape, shape)) {
      p->incomplete = true;
      return;
   }
   if (!u->pending) p->touched[p->count++] = (uint8_t)i;
   u->pending |= access;
}

static inline void
dodge_end(struct dodge_access *p)
{
   if (!p->open) p->incomplete = true;
   for (unsigned i = 0; i < p->count; i++) {
      struct dodge_use *u = &p->rows[p->touched[i]];
      unsigned a = u->pending;
      if (!u->last) u->initial = a;
      u->alias |= !!(a & DODGE_ALIAS);
      if (a & DODGE_READ) {
         p->window.reads++;
         p->window.raw += !!(u->previous & DODGE_WRITE);
      }
      if (a & DODGE_WRITE) {
         u->wrote = true;
         p->window.writes++;
         p->window.war += !!(u->previous & DODGE_READ);
         p->window.waw += !!(u->previous & DODGE_WRITE);
      }
      u->previous = a;
      u->pending = 0;
      u->last = p->step;
   }
   p->open = false;
   p->count = 0;
}

static inline void
dodge_close_window(struct dodge_access *p)
{
   struct dodge_counts *t = &p->total;
   t->windows++;
   if (p->open || p->incomplete) {
      t->incomplete++;
   } else {
      t->operations += p->step;
      t->roots += p->used;
      t->bytes += p->window.bytes;
      t->reads += p->window.reads;
      t->writes += p->window.writes;
      t->raw += p->window.raw;
      t->war += p->window.war;
      t->waw += p->window.waw;
      /* First-use order, disjoint pairs, neither identity counted twice.
       * Only a full clear with no simultaneous read is a new start. This
       * says nothing about use AFTER the flush, or when a BO can retire. */
      for (unsigned i = 1; i < p->used; i++) {
         struct dodge_use *b = &p->rows[i];
         if (b->alias || b->initial != (DODGE_WRITE | DODGE_CLEAR)) continue;
         for (unsigned j = 0; j < i; j++) {
            struct dodge_use *a = &p->rows[j];
            if (a->paired || a->alias || !a->wrote || a->last >= b->first ||
                !(a->previous & DODGE_READ) || (a->previous & DODGE_WRITE) ||
                !dodge_same_shape(a->shape, b->shape)) continue;
            a->paired = b->paired = true;
            t->pairs++;
            t->paired_bytes += b->shape.bytes;
            break;
         }
      }
   }
   p->used = p->count = p->step = 0;
   p->open = p->incomplete = false;
   p->window = (struct dodge_counts){0};
}

#endif
