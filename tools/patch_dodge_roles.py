"""Observe poster outputs and compositor sample bindings at the actual MSM fence."""
from pathlib import Path


def patch(fd: Path, change):
    drm = fd.parents[2] / "freedreno/drm"
    roles = Path(__file__).resolve().parents[1] / "userland/dodge_surface_roles.h"
    public = drm / "freedreno_drmif.h"
    change(public, "   bool dodge_charged;", "   uint32_t dodge_surface;\n   bool dodge_charged;")
    change(public, "void fd_device_del(struct fd_device *dev);",
           roles.read_text("utf-8") + """
struct fd_submit;
void fd_dodge_role(struct fd_submit *, const struct fd_bo *, unsigned);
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
           "struct fd_submit {\n   int32_t refcnt;\n   struct dodge_surface_roles dodge_roles;")
    ring = drm / "freedreno_ringbuffer.c"
    change(ring, "   submit->refcnt = 1;",
           "   submit->dodge_roles = (struct dodge_surface_roles){0};\n   submit->refcnt = 1;")
    change(ring, "struct fd_submit *\nfd_submit_ref(", """void
fd_dodge_role(struct fd_submit *submit, const struct fd_bo *bo, unsigned role)
{
   if (submit && bo && bo->dodge_surface)
      dodge_role_add(&submit->dodge_roles, bo->dodge_surface, bo->handle, role);
}

struct fd_submit *
fd_submit_ref(""")
    change(fd / "freedreno_context.h", "   uint32_t submit_count;",
           "   uint32_t submit_count;\n   unsigned dodge_surface_profile, dodge_poster_draws;")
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
      for (unsigned i = 0; i < pfb->nr_cbufs; i++) {
         struct pipe_resource *target = pfb->cbufs[i].texture;
         unsigned bit = PIPE_CLEAR_COLOR0 << i;
         if (!target || !(batch->resolve & bit) || !fd_resource(target)->valid) continue;
         unsigned role = DODGE_STORE;
         if (batch->cleared & bit) role |= DODGE_CLEARED;
         if (sysmem) role |= DODGE_SYSMEM;
         else if (batch->restore & bit) role |= DODGE_RESTORE;
         fd_dodge_role(batch->submit, fd_resource(target)->bo, role);
      }
   }
   flush_ring(batch);""")
    # Log identity-free IR3 costs for the actual draw, including cache
    # hits. Shader-cache populations alone cannot identify the hot stage.
    change(fd / "a6xx/fd6_draw.cc", '#include "pipe/p_state.h"', '#include <stdio.h>\n#include "pipe/p_state.h"')
    change(fd / "a6xx/fd6_draw.cc", "   emit.fs = fd6_emit_get_prog(&emit)->fs;",
           r"""   emit.fs = fd6_emit_get_prog(&emit)->fs;
   if (CHIP == A8XX && ctx->dodge_surface_profile == 1 && emit.fs && draws && num_draws && !indirect) {
      unsigned n = ++ctx->dodge_poster_draws;
      /* A power-of-two period can always hit the same draw in the two
       * repeating wallpaper passes. Sample a prime stride instead. */
      if (n <= 32 || (n <= 262144 && !(n % 509))) {
         const auto &i = emit.fs->info;
         const auto &fb = ctx->batch->framebuffer;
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
   struct dodge_surface_roles roles = {0};""")
    change(msm, "      nr_cmds += to_fd_ringbuffer_sp(submit->primary)->u.nr_cmds;",
           """      if (submit->dodge_roles.count) dodge_role_merge(&roles, &submit->dodge_roles);
      nr_cmds += to_fd_ringbuffer_sp(submit->primary)->u.nr_cmds;""")
    change(msm, "      submit_bos[i].presumed = 0;", """      submit_bos[i].presumed = 0;
      if (roles.count && fd_submit->bos[i]->dodge_surface)
         dodge_matched |= dodge_role_match(&roles, fd_submit->bos[i]->dodge_surface, submit_bos[i].handle);""")
    change(msm, "      fd_submit->out_fence->fence_fd = req.fence_fd;",
           r"""      fd_submit->out_fence->fence_fd = req.fence_fd;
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
