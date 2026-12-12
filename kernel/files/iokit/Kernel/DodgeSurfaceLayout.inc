/* Included before surfaceCreate(), after alignUp() and dictNumber().
 * R10: backboardd rejected two 360 x 792 surfaces with 1440-byte rows.
 * A newly allocated image can have padding. An existing allocation cannot
 * be reinterpreted at a different pitch, even when its length is sufficient.
 */
extern "C" bool platform_is_dodge(void);

static bool
dodge_ui_image(uint32_t width, uint32_t height, uint32_t row)
{
	if (!((width == 360 && height == 792) || (width == 792 && height == 360)) ||
	    row != width * 4 || !platform_is_dodge()) return false;
	uint32_t scale = 0;
	return PE_parse_boot_argn("dodge_ui_scale", &scale, sizeof(scale)) && scale == 4;
}

static uint32_t
dodge_ui_pitch(uint32_t row, uint32_t height, uint32_t format, uint32_t bytes,
    uint32_t elementWidth, uint32_t elementHeight, uint32_t offset, uint32_t planes,
    uint32_t slices, uint32_t allocation, bool own)
{
	if (!own || planes || offset || slices > 1 || bytes != 4 || elementWidth != 1 ||
	    elementHeight != 1 || (format != FOURCC('B', 'G', 'R', 'A') &&
	    format != FOURCC('R', 'G', 'B', 'A') && format != FOURCC('l', '1', '0', 'r'))) return row;
	const uint64_t packed = (uint64_t)row * height;
	if (packed > MINISURF_MAX_ALLOC || (allocation &&
	    (allocation < packed || allocation > alignUp(packed, (uint32_t)PAGE_SIZE)))) return row;
	return alignUp(row, MINISURF_ROW_ALIGN);
}
