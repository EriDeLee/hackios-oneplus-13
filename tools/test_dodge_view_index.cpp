/* Compare A830 view invalidation with a full walk after every mutation.
 * The fake table can move an entry without notifying the index, just as
 * a Mesa resize can. Never rely on the hint for the identity of a view. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>

#define ARRAY_SIZE(v) (sizeof(v) / sizeof(*(v)))
struct fd6_texture_state { struct { uint32_t view_seqno[16]; } key; };
struct hash_entry { bool present; void *data; };
struct hash_table { hash_entry *table; unsigned size; };
struct screen_info { unsigned gen; };
struct fd6_context {
   struct { screen_info *screen; } base;
   hash_table *tex_cache;
   struct { uint16_t count, slot; } dodge_views[2048];
};
#include "../userland/dodge_view_index.inc"

static hash_entry slots[97];
static fd6_texture_state states[ARRAY_SIZE(slots)];
static hash_table cache = {slots, ARRAY_SIZE(slots)};
static screen_info gpu = {8};
static fd6_context ctx = {{&gpu}, &cache, {}};

static void
drop(unsigned i)
{
   if (!slots[i].present) return;
   dodge_track_views(&ctx, (fd6_texture_state *)slots[i].data, nullptr);
   slots[i].present = false;
}

static void
put(unsigned i, unsigned a, unsigned b)
{
   drop(i);
   /* Recycle the backing state currently at this slot, including after moves. */
   auto *s = (fd6_texture_state *)slots[i].data;
   s->key.view_seqno[0] = a;
   s->key.view_seqno[15] = b;
   slots[i].present = true;
   dodge_track_views(&ctx, s, slots + i);
}

static unsigned outcomes[3];
static enum dodge_view_result
invalidate(unsigned id)
{
   hash_entry *only = nullptr;
   auto mode = dodge_find_view(&ctx, id, &only);
   outcomes[mode]++;
   for (unsigned i = 0; i < cache.size; i++) {
      if (!slots[i].present) continue;
      bool match = false;
      for (unsigned seq : ((fd6_texture_state *)slots[i].data)->key.view_seqno)
         match |= seq == id;
      if (mode != DODGE_VIEW_WALK)
         assert(match == (mode == DODGE_VIEW_SINGLE && only == &slots[i]));
      if (match) drop(i);
   }
   return mode;
}

static void
move_slot(unsigned i, unsigned j)
{
   auto tmp = slots[i];
   slots[i] = slots[j];
   slots[j] = tmp;
}

int
main()
{
   for (unsigned i = 0; i < cache.size; i++) slots[i].data = &states[i];
   assert(invalidate(1) == DODGE_VIEW_ABSENT);
   put(0, 1, 2);
   put(1, 3, 4);
   move_slot(0, 1);
   assert(invalidate(2) == DODGE_VIEW_WALK && slots[0].present);
   assert(invalidate(1) == DODGE_VIEW_ABSENT);
   put(1, 2, 2);
   assert(invalidate(2) == DODGE_VIEW_WALK);
   put(1, 2, 2048);
   assert(invalidate(2) == DODGE_VIEW_SINGLE);
   put(2, 2048, 65537);
   assert(invalidate(65537) == DODGE_VIEW_WALK);
   gpu.gen = 7;
   assert(invalidate(13) == DODGE_VIEW_WALK);
   gpu.gen = 8;
   uint32_t seed = 0x834;
   for (unsigned n = 0; n < 262144; n++) {
      seed = seed * 1664525u + 1013904223u;
      unsigned i = (seed >> 3) % cache.size;
      switch (seed & 7) {
      case 0: move_slot(i, (seed >> 16) % cache.size); break;
      case 1: drop(i); break;
      case 2: case 3: case 4: invalidate(1 + (seed >> 22) % 180); break;
      default: put(i, 1 + (seed >> 10) % 180, (seed >> 22) % 120); break;
      }
   }
   for (unsigned i = 0; i < cache.size; i++) drop(i);
   for (const auto &view : ctx.dodge_views) assert(!view.count);
   ctx.dodge_views[1].count = UINT16_MAX - 1;
   put(1, 1, 0);
   assert(invalidate(1) == DODGE_VIEW_WALK);
   assert(invalidate(1) == DODGE_VIEW_WALK);
   for (unsigned n : outcomes) assert(n);
   printf("A830 view model: %u absent, %u single, %u walks\n",
          outcomes[DODGE_VIEW_ABSENT], outcomes[DODGE_VIEW_SINGLE], outcomes[DODGE_VIEW_WALK]);
   return 0;
}
