/* Metal encoder state is dynamic, unlike the blend state in a pipeline.
 * AIR uses top-left render targets and a negative Y viewport scale, so
 * clockwise on the screen corresponds to Gallium front_ccw == false. */
static void *
dodge_face_state(struct rwa_render *render, const struct rwa_draw *draw)
{
   unsigned mode = (draw->discard >> 17) & 3u;
   unsigned ccw = (draw->discard >> 19) & 1u;
   unsigned scissor = draw->scissor != NULL;
   if (mode == 3) return NULL;
   if ((!mode && !ccw) || (draw->primitive != 3 && draw->primitive != 4))
      return scissor ? render->rast_scissor : render->rast;

   /* The default pair already lives on the pipeline. Make each of
    * the other ten states at most once, under the draw lock. */
   unsigned index = ((ccw * 3 + mode) - 1) * 2 + scissor;
   void **slot = &render->dodge_faces[index];
   if (!*slot) {
      struct pipe_context *pipe = render->device->pipe;
      struct pipe_rasterizer_state state = render->dodge_raster;
      state.cull_face = mode == 1 ? PIPE_FACE_FRONT : mode == 2 ? PIPE_FACE_BACK : PIPE_FACE_NONE;
      state.front_ccw = ccw;
      state.scissor = scissor;
      *slot = pipe->create_rasterizer_state(pipe, &state);
      if (*slot) {
         static unsigned reported;
         unsigned flag = 1u << index;
         if (!(__atomic_fetch_or(&reported, flag, __ATOMIC_RELAXED) & flag))
            printf("dodge: AIR face state cull %u ccw %u scissor %u\n", mode, ccw, scissor);
      }
   }
   return *slot;
}

static void
dodge_release_faces(struct rwa_render *render, struct pipe_context *pipe)
{
   /* The context can still point at a scissored or dynamic state. */
   if (render->rast || render->rast_scissor)
      pipe->bind_rasterizer_state(pipe, NULL);
   for (unsigned i = 0; i < ARRAY_SIZE(render->dodge_faces); i++)
      if (render->dodge_faces[i])
         pipe->delete_rasterizer_state(pipe, render->dodge_faces[i]);
   if (render->rast_scissor)
      pipe->delete_rasterizer_state(pipe, render->rast_scissor);
   if (render->rast)
      pipe->delete_rasterizer_state(pipe, render->rast);
}
