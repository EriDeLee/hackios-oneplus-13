/* Stand-in for Gallium: check the exact calls that a validated vertex
 * stage makes, including removal of stale sampler/view state. */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
enum { MESA_SHADER_VERTEX = 1, MESA_SHADER_FRAGMENT, RWA_MAX_TEXTURES = 16, PIPE_MAX_CONSTANT_BUFFERS = 32 };
enum { AIR_RESOURCE_CONSTANT_BUFFER, AIR_RESOURCE_TEXTURE, AIR_RESOURCE_SAMPLER, DODGE_READ };
struct pipe_sampler_view { unsigned tag; };
struct pipe_constant_buffer {
   void *buffer;
   unsigned buffer_offset, buffer_size;
   const void *user_buffer;
};
struct pipe_context {
   void (*set_constant_buffer)(struct pipe_context *, unsigned, unsigned, const struct pipe_constant_buffer *);
};
struct rwa_device { struct pipe_context *pipe; void *dodge_access; };
struct air_resource { unsigned index, slot, kind, argbuf_set; bool const_win, inline_sampler, unused; };
struct air_shader_info { unsigned const_win_size, num_resources; struct air_resource *resources; };
struct rwa_texture { struct pipe_sampler_view *view; void *chroma; };
struct rwa_sampler { void *cso, *cso_compare; bool cubic; };
struct rwa_bindings {
   unsigned texture_count, sampler_count;
   struct rwa_texture **textures;
   struct rwa_sampler **samplers;
};
struct rwa_buffer { void *res; size_t size; };
static unsigned calls, errors;
static struct pipe_context ctx;
static struct pipe_sampler_view view;
static unsigned fallback, normal, shadow, checked, observed;

static void
constant(struct pipe_context *p, unsigned stage, unsigned slot, const struct pipe_constant_buffer *cb)
{
   if (stage == MESA_SHADER_FRAGMENT) {
      if (slot != 2 || cb->buffer != p || calls != 1) errors++;
      calls++;
      return;
   }
   if (p != &ctx || stage != MESA_SHADER_VERTEX || slot != 7 - calls || cb->user_buffer ||
       cb->buffer != p || cb->buffer_offset != calls * 16 || cb->buffer_size != 512 - calls * 16)
      errors++;
   calls++;
}

static void
state_views(struct rwa_device *d, unsigned stage, unsigned n, struct pipe_sampler_view **views)
{
   if (stage == MESA_SHADER_FRAGMENT) {
      if (n != 4 || calls != 2 || views[0] || views[1] || views[2] || views[3] != &view) errors++;
      calls++;
      return;
   }
   if (d->pipe != &ctx || stage != MESA_SHADER_VERTEX || n || !views || calls != 4) errors++;
   calls++;
}

static void
state_samplers(struct rwa_device *d, unsigned stage, unsigned n, void **samplers)
{
   if (stage == MESA_SHADER_FRAGMENT) {
      if (n != 4 || calls != 3 || samplers[0] != &shadow || samplers[1] != &fallback ||
          samplers[2] != &fallback || samplers[3] != &fallback) errors++;
      calls++;
      return;
   }
   if (d->pipe != &ctx || stage != MESA_SHADER_VERTEX || n || !samplers || calls != 5) errors++;
   calls++;
}

#include "../userland/dodge_bindings.inc"

static bool
texture_ensure_sampler_view(struct rwa_device *d, struct pipe_context *pipe, struct rwa_texture *t,
                            unsigned i, char *why, size_t len)
{
   if (pipe != d->pipe || i != 3 || calls || why || len) errors++;
   calls++;
   checked++;
   return !!t->view;
}

static void *default_sampler(struct rwa_device *d) { return d->pipe ? &fallback : NULL; }
static void dodge_texture_use(void *plan, struct rwa_texture *t, unsigned flags)
{
   if (plan != &ctx || t->view != &view || flags != DODGE_READ) errors++;
   observed++;
}
#define say(...) ((void)0)
#include "../userland/dodge_fragment.inc"

static int fragments(struct rwa_device *device)
{
   struct air_resource rs[] = {
      {.index=3, .kind=AIR_RESOURCE_TEXTURE, .argbuf_set=~0u},
      {.index=0, .kind=AIR_RESOURCE_SAMPLER, .argbuf_set=~0u},
      {.index=2, .slot=2, .kind=AIR_RESOURCE_CONSTANT_BUFFER, .argbuf_set=~0u},
   };
   struct air_shader_info info = {0, 3, rs};
   struct dodge_fragment_layout plan = dodge_fragment_layout(&info);
   struct rwa_texture image = {&view, NULL}, *images[] = {NULL, NULL, NULL, &image};
   struct rwa_sampler sampler = {&normal, &shadow, false}, *samplers[] = {&sampler};
   struct rwa_bindings bindings = {4, 1, images, samplers};
   struct dodge_stage stage = {.direct = true};
   struct rwa_buffer buf = {&ctx, 512};
   dodge_stage_buffer(&stage, rs + 2, &buf, 16);
   device->dodge_access = &ctx;
   calls = 0;
   if (!plan.valid || dodge_bind_fragment(device, &stage, plan, &bindings, true, NULL, 0) != 1 ||
       calls != 4 || observed != 1 || checked != 1 || errors) return 6;
   image.view = NULL;
   calls = 0;
   if (dodge_bind_fragment(device, &stage, plan, &bindings, false, NULL, 0) != -1 ||
       calls != 1 || checked != 2 || observed != 1 || errors) return 7;
   calls = 0;
   image.view = &view;
   for (unsigned i = 0; i < 4; ++i) {
      image.chroma = i == 0 ? &ctx : NULL;
      bindings.texture_count = i == 1 ? 3 : 4;
      bindings.sampler_count = i == 2 ? 0 : 1;
      sampler.cubic = i == 3;
      if (dodge_bind_fragment(device, &stage, plan, &bindings, true, NULL, 0) || calls || errors) return 8;
   }
   rs[0].index = 4;
   if (dodge_fragment_layout(&info).valid) return 9;
   rs[0].index = 3;
   rs[1].inline_sampler = true;
   if (dodge_fragment_layout(&info).valid) return 10;
   rs[1].inline_sampler = false;
   rs[2].argbuf_set = 1;
   if (dodge_fragment_layout(&info).valid) return 11;
   return 0;
}

int main(void)
{
   ctx.set_constant_buffer = constant;
   struct rwa_device device = {&ctx, NULL};
   struct rwa_buffer buf = {&ctx, 512};
   struct air_resource r = {0};
   struct dodge_stage stage = {.direct = true};
   for (unsigned i = 0; i < 4; i++) {
      r.index = i + 11;
      r.slot = 7 - i;
      dodge_stage_buffer(&stage, &r, &buf, 16 * i);
   }
   if (!stage.direct || calls) return 1;
   dodge_bind_constants(&device, &stage);
   if (errors || calls != 6) return 2;
   dodge_stage_buffer(&stage, &r, &buf, 0);
   if (stage.direct || stage.count != 4) return 3;
   for (unsigned i = 0; i < 512; i++) {
      stage = (struct dodge_stage){.direct = true};
      dodge_stage_buffer(&stage, &r, &buf, i);
      if (stage.direct != !(i % 16)) return 4;
   }
   for (unsigned i = 0; i < 7; i++) {
      buf = (struct rwa_buffer){&ctx, 512};
      r = (struct air_resource){0};
      size_t off = 0;
      if (i == 0) off = 512;
      if (i == 1) off = (size_t)UINT32_MAX + 1;
      if (i == 2) buf.size = (size_t)UINT32_MAX + 1;
      if (i == 3) buf.res = NULL;
      if (i == 4) r.index = PIPE_MAX_CONSTANT_BUFFERS;
      if (i == 5) r.slot = PIPE_MAX_CONSTANT_BUFFERS;
      if (i == 6) r.const_win = true;
      stage = (struct dodge_stage){.direct = true};
      dodge_stage_buffer(&stage, &r, &buf, off);
      if (stage.direct || stage.count || calls != 6) return 5;
   }
   int rc = fragments(&device);
   if (rc) return rc;
   puts("A830 bindings: vertex, compact fragments, stale state and fallback checks passed");
   return 0;
}
