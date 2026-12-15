/* A slice of the Darwin BO cache's ordinary age-based expiry. No active
 * allocation, ring, suballocation, external name or shared surface here.
 * The caller pins the screen with rwa_lock for this slice only. */
static unsigned
dodge_icon_expire(struct fd_device *dev, time_t now)
{
   struct fd_bo_cache *cache = &dev->bo_cache;
   struct list_head retired;
   unsigned seen = 0, count = 0, bytes = 0;
   if (now <= 3) return 0;
   list_inithead(&retired);
   simple_mtx_lock(&cache->lock);
   /* Rotate on a full slice: an entire bucket of shared buffers must
    * not block all larger private image buckets for the idle window. */
   unsigned buckets = cache->num_buckets;
   unsigned i = cache->dodge_icon_bucket < buckets ? cache->dodge_icon_bucket : 0;
   for (unsigned step = 0; step < buckets; step++) {
      if (seen == 128) break;
      struct fd_bo_bucket *bucket = &cache->cache_bucket[i];
      if (++i == buckets) i = 0;
      cache->dodge_icon_bucket = i;
      if (bucket->size >= (8u << 20)) continue;
      foreach_bo_safe (bo, &bucket->list) {
         if (seen == 128) goto done;
         seen++;
         /* Match the normal expiry's per-bucket cutoff exactly. */
         if (bo->free_time <= 0 || bo->free_time > now || now - bo->free_time <= 3) break;
         if (bo->dev != dev || bo->size != bucket->size || !bo->handle || bo->name ||
             bo->bo_reuse != BO_CACHE || __atomic_load_n(&bo->refcnt, __ATOMIC_RELAXED) ||
             bo->dodge_charged || bo->dodge_surface ||
             bo->alloc_flags != (FD_BO_NOMAP | FD_BO_HINT_IMAGE) ||
             fd_bo_state(bo) != FD_BO_STATE_IDLE) continue;
         if (bo->size > (8u << 20) - bytes) goto done;
         VG_BO_OBTAIN(bo);
         bo_remove_from_bucket(bucket, bo);
         BO_CACHE_INC(bucket, expired);
         list_addtail(&bo->node, &retired);
         fd_alloc_log(bo, FD_ALLOC_CACHE, FD_ALLOC_NONE);
         count++;
         bytes += bo->size;
         if (count == 16 || bytes == (8u << 20)) goto done;
      }
   }
done:
   simple_mtx_unlock(&cache->lock);
   if (count) {
      fd_bo_del_list_nocache(&retired);
      fd_bo_stats_note(FD_BO_STAT_EXPIRED, count);
   }
   return count;
}
