"""Track references in the pinned A830 texture-state cache without adding owners."""
from pathlib import Path
import re


def patch(fd: Path, change):
    texture = fd / "a6xx/fd6_texture.cc"
    context = fd / "a6xx/fd6_context.h"
    helper = Path(__file__).resolve().parents[1] / "userland/dodge_view_index.inc"
    src = texture.read_text(encoding="utf-8")
    mutations = re.findall(r"_mesa_hash_table_(insert\w*|remove\w*|clear)\(\s*fd6_ctx->tex_cache\b", src)
    if (sorted(mutations) != ["insert_pre_hashed", "remove"] or
            src.count("fd6_texture_state_destroy(tex);") != 1 or "assert(zero_id == 0);" not in src or
            "uint32_t view_seqno[16];" not in (fd / "a6xx/fd6_texture.h").read_text(encoding="utf-8")):
        raise RuntimeError("unexpected fd6 texture cache mutation sites or ID layout")
    change(context, "   bool tex_cache_needs_invalidate;", """   bool tex_cache_needs_invalidate;
   bool dodge_view_profile;
   unsigned dodge_view_calls, dodge_view_hits[3];
   struct { uint16_t count, slot; } dodge_views[2048];""")
    anchor = "static void fd6_texture_state_destroy(struct fd6_texture_state *state);"
    change(texture, anchor, "#include <stdio.h>\n#include <stdlib.h>\n\n" + helper.read_text(encoding="utf-8")
           + "\n" + anchor)
    # Every removal, including rebind, sampler deletion, stale hits and
    # teardown, passes this point before freeing the state object.
    change(texture, "   _mesa_hash_table_remove(fd6_ctx->tex_cache, entry);",
           """   dodge_track_views(fd6_ctx, tex, NULL);
   _mesa_hash_table_remove(fd6_ctx->tex_cache, entry);""")
    change(texture, """   _mesa_hash_table_insert_pre_hashed(fd6_ctx->tex_cache, hash, &state->key,
                                      state);""", """   {
      struct hash_entry *added =
         _mesa_hash_table_insert_pre_hashed(fd6_ctx->tex_cache, hash, &state->key, state);
      if (added) dodge_track_views(fd6_ctx, state, added);
   }""")
    change(texture, "   util_idalloc_init(&fd6_ctx->tex_ids, 256);", """   util_idalloc_init(&fd6_ctx->tex_ids, 256);
   const char *profile = getenv("DODGE_VIEW_STATS");
   fd6_ctx->dodge_view_profile = CHIP == A8XX && profile && !strcmp(profile, "1");""")
    start = src.index("fd6_sampler_view_invalidate(struct fd_context *ctx,")
    loop = src.index("   hash_table_foreach (fd6_ctx->tex_cache, entry) {", start)
    unlock = src.index("   fd_screen_unlock(ctx->screen);", loop)
    original = src[loop:unlock]
    if "view->seqno == state->key.view_seqno[i]" not in original or original.count("remove_tex_entry") != 1:
        raise RuntimeError("unexpected fd6 sampler view invalidation")
    walk = "\n".join("   " + line if line else "" for line in original.rstrip().splitlines())
    change(texture, original + "   fd_screen_unlock(ctx->screen);", """   struct hash_entry *only = NULL;
   enum dodge_view_result result = dodge_find_view(fd6_ctx, view->seqno, &only);
   if (result == DODGE_VIEW_SINGLE) {
      remove_tex_entry(fd6_ctx, only);
   } else if (result == DODGE_VIEW_WALK) {
""" + walk + r"""
   }

   unsigned calls = 0, empty = 0, single = 0, walks = 0;
   if (fd6_ctx->dodge_view_profile) {
      fd6_ctx->dodge_view_hits[result]++;
      unsigned n = ++fd6_ctx->dodge_view_calls;
      if (n == 64 || n == 256 || (n <= 262144 && !(n & 1023))) {
         calls = n;
         empty = fd6_ctx->dodge_view_hits[DODGE_VIEW_ABSENT];
         single = fd6_ctx->dodge_view_hits[DODGE_VIEW_SINGLE];
         walks = fd6_ctx->dodge_view_hits[DODGE_VIEW_WALK];
      }
   }
   fd_screen_unlock(ctx->screen);
   if (calls)
      printf("dodge: sampler view invalidations %u empty %u single %u walks %u\n",
             calls, empty, single, walks);""")
