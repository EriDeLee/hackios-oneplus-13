/* A new owned FP16 colour target can be released without ever being
 * attached to a physical framebuffer. Keep its real layout and lifetime.
 * Defer only the BO, not format validation, tracking or the zero contract. */
#ifdef GALLIUM_FREEDRENO
struct pipe_resource *fd_dodge_plan_fp16(struct pipe_screen *, const struct pipe_resource *, uint32_t *);
bool fd_dodge_back_fp16(struct pipe_screen *, struct pipe_resource *, uint32_t);
#endif

/* Constructors and final releases can run outside rwa_lock. Never enter
 * Gallium, take another lock or log while holding this accounting lock. */
static pthread_mutex_t dodge_fp16_lock = PTHREAD_MUTEX_INITIALIZER;

static bool
dodge_fp16_candidate(const struct rwa_texture *t)
{
   const struct rwa_device *d = t->device;
   const struct pipe_resource *r = &t->res_templ;
   const struct rwa_texture_shape *s = &t->shape;
   return d->dodge_window_server && (d->dodge_late || d->dodge_access) &&
          !d->software && d->pipe->clear && d->pipe->clear_texture &&
          !t->imported && t->has_res_templ && !t->storage_owner && !t->chroma && !t->backing &&
          s->pixel_format == 115 && s->type == RWA_TYPE_2D && s->sample_count == 1 &&
          s->depth == 1 && s->array_length == 1 && s->mip_levels == 1 &&
          (s->usage & RWA_USAGE_RENDER_TARGET) && !(s->usage & RWA_USAGE_SHADER_WRITE) &&
          r->format == PIPE_FORMAT_R16G16B16A16_FLOAT && r->target == PIPE_TEXTURE_2D &&
          !r->last_level && !r->nr_samples && r->depth0 == 1 && r->array_size == 1 &&
          (r->bind & PIPE_BIND_RENDER_TARGET) && r->width0 == s->width && r->height0 == s->height &&
          r->width0 >= 128 && r->height0 >= 128 && r->width0 <= 4096 && r->height0 <= 4096 &&
          (uint64_t)r->width0 * r->height0 * 8 >= (8u << 20) &&
          (uint64_t)r->width0 * r->height0 * 8 <= (40u << 20);
}

static struct pipe_resource *
dodge_fp16_create(struct rwa_texture *t)
{
   struct rwa_device *d = t->device;
   struct pipe_screen *s = d->screen;
   uint64_t start = d->dodge_access ? device_us() : 0;
   struct pipe_resource *r = NULL;
#ifdef GALLIUM_FREEDRENO
   if (d->dodge_late) {
      uint32_t bytes = 0;
      r = fd_dodge_plan_fp16(s, &t->res_templ, &bytes);
      if (r) {
         uint64_t end = start ? device_us() : 0;
         pthread_mutex_lock(&dodge_fp16_lock);
         if (!d->dodge_stopped && bytes <= (128u << 20) - d->dodge_pending) {
            d->dodge_pending += bytes;
            t->dodge_owed = bytes;
            t->dodge_needs_zero = true;
            if (d->dodge_access) {
               d->dodge_fp16.requests++;
               d->dodge_fp16.create_us += end >= start ? end - start : 0;
               d->dodge_fp16.plans++;
               d->dodge_fp16.planned += bytes;
            }
         }
         pthread_mutex_unlock(&dodge_fp16_lock);
         if (!t->dodge_owed) pipe_resource_reference(&r, NULL);
      }
   }
#endif
   if (!r) r = s->resource_create(s, &t->res_templ);
   if (d->dodge_access && !t->dodge_owed) {
      uint64_t end = start ? device_us() : 0;
      pthread_mutex_lock(&dodge_fp16_lock);
      d->dodge_fp16.requests++;
      d->dodge_fp16.create_us += end >= start ? end - start : 0;
      pthread_mutex_unlock(&dodge_fp16_lock);
   }
   return r;
}

/* Drop an unneeded layout, or retire its debt after the BO has actually
 * arrived. A failed attempt keeps the debt for a retry or final release. */
static void
dodge_fp16_close(struct rwa_texture *t, bool used, bool failed, uint64_t elapsed)
{
   uint32_t bytes = t->dodge_owed;
   if (!bytes) return;
   struct rwa_device *d = t->device;
   pthread_mutex_lock(&dodge_fp16_lock);
   if (failed) {
      d->dodge_stopped = true;
   } else {
      d->dodge_pending -= bytes;
      t->dodge_owed = 0;
   }
   if (d->dodge_access) {
      struct dodge_fp16_counts *p = &d->dodge_fp16;
      if (failed) p->failures++;
      else if (used) { p->backed++; p->allocated += bytes; }
      else { p->drops++; p->dropped += bytes; }
      p->back_us += elapsed;
      if (elapsed > p->peak_us) p->peak_us = elapsed;
   }
   pthread_mutex_unlock(&dodge_fp16_lock);
}

/* Every first consumer holds the recursive AIR context lock. The
 * resource pointer stays stable even in a cached logical framebuffer. */
static bool
dodge_fp16_back(struct rwa_texture *t, const char *op, char *why, size_t why_size)
{
   if (!t->dodge_owed) return true;
   struct rwa_device *d = t->device;
   uint64_t start = d->dodge_access ? device_us() : 0;
   bool ok = false;
#ifdef GALLIUM_FREEDRENO
   ok = t->dodge_needs_zero && fd_dodge_back_fp16(d->screen, t->res, t->dodge_owed);
#endif
   uint64_t end = start ? device_us() : 0;
   dodge_fp16_close(t, true, !ok, end >= start ? end - start : 0);
   if (!ok) {
      say(why, why_size, "%s: could not back private FP16 target (%u KiB)", op, t->dodge_owed >> 10);
      return false;
   }
   dodge_note_texture_size(t);
   if (d->dodge_access) dodge_new_generation(t);
   return true;
}

static void
dodge_fp16_report(struct rwa_device *d, unsigned serial)
{
   pthread_mutex_lock(&dodge_fp16_lock);
   struct dodge_fp16_counts c = d->dodge_fp16;
   d->dodge_fp16 = (struct dodge_fp16_counts){0};
   uint32_t pending = d->dodge_pending;
   pthread_mutex_unlock(&dodge_fp16_lock);
   printf("dodge: AIR fp16 v1 %u %u %u %llu %u %llu %u %llu %u %llu %u %llu %llu %u\n",
          serial, (unsigned)d->dodge_late, c.requests, (unsigned long long)c.create_us,
          c.plans, (unsigned long long)(c.planned >> 10), c.backed,
          (unsigned long long)(c.allocated >> 10), c.drops, (unsigned long long)(c.dropped >> 10),
          c.failures, (unsigned long long)c.back_us, (unsigned long long)c.peak_us, pending >> 10);
}
