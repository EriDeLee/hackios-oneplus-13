/* The capture graph owns the pixel buffer. Resolve its active planes
 * once, after locking, before any worker sees an address. */
struct render_job {
	const struct isp *isp;
	const struct annibale_camera_frame *f;
	const uint8_t *raw;
	uint32_t format, width, height, pieces;
	bool still, failed;
	uint8_t *base[2];
	size_t stride[2];
};

static bool
dodge_pixel_shape(CVPixelBufferRef pb, uint32_t pf, uint32_t w, uint32_t h)
{
	return w && h && w <= 8192 && h <= 8192 && CVPixelBufferGetWidth(pb) == w &&
	    CVPixelBufferGetHeight(pb) == h && CVPixelBufferGetPixelFormatType(pb) == pf &&
	    (pf == PF_BGRA || pf == PF_420F || pf == PF_420V ||
	     pf == PF_X420 || pf == PF_XF20 || pf == PF_X422);
}

static bool
dodge_pixel_planes(CVPixelBufferRef pb, struct render_job *j)
{
	uint32_t pf = j->format, w = j->width, h = j->height;
	bool bgra = pf == PF_BGRA, wide = pf == PF_X420 || pf == PF_XF20 || pf == PF_X422;
	if (!dodge_pixel_shape(pb, pf, w, h) || !!CVPixelBufferIsPlanar(pb) == bgra ||
	    CVPixelBufferGetPlaneCount(pb) != (bgra ? 0u : 2u)) return false;
	size_t available = CVPixelBufferGetDataSize(pb);
	uintptr_t first[2], limit[2];
	for (unsigned p = 0; p < (bgra ? 1u : 2u); ++p) {
		size_t columns = p ? (w + 1) / 2 : w;
		size_t rows = p && pf != PF_X422 ? (h + 1) / 2 : h;
		size_t bytes = columns * (bgra ? 4 : p ? 2 : 1) * (wide ? 2 : 1);
		if (!bgra && (CVPixelBufferGetWidthOfPlane(pb, p) != columns ||
		    CVPixelBufferGetHeightOfPlane(pb, p) != rows)) return false;
		j->base[p] = bgra ? CVPixelBufferGetBaseAddress(pb) : CVPixelBufferGetBaseAddressOfPlane(pb, p);
		size_t stride = bgra ? CVPixelBufferGetBytesPerRow(pb) : CVPixelBufferGetBytesPerRowOfPlane(pb, p);
		first[p] = (uintptr_t)j->base[p];
		if (!first[p] || stride < bytes || (wide && ((first[p] | stride) & 1)) ||
		    available < bytes || (rows - 1) > (available - bytes) / stride) return false;
		size_t span = (rows - 1) * stride + bytes;
		if (first[p] > UINTPTR_MAX - span) return false;
		limit[p] = first[p] + span;
		available -= span;
		j->stride[p] = stride;
	}
	return bgra || limit[0] <= first[1] || limit[1] <= first[0];
}

static void
render_piece(void *context, size_t i)
{
	struct render_job *j = context;
	/* Partition pairs, including the last single row of an odd height.
	 * Each worker owns whole chroma rows even if scheduled out of order. */
	uint32_t pairs = (j->height + 1) / 2;
	uint32_t first = 2 * (uint32_t)(i * pairs / j->pieces);
	uint32_t end = i + 1 == j->pieces ? j->height : 2 * (uint32_t)((i + 1) * pairs / j->pieces);
	if (first >= end) return;
	bool video = j->format == PF_420V || j->format == PF_X420 || j->format == PF_X422;
	bool ok;
	if (j->format == PF_BGRA) {
		ok = isp_render_bgra(j->isp, j->f, j->raw, j->base[0], j->stride[0],
		    j->width, j->height, first, end);
	} else {
		ok = (j->still ? isp_render_still_nv12 : isp_render_nv12)(j->isp, j->f, j->raw,
		    j->base[0], j->stride[0], j->base[1], j->stride[1], j->width, j->height, first, end, video);
	}
	if (!ok) {
		__atomic_store_n(&j->failed, true, __ATOMIC_RELAXED);
		return;
	}
	/* Expand independent preview rows while hot. Stills need 8-bit means
	 * first. In x422 the doubled UV rows can overwrite a neighbour's
	 * source; do those only after all workers finish, in descending order. */
	if (!j->still && (j->format == PF_X420 || j->format == PF_XF20 || j->format == PF_X422)) {
		isp_expand_10bit_plane(j->base[0] + first * j->stride[0], j->stride[0], j->width, end - first, false);
		if (j->format != PF_X422)
			isp_expand_10bit_plane(j->base[1] + (first / 2) * j->stride[1], j->stride[1],
			    (j->width + 1) & ~1u, (end - first + 1) / 2, false);
	}
}

static void
dodge_finish_planes(const struct render_job *j)
{
	if (j->format != PF_X420 && j->format != PF_XF20 && j->format != PF_X422) return;
	if (j->still)
		isp_expand_10bit_plane(j->base[0], j->stride[0], j->width, j->height, false);
	if (j->still || j->format == PF_X422)
		isp_expand_10bit_plane(j->base[1], j->stride[1], (j->width + 1) & ~1u,
		    j->format == PF_X422 ? j->height : (j->height + 1) / 2, j->format == PF_X422);
}
