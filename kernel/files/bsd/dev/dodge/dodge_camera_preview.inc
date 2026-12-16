/* Camera.app -> CMCapture worker -> read-only PJZ110 camera device.
 * One stream per diagnostic boot. Opening for discovery never streams.
 * All device calls and the idle watchdog share the camera mutex. */
#include <kern/thread_call.h>
static struct dc_video dc_session;
static const uint8_t *dc_session_sensor, *dc_session_phy;
static uint64_t dc_lease, dc_last_call, dc_opened;
static thread_call_t dc_expiry;
static int dc_owner;
static bool dc_spent;

static uint64_t
dc_us(void)
{
	uint64_t ns;
	absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
	return ns / 1000;
}

void dodge_camera_supply(bool ready);
void
dodge_camera_supply(bool ready)
{
	__atomic_store_n(&dc_lease, ready ? dc_us() + 8000000 : 0, __ATOMIC_RELEASE);
}

enum { DC_PREVIEW_FRAMES = 1440, DC_PREVIEW_US = 60000000, DC_PREVIEW_IDLE_US = 2000000 };

/* A pending timer cannot intervene while capture or read holds cam_lock.
 * Recheck at each ownership change, including after the writer wait. */
static uint64_t
dc_remaining(uint64_t now)
{
	uint64_t limit = __atomic_load_n(&dc_lease, __ATOMIC_ACQUIRE);
	if (now < dc_opened || now >= limit || now - dc_opened >= DC_PREVIEW_US) return 0;
	uint64_t left = DC_PREVIEW_US - (now - dc_opened);
	if (limit - now < left) left = limit - now;
	if (dc_last_call) {
		if (now < dc_last_call || now - dc_last_call >= DC_PREVIEW_IDLE_US) return 0;
		uint64_t idle = DC_PREVIEW_IDLE_US - (now - dc_last_call);
		if (idle < left) left = idle;
	}
	return left;
}

static bool
dc_preview_live(void)
{
	return dc_remaining(dc_us()) != 0;
}

static void
dc_stop_preview(void)
{
	thread_call_cancel(dc_expiry);
	if (!dc_session.powered) return;
	bool ok = dc_video_end(&dc_session);
	if (!ok) dc_session.failed = true;
	printf("dodge: preview stopped v1 %u %u %u %u\n", dc_session.frames, (unsigned)ok,
	    (unsigned)dc_session.failed, (unsigned)dc_board_held);
}

static bool
dc_timer(void)
{
	uint64_t deadline, left = dc_remaining(dc_us());
	if (!left) return false;
	unsigned ms = left < 500000 ? (unsigned)((left + 999) / 1000) : 500;
	clock_interval_to_deadline(ms, NSEC_PER_MSEC, &deadline);
	thread_call_enter_delayed(dc_expiry, deadline);
	return true;
}

static void
dc_expire(thread_call_param_t unused0 __unused, thread_call_param_t unused1 __unused)
{
	lck_mtx_lock(cam_lock);
	if (dc_session.powered && !dc_timer()) dc_stop_preview();
	lck_mtx_unlock(cam_lock);
}

static int
dc_open(dev_t dev __unused, int flags __unused, int type __unused, struct proc *p)
{
	char who[32] = {0};
	proc_selfname(who, sizeof(who));
	if (!p || (strcmp(who, "cameracaptured") && strcmp(who, "mediaserverd"))) return ENXIO;
	lck_mtx_lock(cam_lock);
	int err = dc_owner || dc_board_held ? EBUSY : 0;
	if (!err) dc_owner = proc_pid(p);
	lck_mtx_unlock(cam_lock);
	return err;
}

static int
dc_close(dev_t dev __unused, int flags __unused, int type __unused, struct proc *p __unused)
{
	lck_mtx_lock(cam_lock);
	dc_stop_preview();
	dc_owner = 0;
	lck_mtx_unlock(cam_lock);
	return 0;
}

static int
dc_capture(struct annibale_camera_capture *out)
{
	struct dc_video *v = &dc_session;
	if (v->running && !dc_preview_live()) goto fail;
	if (v->readable) return EBUSY;
	if (!v->running) {
		if (dc_spent) return ENXIO;
		uint64_t now = dc_us();
		if (now >= __atomic_load_n(&dc_lease, __ATOMIC_ACQUIRE)) return EAGAIN;
		dc_spent = true;
		dc_opened = now;
		dc_last_call = 0;
		if (!dc_video_begin(v, dc_session_sensor, dc_session_phy)) goto fail;
	}
	if (!dc_preview_live() || v->frames >= DC_PREVIEW_FRAMES ||
	    !dc_video_take(v, v->frames + 1 < DC_PREVIEW_FRAMES, dc_preview_live) ||
	    !dc_preview_live()) goto fail;
	dc_last_call = dc_us();
	if (!dc_timer()) goto fail;
	bzero(out, sizeof(*out));
	out->state = ANNIBALE_CAM_CAPTURE_STREAMING;
	out->flags = ANNIBALE_CAM_CAPTURE_BUF_DONE | ANNIBALE_CAM_CAPTURE_ADDR_MATCH;
	out->buf_done = v->writer.buf;
	out->consumed_addr = v->writer.consumed;
	out->rx_irq = v->writer.rx;
	out->path_irq = v->writer.path;
	out->width = DC_RAW_WIDTH;
	out->height = DC_RAW_HEIGHT;
	out->stride = DC_RAW_STRIDE;
	out->bytes = DC_RAW_BYTES;
	out->sequence = v->frames;
	out->time = v->stamp;
	return 0;
fail:
	v->failed = true;
	dc_stop_preview();
	return EIO;
}

static int
dc_ioctl(dev_t dev __unused, u_long cmd, caddr_t data, int flags __unused, struct proc *p)
{
	if (!data || !p) return EINVAL;
	int err = 0;
	lck_mtx_lock(cam_lock);
	if (!dc_owner || dc_owner != proc_pid(p)) err = ENXIO;
	else if (cmd == CAMIOC_G_INFO) {
		struct annibale_camera_info *info = (struct annibale_camera_info *)data;
		bzero(info, sizeof(*info));
		info->flags = ANNIBALE_CAM_INFO_FLAG_WIDE_DETECTED | ANNIBALE_CAM_INFO_FLAG_NATIVE_PROFILE | (1u << 8);
		info->wide_chip_id = 0x9186;
		info->wide_slave = 0x1a;
		info->active_sensor = 1;
		info->smmu_slot = cam_smmu_slot;
		info->csid_hw_ver = 0x30000004;
		info->ife_hw_ver = 0x20050000;
	} else if (cmd == CAMIOC_CAPTURE) err = dc_capture((struct annibale_camera_capture *)data);
	else err = ENOTTY;
	lck_mtx_unlock(cam_lock);
	return err;
}

static int
dc_read_frame(dev_t dev __unused, struct uio *uio, int flags __unused)
{
	struct dc_video *v = &dc_session;
	struct annibale_camera_frame frame;
	int err = 0;
	lck_mtx_lock(cam_lock);
	if (!dc_owner || dc_owner != proc_selfpid() || !v->running || !v->readable ||
	    v->ready > 1 || v->ready == v->queued) err = EAGAIN;
	else if (!dc_preview_live()) {
		v->failed = true;
		dc_stop_preview();
		err = EIO;
	} else if (uio_resid(uio) != (user_ssize_t)(sizeof(frame) + DC_RAW_BYTES)) err = EINVAL;
	else {
		bzero(&frame, sizeof(frame));
		memcpy(frame.magic, ANNIBALE_CAMERA_MAGIC, sizeof(frame.magic));
		frame.header_bytes = sizeof(frame);
		frame.width = DC_RAW_WIDTH;
		frame.height = DC_RAW_HEIGHT;
		frame.stride = DC_RAW_STRIDE;
		frame.format = 1;
		frame.bayer = 0;
		frame.black = 64;
		frame.sequence = v->frames;
		frame.time = v->stamp;
		frame.sensor = 1;
		frame.focus = ANNIBALE_CAMERA_NO_FOCUS;
		frame.exposure_lines = 1000;
		frame.line_ns = 1000000000u / (2380u * 24u);
		frame.gain = frame.gain_unity = frame.gain_max = 1;
		frame.frame_lines = frame.frame_lines_min = frame.frame_lines_max = 2380;
		err = uiomove((caddr_t)&frame, sizeof(frame), uio);
		if (!err && !dc_preview_live()) err = EIO;
		if (!err) err = uiomove((caddr_t)(cam_region_vbase + v->ready * DC_RAW_SLOT), DC_RAW_BYTES, uio);
		if (!dc_video_return(v) || err || !dc_preview_live()) {
			v->failed = true;
			dc_stop_preview();
			if (!err) err = EIO;
		} else if (v->frames == DC_PREVIEW_FRAMES) {
			dc_stop_preview();
			if (v->failed) err = EIO;
		}
	}
	lck_mtx_unlock(cam_lock);
	return err;
}

static const struct cdevsw dc_cdev = {
	.d_open = dc_open, .d_close = dc_close, .d_read = dc_read_frame, .d_write = eno_rdwrt,
	.d_ioctl = dc_ioctl, .d_stop = eno_stop, .d_reset = eno_reset, .d_select = eno_select,
	.d_mmap = eno_mmap, .d_strategy = eno_strat, .d_type = 0
};

static void
dc_publish(const uint8_t *sensor, const uint8_t *phy)
{
	if (!sensor || !phy || dc_board_held || !cam_region_alloc()) return;
	cam_lock_grp = lck_grp_alloc_init("dodge-camera", LCK_GRP_ATTR_NULL);
	if (!cam_lock_grp) return;
	cam_lock = lck_mtx_alloc_init(cam_lock_grp, LCK_ATTR_NULL);
	if (!cam_lock) return;
	dc_expiry = thread_call_allocate(dc_expire, NULL);
	if (!dc_expiry) return;
	dc_session_sensor = sensor;
	dc_session_phy = phy;
	int major = cdevsw_add(-1, &dc_cdev);
	if (major >= 0 && devfs_make_node(makedev(major, 0), DEVFS_CHAR, UID_ROOT, GID_WHEEL,
	    0444, "annibale-camera")) {
		printf("dodge: preview limits v2 %u %u %u\n", (unsigned)DC_PREVIEW_FRAMES,
		    (unsigned)DC_PREVIEW_US, (unsigned)DC_PREVIEW_IDLE_US);
		printf("dodge: camera preview ready v1 1984 1488 2480 24\n");
	}
}
