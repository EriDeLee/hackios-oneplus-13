"""Trial 19: postpone backing owned compositor FP16 targets until physical use."""
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "userland"


def patch_driver(driver: Path, change):
    # Do not extend the ABI of rwa_texture_shape. Older AIR images, buffer
    # mirrors and the private rotation scratch constructor all stay eager.
    bridge = driver / "annibalemetal_mesa.inc"
    anchor = "struct rwa_texture *(*texture_create)(struct rwa_device *,"
    change(bridge, anchor, """struct rwa_texture *(*dodge_private)(struct rwa_device *,
\t\t\t\t\t      const struct rwa_texture_shape *, char *, size_t);
\t""" + anchor)
    anchor = '\t*(void **)&mesa.texture_create = dlsym(mesa.handle, "rwa_texture_create");'
    change(bridge, anchor, anchor + """
\tif (getprogname() && !strcmp(getprogname(), "backboardd"))
\t\t*(void **)&mesa.dodge_private = dlsym(mesa.handle, "rwa_dodge_private_v1");""")
    change(driver / "annibalemetal_device.inc",
           "\tstruct rwa_texture *texture = mesa.texture_create(_mesa, &made, why, sizeof(why));",
           """\tbool private_fp16 = mesa.dodge_private && shape.pixel_format == MTLPixelFormatRGBA16Float &&
\t    shape.sample_count == 1 && (shape.usage & MTLTextureUsageRenderTarget) &&
\t    [descriptor storageMode] == MTLStorageModePrivate;
\tuint64_t allocation_start = dodge_scope.serial ? mach_absolute_time() : 0;
\tstruct rwa_texture *texture = (private_fp16 ? mesa.dodge_private : mesa.texture_create)(
\t    _mesa, &made, why, sizeof(why));
\tif (allocation_start) dodge_record_texture(&dodge_scope, allocation_start, &made, private_fp16, texture);""")


def patch_freedreno(fd: Path, change):
    anchor = "/**\n * Create a texture from a winsys_handle."
    change(fd / "freedreno_resource.c", anchor,
           (SOURCE / "dodge_fp16_fd.inc").read_text("utf-8") + "\n" + anchor)
    # The original slow-BO timer includes pressure relief. These Mach
    # stamps enclose just the first kernel request, excluding cleanup.
    bo = fd.parents[2] / "freedreno/drm/freedreno_bo.c"
    change(bo, "#include <mach/mach.h>", "#include <mach/mach.h>\n#include <mach/mach_time.h>")
    change(bo, "   bo = dev->funcs->bo_new(dev, size, flags);\n   uint64_t took =",
           """   bool trace_image = cache->dodge_trace && size >= (8u << 20) &&
                      flags == (FD_BO_NOMAP | FD_BO_HINT_IMAGE);
   uint64_t ask = trace_image ? mach_absolute_time() : 0;
   bo = dev->funcs->bo_new(dev, size, flags);
   uint64_t done = ask ? mach_absolute_time() : 0;
   uint64_t took =""")
    anchor = '      printf("fd bo new slow:'
    change(bo, anchor, r'''      if (tid && ask && done > ask)
         printf("dodge: make v1 %llu %llu %llu %u %u\n", (unsigned long long)tid,
                (unsigned long long)ask, (unsigned long long)done, size, (unsigned)(bo != NULL));
''' + anchor)


def patch_air(air: Path, change):
    private = air / "air_metal_resource_private.h"
    front = air / "air_metal.c"
    alloc = air / "air_metal_allocation.inc"
    purge = air / "air_metal_purgeable.inc"
    clear = air / "air_metal_clear.inc"
    draw = air / "air_metal_render_draw.inc"
    change(private, "struct rwa_device {", """struct dodge_fp16_counts {
   unsigned requests, plans, backed, drops, failures;
   uint64_t planned, allocated, dropped, create_us, back_us, peak_us;
};

struct rwa_device {
   struct dodge_fp16_counts dodge_fp16;
   uint32_t dodge_pending;
   bool dodge_late, dodge_stopped;""")
    change(private, "   uint64_t dodge_allocated, dodge_generation;",
           "   uint64_t dodge_allocated, dodge_generation;\n   uint32_t dodge_owed;")
    change(front, "#include <unistd.h>", "#include <unistd.h>\n#include <errno.h>\n#include <sys/sysctl.h>")
    anchor = "struct rwa_device *\nrwa_device_open(char *why, size_t why_size)"
    change(front, anchor, r"""static bool
dodge_late_trial(void)
{
#ifdef GALLIUM_FREEDRENO
   int saved = errno;
   char args[1024] = {0};
   size_t size = sizeof(args);
   int rc = sysctlbyname("kern.bootargs", args, &size, NULL, 0);
   errno = saved;
   if (rc || !size || size > sizeof(args) || args[size - 1]) return false;
   const char *required[] = {"dodge_perf=19", "dodge_gestures=1", "dodge_timing=1",
                             "dodge_direct=1", "dodge_ui_scale=4", "batt_dsp=4", "gpu_recover=1"};
   for (unsigned i = 0; i < ARRAY_SIZE(required); ++i) {
      const char *p = strstr(args, required[i]);
      size_t n = strlen(required[i]);
      if (!p || (p != args && p[-1] != ' ') || (p[n] && p[n] != ' ')) return false;
   }
   return true;
#else
   return false;
#endif
}

""" + anchor)
    anchor = "   if (device->dodge_access) device->dodge_access->since = device_us();"
    change(front, anchor, anchor + r"""
   device->dodge_late = device->dodge_window_server && dodge_late_trial();
   if (device->dodge_late) printf("dodge: AIR late FP16 v1\n");""")
    anchor = '#include "air_metal_allocation.inc"'
    change(front, anchor, (SOURCE / "dodge_fp16.inc").read_text("utf-8") + "\n" + anchor)
    # The choice must survive descriptor validation without relying on
    # thread-local flags, which nested allocations could inherit.
    signature = "texture_make(struct rwa_device *device, const struct rwa_texture_shape *shape,\n" \
                "             const struct rwa_surface_import *import, char *why, size_t why_size)"
    for tail in (";", "\n{"):
        change(alloc, signature + tail, signature[:-1] + ", bool private_fp16)" + tail)
    change(alloc, "texture_make(device, shape, import, reason, sizeof(reason));",
           "texture_make(device, shape, import, reason, sizeof(reason), private_fp16);")
    change(alloc, "   } else if (!import) {\n      dodge_note_texture_size(texture);",
           """   } else if (!import && !texture->dodge_owed) {
      dodge_note_texture_size(texture);""")
    change(alloc, "   texture->res = device->screen->resource_create(device->screen, &templ);",
           """   texture->res = private_fp16 && dodge_fp16_candidate(texture) ?
      dodge_fp16_create(texture) : device->screen->resource_create(device->screen, &templ);""")
    change(alloc, "   return dodge_allocate_texture(device, shape, NULL, why, why_size, true);",
           """   return dodge_allocate_texture(device, shape, NULL, why, why_size, true, false);
}

__attribute__((visibility("default")))
struct rwa_texture *rwa_dodge_private_v1(struct rwa_device *, const struct rwa_texture_shape *, char *, size_t);

struct rwa_texture *
rwa_dodge_private_v1(struct rwa_device *device, const struct rwa_texture_shape *shape,
                     char *why, size_t why_size)
{
   return dodge_allocate_texture(device, shape, NULL, why, why_size, true, true);""")
    for file in (purge, air / "air_metal_texture.inc"):
        change(file, "   dodge_release_generation(texture);",
               "   dodge_fp16_close(texture, false, false, 0);\n   dodge_release_generation(texture);")
    change(purge, "   dodge_materialize(texture);",
           "   if (!dodge_fp16_back(texture, op, why, why_size)) return false;\n   dodge_materialize(texture);")
    change(air / "air_metal_texels.inc", "   dodge_materialize(texture);",
           '   if (!texture_require_backing(texture, "thumbnail", why, sizeof(why))) return -1;')
    # Split resolve validation from the actual blit. A failed allocation
    # must leave no writes, including to earlier colours of the same draw.
    change(clear, "resolve_color_attachments(struct pipe_context *pipe, const struct rwa_draw *draw,",
           "resolve_color_attachments(struct pipe_context *pipe, const struct rwa_draw *draw, bool prepare,")
    change(clear, "      if (into->first_level != 0) {", """      if (into->device->pipe != pipe ||
          !texture_check_backing(into, "resolve destination", why, why_size)) {
         say(why, why_size, "missing or foreign resolve destination");
         return -1;
      }
      if (into->first_level != 0) {""")
    change(clear, "      dodge_materialize(into);", """      if (prepare) {
         if (!dodge_fp16_back(into, "resolve destination", why, why_size)) return -1;
         continue;
      }
      dodge_materialize(into);""")
    for file in (clear, draw):
        change(file, "resolve_color_attachments(pipe, draw, why, why_size);",
               "resolve_color_attachments(pipe, draw, false, why, why_size);")
    anchor = "/* Render-pass clears run without a pipeline or shader bindings. */"
    change(clear, anchor, """/* Called after shader and logical framebuffer validation, before
 * changing the physical binding. A narrow layout has exactly one real
 * colour. Any future widening comes back through this function. */
static bool
dodge_prepare_colors(struct rwa_device *d, const struct rwa_draw *draw,
                     const struct pipe_framebuffer_state *fb, bool primary,
                     char *why, size_t why_size)
{
   if (draw->resolve && resolve_color_attachments(d->pipe, draw, true, why, why_size))
      return false;
   if (!d->dodge_late) return true;
   for (unsigned i = 0; i < fb->nr_cbufs; i++) {
      struct rwa_texture *t = draw->color[i];
      if (!t || !t->dodge_owed || (primary && i == 1)) continue;
      if (!dodge_fp16_back(t, "render attachment", why, why_size)) return false;
   }
   return true;
}

""" + anchor)
    change(draw, "      if (!attachment_shape_fits(t, samples, labels[i], why, why_size))",
           """      if (t->device != device) {
         say(why, why_size, "colour attachment belongs to another device");
         return -1;
      }
      if (!attachment_shape_fits(t, samples, labels[i], why, why_size))""")
    change(draw, "      texture_written(draw->color[i]);\n", "")
    change(draw, "      texture_written(draw->depth);\n", "")
    change(draw, "   state_framebuffer(device, &fb, primary_layout);",
           """   if (!dodge_prepare_colors(device, draw, &fb, primary_layout, why, why_size)) {
      for (unsigned i = 0; i < fb.nr_cbufs; ++i)
         pipe_resource_reference(&surf[i].texture, NULL);
      pipe_resource_reference(&zsurf.texture, NULL);
      return -1;
   }
   for (unsigned i = 0; i < fb.nr_cbufs; ++i)
      if (draw->color[i] && !draw->color[i]->dodge_owed) texture_written(draw->color[i]);
   if (draw->depth) texture_written(draw->depth);
   state_framebuffer(device, &fb, primary_layout);""")
    change(clear, "   state_framebuffer(device, &fb, mask == 1 && dodge_primary_layout(device, draw, &fb));",
           """   bool primary = mask == 1 && dodge_primary_layout(device, draw, &fb);
   if (!dodge_prepare_colors(device, draw, &fb, primary, why, why_size)) {
      for (unsigned i = 0; i < fb.nr_cbufs; ++i)
         pipe_resource_reference(&fb.cbufs[i].texture, NULL);
      pipe_resource_reference(&fb.zsbuf.texture, NULL);
      return -1;
   }
   state_framebuffer(device, &fb, primary);""")
    change(clear, "      if (!t || !t->dodge_needs_zero) continue;",
           """      /* Only the omitted second attachment can still lack backing. */
      if (!t || !t->dodge_needs_zero || t->dodge_owed) continue;""")
