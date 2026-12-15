"""Observe poster outputs and compositor sample bindings at the actual MSM fence."""
from pathlib import Path


def patch(fd: Path, change):
    drm = fd.parents[2] / "freedreno/drm"
    roles = Path(__file__).resolve().parents[1] / "userland/dodge_surface_roles.h"
    patch_pass_clock(fd.parents[2] / "util/perf", roles.with_name("dodge_pass_clock.h"), change)
    # Mesa 26 u_trace_appendv can alias a timestamp view. Use that path only
    # when the producer itself observed an unchanged command pointer. A zero
    # returned by read_ts (including failed CPU prep) is still missing data.
    same = "   if (ring->cur == batch->last_timestamp_cmd) {"
    change(fd / "freedreno_context.c", same, same + """
      if (ut->dodge_tag && ut->last_timestamp.buffer_index != UINT32_MAX)
         return false;""")
    public = drm / "freedreno_drmif.h"
    change(public, "   bool dodge_charged;", "   uint32_t dodge_surface;\n   bool dodge_charged;")
    change(public, "void fd_device_del(struct fd_device *dev);",
           roles.read_text("utf-8") + """
struct fd_submit;
void fd_dodge_role(struct fd_submit *, const struct fd_bo *, unsigned);
void fd_dodge_pass(struct fd_submit *, unsigned, unsigned, const struct fd_bo *);
void fd_device_del(struct fd_device *dev);""")
    bo = drm / "freedreno_bo.c"
    change(bo, "   bo->dodge_charged = false;",
           "   bo->dodge_surface = 0;\n   bo->dodge_charged = false;")
    # Called under table_lock, on the creation path only. No handle lookup
    # on subsequent draws or mutations of a live / cached BO's identity.
    change(bo, """   size = (int)surface.size;
#else""", """   size = (int)surface.size;
   bool dodge_imported = fd > 0 && surface.handle == handle && surface.surface == (uint32_t)fd;
#else""")
    change(bo, """   bo = import_bo_from_handle(dev, size, handle);

   VG_BO_ALLOC(bo);

out_unlock:
#ifdef __APPLE__
   if (bo == &zombie""", """   bo = import_bo_from_handle(dev, size, handle);
#ifdef __APPLE__
   if (bo && dodge_imported) bo->dodge_surface = (uint32_t)fd;
#endif
   VG_BO_ALLOC(bo);

out_unlock:
#ifdef __APPLE__
   if (bo == &zombie""")
    change(drm / "freedreno_priv.h", "struct fd_submit {\n   int32_t refcnt;",
           """struct dodge_pass_link {
   uint32_t tag, draws, sid, handle;
};
struct fd_submit {
   int32_t refcnt;
   struct dodge_surface_roles dodge_roles;
   struct dodge_pass_link dodge_pass;""")
    ring = drm / "freedreno_ringbuffer.c"
    change(ring, "   submit->refcnt = 1;",
           """   submit->dodge_roles = (struct dodge_surface_roles){0};
   submit->dodge_pass = (struct dodge_pass_link){0};
   submit->refcnt = 1;""")
    change(ring, "struct fd_submit *\nfd_submit_ref(", """void
fd_dodge_role(struct fd_submit *submit, const struct fd_bo *bo, unsigned role)
{
   if (submit && bo && bo->dodge_surface)
      dodge_role_add(&submit->dodge_roles, bo->dodge_surface, bo->handle, role);
}

void
fd_dodge_pass(struct fd_submit *submit, unsigned tag, unsigned draws, const struct fd_bo *output)
{
   if (!submit || !tag || !draws) return;
   submit->dodge_pass = (struct dodge_pass_link){
      tag, draws, output ? output->dodge_surface : 0, output ? output->handle : 0,
   };
}

struct fd_submit *
fd_submit_ref(""")
    trial = roles.with_name("dodge_pm4_trial.h")
    change(fd / "freedreno_context.h", "struct fd_vertex_stateobj;",
           trial.read_text("utf-8") + "\nstruct fd_vertex_stateobj;")
    change(fd / "freedreno_context.h", "   uint32_t submit_count;",
           "   uint32_t submit_count;\n   unsigned dodge_surface_profile;\n   struct dodge_pm4_trial dodge_pair;")
    anchor = "unsigned fd_dodge_icon_screen(struct pipe_screen *screen);"
    change(fd / "freedreno_resource.c", anchor, """unsigned fd_dodge_pair_control(struct pipe_context *, unsigned, unsigned);
unsigned
fd_dodge_pair_control(struct pipe_context *pipe, unsigned mode, unsigned shape)
{
   if (!pipe || !pipe->screen || pipe->screen->resource_get_param != fd_resource_get_param) return 0;
   struct fd_context *ctx = fd_context(pipe);
   if (ctx->screen != fd_screen(pipe->screen) || ctx->screen->gen != 8 || !ctx->screen->dev_id ||
       ctx->screen->dev_id->chip_id != 0x44050001ull) return 0;
   return dodge_pair_command(&ctx->dodge_pair, mode, shape);
}

""" + anchor)
    change(fd / "a6xx/fd6_texture.cc", '   const char *profile = getenv("DODGE_VIEW_STATS");',
           """   const char *passes = getenv("ANNIBALE_PASS_TIMES");
   const char *client = CHIP == A8XX && passes && !strcmp(passes, "1") ? getprogname() : NULL;
   ctx->dodge_surface_profile = !client ? 0 : !strcmp(client, "MercuryPosterExtension") ? 1 :
      !strcmp(client, "backboardd") ? 2 : 0;
   const char *profile = getenv("DODGE_VIEW_STATS");""")
    # Only positive evidence. A sampler may still have a dynamic branch.
    # Missing dirty bits, copies or unsampled planes never imply "unused".
    change(fd / "freedreno_draw.c", """            u_foreach_bit (i, ctx->tex[s].valid_textures)
               resource_read(batch, ctx->tex[s].textures[i]->texture);""",
           """            u_foreach_bit (i, ctx->tex[s].valid_textures) {
               struct pipe_resource *input = ctx->tex[s].textures[i]->texture;
               if (ctx->dodge_surface_profile && input && input->width0 >= 720 && input->height0 >= 720)
                  fd_dodge_role(batch->submit, fd_resource(input)->bo, DODGE_SAMPLED);
               resource_read(batch, input);
            }""")
    change(fd / "freedreno_gmem.c", "   flush_ring(batch);", """   if (ctx->dodge_surface_profile == 1 && !batch->nondraw) {
      const struct fd_bo *output = NULL;
      for (unsigned i = 0; i < pfb->nr_cbufs; i++) {
         struct pipe_resource *target = pfb->cbufs[i].texture;
         unsigned bit = PIPE_CLEAR_COLOR0 << i;
         if (!target || !(batch->resolve & bit) || !fd_resource(target)->valid) continue;
         unsigned role = DODGE_STORE;
         if (batch->cleared & bit) role |= DODGE_CLEARED;
         if (sysmem) role |= DODGE_SYSMEM;
         else if (batch->restore & bit) role |= DODGE_RESTORE;
         fd_dodge_role(batch->submit, fd_resource(target)->bo, role);
         if (!i && pfb->nr_cbufs == 1) output = fd_resource(target)->bo;
      }
      if (batch->trace.dodge_tag)
         fd_dodge_pass(batch->submit, batch->trace.dodge_tag, batch->num_draws, output);
   }
   flush_ring(batch);""")
    # Log identity-free IR3 costs for the actual draw, including cache
    # hits. Shader-cache populations alone cannot identify the hot stage.
    change(fd / "a6xx/fd6_draw.cc", '#include "pipe/p_state.h"', '#include <stdio.h>\n#include "pipe/p_state.h"')
    change(fd / "a6xx/fd6_draw.cc", "enum draw_type {",
           "static uint64_t dodge_poster_serial;\n\nenum draw_type {")
    # Compare the words actually emitted by the finished fd_pkt7. Read
    # the current segment only, after any grow, before streamout writes.
    pm4 = roles.with_name("dodge_pm4.h")
    anchor = "static void\nfixup_draw_state("
    change(fd / "a6xx/fd6_draw.cc", anchor, pm4.read_text("utf-8") + "\n" +
           pm4.with_name("dodge_pm4_draw.inc").read_text("utf-8") + "\n" + anchor)
    direct = "         draw_emit<DRAW>(cs, &draw0, info, &draws[0], index_offset);"
    change(fd / "a6xx/fd6_draw.cc", direct, """         if (CHIP == A8XX && unlikely(ctx->dodge_pair.mode)) {
            bool allowed = PIPELINE == NO_TESS_GS && !ctx->prog.gs && !emit.prog->stream_output &&
                           num_draws == 1 && !indirect && !ctx->last.index_start &&
                           !ctx->last.instance_start && ctx->last.primitive_restart == !!info->index_size &&
                           ctx->last.restart_index == (info->index_size == 2 ? 0xffffu : 0xffffffffu);
            dodge_pair_draw<DRAW>(&ctx->dodge_pair, ctx->batch, cs, &draw0, info, draws, index_offset, allowed);
         } else {
            draw_emit<DRAW>(cs, &draw0, info, &draws[0], index_offset);
         }""")
    after_draw = '''            draw_emit<DRAW>(cs, &draw0, info, &draws[0], index_offset);
         }
         ended = fd_draw_stamp_take();
         fd_draw_seg_say("emit", &began, &ended);
      }'''
    change(fd / "a6xx/fd6_draw.cc", after_draw, after_draw + r"""
      if (CHIP == A8XX && ctx->dodge_surface_profile == 1 && ctx->batch &&
          emit.fs && draws && num_draws == 1 && !indirect) {
         uint64_t serial = __atomic_add_fetch(&dodge_poster_serial, 1u, __ATOMIC_RELAXED);
         /* A power-of-two period can always hit the same draw in the two
          * repeating wallpaper passes. Sample a prime stride instead. */
         if (serial <= 262144 && (serial <= 32 || !(serial % 509))) {
            unsigned n = (unsigned)serial;
            if (!ctx->batch->trace.dodge_tag) ctx->batch->trace.dodge_tag = n;
            const auto &i = emit.fs->info;
            const auto &fb = ctx->batch->framebuffer;
            unsigned result = 0;
            if (PIPELINE == NO_TESS_GS && !ctx->prog.gs && !emit.prog->stream_output &&
                ctx->screen->dev_id && ctx->screen->dev_id->chip_id == 0x44050001ull)
               result = dodge_pm4_check(cs, info, draws, index_offset, DRAW == DRAW_DIRECT_OP_INDEXED);
            printf("dodge: PM4 shadow v1 %u %u %u %u\n", n, (unsigned)info->index_size, draws[0].count, result);
            printf("dodge: poster stage %u %ux%u count %u instructions %u nops %u preamble %u "
                   "regs %d width %u tex %u sfu %u ss %u sy %u\n", n, fb.width, fb.height,
                   draws[0].count, i.instrs_count, i.nops_count, i.preamble_instrs_count,
                   (int)i.max_reg + 1, i.subgroup_size, i.instrs_per_cat[5], i.instrs_per_cat[4],
                   i.sstall, i.systall);
         }
      }""")
    # One kernel request may contain several Mesa batches. Fold all of
    # them before the merge consumes earlier submits, then corroborate
    # against the exact final list. Leave flags and presumed words intact.
    msm = drm / "msm/msm_ringbuffer_sp.c"
    change(msm, "   unsigned nr_cmds = 0;", """   unsigned nr_cmds = 0, dodge_matched = 0;
   struct dodge_pass_link sampled[4];
   unsigned n_sampled = 0;
   struct dodge_surface_roles roles = {0};""")
    change(msm, "      nr_cmds += to_fd_ringbuffer_sp(submit->primary)->u.nr_cmds;",
           """      if (submit->dodge_roles.count) dodge_role_merge(&roles, &submit->dodge_roles);
      if (submit->dodge_pass.tag && n_sampled < 4) sampled[n_sampled++] = submit->dodge_pass;
      nr_cmds += to_fd_ringbuffer_sp(submit->primary)->u.nr_cmds;""")
    change(msm, "      submit_bos[i].presumed = 0;", """      submit_bos[i].presumed = 0;
      if (roles.count && fd_submit->bos[i]->dodge_surface)
         dodge_matched |= dodge_role_match(&roles, fd_submit->bos[i]->dodge_surface, submit_bos[i].handle);""")
    change(msm, "      fd_submit->out_fence->fence_fd = req.fence_fd;",
           r"""      fd_submit->out_fence->fence_fd = req.fence_fd;
      for (unsigned i = 0; req.fence && i < n_sampled; i++) {
         const struct dodge_pass_link *p = &sampled[i];
         unsigned sid = !roles.incomplete && p->sid &&
            (dodge_matched & dodge_role_match(&roles, p->sid, p->handle)) ? p->sid : 0;
         printf("dodge: poster link v1 %u %u %u %u\n", p->tag, req.fence, p->draws, sid);
      }
      if (roles.count && req.fence) {
         static unsigned reports;
         if (__atomic_add_fetch(&reports, 1u, __ATOMIC_RELAXED) <= 16384) {
            if (roles.incomplete || dodge_matched != (1u << roles.count) - 1)
               printf("dodge: roles %u incomplete\n", req.fence);
            else
               printf("dodge: roles %u %u %u %u %u %u %u %u %u\n", req.fence,
                      roles.sid[0], roles.flags[0], roles.sid[1], roles.flags[1],
                      roles.sid[2], roles.flags[2], roles.sid[3], roles.flags[3]);
         }
      }""")


def patch_pass_clock(perf: Path, clock: Path, change):
    # u_trace_init zeroes the trace, u_trace_move transfers ownership and
    # reinitializes the source. The async printer needs only this scalar.
    trace = perf / "u_trace.c"
    source = trace.read_text("utf-8")
    if ("memset(ut, 0, sizeof(struct u_trace));" not in source or
            "event->timestamp = ut->last_timestamp;\n      release_last_device_memory(" not in source or
            "memcpy(dst, src, sizeof(struct u_trace));\n   u_trace_init(src, dst->utctx);" not in source):
        raise RuntimeError("unexpected Mesa trace lifetime")
    change(perf / "u_trace.h", "struct u_trace {\n   struct u_trace_context *utctx;",
           "struct u_trace {\n   struct u_trace_context *utctx;\n   uint32_t dodge_tag;")
    change(trace, "static void\nprocess_flush(", clock.read_text("utf-8") + "\nstatic void\nprocess_flush(")
    change(trace, "   uint64_t last_timestamp = 0;",
           "   struct dodge_pass_clock dodge_clock = {0};\n   uint64_t last_timestamp = 0;")
    change(trace, "      int32_t delta;\n\n      if (!utctx->first_time_ns)",
           """      if (ut->dodge_tag) dodge_pass_event(&dodge_clock, event->tp->name, timestamp);
      int32_t delta;

      if (!utctx->first_time_ns)""")
    change(trace, "   utctx->batch_nr++;\n   utctx->last_time_ns = 0;", r"""   if (ut->dodge_tag) {
      if (dodge_pass_complete(&dodge_clock))
         printf("dodge: poster range v1 %u %llu %llu %llu\n", ut->dodge_tag,
                (unsigned long long)(dodge_clock.end - dodge_clock.start),
                (unsigned long long)dodge_clock.loads, (unsigned long long)dodge_clock.stores);
      else {
         printf("dodge: poster range v1 %u incomplete\n", ut->dodge_tag);
         printf("dodge: pass rejection v1 %u %u %u %u %u\n", ut->dodge_tag,
                dodge_clock.invalid, (unsigned)!!dodge_clock.start, (unsigned)!!dodge_clock.end,
                dodge_clock.child);
      }
   }
   utctx->batch_nr++;
   utctx->last_time_ns = 0;""")
