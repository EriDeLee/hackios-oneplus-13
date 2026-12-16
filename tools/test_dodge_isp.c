/* Exercise the compiled camera ISP with synthetic RGGB cells, not a
 * substitute capture source. On macOS also use real CoreVideo buffers. */
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <CoreVideo/CoreVideo.h>
#include <dispatch/dispatch.h>
#include "camera_isp.h"

#define PF_BGRA 0x42475241u
#define PF_420F 0x34323066u
#define PF_420V 0x34323076u
#define PF_X420 0x78343230u
#define PF_XF20 0x78663230u
#define PF_X422 0x78343232u
#include "../userland/dodge_camera_render.inc"

static const struct annibale_camera_frame frame = {
	.width = 1984, .height = 1488, .stride = 2480, .format = 1, .black = 64,
	.sensor = 1, .exposure_lines = 1000, .gain = 1, .gain_unity = 1,
};
static uint8_t raw[2480 * 1488];
static struct isp isp;

static void fill(unsigned r, unsigned g, unsigned b, bool ramp)
{
	for (unsigned y = 0; y < frame.height; y++) {
		for (unsigned x = 0; x < frame.width; x += 4) {
			uint8_t *p = raw + frame.stride * y + x / 4 * 5;
			p[4] = 0;
			for (unsigned k = 0; k < 4; k++) {
				unsigned v = y & 1 ? (k & 1 ? b : g) : (k & 1 ? g : r);
				if (ramp) v = (v + 7 * (x + k) + 13 * y) & 1023;
				p[k] = (uint8_t)(v >> 2);
				p[4] |= (v & 3u) << (2 * k);
			}
		}
	}
}

static void solid(uint32_t format, unsigned y, unsigned cb, unsigned cr, unsigned rgb)
{
	CVPixelBufferRef pb = NULL;
	assert(CVPixelBufferCreate(NULL, 320, 240, format, NULL, &pb) == kCVReturnSuccess && pb);
	struct render_job j = { .isp = &isp, .f = &frame, .raw = raw, .format = format,
	    .width = 320, .height = 240, .pieces = 24 };
	assert(CVPixelBufferLockBaseAddress(pb, 0) == kCVReturnSuccess && dodge_pixel_planes(pb, &j));
	assert(!dodge_pixel_shape(pb, format, 321, 240));
	dispatch_apply_f(j.pieces, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), &j, render_piece);
	assert(!j.failed);
	for (unsigned row = 0; row < j.height; ++row) {
		const uint8_t *p = j.base[0] + row * j.stride[0];
		for (unsigned x = 0; x < j.width; ++x) {
			if (format == PF_BGRA) {
				assert(p[4*x] == (rgb & 255) && p[4*x+1] == ((rgb >> 8) & 255));
				assert(p[4*x+2] == (rgb >> 16) && p[4*x+3] == 255);
			} else {
				assert(p[x] == y);
				assert(j.base[1][(row / 2) * j.stride[1] + x] == (x & 1 ? cr : cb));
			}
		}
	}
	assert(CVPixelBufferUnlockBaseAddress(pb, 0) == kCVReturnSuccess);
	CVPixelBufferRelease(pb);
}

/* Compare parallel slice expansion with one complete 8-bit render. Also
 * cover non-vector tails, odd last rows and the x422 source/dest overlap. */
static void expand(uint32_t pf, unsigned w, unsigned h, bool still)
{
	unsigned cw = (w + 1) & ~1u, rows = pf == PF_X422 ? h : (h + 1) / 2;
	size_t ys = 2 * cw + 34, cs = 2 * cw + 18;
	size_t bytes = ys * h + cs * rows;
	uint8_t *ref = malloc(bytes), *data = malloc(bytes);
	assert(ref && data);
	memset(ref, 0xa7, bytes);
	memset(data, 0xa7, bytes);
	assert((still ? isp_render_still_nv12 : isp_render_nv12)(&isp, &frame, raw,
	    ref, ys, ref + h * ys, cs, w, h, 0, h, pf != PF_XF20));
	struct render_job j = { .isp = &isp, .f = &frame, .raw = raw, .format = pf,
	    .width = w, .height = h, .pieces = still ? 2 : 24, .still = still,
	    .base = { data, data + h * ys }, .stride = { ys, cs } };
	dispatch_apply_f(j.pieces, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), &j, render_piece);
	assert(!j.failed);
	dodge_finish_planes(&j);
	for (unsigned p = 0; p < 2; ++p) {
		unsigned n = p ? cw : w, lines = p ? rows : h;
		const uint8_t *base = p ? ref + h * ys : ref;
		for (unsigned row = 0; row < lines; ++row) {
			const uint8_t *want = base + (p && pf == PF_X422 ? row / 2 : row) * j.stride[p];
			const uint8_t *got = j.base[p] + row * j.stride[p];
			for (unsigned x = 0; x < n; ++x)
				assert(!got[2*x] && got[2*x+1] == want[x]);
			for (size_t x = 2 * n; x < j.stride[p]; ++x) assert(got[x] == 0xa7);
		}
	}
	free(data);
	free(ref);
}

int main(void)
{
	struct isp_stats stats;
	isp_init(&isp);
	fill(63, 64, 0, false);
	isp_measure(&isp, &frame, raw, &stats);
	assert(stats.cells == 46128 && stats.hist[0] == stats.cells && !stats.mean[0] && !stats.mean[1] && !stats.mean[2]);
	solid(PF_420F, 0, 128, 128, 0);
	solid(PF_420V, 16, 128, 128, 0);
	fill(1023, 1023, 1023, false);
	solid(PF_420F, 255, 128, 128, 0);
	solid(PF_420V, 235, 128, 128, 0);
	fill(1023, 64, 64, false);
	solid(PF_BGRA, 0, 0, 0, 0xff0000);
	solid(PF_420F, 76, 85, 255, 0);
	solid(PF_420V, 81, 90, 240, 0);
	fill(64, 64, 1023, false);
	solid(PF_BGRA, 0, 0, 0, 0x0000ff);
	fill(135, 206, 348, false);
	isp_measure(&isp, &frame, raw, &stats);
	assert(stats.mean[0] == 71 && stats.mean[1] == 142 && stats.mean[2] == 284);
	for (int i = 0; i < 80; ++i) isp_awb(&isp, &stats);
	assert(fabsf(isp.wb[0] - 2) < 0.001f && fabsf(isp.wb[2] - 0.5f) < 0.001f);
	fill(121, 348, 791, true);
	expand(PF_X420, 1984, 1488, true);
	expand(PF_XF20, 1920, 1080, false);
	expand(PF_X422, 1280, 720, false);
	isp.zoom = 2.5f;
	const uint32_t formats[] = { PF_X420, PF_XF20, PF_X422 };
	for (unsigned i = 0; i < 3; ++i) {
		expand(formats[i], 317, 241, false);
		expand(formats[i], 65, 17, true);
		expand(formats[i], 15, 3, false);
	}
	isp_destroy(&isp);
	puts("PJZ110 ISP: RAW10 levels, WB, CoreVideo BGRA/420f/420v and 12 split 10-bit layouts passed");
	return 0;
}
