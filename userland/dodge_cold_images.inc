/* Mesa's cache is separate from the kernel's idle pool. At the point
 * where XNU stops retaining returned buffers, look for older duplicates
 * of private images below the large-target bypass. The caller is making
 * a new large allocation, not blocking on an existing image. */
struct dodge_cold {
   unsigned seen, idle_kib, cold_kib, count, released_kib;
};

static inline void
dodge_cold_images(struct fd_device *dev, time_t now, struct dodge_cold *stats)
{
   struct fd_bo_cache *cache = &dev->bo_cache;
   struct list_head retired;
   list_inithead(&retired);
   simple_mtx_lock(&cache->lock);
   for (int i = cache->num_buckets - 1; i >= 0; i--) {
      struct fd_bo_bucket *bucket = &cache->cache_bucket[i];
      if (bucket->size < (1u << 20)) break;
      if (bucket->size >= (8u << 20)) continue;
      struct fd_bo *spare = NULL;
      foreach_bo (bo, &bucket->list) {
         if (stats->seen == 64 || stats->count == 4 || stats->released_kib == 8192)
            goto done;
         stats->seen++;
         if (bo->dev != dev || bo->size != bucket->size || !bo->handle ||
             bo->bo_reuse != BO_CACHE || bo->refcnt || bo->dodge_charged || bo->dodge_surface ||
             bo->alloc_flags != (FD_BO_NOMAP | FD_BO_HINT_IMAGE) ||
             bo->free_time <= 0 || bo->free_time > now ||
             fd_bo_state(bo) != FD_BO_STATE_IDLE) continue;
         unsigned kib = bo->size >> 10;
         stats->idle_kib += kib;
         if (now - bo->free_time >= 2) stats->cold_kib += kib;
         /* A previous idle image in THIS bucket can go only once
          * another idle one is confirmed. Never remove the iterator. */
         if (spare && now - spare->free_time >= 2 && kib <= 8192 - stats->released_kib) {
            VG_BO_OBTAIN(spare);
            bo_remove_from_bucket(bucket, spare);
            BO_CACHE_INC(bucket, expired);
            list_addtail(&spare->node, &retired);
            fd_alloc_log(spare, FD_ALLOC_CACHE, FD_ALLOC_NONE);
            stats->released_kib += kib;
            stats->count++;
         }
         spare = bo;
      }
   }
done:
   simple_mtx_unlock(&cache->lock);
   /* Same finalization, table removal and kernel retirement as expiry. */
   fd_bo_del_list_nocache(&retired);
}
