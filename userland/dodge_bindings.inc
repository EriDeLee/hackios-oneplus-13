/* Consume validation results in the SAME draw under rwa_lock. Nothing
 * survives a return, so a new offset or a different table cannot inherit
 * a previous binding. Keep indirect members on AIR's full lookup path. */
struct dodge_stage {
   bool planes, direct;
   unsigned count;
   unsigned slot[4];
   struct pipe_constant_buffer cb[4];
};

static inline void
dodge_stage_buffer(struct dodge_stage *s, const struct air_resource *r,
                   const struct rwa_buffer *b, size_t offset)
{
   if (r->index >= PIPE_MAX_CONSTANT_BUFFERS || r->slot >= PIPE_MAX_CONSTANT_BUFFERS ||
       r->const_win || !b->res || offset >= b->size || (offset & 15) ||
       offset > UINT32_MAX || b->size - offset > UINT32_MAX || s->count >= ARRAY_SIZE(s->cb)) {
      s->direct = false;
      return;
   }
   unsigned i = s->count++;
   s->slot[i] = r->slot;
   s->cb[i] = (struct pipe_constant_buffer){
      .buffer = b->res, .buffer_offset = (unsigned)offset,
      .buffer_size = (unsigned)(b->size - offset),
   };
}

static inline void
dodge_bind_constants(struct rwa_device *device, const struct dodge_stage *s)
{
   struct pipe_context *pipe = device->pipe;
   for (unsigned i = 0; i < s->count; i++)
      pipe->set_constant_buffer(pipe, MESA_SHADER_VERTEX, s->slot[i], &s->cb[i]);
   /* A texture-free vertex shader may follow one that sampled. The old
    * context still owns those slots; let the normal state cache unbind. */
   static struct pipe_sampler_view *views[RWA_MAX_TEXTURES];
   static void *samplers[RWA_MAX_TEXTURES];
   state_views(device, MESA_SHADER_VERTEX, 0, views);
   state_samplers(device, MESA_SHADER_VERTEX, 0, samplers);
}
