/* One sampled batch, not a running total. Use the existing GPU timestamps;
 * never borrow the preceding event's time when a marker is missing. */
#ifndef DODGE_PASS_CLOCK_H
#define DODGE_PASS_CLOCK_H
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

struct dodge_pass_clock {
   uint64_t start, end, last, loads, stores;
   unsigned child, invalid;
};

static inline void
dodge_pass_event(struct dodge_pass_clock *c, const char *name, uint64_t ns)
{
   if (c->invalid) return;
   if (!strcmp(name, "start_render_pass")) {
      if (!ns || c->start) c->invalid = !ns ? 1 : 2;
      c->start = c->last = ns;
      return;
   }
   if (!strcmp(name, "end_render_pass")) {
      if (!c->start || c->end || c->child || ns < c->last || ns <= c->start)
         c->invalid = !ns ? 3 : !c->start || c->end || c->child ? 4 : 5;
      c->end = ns;
      return;
   }
   unsigned begin = !strcmp(name, "start_tile_loads") ? 1 : !strcmp(name, "start_tile_stores") ? 2 : 0;
   unsigned end = !strcmp(name, "end_tile_loads") ? 1 : !strcmp(name, "end_tile_stores") ? 2 : 0;
   if (!begin && !end) return;
   if (!c->start || c->end || ns < c->last || (begin ? c->child != 0 : c->child != end)) {
      c->invalid = !ns ? 6 : ns < c->last ? 7 : 8;
      return;
   }
   if (end == 1) c->loads += ns - c->last;
   if (end == 2) c->stores += ns - c->last;
   c->child = begin;
   c->last = ns;
}

static inline bool
dodge_pass_complete(const struct dodge_pass_clock *c)
{
   return !c->invalid && c->start && c->end > c->start && !c->child;
}
#endif
