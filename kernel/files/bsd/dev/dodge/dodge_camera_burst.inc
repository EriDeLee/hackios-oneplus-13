/* PJZ110 production main module, .402 mode 7. Observe a bounded sensor
 * transition without enabling an IFE writer or retaining any image. Register
 * 0x0005 is sampled as a candidate counter, never as a receiver completion. */
struct dc_burst_result {
	uint8_t before, first, last, after;
	unsigned changes, samples;
	bool attempted, active, stopped;
};

/* Supplied either by the exclusive GPIO115/116 owner or by the host test. */
static bool dc_burst_get(uint16_t reg, uint8_t *out);
static bool dc_burst_set(uint16_t reg, uint8_t value);
static void dc_burst_wait(unsigned us);

static bool
dc_burst_start(struct dc_burst_result *r)
{
	uint8_t mode = 0xff;
	if (!dc_burst_get(0x0100, &mode) || mode || !dc_burst_get(0x0005, &r->before)) return false;
	/* A missing ACK for START does not establish that the sensor is off. */
	r->attempted = true;
	r->active = dc_burst_set(0x0100, 1) && dc_burst_get(0x0100, &mode) && mode == 1;
	return r->active;
}

static bool
dc_burst_stop(struct dc_burst_result *r)
{
	if (!r->attempted) return false;
	uint8_t mode = 0xff;
	/* Always try the final MODE_SELECT write, even if a preparatory write
	 * failed. The board owner subsequently asserts reset before power down. */
	for (unsigned retry = 0; retry < 2 && !r->stopped; retry++) {
		bool ok = dc_burst_set(0x3160, 0);
		ok = dc_burst_set(0x3161, 0) && ok;
		ok = dc_burst_set(0x0100, 0) && ok;
		dc_burst_wait(50000);
		r->stopped = dc_burst_get(0x0100, &mode) && !mode && ok;
	}
	return r->stopped && dc_burst_get(0x0005, &r->after);
}

static bool
dc_burst_run(struct dc_burst_result *r)
{
	if (dc_burst_start(r)) {
		for (unsigned i = 0; i < 12; i++) {
			uint8_t value;
			dc_burst_wait(12000);
			if (!dc_burst_get(0x0005, &value)) break;
			if (!i) r->first = value;
			else if (r->last != value) r->changes++;
			r->last = value;
			r->samples++;
		}
	}
	return dc_burst_stop(r) && r->active && r->samples == 12;
}
