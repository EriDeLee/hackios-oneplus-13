/* Observation only. Framebuffer-fetch counters are diagnostic as well.
 * A row describes one generation of private texture
 * storage between explicit AIR flushes. No references, waits or commands.
 * As in NativeMetal's access summaries, combine reads and writes of the
 * same root before comparing them with an earlier operation. Counts are
 * adjacent-use hazards, not numbers of hardware barriers. */
#ifndef DODGE_ACCESS_H
#define DODGE_ACCESS_H

#include <stdbool.h>
#include <stddef.h>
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
   bool fetch, fetch_single, fetch_single_sample;
};

struct dodge_counts {
   unsigned windows, incomplete, operations, roots, reads, writes;
   unsigned raw, war, waw, pairs;
   uint64_t bytes, paired_bytes;
   unsigned fetch_draws, fetch_single_color, fetch_single_sample;
   unsigned fetch_first_load, fetch_after_clear, fetch_same_op, fetch_after_write;
   unsigned fetch_slots, fetch_untracked, fetch_views, fetch_physical_one;
   unsigned fetch_first_single, fetch_clear_in_op;
};

/* Follow the earlier root of a disjoint pair across subsequent flushes.
 * No pointer to a resource survives a call. A release notification refers
 * to an AIR generation, not the time the kernel can recycle its BO. */
struct dodge_watch {
   uint64_t generation;
   struct dodge_shape shape;
   bool alias;
};

struct dodge_follow {
   unsigned pending, read, clear, write, released, unknown, overflow;
   uint64_t read_bytes, released_bytes;
};

struct dodge_access {
   struct dodge_use rows[DODGE_ROOTS];
   uint8_t touched[DODGE_ROOTS];
   unsigned used, count, step;
   bool open, incomplete;
   struct dodge_counts window, total;
   struct dodge_watch watches[DODGE_ROOTS];
   struct dodge_follow follow;
   unsigned serial;
   uint64_t since;
   /* Allocation/destruction need not take the context lock. Only these
    * lifetime counters are shared with those threads. */
   uint64_t generations, initialized, still_zero;
   uint64_t ended[256];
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
dodge_fetch_mark(struct dodge_access *p, uint64_t generation, bool single_color, bool single_sample)
{
   if (p->incomplete) return;
   if (!generation || !p->open) {
      p->incomplete = true;
      return;
   }
   unsigned i = 0;
   while (i < p->used && p->rows[i].generation != generation) i++;
   if (i == p->used || i == DODGE_ROOTS) {
      p->incomplete = true;
      return;
   }
   struct dodge_use *u = &p->rows[i];
   if (!(u->pending & DODGE_READ)) {
      p->incomplete = true;
      return;
   }
   u->fetch = true;
   u->fetch_single = single_color;
   u->fetch_single_sample = single_color && single_sample;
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
      if (u->fetch && (a & DODGE_READ)) {
         p->window.fetch_draws++;
         p->window.fetch_single_color += u->fetch_single;
         p->window.fetch_single_sample += u->fetch_single_sample;
         /* First observed access to this root in a flush window, NOT
          * MTLLoadActionLoad. A folded clear belongs to this operation. */
         bool first = !u->last && !(a & DODGE_CLEAR);
         p->window.fetch_first_load += first;
         p->window.fetch_first_single += first && u->fetch_single_sample;
         p->window.fetch_clear_in_op += !!(a & DODGE_CLEAR);
         p->window.fetch_after_clear += !!(u->previous & DODGE_CLEAR);
         p->window.fetch_same_op += !!(a & DODGE_WRITE);
         p->window.fetch_after_write += !!(u->previous & DODGE_WRITE);
      }
      u->fetch = false;
      u->previous = a;
      u->pending = 0;
      u->last = p->step;
   }
   p->open = false;
   p->count = 0;
}

static inline void
dodge_ended(struct dodge_access *p, uint64_t generation)
{
   /* Teardown may run outside rwa_lock. An index collision can lose
    * evidence of release, never mark the wrong generation as released. */
   if (generation) __atomic_store_n(&p->ended[generation & 255], generation, __ATOMIC_RELEASE);
}

static inline void
dodge_view_created(struct dodge_access *p, uint64_t generation)
{
   /* A view created and destroyed between two draws would otherwise
    * evade the checks of the reference count at binding time. */
   for (unsigned i = 0; i < p->used; i++)
      if (p->rows[i].generation == generation) p->rows[i].alias = true;
   for (unsigned i = 0; i < p->follow.pending; i++)
      if (p->watches[i].generation == generation) p->watches[i].alias = true;
}

static inline void
dodge_watch_or_close(struct dodge_access *p, struct dodge_watch w)
{
   struct dodge_follow *f = &p->follow;
   if (__atomic_load_n(&p->ended[w.generation & 255], __ATOMIC_ACQUIRE) == w.generation) {
      f->released++;
      f->released_bytes += w.shape.bytes;
   } else if (f->pending < DODGE_ROOTS) {
      p->watches[f->pending++] = w;
   } else {
      f->overflow++;
   }
}

static inline void
dodge_observe_next(struct dodge_access *p)
{
   struct dodge_follow *f = &p->follow;
   unsigned count = f->pending;
   f->pending = 0;
   if (p->open || p->incomplete) {
      f->unknown += count;
      return;
   }
   for (unsigned i = 0; i < count; i++) {
      struct dodge_watch w = p->watches[i];
      unsigned j = 0;
      while (j < p->used && p->rows[j].generation != w.generation) j++;
      const struct dodge_use *u = j == p->used ? NULL : &p->rows[j];
      /* A read followed by teardown before this flush is still a read.
       * A partial write cannot prove the previous contents are dead. */
      if (w.alias || (u && (u->alias || !dodge_same_shape(w.shape, u->shape)))) {
         f->unknown++;
      } else if (!u) {
         dodge_watch_or_close(p, w);
      } else if (u->initial & DODGE_READ) {
         f->read++;
         f->read_bytes += w.shape.bytes;
      } else if (u->initial == (DODGE_WRITE | DODGE_CLEAR)) {
         f->clear++;
      } else {
         f->write++;
      }
   }
}

static inline void
dodge_close_window(struct dodge_access *p)
{
   struct dodge_counts *t = &p->total;
   if (p->follow.pending) dodge_observe_next(p);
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
      t->fetch_draws += p->window.fetch_draws;
      t->fetch_single_color += p->window.fetch_single_color;
      t->fetch_single_sample += p->window.fetch_single_sample;
      t->fetch_first_load += p->window.fetch_first_load;
      t->fetch_after_clear += p->window.fetch_after_clear;
      t->fetch_same_op += p->window.fetch_same_op;
      t->fetch_after_write += p->window.fetch_after_write;
      t->fetch_slots += p->window.fetch_slots;
      t->fetch_untracked += p->window.fetch_untracked;
      t->fetch_views += p->window.fetch_views;
      t->fetch_physical_one += p->window.fetch_physical_one;
      t->fetch_first_single += p->window.fetch_first_single;
      t->fetch_clear_in_op += p->window.fetch_clear_in_op;
      /* First-use order, disjoint pairs, neither identity counted twice.
       * Only a full clear with no simultaneous read is a new start.
       * Track what subsequently happens to the earlier generation. */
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
            dodge_watch_or_close(p, (struct dodge_watch){
               .generation = a->generation, .shape = a->shape });
            break;
         }
      }
   }
   p->used = p->count = p->step = 0;
   p->open = p->incomplete = false;
   p->window = (struct dodge_counts){0};
}

#endif
