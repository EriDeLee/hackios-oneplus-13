/* Exercise the AIR state selector against a recording Gallium context. */
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>

#define ARRAY_SIZE(a) (sizeof(a) / sizeof(*(a)))
enum { PIPE_FACE_NONE, PIPE_FACE_FRONT, PIPE_FACE_BACK };
struct pipe_rasterizer_state {
	unsigned cull_face, front_ccw, scissor, clip_halfz, clip_plane_enable, multisample;
};
struct pipe_context {
	void *(*create_rasterizer_state)(struct pipe_context *, const struct pipe_rasterizer_state *);
	void (*bind_rasterizer_state)(struct pipe_context *, void *);
	void (*delete_rasterizer_state)(struct pipe_context *, void *);
};
struct rwa_device { struct pipe_context *pipe; };
struct rwa_render {
	struct rwa_device *device;
	struct pipe_rasterizer_state dodge_raster;
	void *rast, *rast_scissor, *dodge_faces[10];
};
struct rwa_draw { unsigned primitive, discard; const unsigned *scissor; };
#include "../userland/dodge_air_faces.inc"

static struct pipe_rasterizer_state states[12];
static void *bound;
static bool fail;
static unsigned created, released;

static void *
create(struct pipe_context *pipe, const struct pipe_rasterizer_state *state)
{
	assert(pipe && created < ARRAY_SIZE(states));
	if (fail) return NULL;
	states[created] = *state;
	return &states[created++];
}

static void
bind(struct pipe_context *pipe, void *state)
{
	assert(pipe);
	bound = state;
}

static void
release(struct pipe_context *pipe, void *state)
{
	assert(pipe && !bound);
	unsigned index = (unsigned)((struct pipe_rasterizer_state *)state - states);
	assert(index < created && !(released & (1u << index)));
	released |= 1u << index;
}

int
main(void)
{
	struct pipe_context pipe = {create, bind, release};
	struct rwa_device device = {&pipe};
	struct rwa_render render = {.device = &device,
	    .dodge_raster = {.clip_halfz = 1, .clip_plane_enable = 5, .multisample = 1}};
	render.rast = create(&pipe, &render.dodge_raster);
	struct pipe_rasterizer_state clip = render.dodge_raster;
	clip.scissor = 1;
	render.rast_scissor = create(&pipe, &clip);
	struct rwa_draw draw = {.primitive = 3, .discard = 1u << 17};
	fail = true;
	assert(!dodge_face_state(&render, &draw));
	fail = false;
	for (unsigned k = 0; k < 120; k++) {
		unsigned mode = k % 3, winding = k / 3 % 2, scissor = k / 6 % 2;
		draw.primitive = k / 12 % 5;
		draw.discard = (mode << 17) | (winding << 19) | (k >= 60 ? 0x1ffff : 0);
		draw.scissor = scissor ? &k : NULL;
		struct pipe_rasterizer_state *state = dodge_face_state(&render, &draw);
		assert(state && state == dodge_face_state(&render, &draw));
		assert(state->clip_halfz && state->clip_plane_enable == 5 && state->multisample);
		assert(state->scissor == scissor);
		assert(state->front_ccw == (draw.primitive >= 3 && winding));
		assert(state->cull_face == (draw.primitive >= 3 ? mode : PIPE_FACE_NONE));
		bind(&pipe, state);
	}
	assert(created == ARRAY_SIZE(states));
	draw.discard = 3u << 17;
	assert(!dodge_face_state(&render, &draw));
	dodge_release_faces(&render, &pipe);
	assert(released == 0xfff && !bound);
	return 0;
}
