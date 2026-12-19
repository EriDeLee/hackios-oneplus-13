/* Read only during initialization, never under scheduler locks. */
unsigned
dodge_perf_trial(void)
{
	uint32_t arm = 0, value = 0;
	if (!platform_is_dodge() || !PE_parse_boot_argn("dodge_perf", &arm, sizeof(arm)) ||
	    arm < DODGE_FOREGROUND || (arm > DODGE_NATIVE_FIT && !dodge_page_trial_enabled(arm))) return DODGE_BASELINE;
	const char *const required[] = {
		"dodge_gestures", "dodge_timing", "dodge_direct", "dodge_adaptive_refresh",
		"gpu_recover", "cpufreq", "metal",
	};
	for (unsigned i = 0; i < sizeof(required) / sizeof(required[0]); i++) {
		if (!PE_parse_boot_argn(required[i], &value, sizeof(value)) || value != 1)
			return DODGE_BASELINE;
	}
	if (!PE_parse_boot_argn("batt_dsp", &value, sizeof(value)) || value != 4 ||
	    !PE_parse_boot_argn("adreno8", &value, sizeof(value)) || value != 23 ||
	    !PE_parse_boot_argn("bootcpu", &value, sizeof(value)) || value != 5 ||
	    !PE_parse_boot_argn("cpus", &value, sizeof(value)) || value != (arm == DODGE_SEVEN ? 7u : 4u) ||
	    !PE_parse_boot_argn("cpufreq_mhz", &value, sizeof(value)) ||
	    value != (arm == DODGE_FOREGROUND || arm == DODGE_CEILING ? 3100u : 2500u) ||
	    !PE_parse_boot_argn("adreno8_speed", &value, sizeof(value)) || value != 14 ||
	    PE_parse_boot_argn("adreno8_preempt", &value, sizeof(value)) ||
	    PE_parse_boot_argn("adreno8_inflight", &value, sizeof(value)) ||
	    PE_parse_boot_argn("adreno8_direct_ring", &value, sizeof(value))) return DODGE_BASELINE;
	return arm;
}

static bool dodge_foreground, dodge_placement, dodge_observe_cpu;
static bool dodge_idle_big;
static uint32_t dodge_inversions, dodge_eligible_ticks;
static uint64_t dodge_inversion_at;
static uint64_t dodge_first_touch, dodge_ui_expiry[MAX_CORES], dodge_tick_abs;
static uint32_t dodge_pulses[PERF_DOMAINS], dodge_pressure[PERF_DOMAINS];
static uint32_t dodge_quanta[MAX_CORES];
static uint64_t dodge_prime_mask;
/* Published by the governor. Only the scheduler writes the hint count. */
uint64_t dodge_idle_hint, dodge_hint_until;
uint32_t dodge_hint_changes;
