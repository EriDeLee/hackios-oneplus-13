/* Compile resource positions, never the caller's values. These four
 * bytes live with the pipeline; the AIR metadata is immutable by now. */
struct dodge_fragment_layout {
   bool valid, sampler;
   uint8_t views, constants_before_texture;
};

static inline struct dodge_fragment_layout
dodge_fragment_layout(const struct air_shader_info *info)
{
   struct dodge_fragment_layout layout = {0};
   if (info->const_win_size || info->num_resources > 6) return layout;
   unsigned constants = 0;
   for (unsigned i = 0; i < info->num_resources; ++i) {
      const struct air_resource *r = &info->resources[i];
      if (r->unused) continue;
      if (r->argbuf_set != ~0u) return layout;
      if (r->kind == AIR_RESOURCE_CONSTANT_BUFFER) {
         if (r->const_win || ++constants > 4) return layout;
      } else if (r->kind == AIR_RESOURCE_TEXTURE && r->index < 4 && !layout.views) {
         layout.views = r->index + 1;
         layout.constants_before_texture = constants;
      } else if (r->kind == AIR_RESOURCE_SAMPLER && !r->inline_sampler && !r->index && !layout.sampler) {
         layout.sampler = true;
      } else {
         return layout;
      }
   }
   layout.valid = !layout.sampler || layout.views;
   return layout;
}

/* Fast subset of bind_stage for the window server. The compositor's
 * common texture is slot 3 with a sampler at 0. Keep the other three
 * views empty and bind the normal default sampler in every hole.
 * 0 = not applicable (before any bind), -1 = error, 1 = bound. */
static int
dodge_bind_fragment(struct rwa_device *device, const struct dodge_stage *s,
                    struct dodge_fragment_layout layout, const struct rwa_bindings *bindings,
                    bool compare, char *why, size_t why_size)
{
   unsigned n = layout.views;
   struct rwa_texture *t = n && n <= bindings->texture_count ? bindings->textures[n - 1] : NULL;
   struct rwa_sampler *sm = layout.sampler && bindings->sampler_count ? bindings->samplers[0] : NULL;
   if ((n && (!t || t->chroma)) || (layout.sampler && (!sm || sm->cubic))) return 0;
   struct pipe_context *pipe = device->pipe;
   struct pipe_sampler_view *views[4] = {0};
   void *samplers[4] = {0};
   /* Preserve the original resource order, including the point where a
    * failed view creation or buffer-texture synchronisation stops binding. */
   for (unsigned i = 0; i <= s->count; ++i) {
      if (t && i == layout.constants_before_texture) {
         if (!texture_ensure_sampler_view(device, pipe, t, n - 1, why, why_size)) return -1;
         if (device->dodge_access) dodge_texture_use(device->dodge_access, t, DODGE_READ);
         views[n - 1] = t->view;
      }
      if (i < s->count)
         pipe->set_constant_buffer(pipe, MESA_SHADER_FRAGMENT, s->slot[i], &s->cb[i]);
   }
   if (sm) samplers[0] = compare ? sm->cso_compare : sm->cso;
   if (n > !!samplers[0]) {
      void *fallback = default_sampler(device);
      if (!fallback) {
         say(why, why_size, "%s would not make a sampler at all", rwa_device_name(device));
         return -1;
      }
      for (unsigned i = !!samplers[0]; i < n; ++i) samplers[i] = fallback;
   }
   state_views(device, MESA_SHADER_FRAGMENT, n, views);
   state_samplers(device, MESA_SHADER_FRAGMENT, n, samplers);
   return 1;
}
