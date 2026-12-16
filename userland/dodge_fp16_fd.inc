/* A layout owned by AIR, never a general-purpose Gallium resource_create
 * result. Only reference operations and metadata queries are permitted
 * before fd_dodge_back_fp16. Reuse exactly the normal modifier and BO path. */
struct pipe_resource *fd_dodge_plan_fp16(struct pipe_screen *, const struct pipe_resource *, uint32_t *);
bool fd_dodge_back_fp16(struct pipe_screen *, struct pipe_resource *, uint32_t);

struct pipe_resource *
fd_dodge_plan_fp16(struct pipe_screen *s, const struct pipe_resource *t, uint32_t *bytes)
{
   /* The transfer helper forwards single-sample colour templates unchanged. */
   if (s->resource_create != u_transfer_helper_resource_create ||
       s->resource_get_param != fd_resource_get_param ||
       t->target != PIPE_TEXTURE_2D || t->format != PIPE_FORMAT_R16G16B16A16_FLOAT ||
       t->usage != PIPE_USAGE_DEFAULT || t->flags || t->nr_samples || t->nr_storage_samples ||
       t->last_level || t->depth0 != 1 || t->array_size != 1 ||
       !(t->bind & PIPE_BIND_RENDER_TARGET) ||
       (t->bind & ~(PIPE_BIND_RENDER_TARGET | PIPE_BIND_SAMPLER_VIEW)))
      return NULL;
   struct fd_screen *screen = fd_screen(s);
   if (screen->ro || screen->gen != 8 || !screen->dev_id ||
       screen->dev_id->chip_id != 0x44050001ull) return NULL;

   const uint64_t mod = DRM_FORMAT_MOD_INVALID;
   uint32_t size = 0;
   struct pipe_resource *r = fd_resource_allocate_and_resolve(s, t, &mod, 1, &size);
   if (!r) return NULL;
   struct fd_resource *rs = fd_resource(r);
   if (rs->bo || rs->lrz || rs->scanout || rs->b.is_shared || !rs->layout.tile_mode ||
       size != rs->layout.size || size < (uint64_t)t->width0 * t->height0 * 8 ||
       size < (8u << 20) || size > (48u << 20) || (size & 1023u)) {
      fd_resource_destroy(s, r);
      return NULL;
   }
   *bytes = size;
   return r;
}

bool
fd_dodge_back_fp16(struct pipe_screen *s, struct pipe_resource *r, uint32_t bytes)
{
   if (!r || r->screen != s || s->resource_get_param != fd_resource_get_param ||
       s->resource_create != u_transfer_helper_resource_create) return false;
   struct fd_resource *rs = fd_resource(r);
   if (rs->bo || !bytes || rs->layout.size != bytes || rs->b.is_shared ||
       rs->track->batch_mask || rs->track->bc_batch_mask || rs->track->write_batch)
      return false;
   realloc_bo(rs, bytes);
   return rs->bo != NULL;
}
