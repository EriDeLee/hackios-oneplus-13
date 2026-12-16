/* The .402 board owner, not a user-supplied register file, selects
 * the sensor. Enumeration only opens the node and queries its identity.
 * No sensor power-up until the native capture worker requests a frame. */
static int
camera_native_open(uint32_t sensor, struct annibale_camera_profile *profile)
{
	if (sensor != 1 || !profile) {
		errno = ENOTSUP;
		return -1;
	}
	int device = -1;
	for (unsigned attempt = 0; attempt < 20; ++attempt) {
		device = open(ANNIBALE_CAMERA_DEVICE, O_RDONLY | O_CLOEXEC);
		if (device >= 0 || errno != EBUSY) break;
		usleep(25000);
	}
	if (device < 0) return -1;
	struct annibale_camera_info info = {0};
	if (ioctl(device, CAMIOC_G_INFO, &info) != 0 || info.wide_chip_id != 0x9186 ||
	    info.wide_slave != 0x1a || info.active_sensor != 1 || info.csid_hw_ver != 0x30000004 ||
	    info.ife_hw_ver != 0x20050000 || !(info.flags & (1u << 8)) ||
	    !(info.flags & ANNIBALE_CAM_INFO_FLAG_WIDE_DETECTED) ||
	    !(info.flags & ANNIBALE_CAM_INFO_FLAG_NATIVE_PROFILE) ||
	    (info.flags & (ANNIBALE_CAM_INFO_FLAG_TPG_FALLBACK | ANNIBALE_CAM_INFO_FLAG_SMMU_BYPASS))) {
		close(device);
		errno = ENXIO;
		return -1;
	}
	*profile = (struct annibale_camera_profile){
		.magic = "PJZ1M007", .bytes = sizeof(*profile), .sensor = 1, .mode = 7,
		.width = 1984, .height = 1488, .stride = 2480, .bayer = 0,
		.lane_assign = 0x210, .lane_count = 3, .settle_count = 63,
		.virtual_channel = 0, .data_type = 0x2b, .output_pixel_clock = 205710000,
		.line_length = 14976, .frame_length = 2380, .fps_milli = 24000,
	};
	return device;
}

/* The writer reports addresses in 256-byte units. Only the two translated
 * mode-7 slots may reach the ISP; never advance on a skipped/repeated id. */
static bool
dodge_capture_order(const struct annibale_camera_capture *c, uint32_t previous, uint64_t stamp)
{
	return c->state == ANNIBALE_CAM_CAPTURE_STREAMING && (c->buf_done & 2u) &&
	    previous < 1440 && c->sequence == previous + 1u && c->time > stamp &&
	    c->consumed_addr == 0x400000u + (previous & 1u) * 0x8000u;
}

static bool
dodge_frame_layout(const struct annibale_camera_frame *frame)
{
	return frame->black == 64 && !frame->pd_flags && !frame->pd_bytes && !frame->pd_width &&
	    !frame->pd_height && !frame->pd_stride && frame->focus == ANNIBALE_CAMERA_NO_FOCUS &&
	    frame->exposure_lines == 1000 && frame->line_ns == 1000000000u / (2380u * 24u) &&
	    frame->gain == 1 && frame->gain_unity == 1 && frame->gain_max == 1 &&
	    frame->frame_lines == 2380 && frame->frame_lines_min == 2380 && frame->frame_lines_max == 2380;
}

/* Mode 7 has no phase-detection stream. The fixed .402 integration and
 * gain remain in the sensor. Use only the software ISP's digital gain. */
static void
dodge_isp_meter(struct isp *isp, const struct isp_stats *s, uint32_t black)
{
	if (!s->cells || !isfinite(s->key) || !isfinite(s->bright) ||
	    !isfinite(isp->bias) || black >= 1023 || isp->bias <= 0) return;
	double white = 1023 - black;
	double target = 0.18 * white * isp->bias / fmax(1, s->key);
	if (s->bright > 0) target = fmin(target, 0.95 * white / s->bright);
	target = fmin(4, fmax(0.25, target));
	isp->digital += (float)((target - isp->digital) * 0.25);
}

static void
dodge_camera_note(const char *kind, uint64_t seq, uint32_t w, uint32_t h)
{
	char msg[128];
	int n = snprintf(msg, sizeof(msg), "dodge: media mode7 v2 %s %llu %u %u",
	    kind, (unsigned long long)seq, w, h);
	if (n > 0 && (size_t)n < sizeof(msg))
		sysctlbyname("kern.annibale.say", NULL, NULL, msg, (size_t)n + 1);
}
