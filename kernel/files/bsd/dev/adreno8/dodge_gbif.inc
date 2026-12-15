/* PJZ110 .402 gen8_reg.h and adreno_get_bus_counters(): two AXI read
 * beat counters, two write beat counters, two starvation counters. Raw
 * observations only. Never translate beats to bytes or wait to wall time. */
enum {
	DGB_ENABLE = 0x3cc0, DGB_DATA = 0x3cc2, DGB_POWER = 0x3cc4,
	DGB_OWN = 0x3000f, DGB_BEATS = 34 | (35 << 8) | (46 << 16) | (47 << 24),
	DGB_WAITS = 1 << 8,
};

static struct {
	bool attempted, owned, sampled;
	uint32_t data, power;
	uint64_t at, counts[6];
} dodge_gbif;

static bool
dodge_gbif_selected(void)
{
	return gpu_read(DGB_DATA) == DGB_BEATS && (gpu_read(DGB_POWER) & 0xffffu) == DGB_WAITS;
}

void
dodge_gbif_stop(void)
{
	if (!dodge_gbif.owned) return;
	dodge_gbif.owned = false;
	dodge_gbif.sampled = false;
	if (gpu_state != GPU_TESTED || !gpu_accessible() || !dodge_gbif_selected()) return;
	gpu_write(DGB_ENABLE, gpu_read(DGB_ENABLE) & ~DGB_OWN);
	if (gpu_read(DGB_ENABLE) & DGB_OWN) return;
	gpu_write(DGB_DATA, dodge_gbif.data);
	gpu_write(DGB_POWER, (gpu_read(DGB_POWER) & ~0xffffu) | dodge_gbif.power);
}

static bool
dodge_gbif_start(void)
{
	dodge_gbif.attempted = true;
	uint32_t enabled = gpu_read(DGB_ENABLE);
	if (enabled & DGB_OWN) {
		printf("dodge: GBIF counters occupied\n");
		return false;
	}
	dodge_gbif.data = gpu_read(DGB_DATA);
	uint32_t power = gpu_read(DGB_POWER);
	dodge_gbif.power = power & 0xffffu;
	/* Use a private baseline instead of resetting any counter. */
	gpu_write(DGB_DATA, DGB_BEATS);
	gpu_write(DGB_POWER, (power & ~0xffffu) | DGB_WAITS);
	if (!dodge_gbif_selected()) {
		gpu_write(DGB_DATA, dodge_gbif.data);
		gpu_write(DGB_POWER, power);
		return false;
	}
	dodge_gbif.owned = true;
	gpu_write(DGB_ENABLE, enabled | DGB_OWN);
	if ((gpu_read(DGB_ENABLE) & DGB_OWN) != DGB_OWN) {
		dodge_gbif_stop();
		return false;
	}
	return true;
}

bool
dodge_gbif_sample(uint64_t at, uint64_t *elapsed, uint64_t diff[6])
{
	static const uint32_t low[]  = {0x3cc6, 0x3cc8, 0x3cca, 0x3ccc, 0x3ce0, 0x3ce1};
	static const uint32_t high[] = {0x3cc7, 0x3cc9, 0x3ccb, 0x3ccd, 0x3ce3, 0x3ce4};
	uint64_t sample[6];
	if (gpu_state != GPU_TESTED || adreno8_gpu8_ifpc || adreno8_gpu8_preempt ||
	    adreno8_direct_ring || !gpu_accessible()) {
		dodge_gbif.sampled = false;
		return false;
	}
	if (!dodge_gbif.attempted && !dodge_gbif_start()) return false;
	if (!dodge_gbif.owned) return false;
	if ((gpu_read(DGB_ENABLE) & DGB_OWN) != DGB_OWN || !dodge_gbif_selected()) {
		dodge_gbif_stop();
		return false;
	}
	bool valid = dodge_gbif.sampled && at > dodge_gbif.at;
	for (unsigned i = 0; i < 6; i++) {
		uint32_t hi = gpu_read(high[i]), lo = gpu_read(low[i]);
		if (gpu_read(high[i]) != hi) {
			dodge_gbif.sampled = false;
			return false;
		}
		sample[i] = ((uint64_t)hi << 32) | lo;
		if (sample[i] < dodge_gbif.counts[i]) valid = false;
	}
	*elapsed = valid ? at - dodge_gbif.at : 0;
	for (unsigned i = 0; i < 6; i++) {
		diff[i] = valid ? sample[i] - dodge_gbif.counts[i] : 0;
		dodge_gbif.counts[i] = sample[i];
	}
	dodge_gbif.at = at;
	dodge_gbif.sampled = true;
	return valid;
}
