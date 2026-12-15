/* Stand-in for Gallium: check the exact calls that a validated vertex
 * stage makes, including removal of stale sampler/view state. */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
enum { MESA_SHADER_VERTEX = 1, RWA_MAX_TEXTURES = 16, PIPE_MAX_CONSTANT_BUFFERS = 32 };
struct pipe_sampler_view;
struct pipe_constant_buffer {
   void *buffer;
   unsigned buffer_offset, buffer_size;
   const void *user_buffer;
};
struct pipe_context {
   void (*set_constant_buffer)(struct pipe_context *, unsigned, unsigned, const struct pipe_constant_buffer *);
};
struct rwa_device { struct pipe_context *pipe; };
struct air_resource { unsigned index, slot; bool const_win; };
struct rwa_buffer { void *res; size_t size; };
static unsigned calls, errors;
static struct pipe_context ctx;

static void
constant(struct pipe_context *p, unsigned stage, unsigned slot, const struct pipe_constant_buffer *cb)
{
   if (p != &ctx || stage != MESA_SHADER_VERTEX || slot != 7 - calls || cb->user_buffer ||
       cb->buffer != p || cb->buffer_offset != calls * 16 || cb->buffer_size != 512 - calls * 16)
      errors++;
   calls++;
}

static void
state_views(struct rwa_device *d, unsigned stage, unsigned n, struct pipe_sampler_view **views)
{
   if (d->pipe != &ctx || stage != MESA_SHADER_VERTEX || n || !views || calls != 4) errors++;
   calls++;
}

static void
state_samplers(struct rwa_device *d, unsigned stage, unsigned n, void **samplers)
{
   if (d->pipe != &ctx || stage != MESA_SHADER_VERTEX || n || !samplers || calls != 5) errors++;
   calls++;
}

#include "../userland/dodge_bindings.inc"

int main(void)
{
   ctx.set_constant_buffer = constant;
   struct rwa_device device = {&ctx};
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
   puts("A830 bindings: offsets, slots, stale state and fallback checks passed");
   return 0;
}
