"""Isolated PJZ110 governor, producer admission and Gen8 bandwidth trials."""
from pathlib import Path
import shutil


def patch(xfiles: Path, repo: Path, change):
    gpu = xfiles / "bsd/dev/adreno8"
    source = repo / "kernel/files/bsd/dev/adreno8"
    iokit = xfiles / "iokit/Kernel"
    for name in ("dodge_perf.h", "dodge_foreground.inc", "dodge_bandwidth.h", "dodge_gbif.inc"):
        shutil.copy2(source / name, gpu / name)
    shutil.copy2(source / "dodge_perf.h", iokit / "dodge_perf.h")
    foreground(xfiles / "bsd/dev/annibale/annibale_cpufreq.c", change)
    admission(iokit, change)
    gbif(gpu, change)
    bandwidth(gpu / "adreno8_hfi.c", change)


def foreground(cpu: Path, change):
    change(cpu, "static uint64_t wi_frame_at[4][2];", '''static uint64_t wi_frame_at[4][2];
#include "../adreno8/dodge_perf.h"
#include "../adreno8/dodge_foreground.inc"''')
    change(cpu, "perfctl_state_update(perfcontrol_event event, __unused uint32_t cpu_id, __unused uint64_t timestamp,",
           "perfctl_state_update(perfcontrol_event event, uint32_t cpu_id, uint64_t timestamp,")
    change(cpu, "\tgoverning = mode == 1 || mode == 3;", r"""	unsigned trial = dodge_perf_trial();
	dodge_foreground = trial == DODGE_FOREGROUND;
	dodge_idle_big = trial == DODGE_IDLE_BIG;
	dodge_placement = trial == DODGE_PLACEMENT || dodge_idle_big;
	dodge_observe_cpu = dodge_foreground || dodge_placement || trial == DODGE_CPU_OBSERVE ||
	    trial == DODGE_CEILING || trial == DODGE_SEVEN;
	for (unsigned i = 0; dodge_placement && i < topology->num_cpus && i < MAX_CORES; i++) {
		uint32_t domain = (topology->cpus[i].phys_id >> 16) & 0xff;
		if (domain >= PERF_DOMAINS) dodge_placement = false;
		if (domain == 1) dodge_prime_mask |= 1ull << i;
	}
	nanoseconds_to_absolutetime(TICK_MS * NSEC_PER_MSEC, &dodge_tick_abs);
	if (trial) tell("dodge: performance trial %u cpus %u\n", trial, (unsigned)topology->num_cpus);
	governing = mode == 1 || mode == 3;""")
    change(cpu, "\t\tos_atomic_inc(&ui_quantum_expiries, relaxed);", """		os_atomic_inc(&ui_quantum_expiries, relaxed);
		if (dodge_observe_cpu && cpu_id < MAX_CORES &&
		    (thr_data->perfctl_class == PERFCONTROL_CLASS_USER_INITIATED ||
		    thr_data->perfctl_class == PERFCONTROL_CLASS_UI ||
		    thr_data->perfctl_class == PERFCONTROL_CLASS_ABOVEUI)) {
			os_atomic_store(&dodge_ui_expiry[cpu_id], timestamp, relaxed);
			os_atomic_inc(&dodge_quanta[cpu_id], relaxed);
		}""")
    change(cpu, "\tif (governing && (last == 0 || now - last >= boost_abs)) {",
           """	if (governing && (last == 0 || now - last >= boost_abs)) {
		if (dodge_foreground) os_atomic_store(&dodge_first_touch, now, relaxed);""")
    change(cpu, "\t\tuint32_t busy[PERF_DOMAINS] = { 0 };", """		uint32_t busy[PERF_DOMAINS] = { 0 };
		uint64_t recent[PERF_DOMAINS] = { 0 };
		unsigned cool_domains = 0, fresh_domains = 0;""")
    change(cpu, "\t\t\tidle_span = MIN(idle - idle_before[i], span);", """			if (dodge_observe_cpu) {
				uint64_t expiry = os_atomic_load(&dodge_ui_expiry[i], relaxed);
				recent[d] = MAX(recent[d], expiry);
			}
			idle_span = MIN(idle - idle_before[i], span);""")
    # Keep the baseline thermal staircase. Above 65 C first discard all
    # extra headroom, then apply the existing 70/75 C limits unchanged.
    change(cpu, "\tif (!valid || t >= CUT_TENTHS) {", """	if (dodge_foreground && valid && t >= RELEASE_TENTHS)
		pd->limit = MIN(pd->limit, pd->boost);
	if (!valid || t >= CUT_TENTHS) {""")
    change(cpu, "\t\t\tif (want > pd->now || pd->limit < pd->now) {", """			if (dodge_observe_cpu) {
				bool cool = !panel_idle && valid && raw_peak && t < RELEASE_TENTHS;
				if (cool && pd->limit == pd->ceiling) cool_domains++;
				if (dodge_idle_big && !panel_idle && valid && raw_peak && t < HOT_TENTHS &&
				    (d || (t < HOT_TENTHS - 10 && pd->limit == pd->ceiling))) fresh_domains++;
				dodge_pressure[d] += recent[d] && recent[d] <= now && now - recent[d] <= dodge_tick_abs;
			}
			if (dodge_foreground) {
				uint64_t began = os_atomic_load(&dodge_first_touch, relaxed);
				want = dodge_foreground_level(want, pd->boost, pd->limit, now, began,
				    recent[d], boost_abs, dodge_tick_abs, !panel_idle && valid && raw_peak && t < RELEASE_TENTHS);
				dodge_pulses[d] += want > pd->boost;
			}
			if (want > pd->now || pd->limit < pd->now ||
			    (dodge_foreground && pd->now > pd->boost && want < pd->now)) {""")
    change(cpu, "\t\tabsolutetime_to_nanoseconds(span, &ns);\n\t\treport_ns += ns;", """		if (dodge_placement) {
			/* Both levels must be accepted, both sensor peaks fresh. Expire the hint
			 * even if the governor subsequently misses its wakeup. */
			bool ready = cool_domains == PERF_DOMAINS && !perf_domain[0].refused && !perf_domain[1].refused;
			uint32_t big = perf_domain[0].khz[perf_domain[0].now];
			uint32_t prime = perf_domain[1].khz[perf_domain[1].now];
			uint64_t prefer = 0;
			if (dodge_idle_big) {
				bool fresh = fresh_domains == PERF_DOMAINS && !perf_domain[0].refused && !perf_domain[1].refused;
				uint64_t mask = dodge_idle_big_mask(dodge_prime_mask, topology->num_cpus,
				    big, prime, touched, now, boost_abs, fresh);
				if (mask) {
					dodge_inversions++;
					if (dodge_inversion_at && now > dodge_inversion_at &&
					    now - dodge_inversion_at <= 2 * dodge_tick_abs) {
						prefer = mask;
						dodge_eligible_ticks++;
					}
				}
				dodge_inversion_at = mask ? now : 0;
			} else if (dodge_prime_available(dodge_prime_mask, topology->num_cpus,
			    big, prime, touched, now, boost_abs, ready)) {
				prefer = dodge_prime_mask;
			}
			uint64_t until = prefer ? MIN(touched + boost_abs, now + 2 * dodge_tick_abs) : 0;
			os_atomic_store(&dodge_hint_until, until, relaxed);
			os_atomic_store(&dodge_idle_hint, prefer, release);
		}
		absolutetime_to_nanoseconds(span, &ns);
		report_ns += ns;""")
    change(cpu, "\treports++;\n\tfor (uint32_t d", r"""	reports++;
	if (dodge_observe_cpu) {
		const ml_topology_info_t *topo = ml_get_topology_info();
		printf("dodge: placement v1 %u %u\n", reports, os_atomic_xchg(&dodge_hint_changes, 0, relaxed));
		if (dodge_idle_big) {
			printf("dodge: frequency inversion v1 %u %u %u\n", reports, dodge_inversions, dodge_eligible_ticks);
			dodge_inversions = dodge_eligible_ticks = 0;
		}
		for (unsigned i = 0; i < topo->num_cpus && i < MAX_CORES; i++) {
			printf("dodge: UI quanta v1 %u %u %u %u\n", reports, i,
			    (unsigned)((topo->cpus[i].phys_id >> 16) & 0xff), os_atomic_xchg(&dodge_quanta[i], 0, relaxed));
		}
	}
	for (uint32_t d""")
    change(cpu, "\t\tpd->hottest = NO_READING;", r"""		if (dodge_observe_cpu) {
			printf("dodge: foreground v1 %u %u %u %u\n", reports, d, dodge_pressure[d], dodge_pulses[d]);
			dodge_pressure[d] = dodge_pulses[d] = 0;
		}
		pd->hottest = NO_READING;""")


def admission(iokit: Path, change):
    gpu = iokit / "AnnibaleGPU.cpp"
    submit = iokit / "AnnibaleGPUSubmit.inc"
    change(gpu, "static void\ngpuNoteSubmit(pid_t pid)", """#include "dodge_perf.h"
extern "C" bool adreno8_gpu8_preempt;
static uint64_t dodge_compositor_at, dodge_admission_window;
static unsigned dodge_poster_checks, dodge_poster_waits;
static bool dodge_target_trial, dodge_return_trial, dodge_native_trial;

static void
gpuNoteSubmit(pid_t pid)""")
    change(gpu, "\tgGPUCached = gGPUCached || gGPUCoherent;", """	gGPUCached = gGPUCached || gGPUCoherent;
	dodge_target_trial = dodge_perf_trial() == DODGE_TARGET_BANDS;
	dodge_return_trial = dodge_perf_trial() == DODGE_RETURN_WINDOW;
	dodge_native_trial = dodge_perf_trial() == DODGE_NATIVE_FIT;
	if (dodge_perf_trial() == DODGE_ADMISSION && !adreno8_gpu8_preempt)
		nanoseconds_to_absolutetime(50ULL * NSEC_PER_MSEC, &dodge_admission_window);""")
    change(gpu, "bool                    fDodgeDisplayClient;",
           "bool                    fDodgeDisplayClient, fDodgePosterClient;")
    change(gpu, '\tfDodgeDisplayClient = platform_is_dodge() && !strcmp(clientName, "backboardd");',
           """	fDodgeDisplayClient = platform_is_dodge() && !strcmp(clientName, "backboardd");
	fDodgePosterClient = dodge_admission_window && !strcmp(clientName, "MercuryPosterExtension");""")
    # Use exactly the same fixed retirement target and lock-dropping wait as
    # the four-deep path. No ring changes, waits on future jobs or fence edits.
    change(submit, "\t\t\ttarget = annibale_gpu_depth_target(slot, depth);", """			depth = dodge_submit_depth(depth, fDodgePosterClient, !adreno8_gpu8_preempt,
			    roomed, dodge_compositor_at, dodge_admission_window);
			target = annibale_gpu_depth_target(slot, depth);""")
    change(submit, "\t\tif (depthWaited) {\n\t\t\tdepthWaitEntry(target, depth);", r"""		if (fDodgePosterClient && depth == 3 && gpu_log) {
			dodge_poster_waits += depthWaited;
			if (!(++dodge_poster_checks & 127u))
				annibale_tl("dodge: poster admission %u %u\n", dodge_poster_checks, dodge_poster_waits);
		}
		if (depthWaited) {
			depthWaitEntry(target, depth);""")
    change(submit, "\tseg_sub = mach_absolute_time();", """	seg_sub = mach_absolute_time();
	if (request->fence && fDodgeDisplayClient && dodge_admission_window)
		dodge_compositor_at = seg_sub;""")


def gbif(gpu: Path, change):
    change(gpu / "adreno8_private.h", "extern uint32_t adreno8_speed_bin;", """extern uint32_t adreno8_speed_bin;
bool dodge_gbif_sample(uint64_t at, uint64_t *elapsed, uint64_t diff[6]);
void dodge_gbif_stop(void);""")
    change(gpu / "adreno8_gpu.c", "static bool\ngpu_status_ok(void)",
           '#include "dodge_gbif.inc"\n\nstatic bool\ngpu_status_ok(void)')
    # Recovery may already have lost access. Drop the baseline without
    # touching the device; the new epoch must qualify from scratch.
    change(gpu / "adreno8_gpu.c", "\tgpu_hang_dumped = false;",
           "\tmemset(&dodge_gbif, 0, sizeof(dodge_gbif));\n\tgpu_hang_dumped = false;")
    change(gpu.parent / "annibale/annibale_gpu_dispatch.c", "\t\t(void)adreno8_context_close();",
           "\t\tdodge_gbif_stop();\n\t\t(void)adreno8_context_close();")


def bandwidth(hfi: Path, change):
    change(hfi, "static unsigned adreno8_hfi_seq;", """#include "dodge_perf.h"
#include "dodge_bandwidth.h"
static unsigned dodge_bw_trial, dodge_bw_reports, dodge_vote_reports;
static uint32_t dodge_hfi_version, dodge_last_bw, dodge_loading;
static struct dodge_activity dodge_busy;
static bool dodge_can_vote, dodge_bw_trace;
static unsigned adreno8_hfi_seq;""")
    change(hfi, "\tadreno8_retired_total += ticks;", """	adreno8_retired_total += ticks;
	if (dodge_bw_trial) dodge_activity_add(&dodge_busy, msg);""")
    change(hfi, "adreno8_hfi_pump(uint32_t request, bool *ack, unsigned *notices)",
           "adreno8_hfi_pump(uint32_t request, bool *ack, unsigned *notices, struct dodge_ab_reply *ab)")
    change(hfi, "\t\t\t\t/* FEATURE_CTRL uses", """				if (ab) {
					if (!dodge_ab_ack(ab, request, resp, words)) return false;
					*ack = true;
					continue;
				}
				/* A structured vote ACK has a separate error field. */
				if (dodge_can_vote && id == 30 && words >= 4 && resp[3]) return false;
				/* FEATURE_CTRL uses""")
    change(hfi, "adreno8_hfi_pump(0, &ack, &notices)", "adreno8_hfi_pump(0, &ack, &notices, NULL)")
    change(hfi, "adreno8_hfi_pump(msg[0], &ack, &notices)", "adreno8_hfi_pump(msg[0], &ack, &notices, ab)")
    send = "bool\nadreno8_hfi_send(uint32_t id, const uint32_t *payload, uint32_t count, const char *what)"
    change(hfi, send, """static bool
dodge_hfi_exchange(uint32_t id, const uint32_t *payload, uint32_t count, const char *what,
    struct dodge_ab_reply *ab)""")
    anchor = "bool\nadreno8_step_queues(void)\n{"
    change(hfi, anchor, send + """
{
	return dodge_hfi_exchange(id, payload, count, what, NULL);
}

static void
dodge_bw_reset(void)
{
	dodge_hfi_version = dodge_bw_trial = dodge_bw_reports = dodge_vote_reports = 0;
	dodge_loading = dodge_last_bw = 0;
	dodge_can_vote = dodge_bw_trace = false;
	dodge_busy = (struct dodge_activity){0};
}

""" + anchor + "\n\tdodge_bw_reset();")
    change(hfi, "adreno8_hfi_reset_for_recovery(void)\n{",
           "adreno8_hfi_reset_for_recovery(void)\n{\n\tdodge_bw_reset();")
    change(hfi, "\t\t/* Gen8 switched the performance table", """		dodge_hfi_version = version;
		/* Gen8 switched the performance table""")
    change(hfi, '\tpower = adreno8_get(&adreno8_gmu, "power clock status after DCVS", GMU_PWR_CLK_STATUS);',
           r"""	unsigned trial = dodge_perf_trial();
	if ((trial == DODGE_AB_PROBE || trial == DODGE_AB_LOAD || trial == DODGE_AB_FLOOR) && !adreno8_direct_ring &&
	    !adreno8_gpu8_preempt && adreno8_speed_bin == 232 && adreno8_gx_count == 15 &&
	    dodge_hfi_version == 0x20070001u && adreno8_bw_kb[BW_COUNT - 1] == 18597656u) {
		const uint32_t query[] = { 122, 0 };
		struct dodge_ab_reply answer = {0};
		if (!dodge_hfi_exchange(12, query, 2, "GMU_AB_VOTE", &answer)) return false;
		dodge_bw_trial = trial;
		dodge_can_vote = (trial == DODGE_AB_LOAD || trial == DODGE_AB_FLOOR) && dodge_ab_supported(&answer);
		uint32_t trace = 0;
		dodge_bw_trace = PE_parse_boot_argn("xfm_log", &trace, sizeof(trace)) && trace == 1;
		printf("dodge: GMU AB v1 %u %u %u %u\n", trial, answer.value, answer.error,
		    (unsigned)dodge_can_vote);
	}
	power = adreno8_get(&adreno8_gmu, "power clock status after DCVS", GMU_PWR_CLK_STATUS);""")
    change(hfi, "\tbool touch_boost, interactive_boost;", """	bool touch_boost, interactive_boost;
	bool sampled = false;""")
    change(hfi, "\t\tadreno8_speed_ticked = now;", r"""		if (dodge_bw_trial && adreno8_speed_ticked && since) {
			sampled = true;
			dodge_loading = dodge_activity_permille(&dodge_busy, since);
			uint32_t partial = dodge_bw_trial == DODGE_AB_FLOOR ?
			    dodge_activity_floor(&dodge_busy, since) : dodge_loading;
			if (dodge_bw_trace && dodge_bw_reports < 1024) {
				uint64_t stamp, elapsed, diff[6];
				absolutetime_to_nanoseconds(now, &stamp);
				stamp /= 1000;
				dodge_bw_reports++;
				annibale_tl("dodge: activity v1 %llu %llu %llu %llu %u %u %u %u\n",
				    (unsigned long long)stamp, (unsigned long long)(since / 1000), (unsigned long long)dodge_busy.span,
				    (unsigned long long)dodge_busy.active, dodge_busy.samples, dodge_busy.rejected,
				    dodge_loading, adreno8_speed_now);
				if (dodge_busy.rejected)
					annibale_tl("dodge: partial v1 %llu %u %u %u %u\n",
					    (unsigned long long)stamp, dodge_busy.empty, dodge_busy.one_tick, dodge_busy.longer, partial);
				if (dodge_gbif_sample(stamp, &elapsed, diff))
					annibale_tl("dodge: GBIF v1 %llu %llu %llu %llu %llu %llu %llu %llu\n",
					    (unsigned long long)stamp, (unsigned long long)elapsed,
					    (unsigned long long)diff[0], (unsigned long long)diff[1],
					    (unsigned long long)diff[2], (unsigned long long)diff[3],
					    (unsigned long long)diff[4], (unsigned long long)diff[5]);
				if (dodge_bw_reports == 1024) dodge_gbif_stop();
			}
			dodge_loading = partial;
		}
		if (dodge_bw_trial) dodge_busy = (struct dodge_activity){0};
		adreno8_speed_ticked = now;""")
    change(hfi, "\tif (want == adreno8_speed_now) {\n\t\treturn;\n\t}", """	bool same = want == adreno8_speed_now;
	if (same && !(sampled && dodge_can_vote)) return;
	uint32_t bus = adreno8_speeds[want - 1].bus;
	uint32_t bw = dodge_can_vote ? dodge_ab_word(adreno8_bw_kb, BW_COUNT, bus,
	    want > 1 && sampled ? dodge_loading : 0) : bus;
	if (same && bw == dodge_last_bw) return;""")
    change(hfi, "(dodge_preparing_gx || want < adreno8_speed_now);",
           "(same || dodge_preparing_gx || want < adreno8_speed_now);")
    change(hfi, """	msg[1] = want;
	msg[2] = adreno8_speeds[want - 1].bus;""", """	msg[1] = same ? 0xffu : want;
	msg[2] = bw;""")
    change(hfi, "\tadreno8_speed_now = want;\n\tadreno8_speed_changes++;", r"""	if (dodge_bw_trial && dodge_last_bw != bw) {
		if (dodge_bw_trace && dodge_vote_reports < 1024) {
			uint64_t stamp;
			absolutetime_to_nanoseconds(mach_absolute_time(), &stamp);
			dodge_vote_reports++;
			annibale_tl("dodge: bus v1 %llu %u %u %u %u\n", (unsigned long long)(stamp / 1000),
			    want, bus, bw, (unsigned)same);
		}
		dodge_last_bw = bw;
	}
	if (!same) {
		adreno8_speed_now = want;
		adreno8_speed_changes++;
	}""")
