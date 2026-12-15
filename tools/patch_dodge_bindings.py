"""Carry validated direct constants and plane requirements into one draw."""
from pathlib import Path


def patch(air: Path, change):
    bind = air / "air_metal_bind.inc"
    draw = air / "air_metal_render_draw.inc"
    compute = air / "air_metal_dispatch.inc"
    helper = Path(__file__).resolve().parents[1] / "userland/dodge_bindings.inc"
    anchor = "/*\n * Everything a stage declares has to be bound"
    change(bind, anchor, helper.read_text("utf-8") + "\n" + anchor)
    change(bind, "check_bindings(const struct air_shader_info *info,",
           "check_bindings(struct dodge_stage *stage, const struct air_shader_info *info,")
    change(bind, "      bool member = r->argbuf_set != ~0u;",
           """      bool member = r->argbuf_set != ~0u;
      if (stage) {
         if (member || r->kind != AIR_RESOURCE_CONSTANT_BUFFER) stage->direct = false;
         if (member && r->kind == AIR_RESOURCE_TEXTURE) stage->planes = true;
      }""")
    change(bind, "            if (unbound && r->kind == AIR_RESOURCE_DEVICE_BUFFER",
           """            if (unbound && stage) stage->direct = false;
            if (unbound && r->kind == AIR_RESOURCE_DEVICE_BUFFER""")
    change(bind, """                moffset ? " after the offset it is bound at" : "", name, r->size);
            return -1;
         }""", """                moffset ? " after the offset it is bound at" : "", name, r->size);
            return -1;
         }
         if (stage && stage->direct) dodge_stage_buffer(stage, r, b, moffset);""")
    change(bind, "         const struct rwa_texture *t = member ? mtexture : bindings->textures[r->index];",
           """         const struct rwa_texture *t = member ? mtexture : bindings->textures[r->index];
         if (stage && !stored && !member && t->chroma) stage->planes = true;""")
    change(compute, "   if (check_bindings(&compute->info,",
           "   if (check_bindings(NULL, &compute->info,")
    change(draw, "   if (check_bindings(&render->finfo,", """   struct dodge_stage fs, vs;
   fs.planes = vs.planes = fs.direct = false;
   vs.count = 0;
   vs.direct = !device->software && !began && device->ubo_offset_align == 64 &&
               !render->generated_vertex && !render->vinfo.const_win_size &&
               render->vinfo.num_resources <= ARRAY_SIZE(vs.cb);
   if (check_bindings(&fs, &render->finfo,""")
    change(draw, "      if (check_bindings(&render->vinfo,", "      if (check_bindings(&vs, &render->vinfo,")
    # A direct non-planar texture needs neither the UV-slot search nor the
    # RGB2P preparation walk. Resolve indirect textures afresh as before.
    change(draw, "   struct rwa_yuv_key fyuv, vyuv = { 0 };", "   struct rwa_yuv_key fyuv = { 0 }, vyuv = { 0 };")
    for name in ("yuv_key_for", "rgb2p_prepare_bindings"):
        start = "   if (!" + name + "(&render->finfo,"
        end = "      return -1;"
        text = draw.read_text("utf-8")
        pos = text.index(start)
        original = text[pos:text.index(end, pos)]
        if original.count("!render->generated_vertex &&") != 1 or original.count("why_size)") != 2:
            raise RuntimeError("unexpected multi-plane draw checks")
        change(draw, original, original.replace("if (!", "if ((fs.planes && !", 1)
               .replace("why_size) ||", "why_size)) ||", 1)
               .replace("!render->generated_vertex &&", "vs.planes &&"))
    change(draw, "   if (!render->generated_vertex &&\n       bind_stage(device, MESA_SHADER_VERTEX,",
           """   if (vs.direct)
      dodge_bind_constants(device, &vs);
   else if (!render->generated_vertex &&
       bind_stage(device, MESA_SHADER_VERTEX,""")
    change(air / "air_metal_resource_private.h", "   struct dodge_access *dodge_access;",
           """   struct dodge_access *dodge_access;
   unsigned dodge_draws, dodge_vertex, dodge_direct, dodge_plain;""")
    change(draw, "      if (fragment_cso != render->fs_cso) plan->incomplete = true;",
           r"""      device->dodge_vertex += !render->generated_vertex;
      device->dodge_direct += vs.direct;
      device->dodge_plain += !fs.planes && !vs.planes;
      if (++device->dodge_draws == 8192) {
         printf("dodge: AIR stages 8192 vertex %u direct %u plain %u\n",
                device->dodge_vertex, device->dodge_direct, device->dodge_plain);
         device->dodge_draws = device->dodge_vertex = device->dodge_direct = device->dodge_plain = 0;
      }
      if (fragment_cso != render->fs_cso) plan->incomplete = true;""")
    # Unbound slots in a sparse list must still be zero, even if resources
    # arrive out of order. No storage image needs a 32-slot table until the
    # first actual image; its mip aliases may use any slot, so clear it all.
    change(bind, "   struct pipe_shader_buffer sb[PIPE_MAX_SHADER_BUFFERS] = { 0 };",
           "   struct pipe_shader_buffer sb[PIPE_MAX_SHADER_BUFFERS];")
    change(bind, "         if (!b) {\n            if (!device->null_ssbo) {",
           """         if (r->index > num_ssbo)
            memset(&sb[num_ssbo], 0, (r->index - num_ssbo) * sizeof(sb[0]));
         if (!b) {
            if (!device->null_ssbo) {""")
    change(bind, "   struct pipe_image_view images[RWA_MAX_IMAGES] = { 0 };",
           "   struct pipe_image_view images[RWA_MAX_IMAGES];")
    change(bind, "         images[r->index] = (struct pipe_image_view){",
           """         if (!num_images) memset(images, 0, sizeof(images));
         images[r->index] = (struct pipe_image_view){""")
    change(bind, "   for (unsigned i = 0; i < RWA_MAX_TEXTURES; i++) {\n      if ((rgb2p_samples",
           "   for (unsigned i = 0; rgb2p_samples && i < RWA_MAX_TEXTURES; i++) {\n      if ((rgb2p_samples")
    # In a draw only const_win is read on failure or after a skipped bind.
    # Compute still initializes its complete object before unbind_stage.
    change(draw, "   struct rwa_bound fbound = { 0 }, vbound = { 0 };",
           "   struct rwa_bound fbound, vbound;\n   fbound.const_win = vbound.const_win = NULL;")
    change(bind, "      if (!bound->const_win) {",
           """      if (bound->const_win == bound->dodge_constants)
         memset(bound->dodge_constants, 0, info->const_win_size);
      if (!bound->const_win) {""")
