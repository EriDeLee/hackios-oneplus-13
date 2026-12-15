"""Avoid constructing disjoint tile replays after the original A830 binning pass."""
from pathlib import Path


def patch(fd: Path, change):
    cover = (Path(__file__).resolve().parents[1] / "userland/dodge_tile_cover.h").read_text("utf-8")
    change(fd / "freedreno_batch.h", "struct fd_batch {\n   struct pipe_reference reference;", cover + """
struct fd_batch {
   struct pipe_reference reference;
   struct dodge_tile_cover dodge_cover;
   unsigned dodge_skip_tiles;""")
    change(fd / "a6xx/fd6_context.h", "   bool dodge_view_profile;", """   bool dodge_view_profile;
   bool dodge_track_tiles, dodge_report_tiles;
   unsigned dodge_passes, dodge_candidates, dodge_total_tiles, dodge_omitted;""")
    change(fd / "a6xx/fd6_texture.cc", "   util_idalloc_init(&fd6_ctx->tex_ids, 256);",
           """   util_idalloc_init(&fd6_ctx->tex_ids, 256);
#ifdef __APPLE__
   const char *dodge_client = getprogname();
   fd6_ctx->dodge_track_tiles = CHIP == A8XX && dodge_client && !strcmp(dodge_client, "backboardd");
   const char *dodge_profile = getenv("ANNIBALE_PASS_TIMES");
   fd6_ctx->dodge_report_tiles = fd6_ctx->dodge_track_tiles && dodge_profile && !strcmp(dodge_profile, "1");
#endif""")

    # Look at the live scissor on *every* draw, including reused state.
    # A bailout before this point leaves a mismatch with batch->num_draws.
    change(fd / "a6xx/fd6_draw.cc", "   ctx->batch->prev_draw_read_fb = emit.fs->fb_read;", """   ctx->batch->prev_draw_read_fb = emit.fs->fb_read;
   if (CHIP == A8XX && fd6_ctx->dodge_track_tiles && !ctx->batch->dodge_cover.veto) {
      auto *c = &ctx->batch->dodge_cover;
      const auto *fb = &ctx->batch->framebuffer;
      const auto *sc = fd_context_get_scissor(ctx);
      if (fb->width != 1440 || fb->height != 3168 || fb->zsbuf.texture ||
          PIPELINE != NO_TESS_GS || is_indirect(DRAW) || num_draws != 1 ||
          emit.prog->num_viewports != 1 || emit.prog->stream_output ||
          ctx->streamout.num_targets || sc != ctx->scissor || ctx->rasterizer->rasterizer_discard ||
          emit.fs->has_ssbo || emit.fs->num_uavs || emit.fs->bindless_ibo || emit.fs->no_earlyz ||
          emit.vs->has_ssbo || emit.vs->num_uavs || emit.vs->bindless_ibo ||
          emit.fs->fb_read || emit.fs->fs.uses_fbfetch_output ||
          ctx->occlusion_queries_active || !list_is_empty(&ctx->hw_active_queries) ||
          !list_is_empty(&ctx->acc_active_queries)) {
         c->veto = true;
      } else {
         dodge_cover_add(c, fb->width, fb->height, sc->minx, sc->miny, sc->maxx, sc->maxy);
      }
   }""")
    # Keep the original tile indices, global setup, binning and epilogue.
    # Every clear, resolve, query, depth or layered pass keeps the native loop.
    change(fd / "a6xx/fd6_gmem.cc", "      emit_binning_pass<CHIP>(cs, batch);", r"""      emit_binning_pass<CHIP>(cs, batch);
      if (CHIP == A8XX && fd6_context(batch->ctx)->dodge_track_tiles) {
         auto *dev = fd6_context(batch->ctx);
         unsigned count = gmem->nbins_x * gmem->nbins_y;
         bool eligible = count >= 2 && count <= 16 && batch->num_draws &&
            batch->dodge_cover.draws == batch->num_draws && !batch->dodge_cover.veto &&
            !batch->cleared && !batch->invalidated && !batch->nondraw && !batch->tessellation &&
            !batch->tile_epilogue && !batch->epilogue && !batch->prologue &&
            !batch->query_providers_used && !batch->query_buf && !batch->ctx->query_prepare_tile &&
            !(batch->gmem_reason & FD_GMEM_FB_READ) && !pfb->zsbuf.texture &&
            !pfb->resolve && !pfb->viewmask && !pfb->pls_enabled &&
            pfb->nr_cbufs >= 1 && pfb->nr_cbufs <= 2 && pfb->samples == 1 && pfb->layers <= 1 &&
            batch->subpass && batch->subpass->num_draws == batch->num_draws &&
            !batch->subpass->subpass_clears;
         for (unsigned i = 0; eligible && i < pfb->nr_cbufs; i++) {
            const auto *s = &pfb->cbufs[i];
            eligible = s->texture && !s->nr_samples && s->texture->nr_samples <= 1 &&
               !s->level && !s->first_layer && !s->last_layer;
         }
         unsigned skip = 0;
         if (eligible) {
            for (unsigned i = 0; i < count; i++) {
               const auto *t = &gmem->tile[i];
               if (dodge_tile_outside(&batch->dodge_cover, batch->num_draws,
                                      t->xoff, t->yoff, t->bin_w, t->bin_h))
                  skip |= 1u << i;
            }
            if (skip == (1u << count) - 1u) skip = 0;
         }
         batch->dodge_skip_tiles = skip;
         if (dev->dodge_report_tiles && pfb->width == 1440 && pfb->height == 3168) {
            unsigned n = ++dev->dodge_passes;
            dev->dodge_candidates += eligible;
            dev->dodge_total_tiles += count;
            dev->dodge_omitted += __builtin_popcount(skip);
            if (n == 64 || !(n & 2047))
               printf("dodge: A830 tile passes %u partial %u tiles %u omitted %u\n",
                      n, dev->dodge_candidates, dev->dodge_total_tiles, dev->dodge_omitted);
         }
      }""")
    change(fd / "freedreno_gmem.c", "      struct fd_tile *tile = &gmem->tile[i];",
           """      struct fd_tile *tile = &gmem->tile[i];
      if (batch->dodge_skip_tiles && i < 16 && (batch->dodge_skip_tiles & (1u << i)))
         continue;""")
