/* One scratch set per invocation of -commit (including recursive commits).
 * Every draw still sees 32 clean slots per array and fills its own bindings.
 * Only the previous draw's write bounds can justify a shorter clear. */
#ifndef DODGE_DRAW_SLOTS_H
#define DODGE_DRAW_SLOTS_H
#include <stdbool.h>
#include <string.h>

struct dodge_draw_slots {
	struct rwa_buffer *vertex_buffers[RW_MAX_BUFFERS], *fragment_buffers[RW_MAX_BUFFERS];
	struct rwa_vertex_stream vertex_streams[RW_MAX_BUFFERS];
	struct rwa_texture *fragment_textures[RW_MAX_BUFFERS], *vertex_textures[RW_MAX_BUFFERS];
	struct rwa_sampler *fragment_samplers[RW_MAX_BUFFERS], *vertex_samplers[RW_MAX_BUFFERS];
	struct rwa_buffer_bind vertex_table[RW_MAX_BUFFERS], fragment_table[RW_MAX_BUFFERS];
};

struct dodge_draw_scratch {
	bool short_clear;
	struct dodge_draw_slots slots;
};

static inline void
dodge_clean_slots(struct dodge_draw_scratch *scratch, bool enabled, unsigned vertex, unsigned fragment,
    unsigned textures, unsigned samplers, unsigned vertex_textures, unsigned vertex_samplers)
{
	struct dodge_draw_slots *s = &scratch->slots;
	if (!enabled || !scratch->short_clear) {
		memset(s, 0, sizeof(*s));
	} else {
#define DODGE_CLEAN(field) memset(s->field, 0, 8 * sizeof(s->field[0]))
		DODGE_CLEAN(vertex_buffers);
		DODGE_CLEAN(fragment_buffers);
		DODGE_CLEAN(vertex_streams);
		DODGE_CLEAN(fragment_textures);
		DODGE_CLEAN(vertex_textures);
		DODGE_CLEAN(fragment_samplers);
		DODGE_CLEAN(vertex_samplers);
		DODGE_CLEAN(vertex_table);
		DODGE_CLEAN(fragment_table);
#undef DODGE_CLEAN
	}
	scratch->short_clear = enabled && vertex <= 8 && fragment <= 8 && textures <= 8 &&
	    samplers <= 8 && vertex_textures <= 8 && vertex_samplers <= 8;
}
#endif
