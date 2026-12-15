/*
 * OnePlus 13 production 5D0D, OxygenOS .402: read the primary chip ID once.
 * No stream, sensor programming, OTP or calibration accesses.
 * The caller supplies serialized board operations; see inspect_dodge_camera.py
 * for the matching device-tree nodes and the other consumers of each supply.
 */
enum dodge_cam_resource {
	DCAM_PINS, DCAM_VANA, DCAM_CUSTOM2, DCAM_CUSTOM1, DCAM_VDIG, DCAM_VIO,
	DCAM_VAF, DCAM_TITAN, DCAM_MCLK, DCAM_RESET_HIGH, DCAM_CCI, DCAM_COUNT
};

struct dodge_cam_request {
	const char *rpmh;
	uint32_t uv, ua, hz, delay_us;
};

/* PINS selects MCLK1 on GPIO90 and holds PM8550VE@8 GPIO5 low. VANA is the
 * fixed active-high regulator on the same PMIC's GPIO7. The 135 us ramp is
 * separate from the module's post-step delays. VAF starts at 2.8 V but the
 * sensor requests 3.0 V. Release only this client's votes on shared rails. */
static const struct dodge_cam_request dodge_cam_requests[DCAM_COUNT] = {
	[DCAM_VANA]    = { .uv = 2800000, .ua = 300000 },
	[DCAM_CUSTOM2] = { .rpmh = "ldob14", .uv = 2800000, .ua = 300000 },
	[DCAM_CUSTOM1] = { .rpmh = "ldom6", .uv = 1800000, .ua = 300000 },
	[DCAM_VDIG]    = { .rpmh = "ldom2", .uv = 1100000, .ua = 1200000 },
	[DCAM_VIO]     = { .rpmh = "ldom5", .uv = 1800000, .ua = 300000, .delay_us = 3000 },
	[DCAM_VAF]     = { .rpmh = "ldom7", .uv = 3000000, .ua = 300000, .delay_us = 1000 },
	[DCAM_MCLK]    = { .hz = 19200000, .delay_us = 1000 },
	[DCAM_RESET_HIGH] = { .delay_us = 2000 },
	[DCAM_CCI]     = { .hz = 37500000 }
};

enum dodge_cam_claim { DCAM_DENIED, DCAM_HELD, DCAM_PARTIAL };
enum dodge_cam_status {
	DCAM_UNAVAILABLE, DCAM_POWER, DCAM_BUSY, DCAM_TIMING, DCAM_QUEUE,
	DCAM_TIMEOUT, DCAM_IO, DCAM_FIFO, DCAM_DIFFERENT, DCAM_MATCH
};

struct dodge_cam_result {
	enum dodge_cam_status status;
	enum dodge_cam_resource failed_at;
	uint32_t pending; /* unreleased resources, independent of the ID result */
	uint32_t irq, fifo;
	uint16_t chip;
};

struct dodge_cam_ops {
	void *ctx;
	/* One Titan domain hold covers both MCLK and CCI. CCI requires CPAS,
	 * GPIO115/116, a freshly initialized, exclusively held M1 and polling
	 * access at CCI0 + offset. A partial claim also needs release. */
	enum dodge_cam_claim (*claim)(void *, enum dodge_cam_resource, const struct dodge_cam_request *);
	/* Quiesce and restore the owned controller on CCI release, even on
	 * timeout or a partial queue. Never reset a different bus owner. */
	bool (*release)(void *, enum dodge_cam_resource);
	void (*delay_us)(void *, uint32_t);
	uint32_t (*read)(void *, uint32_t);
	void (*write)(void *, uint32_t, uint32_t);
	/* An exclusive open-drain transaction may use the same pins without
	 * enabling the shared Titan/CCI controller. */
	enum dodge_cam_status (*read_id)(void *, struct dodge_cam_result *);
};

static enum dodge_cam_status
dodge_cam_read_id(const struct dodge_cam_ops *ops, struct dodge_cam_result *r)
{
	/* .402 CCI0 M1 standard mode, 37.5 MHz / (201 + 174) = 100 kHz.
	 * The short-read path uses queue 1 and a repeated START, unlike K90. */
	enum {
		START = 0x008, SCL = 0x200, DATA = 0x218, LEVEL = 0x21c,
		Q0_COUNT = 0x504, EXEC = 0x600, COUNT = 0x604, LOAD = 0x610,
		IRQ = 0xc0c, DONE = 1u << 12, ERROR = 0x60ee6000u,
		SID = 0x1a, ID_REG = 0x0016, ID = 0x9186
	};
	static const uint32_t timing[] = {
		(201u << 16) | 174u, (204u << 16) | 231u, (22u << 16) | 162u, 227u, (6u << 4) | 3u
	};
	static const uint32_t cmd[] = {
		6u, 1u | (SID << 4) | (3u << 16), /* lock, SID and three hardware retries */
		0x2bu | ((ID_REG >> 8) << 8) | ((ID_REG & 255u) << 16), /* two address bytes, no STOP */
		0x2au, 7u /* read two bytes, unlock */
	};
	void *ctx = ops->ctx;
	uint32_t version = ops->read(ctx, 0);
	if (!version || version == 0xffffffffu) return DCAM_IO;
	r->irq = ops->read(ctx, IRQ);
	if ((r->irq & (ERROR | DONE)) || ops->read(ctx, Q0_COUNT) ||
	    ops->read(ctx, COUNT) || ops->read(ctx, LEVEL)) return DCAM_BUSY;
	for (unsigned i = 0; i < sizeof(timing) / sizeof(timing[0]); i++) {
		ops->write(ctx, SCL + 4 * i, timing[i]);
		if (ops->read(ctx, SCL + 4 * i) != timing[i]) return DCAM_TIMING;
	}
	const unsigned n = sizeof(cmd) / sizeof(cmd[0]);
	for (unsigned i = 0; i < n; i++) ops->write(ctx, LOAD, cmd[i]);
	if (ops->read(ctx, COUNT) != n) return DCAM_QUEUE;
	ops->write(ctx, EXEC, n);
	r->irq = ops->read(ctx, IRQ);
	if ((r->irq & (ERROR | DONE)) || ops->read(ctx, Q0_COUNT) || ops->read(ctx, LEVEL)) return DCAM_BUSY;
	if (ops->read(ctx, COUNT) != n) return DCAM_QUEUE;
	ops->write(ctx, START, 1u << 3);
	/* Bounded polling for a single short transfer. Do not accept a stale
	 * report or consume the FIFO before both READ and UNLOCK have drained. */
	for (unsigned i = 0; i < 1000; i++) {
		r->irq = ops->read(ctx, IRQ);
		if (r->irq & ERROR) return DCAM_IO;
		if ((r->irq & DONE) && !ops->read(ctx, COUNT)) {
			if (ops->read(ctx, LEVEL) != 1) return DCAM_FIFO;
			r->fifo = ops->read(ctx, DATA);
			r->irq = ops->read(ctx, IRQ);
			if ((r->irq & (DONE | ERROR)) != DONE) return DCAM_IO;
			if (ops->read(ctx, LEVEL)) return DCAM_FIFO;
			/* The controller puts a SID byte before the big-endian ID. */
			r->chip = (uint16_t)((r->fifo & 0xff00u) | ((r->fifo >> 16) & 0xffu));
			return r->chip == ID ? DCAM_MATCH : DCAM_DIFFERENT;
		}
		ops->delay_us(ctx, 10);
	}
	return DCAM_TIMEOUT;
}

static void
dodge_cam_drop(const struct dodge_cam_ops *ops, struct dodge_cam_result *r,
    enum dodge_cam_resource resource, uint32_t delay)
{
	uint32_t bit = 1u << resource;
	if (!(r->pending & bit)) return;
	/* Also applies if undoing a partially enabled MCLK failed. */
	if (resource == DCAM_TITAN && (r->pending & ((1u << DCAM_CCI) | (1u << DCAM_MCLK)))) return;
	if (ops->release(ops->ctx, resource)) r->pending &= ~bit;
	if (delay) ops->delay_us(ops->ctx, delay);
}

static bool
dodge_camera_power_down(const struct dodge_cam_ops *ops, struct dodge_cam_result *r)
{
	/* Stop a failed transaction before dropping sensor power. A completed
	 * read (including a different chip ID) follows the normal .402 path. */
	bool complete = r->status == DCAM_MATCH || r->status == DCAM_DIFFERENT;
	if (!complete) dodge_cam_drop(ops, r, DCAM_CCI, 0);
	dodge_cam_drop(ops, r, DCAM_RESET_HIGH, 1000);
	dodge_cam_drop(ops, r, DCAM_MCLK, 1000);
	dodge_cam_drop(ops, r, DCAM_VIO, 0);
	dodge_cam_drop(ops, r, DCAM_VDIG, 0);
	dodge_cam_drop(ops, r, DCAM_VAF, 0);
	dodge_cam_drop(ops, r, DCAM_CUSTOM1, 0);
	dodge_cam_drop(ops, r, DCAM_VANA, 0);
	dodge_cam_drop(ops, r, DCAM_CUSTOM2, 0);
	dodge_cam_drop(ops, r, DCAM_PINS, 0);
	if (complete) dodge_cam_drop(ops, r, DCAM_CCI, 0);
	dodge_cam_drop(ops, r, DCAM_TITAN, 0);
	return r->status == DCAM_MATCH && !r->pending;
}

static bool
dodge_camera_acquire_main(const struct dodge_cam_ops *ops, struct dodge_cam_result *r, bool retain)
{
	if (!r) return false;
	*r = (struct dodge_cam_result){ .status = DCAM_UNAVAILABLE, .failed_at = DCAM_COUNT };
	if (!ops || !ops->claim || !ops->release || !ops->delay_us ||
	    (!ops->read_id && (!ops->read || !ops->write))) return false;

	for (unsigned i = 0; i <= DCAM_CCI; i++) {
		const struct dodge_cam_request *req = &dodge_cam_requests[i];
		enum dodge_cam_claim claim = ops->claim(ops->ctx, i, req);
		if (claim != DCAM_DENIED) r->pending |= 1u << i;
		if (claim != DCAM_HELD) {
			r->status = DCAM_POWER;
			r->failed_at = i;
			if (i == DCAM_CCI) break; /* sensor power-up already completed */
			/* Like cam_sensor_core_power_up: roll back acquired steps in
			 * reverse with their original delays, not the normal off table. */
			for (unsigned j = i + 1; j > 0; j--) {
				dodge_cam_drop(ops, r, j - 1, dodge_cam_requests[j - 1].delay_us);
			}
			return false;
		}
		if (i == DCAM_VANA) ops->delay_us(ops->ctx, 135);
		if (req->delay_us) ops->delay_us(ops->ctx, req->delay_us);
		if (i == DCAM_CCI) r->status = ops->read_id ? ops->read_id(ops->ctx, r) : dodge_cam_read_id(ops, r);
	}

	if (retain && r->status == DCAM_MATCH) return true;
	return dodge_camera_power_down(ops, r);
}

static bool
dodge_camera_probe_main(const struct dodge_cam_ops *ops, struct dodge_cam_result *r)
{
	return dodge_camera_acquire_main(ops, r, false);
}
