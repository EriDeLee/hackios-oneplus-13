/* Called only after the normal indexed state, resources and barriers.
 * AIR always enables restart on indexed draws. The sentinel is programmed
 * separately from the draw packet, not subtracted from its index count. */
static unsigned
dodge_pm4_prepare(const struct pipe_draw_info *info, const struct pipe_draw_start_count_bias *draw,
                  unsigned offset, bool indexed, uint32_t scratch[8])
{
   if (info->mode != MESA_PRIM_TRIANGLES || info->instance_count != 1 ||
       info->start_instance || indexed != !!info->index_size ||
       (info->primitive_restart && (!indexed ||
        info->restart_index != (info->index_size == 2 ? 0xffffu : 0xffffffffu)))) return 0;
   struct dodge_index_span span = {};
   if (indexed) {
      if (info->has_user_indices || !info->index.resource) return 0;
      struct fd_bo *bo = fd_resource(info->index.resource)->bo;
      if (!bo) return 0;
      span = {bo->iova, bo->size, info->index.resource->width0, offset};
   } else if (offset) {
      return 0;
   }
   return dodge_pm4_triangles(scratch, 8, draw->start, draw->count, info->index_size, span);
}

static unsigned
dodge_pm4_check(const struct fd_ringbuffer *ring, const struct pipe_draw_info *info,
                const struct pipe_draw_start_count_bias *draw, unsigned offset, bool indexed)
{
   uint32_t scratch[8];
   unsigned words = dodge_pm4_prepare(info, draw, offset, indexed, scratch);
   if (!words) return 0;
   if (!ring || !ring->start || !ring->cur || !ring->end || ring->cur < ring->start ||
       ring->cur > ring->end || (size_t)(ring->cur - ring->start) < words) return 3;
   return memcmp(scratch, ring->cur - words, words * sizeof(uint32_t)) ? 2 : 1;
}

/* On failure leave the cursor and command data untouched. The ordinary
 * builder handles growth; the experiment records such a fallback as a
 * failed trial. Never retry a packet that has already been emitted. */
static bool
dodge_pm4_emit(struct fd_ringbuffer *ring, const struct pipe_draw_info *info,
               const struct pipe_draw_start_count_bias *draw, bool indexed)
{
   uint32_t scratch[8];
   unsigned words = dodge_pm4_prepare(info, draw, 0, indexed, scratch);
   if (!words || !ring || !ring->start || !ring->cur || !ring->end ||
       ring->cur < ring->start || ring->cur > ring->end ||
       (size_t)(ring->end - ring->cur) < words) return false;
   if (indexed) fd_ringbuffer_assert_attached(ring, fd_resource(info->index.resource)->bo);
   memcpy(ring->cur, scratch, words * sizeof(uint32_t));
   ring->cur += words;
   return true;
}

static bool
dodge_pair_target(struct fd_batch *batch, unsigned shape, const struct pipe_draw_info *info,
                  const struct pipe_draw_start_count_bias *draw, bool indexed)
{
   const auto &fb = batch->framebuffer;
   if (fb.nr_cbufs != 4 || fb.samples > 1 || fb.zsbuf.texture || draw->index_bias ||
       !info->index_bounds_valid || indexed != !!info->primitive_restart ||
       indexed != !!info->index_size || info->mode != MESA_PRIM_TRIANGLES ||
       info->instance_count != 1 || info->start_instance ||
       !dodge_pair_geometry(shape, fb.width, fb.height, info->index_size,
                            draw->start, draw->count, info->min_index, info->max_index)) return false;
   if (indexed && (info->has_user_indices || !info->index.resource ||
       info->restart_index != (info->index_size == 2 ? 0xffffu : 0xffffffffu) ||
       !fd_batch_references_resource(batch, fd_resource(info->index.resource)))) return false;
   for (unsigned i = 0; i < 4; ++i) {
      struct pipe_resource *p = fb.cbufs[i].texture;
      if (!p || p->width0 != fb.width || p->height0 != fb.height || p->nr_samples > 1 ||
          !fd_resource(p)->bo || fd_resource(p)->bo->dodge_surface ||
          fb.cbufs[i].format != (i == 1 ? PIPE_FORMAT_R16G16B16A16_FLOAT : PIPE_FORMAT_B8G8R8A8_UNORM))
         return false;
   }
   return true;
}

template <draw_type DRAW>
static void
dodge_pair_draw(struct dodge_pm4_trial *trial, struct fd_batch *batch, fd_cs &cs,
                struct CP_DRAW_INDX_OFFSET_0 *draw0, const struct pipe_draw_info *info,
                const struct pipe_draw_start_count_bias *draw, unsigned offset, bool allowed)
{
   const bool indexed = DRAW == DRAW_DIRECT_OP_INDEXED;
   bool eligible = !trial->result && allowed && !offset && batch && batch->draw == (struct fd_ringbuffer *)cs &&
                   dodge_pair_target(batch, trial->shape, info, draw, indexed);
   /* Even a second draw matching the same shape invalidates the receipt. */
   trial->result = 0xffffffffu;
   if (eligible && trial->mode == DODGE_PAIR_NATIVE && trial->checked == trial->shape + 1 &&
       dodge_pm4_emit(cs, info, draw, indexed)) {
      trial->result = DODGE_PAIR_NATIVE;
      return;
   }
   draw_emit<DRAW>(cs, draw0, info, draw, offset);
   if (!eligible) return;
   if (trial->mode == DODGE_PAIR_MESA)
      trial->result = DODGE_PAIR_MESA;
   else if (trial->mode == DODGE_PAIR_CHECK && dodge_pm4_check(cs, info, draw, offset, indexed) == 1)
      trial->result = DODGE_PAIR_CHECK;
}
