#include <stddef.h>
#include <stdio.h>
#define RW_MAX_BUFFERS 32
struct rwa_vertex_stream { struct rwa_buffer *buffer; size_t offset; };
struct rwa_buffer_bind { struct rwa_buffer *buffer; size_t offset; };
#include "../userland/dodge_draw_slots.h"

int main(void)
{
	struct dodge_draw_scratch scratch;
	struct dodge_draw_slots *s = &scratch.slots;
	static const struct dodge_draw_slots empty = {0};
	memset(s, 0xa5, sizeof(*s));
	scratch.short_clear = false;
	unsigned seed = 13, compact = 0;
	for (unsigned row = 0; row < 65536; row++) {
		unsigned n[6];
		for (unsigned i = 0; i < 6; i++) {
			seed = seed * 1664525u + 1013904223u;
			n[i] = (seed >> 16) % (row & 1 ? 9 : 33);
		}
		bool enabled = (row % 37) != 0;
		compact += enabled && scratch.short_clear;
		dodge_clean_slots(&scratch, enabled, n[0], n[1], n[2], n[3], n[4], n[5]);
		/* Even the unused tails and all stream/argument holes must be
		 * indistinguishable from independent full-size zeroed tables. */
		if (memcmp(&empty, s, sizeof(*s))) return 1;
#define DIRTY(field, count) memset(s->field, 0xa5, n[count] * sizeof(s->field[0]))
		DIRTY(vertex_buffers, 0);
		DIRTY(vertex_table, 0);
		DIRTY(vertex_streams, 0);
		DIRTY(fragment_buffers, 1);
		DIRTY(fragment_table, 1);
		DIRTY(fragment_textures, 2);
		DIRTY(fragment_samplers, 3);
		DIRTY(vertex_textures, 4);
		DIRTY(vertex_samplers, 5);
#undef DIRTY
	}
	if (compact < 30000 || compact > 34000) return 2;
	printf("Metal: 65536 independent binding transitions, %u short clears\n", compact);
	return 0;
}
