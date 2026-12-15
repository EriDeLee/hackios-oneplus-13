/* Exercise the production cache walk with intrusive lists. The simulated
 * backend rejects a close with the cache lock held and checks survivors. */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>

enum { FD_BO_NOMAP = 4, FD_BO_HINT_IMAGE = 512, FD_BO_STATE_IDLE = 1, BO_CACHE = 1 };
struct list_head { struct list_head *next, *prev; };
struct fd_bo_bucket { struct list_head list; unsigned size; };
struct fd_bo_cache {
   int lock, num_buckets;
   unsigned dodge_icon_bucket;
   struct fd_bo_bucket cache_bucket[8];
};
struct fd_device { struct fd_bo_cache bo_cache; };
struct fd_bo {
   struct list_head node;
   struct fd_device *dev;
   unsigned size, handle, name, bo_reuse, refcnt, alloc_flags, dodge_surface, state;
   bool dodge_charged, removed;
   time_t free_time;
};

static struct fd_device display, other;
static struct fd_bo images[2048];
static unsigned errors, freed, kb, expired;
static void list_inithead(struct list_head *l) { l->prev = l->next = l; }
static void list_addtail(struct list_head *n, struct list_head *l)
{
   n->prev = l->prev;
   n->next = l;
   l->prev->next = n;
   l->prev = n;
}
#define foreach_bo(bo, l) \
   for (struct fd_bo *bo = (struct fd_bo *)(l)->next; &bo->node != (l); bo = (struct fd_bo *)bo->node.next)
#define foreach_bo_safe(bo, l) \
   for (struct fd_bo *bo = (struct fd_bo *)(l)->next, *next; \
        &bo->node != (l) && (next = (struct fd_bo *)bo->node.next, true); bo = next)
#define VG_BO_OBTAIN(b) ((void)0)
#define BO_CACHE_INC(b, c) ((void)0)
#define fd_alloc_log(b, f, t) ((void)0)
#define fd_bo_stats_note(kind, n) (expired += (n))
static void simple_mtx_lock(int *v) { if ((*v)++) errors++; }
static void simple_mtx_unlock(int *v) { if (--(*v)) errors++; }
static unsigned fd_bo_state(struct fd_bo *b)
{
   if (display.bo_cache.lock != 1) errors++;
   return b->state;
}
static void bo_remove_from_bucket(struct fd_bo_bucket *bucket, struct fd_bo *b)
{
   if (bucket->size != b->size || display.bo_cache.lock != 1) errors++;
   b->node.next->prev = b->node.prev;
   b->node.prev->next = b->node.next;
}
static void fd_bo_del_list_nocache(struct list_head *list)
{
   if (display.bo_cache.lock) errors++;
   foreach_bo (b, list) {
      if (b->removed) errors++;
      b->removed = true;
      kb += b->size >> 10;
      freed++;
   }
}

#include "../userland/dodge_cold_images.inc"
#include "../userland/dodge_icon_expiry.inc"

static int
icons(unsigned n, unsigned size)
{
   struct fd_bo_cache *cache = &display.bo_cache;
   cache->num_buckets = 1;
   struct fd_bo_bucket *bucket = cache->cache_bucket;
   bucket->size = size;
   list_inithead(&bucket->list);
   freed = expired = kb = 0;
   for (unsigned i = 0; i < n; i++) {
      images[i] = (struct fd_bo){.dev = &display, .handle = i + 1, .size = size,
         .state = 1, .free_time = 100, .bo_reuse = BO_CACHE, .alloc_flags = FD_BO_NOMAP | FD_BO_HINT_IMAGE};
      list_addtail(&images[i].node, &bucket->list);
   }
   if (dodge_icon_expire(&display, 0) || dodge_icon_expire(&display, 99) ||
       dodge_icon_expire(&display, 103)) return 6;
   images[0].name = 4;
   images[1].dodge_surface = 1;
   images[2].dodge_charged = true;
   images[3].state = 2;
   images[4].state = 0;
   images[5].refcnt++;
   images[6].dev = &other;
   images[7].alloc_flags = 0x110;
   images[8].bo_reuse = 2;
   images[9].handle = 0;
   images[n - 1].free_time = 101;
   unsigned count;
   do {
      unsigned prior = kb;
      count = dodge_icon_expire(&display, 104);
      if (errors || cache->lock || expired != freed || count > 16 ||
          kb - prior != count * (size >> 10) || kb - prior > 8192) return 7;
   } while (count && freed < n);
   for (unsigned i = 0; i < n; i++)
      if (images[i].removed != (i >= 10 && i + 1 < n)) return 8;
   if (dodge_icon_expire(&display, 105) != 1 || freed != n - 10) return 9;
   images[3].state = FD_BO_STATE_IDLE;
   if (dodge_icon_expire(&display, 106) != 1 || !images[3].removed) return 10;
   list_inithead(&bucket->list);
   for (unsigned i = 0; i < 160; i++) {
      images[i].name = 1;
      list_addtail(&images[i].node, &bucket->list);
   }
   cache->num_buckets = 2;
   list_inithead(&bucket[1].list);
   bucket[1].size = 2 * size;
   images[160].size = 2 * size;
   images[160].removed = false;
   list_addtail(&images[160].node, &bucket[1].list);
   if (dodge_icon_expire(&display, 107) || dodge_icon_expire(&display, 107) != 1 ||
       !images[160].removed || errors) return 11;
   return 0;
}

static unsigned
next(void)
{
   static uint32_t x = 0xa830;
   x = x * 1664525 + 1013904223;
   return x >> 8;
}

static int
run(unsigned mode)
{
   const unsigned sizes[] = {512, 1024, 1280, 2048, 4096, 6144, 7168, 8192};
   struct fd_bo_cache *cache = &display.bo_cache;
   cache->num_buckets = 8;
   for (int i = 0; i < 8; i++) {
      list_inithead(&cache->cache_bucket[i].list);
      cache->cache_bucket[i].size = sizes[i] << 10;
   }
   int last[8] = {-1,-1,-1,-1,-1,-1,-1,-1};
   bool allowed[96] = {false};
   unsigned n = mode <= 2 ? 96 : next() % 97;
   for (unsigned i = 0; i < n; i++) {
      unsigned k = mode == 0 ? 1 : mode <= 2 ? 6 : next() % 8;
      unsigned reason = mode <= 1 ? 0 : mode == 2 ? 1 : next() % 19;
      struct fd_bo *b = &images[i];
      *b = (struct fd_bo){.dev = &display, .handle = i + 1, .size = sizes[k] << 10,
                          .bo_reuse = 1, .alloc_flags = 0x204, .state = 1, .free_time = 98};
      switch (reason) {
      case 1: b->free_time = 99; break;
      case 2: b->state = 2; break;
      case 3: b->state = 0; break;
      case 4: b->dodge_charged = true; break;
      case 5: b->refcnt++; break;
      case 6: b->handle = 0; break;
      case 7: b->alloc_flags |= 0x1000; break;
      case 8: b->alloc_flags = 0x110; break;
      case 9: b->dev = &other; break;
      case 10: b->dodge_surface = 3; break;
      case 11: b->bo_reuse = 2; break;
      case 12: b->free_time = 101; break;
      case 13: b->size += 4096; break;
      case 14: b->free_time = 0; break;
      }
      if (k != 0 && k != 7 && (reason <= 1 || reason > 14)) {
         if (last[k] >= 0 && images[last[k]].free_time == 98) allowed[last[k]] = true;
         last[k] = (int)i;
      }
      list_addtail(&b->node, &cache->cache_bucket[k].list);
   }
   struct dodge_cold stats = {0};
   kb = freed = 0;
   dodge_cold_images(&display, 100, &stats);
   if (errors || cache->lock || stats.seen > 64 || stats.count != freed || stats.released_kib != kb ||
       freed > 4 || kb > 8192 || kb > stats.cold_kib || stats.cold_kib > stats.idle_kib) return 1;
   if ((!mode && freed != 4) || (mode == 1 && (freed != 1 || kb != 7168)) ||
       (mode == 2 && (freed || stats.seen != 64))) return 2;
   for (unsigned i = 0; i < n; i++)
      if (images[i].removed && !allowed[i]) return 3;
   unsigned remaining = 0;
   for (unsigned i = 0; i < 8; i++) {
      foreach_bo (b, &cache->cache_bucket[i].list) {
         if (b->removed || b->node.next->prev != &b->node || ++remaining > n) return 4;
      }
   }
   return remaining + freed == n ? 0 : 5;
}

int main(void)
{
   /* Expiry totals in the four diagnostic reports following a slow
    * icon draw. Their size distribution and retirement times are unknown. */
   const unsigned cases[] = {1990, 1649, 1561, 1672};
   for (unsigned i = 0; i < 4; i++) {
      int rc = icons(cases[i], 16384u << (2 * i));
      if (rc) return rc;
   }
   for (unsigned i = 0; i < 32768; i++) {
      int status = run(i);
      if (status) return status;
   }
   puts("A830 cold cache: 32768 histories, icon slices, limits and ownership passed");
   return 0;
}
