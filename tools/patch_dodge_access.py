"""Measure private compositor colour lifetimes after AIR resolves bindings."""
from pathlib import Path


def patch(air: Path, change):
    src = Path(__file__).resolve().parents[1] / "userland"
    front = air / "air_metal.c"
    private = air / "air_metal_resource_private.h"
    bind = air / "air_metal_bind.inc"
    draw = air / "air_metal_render_draw.inc"
    clear = air / "air_metal_clear.inc"
    dispatch = air / "air_metal_dispatch.inc"
    copy = air / "air_metal_copy.inc"
    purge = air / "air_metal_purgeable.inc"
    change(private, "struct rwa_device {",
           (src / "dodge_access.h").read_text("utf-8") +
           "\nstruct rwa_device {\n   struct dodge_access *dodge_access;")
    change(private, "   uint64_t dodge_allocated;", "   uint64_t dodge_allocated, dodge_generation;")
    change(front, "   return device;\n\nfail:", """   if (device->dodge_layout_profile)
      device->dodge_access = calloc(1, sizeof(*device->dodge_access));
   if (device->dodge_access) device->dodge_access->since = device_us();
   return device;

fail:""")
    change(front, "   device->pipe->destroy(device->pipe);\n   device->screen->destroy(device->screen);",
           """   device->pipe->destroy(device->pipe);
   device->screen->destroy(device->screen);
   free(device->dodge_access);""")
    anchor = '#include "air_metal_allocation.inc"'
    change(front, anchor, (src / "dodge_air_access.inc").read_text("utf-8") + "\n" + anchor)
    # Only direct 2D targets accepted by the existing first-clear gate.
    # Imports, mirrors over caller buffers and multi-plane textures do not
    # get an identity. Empty -> nonvolatile is a new backing generation.
    change(air / "air_metal_allocation.inc", "         texture->dodge_needs_zero = true;",
           """         texture->dodge_needs_zero = true;
         if (device->dodge_access) dodge_new_generation(texture);""")
    change(purge, "         dodge_note_texture_size(texture);",
           """         dodge_note_texture_size(texture);
         if (texture->dodge_generation) dodge_new_generation(texture);""")
    change(purge, "   dodge_note_texture_size(texture);\n   texture->dodge_needs_zero = false;",
           """   dodge_release_generation(texture);
   dodge_note_texture_size(texture);
   texture->dodge_needs_zero = false;""")
    change(air / "air_metal_texture.inc", "   argbuf_scrub(device, NULL, texture, NULL);",
           "   dodge_release_generation(texture);\n   argbuf_scrub(device, NULL, texture, NULL);")
    change(air / "air_metal_texture.inc", "   __atomic_fetch_add(&view->storage_owner->references, 1u, __ATOMIC_RELAXED);",
           """   __atomic_fetch_add(&view->storage_owner->references, 1u, __ATOMIC_RELAXED);
   if (view->storage_owner->dodge_generation)
      dodge_view_created(texture->device->dodge_access, view->storage_owner->dodge_generation);""")
    # Read the shader's resolved direct/argument-buffer slots, not the
    # complete Metal binding tables. Merge both stages into one operation.
    change(bind, "         views[r->index] = t->view;",
           """         if (device->dodge_access) dodge_texture_use(device->dodge_access, t, DODGE_READ);
         views[r->index] = t->view;""")
    change(bind, "         if (r->write) texture_written(t);",
           """         if (device->dodge_access)
            dodge_texture_use(device->dodge_access, t,
                              (r->read ? DODGE_READ : 0) | (r->write ? DODGE_WRITE : 0));
         if (r->write) texture_written(t);""")
    change(air / "air_metal_reflect_vertex.inc", "   bool dodge_unused_second, dodge_primary_output;",
           "   bool dodge_unused_second, dodge_primary_output;\n   unsigned dodge_masks, dodge_blends;")
    change(air / "air_metal_render_create.inc", "   unsigned reads = render->finfo.fbfetch_targets;",
           """   render->dodge_masks = out.color_write_masks;
   render->dodge_blends = out.blend_enabled_mask;
   unsigned reads = render->finfo.fbfetch_targets;""")
    change(draw, "   struct rwa_bound fbound = { 0 }, vbound = { 0 };",
           """   struct dodge_access *plan = device->dodge_access;
   if (plan) dodge_begin(plan);
   struct rwa_bound fbound = { 0 }, vbound = { 0 };""")
    change(draw, "   draw_phase_add(5, mark);", """   if (plan) {
      if (fragment_cso != render->fs_cso) plan->incomplete = true;
      unsigned targets = render->finfo.fbfetch_targets;
      unsigned colors = 0;
      for (unsigned i = 0; targets && i < draw->color_count; i++)
         colors += draw->color && draw->color[i];
      if (targets >> draw->color_count) plan->incomplete = true;
      for (unsigned i = 0; i < draw->color_count; i++) {
         unsigned mask = (render->dodge_masks >> (4 * i)) & 15u;
         bool fetch = targets & (1u << i);
         bool reads = fetch || (mask && (render->dodge_blends & (1u << i)));
         dodge_color_use(plan, draw->color ? draw->color[i] : NULL,
                         (mask ? DODGE_WRITE : 0) | (reads ? DODGE_READ : 0),
                         fetch, colors, fb.samples, device->bound.dodge_single_bound);
      }
      dodge_end(plan);
   }
   draw_phase_add(5, mark);""")
    # Only real clears qualify. A discard hint, a zero write mask or
    # untouched second output is not evidence of full initialization.
    change(clear, "   if (folded) {", """   if (color_clear_count || folded) {
      unsigned cleared = folded;
      for (unsigned j = 0; j < color_clear_count; j++)
         cleared |= 1u << color_clears[j].attachment;
      while (cleared) {
         unsigned i = __builtin_ctz(cleared);
         cleared &= cleared - 1;
         const struct rwa_texture *t = draw->color[i];
         if (t && t->device->dodge_access)
            dodge_texture_use(t->device->dodge_access, t, DODGE_WRITE |
               (fb->width == t->res->width0 && fb->height == t->res->height0 ? DODGE_CLEAR : 0));
      }
   }
   if (folded) {""")
    change(clear, "      texture_written(into);",
           """      if (into->device->dodge_access)
         dodge_texture_use(into->device->dodge_access, into, DODGE_WRITE);
      texture_written(into);""")
    change(clear, "   clear_bound_attachments(pipe, draw, &fb, true);",
           """   if (device->dodge_access) dodge_begin(device->dodge_access);
   clear_bound_attachments(pipe, draw, &fb, true);""")
    change(clear, "   return resolve_color_attachments(pipe, draw, why, why_size);",
           """   int rc = resolve_color_attachments(pipe, draw, why, why_size);
   if (!rc && device->dodge_access) dodge_end(device->dodge_access);
   return rc;""")
    change(dispatch, "   if (bind_stage(device, MESA_SHADER_COMPUTE,",
           """   if (device->dodge_access) dodge_begin(device->dodge_access);
   if (bind_stage(device, MESA_SHADER_COMPUTE,""")
    change(dispatch, "   pipe->launch_grid(pipe, &grid);",
           "   pipe->launch_grid(pipe, &grid);\n   if (device->dodge_access) dodge_end(device->dodge_access);")
    change(copy, "   texture_written(dst);\n   return wait ? finish_or_say_why(src->device, true,",
           """   if (src->device->dodge_access) {
      struct dodge_access *plan = src->device->dodge_access;
      dodge_begin(plan);
      dodge_texture_use(plan, src, DODGE_READ);
      dodge_texture_use(plan, dst, DODGE_WRITE);
      dodge_end(plan);
   }
   texture_written(dst);
   return wait ? finish_or_say_why(src->device, true,""")
    change(copy, "   texture_written(load ? logical : storage);",
           """   if (device->dodge_access) {
      dodge_begin(device->dodge_access);
      dodge_texture_use(device->dodge_access, logical, load ? DODGE_WRITE : DODGE_READ);
      dodge_texture_use(device->dodge_access, storage, load ? DODGE_READ : DODGE_WRITE);
      dodge_end(device->dodge_access);
   }
   texture_written(load ? logical : storage);""")
    texels = air / "air_metal_texels.inc"
    for anchor in ("   texture_written(texture);", "   if (!texture_require_backing(texture, \"texture read\"",
                   "   dodge_materialize(texture);\n   u_box_2d(0, 0, width, height, &box);"):
        change(texels, anchor, "   dodge_cpu_access(texture);\n" + anchor)
    for anchor in ("   if (!device->pending) {", "   if (fence) {\n      device->screen->fence_finish"):
        change(bind, anchor, "   if (device->dodge_access) dodge_flush_access(device);\n" + anchor)
