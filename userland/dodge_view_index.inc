/* A830, under fd_screen_lock. The context and texture cache have the
 * same lifetime. Count occurrences, not distinct states: binding one
 * view in two slots deliberately takes the ordinary invalidation walk.
 * A rehash may move every entry. Never retain a hash_entry pointer. */
enum dodge_view_result {
   DODGE_VIEW_WALK,
   DODGE_VIEW_ABSENT,
   DODGE_VIEW_SINGLE,
};

static inline void
dodge_track_views(struct fd6_context *ctx, const struct fd6_texture_state *state,
                  const struct hash_entry *inserted)
{
   if (ctx->base.screen->gen != 8) return;
   unsigned slot = inserted ? (unsigned)(inserted - ctx->tex_cache->table) : 0;
   for (unsigned i = 0; i < ARRAY_SIZE(state->key.view_seqno); i++) {
      unsigned id = state->key.view_seqno[i];
      if (!id || id >= ARRAY_SIZE(ctx->dodge_views)) continue;
      auto &v = ctx->dodge_views[id];
      if (v.count == UINT16_MAX) continue; /* permanently conservative */
      if (inserted) {
         v.count++;
         v.slot = slot < UINT16_MAX ? (uint16_t)slot : UINT16_MAX;
      } else {
         v.count = v.count ? v.count - 1 : UINT16_MAX;
      }
   }
}

static inline enum dodge_view_result
dodge_find_view(struct fd6_context *ctx, unsigned id, struct hash_entry **only)
{
   if (ctx->base.screen->gen != 8 || !id || id >= ARRAY_SIZE(ctx->dodge_views))
      return DODGE_VIEW_WALK;
   const auto &v = ctx->dodge_views[id];
   if (!v.count) return DODGE_VIEW_ABSENT;
   if (v.count != 1 || v.slot == UINT16_MAX || v.slot >= ctx->tex_cache->size)
      return DODGE_VIEW_WALK;
   struct hash_entry *entry = &ctx->tex_cache->table[v.slot];
   if (!entry->present || !entry->data) return DODGE_VIEW_WALK;
   const auto *state = (const struct fd6_texture_state *)entry->data;
   for (unsigned i = 0; i < ARRAY_SIZE(state->key.view_seqno); i++) {
      if (state->key.view_seqno[i] == id) {
         *only = entry;
         return DODGE_VIEW_SINGLE;
      }
   }
   return DODGE_VIEW_WALK;
}
