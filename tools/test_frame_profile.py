import unittest

import dispatch_profile
from frame_profile import Timeline, access_stats, opening_stats, profile, reversal_stats
from gesture_timing import Touch


def job(seq, who, queued, start, end):
    return [f"tl: Q {seq} {who} at {queued}: 3 buffers, 1 big, 42 words",
            f"tl: R {seq} ctx 1 sub {start - 1100} sop {start - 1000} eop {end - 1000}"]


def scene():
    return [
        "tl: R clock ao 90000 mach 91000",
        "dodge: ao 996000 997000 997001",
        "say 40 dodge-gestures: dodge-test: begin 7",
        *job(1, "private-name", 980000, 990000, 996000),
        *job(2, "MercuryPosterEx", 997000, 998000, 1004000),
        *job(3, "MercuryPosterEx", 999000, 1004000, 1008000),
        *job(4, "backboardd", 1000000, 1008000, 1010000),
        "dodge: refs 4 3 2 1",
        "dodge: source 90 1021000 24 6 4",
        "dodge: stages 90 1001000 997500 998000 1011000 1012000 1021000 1018000",
        "dodge: shown 1 88 92 5 999000 2000 20000 10000 21000",
        "dodge-test: down-us 1000000", "dodge-test: up-us 1050000",
        "dodge-test: complete 7",
        *job(5, "private-name", 1051000, 1053000, 1054000),
    ]


class FrameTests(unittest.TestCase):
    def test_partial_load_never_becomes_a_complete_measurement(self):
        window = "dodge: activity v1 1100001 100000 1920000 960000 8 2 0 14"
        partial = "dodge: partial v1 1100001 1 1 0 500"
        def parse(lines):
            return dispatch_profile.bus_samples(lines, 1000000, 1200000)["windows"][0]
        row = parse([window, partial])
        self.assertIsNone(row["load_permille"])
        self.assertEqual(row["partial"]["floor_permille"], 500)
        self.assertNotIn("partial", parse([window, partial.replace("1100001", "1100002")]))
        for bad in ("1 1 0 700", "2 1 0 0", "1 0 1 500", "1 0 0 500"):
            with self.assertRaises(ValueError):
                parse([window, "dodge: partial v1 1100001 " + bad])

    def test_bus_windows_ignore_straddling_counters_and_keep_votes_distinct(self):
        a = "dodge: activity v1 1100001 100000 1920000 960000 7 0 500 14"
        b = "dodge: GBIF v1 1100001 100001 100 200 45 50 60 70"
        vote = f"dodge: bus v1 1100100 14 11 {0x7fff010b} 1"
        lines = [a, b, b, vote, "dodge: activity v1 1200001 100000 19200 3000 2 1 0 13",
                 "dodge: GBIF v1 1200001 200000 1 1 1 1 1 1", "dodge: bus v1 1200002 13 11 11 0"]
        sample = dispatch_profile.bus_samples(lines, 1000000, 1300000)
        first, second = sample["windows"]
        self.assertEqual(first["gbif"]["read_beats"], [100, 200])
        self.assertEqual(first["gbif"]["starved"], [60, 70])
        self.assertNotIn("gbif", second)
        self.assertIsNone(second["load_permille"])
        self.assertEqual([v["average_code"] for v in sample["acknowledged_requests"]], [32767, None])
        self.assertFalse(dispatch_profile.bus_samples(lines, 1030000, 1190000)["windows"])
        for bad in (a.replace("960000", "2920000"), vote.replace("14 11", "14 10"),
                    vote.replace(str(0x7fff010b), "11"), a.replace("7 0", "7 1")):
            with self.assertRaises(ValueError):
                dispatch_profile.bus_samples([bad], 1000000, 1300000)

    def test_panel_uses_only_the_first_submission_after_an_unambiguous_setup(self):
        lines = [s for s in scene() if not s.startswith(("tl: Q 5", "tl: R 5"))]
        lines += ["dodge: grid control begin at 1001000 us 6000 state 1 views 0 0",
                  "dodge: grid control begin at 1007000 us 100 state 0 views 0 0",
                  *job(5, "backboardd", 1025000, 1026000, 1030000),
                  *job(6, "other", 1210000, 1211000, 1212000)]
        pulls = [Touch(1000000, 1050000, ()), Touch(1150000, 1200000, ())]
        trace = Timeline(lines, pulls)
        first, missing = dispatch_profile.control_pulls(lines, trace, pulls)
        self.assertEqual(first, {"entry_us": 1000, "setup_us": 6000, "return_to_q_us": 18000,
                                 "down_to_q_us": 25000, "busy_before_q_us": 10000, "q_to_start_us": 1000})
        self.assertEqual(missing, {})
        ambiguous = lines + ["dodge: grid control begin at 1002000 us 1000 state 1 views 0 0"]
        self.assertEqual(dispatch_profile.control_pulls(ambiguous, trace, pulls), [{}, {}])

    def test_cover_template_is_nested_and_needs_the_exact_setup_stamp(self):
        pulls = [Touch(1000000, 1050000, ())]
        trace = Timeline([], pulls)
        prefix = "say 29 SpringBoard: dodge: "
        lines = [prefix + "grid cover prepare at 1005000 us 37000 state 1 views 0 0",
                 prefix + "grid cover appearance at 1006000 us 30000 state 0 views 0 0",
                 prefix + "panel cover 1006000 bar 0/0 appearance 4/26000 clock 4/21000 element 1/3200 footer 1/0",
                 prefix + "clock parts 1006000 layout 2/14000 frames 40/300 adaptive 1/120 compact 4/0 "
                          "subtitle 4/1 width 4/0 maximum 4/0 alpha 4/1 rect 4/9"]
        date = prefix + "date v1 1005000 3 3 15000 2 7100 3 2000 1 0 2"
        def parse(*extra):
            return dispatch_profile.panel_pulls(lines + list(extra), trace, pulls, True)[0]
        row = parse(date, date)
        self.assertEqual(row["setup_us"], 37000)
        self.assertEqual(row["inside_appearance"]["clock"], {"calls": 4, "us": 21000})
        self.assertEqual(row["inside_clock"]["layout"]["us"], 14000)
        self.assertEqual((row["date"]["pattern_us"], row["date"]["reused"]), (2000, 2))
        self.assertNotIn("date", parse(date.replace("1005000", "1005001")))
        self.assertNotIn("inside_clock", parse(lines[1].replace("1006000", "1007000")))
        for bad in (date.replace(" 29 ", " 37 "), date.replace(" 3 3 ", " 2 3 "),
                    date.replace(" 1 0 2", " 2 0 2"), date.replace("15000", "38000"),
                    date.replace(" 7100", " 15100"), date.replace(" 1 0 2", " 1 2 2")):
            with self.assertRaises(ValueError):
                parse(bad)

    def test_lunar_reuse_requires_the_same_presentation_and_native_observations(self):
        prefix = "say 29 SpringBoard: dodge: "
        date = prefix + "date v1 1005000 3 3 767 2 439 3 4 0 0 3"
        lunar = prefix + "lunar v1 1005000 3 0 0 2"
        def rows(*extra):
            return dispatch_profile.panel_samples(list(extra), True)[2]
        self.assertEqual(rows(lunar), {})
        self.assertNotIn("lunar", rows(date)[1005000])
        self.assertEqual(rows(lunar, date, lunar)[1005000]["lunar"],
                         {"comparisons": 0, "mismatches": 0, "reused": 2})
        self.assertEqual(rows(date, prefix + "lunar v1 1005000 3 1 1 0")[1005000]["lunar"]["mismatches"], 1)
        for bad in ("1005000 2 0 0 2", "1005000 3 0 0 3", "1005000 3 0 1 0",
                    "1005000 3 0 0 0", "1005000 3 1 1 1", "1005001 3 0 0 2", "1005000 4 0 0 2"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rows(date, prefix + "lunar v1 " + bad)

    def test_clock_groups_require_matching_change_counter_through_retirement(self):
        def vote(mhz, changes):
            return f"AnnibaleGPU: GPU at {mhz} MHz, {changes} speed changes since it started"
        lines = ["tl: R clock ao 1 mach 1001", *job(1, "other", 4000, 4100, 5000),
                 vote(1100, 2), *job(2, "backboardd", 6000, 6500, 7500), vote(1100, 2),
                 *job(3, "backboardd", 8000, 8100, 11500), vote(1100, 4), vote(967, 5),
                 *job(4, "backboardd", 12000, 12100, 14100), vote(967, 5),
                 *job(5, "backboardd", 16000, 16100, 19100),
                 *job(6, "other", 24000, 25000, 26000)]
        trace = Timeline(lines, [Touch(5500, 21000, ())])
        row, = dispatch_profile.stable_shapes(lines, trace, 5500, 21000)
        self.assertEqual(row["by_mhz"], {"1100": {"jobs": 1, "median_us": 1000},
                                         "967": {"jobs": 1, "median_us": 2000}})
        with self.assertRaisesRegex(ValueError, "clock reports"):
            dispatch_profile.stable_shapes(lines + [vote(1100, 5)], trace, 5500, 21000)

    def test_dispatch_splits_previous_work_from_idle_and_logged_source_wait(self):
        # Two poster jobs are still ahead of the compositor. The displayed
        # interval begins 1 ms after Q, so its overlap is shorter than the queue wait.
        part = dispatch_profile.profile(scene(), 7, "glide")["groups"]["single_touch"]
        self.assertEqual(part["wall_us"], {"MercuryPosterExtension": 8000, "backboardd": 2000,
                                           "before_q": 40000})
        self.assertEqual(part["older_at_q"], {"2": 1})
        self.assertEqual(part["poster_ahead_median_us"], 8000)
        self.assertEqual(part["logged_slow"]["poster_ahead_us"], 7000)
        self.assertEqual(part["logged_slow"]["wait_us"], 10000)
        no_source = [s for s in scene() if not s.startswith("dodge: source")]
        unmatched = dispatch_profile.profile(no_source, 7, "glide")["groups"]["single_touch"]
        self.assertNotIn("poster_ahead_us", unmatched["logged_slow"])
        self.assertEqual(unmatched["logged_slow"]["wait_us"], 10000)

    def test_dispatch_clips_idle_at_release_and_handles_late_queue_log(self):
        lines = [s for s in scene() if not s.startswith(("tl: Q 5", "tl: R 5"))]
        lines += [*job(5, "unknown-client", 1049000, 1052000, 1054000),
                  *job(6, "backboardd", 1054001, 1054000, 1055000),
                  *job(7, "backboardd", 1056500, 1056000, 1058000),
                  *job(8, "other", 1070000, 1073000, 1080000),
                  "dodge: shown 2 93 93 1 1100000"]
        groups = dispatch_profile.profile(lines, 7, "glide", 10000)["groups"]
        self.assertEqual(groups["single_touch"]["wall_us"]["after_q"], 1000)
        post = groups["single_post"]
        self.assertEqual(post["wall_us"], {"after_q": 2000, "before_q": 3000,
                                          "other": 2000, "backboardd": 3000})
        self.assertEqual(post["older_at_q"], {"unknown": 1, "0": 1})
        self.assertEqual(post["q_after_start"], 2)
        self.assertIsNone(post["idle_q_to_start_median_us"])
        self.assertNotIn("unknown-client", repr(groups))

    def test_dispatch_does_not_extend_boot_state_or_infer_gpu_coverage(self):
        lines = [s for s in scene() if not s.startswith("dodge: ao")]
        vote = "tl: cf 1 2 1401 at 1010000 t1 w0 o1"
        lines += ["tl: cf 1 6 2438 at 990000 t0 w0 o0", vote, vote,
                  "tl: cf 1 3 1689 at 1040000 t1 w1 o0"]
        result = dispatch_profile.profile(lines, 7, "glide")
        self.assertEqual(result["cpu_requests"][0]["us_by_mhz"], {"unknown": 50000})
        self.assertEqual(result["cpu_requests"][1]["us_by_mhz"],
                         {"unknown": 10000, "1401": 30000, "1689": 10000})
        self.assertNotIn("wall_us", result["groups"]["single_touch"])
        with self.assertRaisesRegex(ValueError, "conflicting"):
            dispatch_profile.profile(lines + [vote.replace("1401", "2438")], 7, "glide")

    def test_poster_roles_require_agreement_on_id_and_kernel_prior_use(self):
        touches = [Touch(997000, 1010000, (1001000,))]
        lines = [s for s in scene() if "dodge: refs" not in s]
        lines += ["dodge: refs 2 1 0 0", "dodge: refs 3 1 1 0", "dodge: refs 4 2 1 0",
                  "dodge: roles 2 623 6 0 0 0 0 0 0", "dodge: roles 3 623 7 0 0 0 0 0 0"]
        target = "dodge: roles 4 289 1 623 1 0 0 0 0"
        def counts(extra):
            return Timeline(lines + extra, touches).poster_references(997000, 1000000)
        r = counts([target, target])
        self.assertEqual(r["source_store"], 2)
        self.assertEqual(r["store_to_compositor_sampler"], 1)
        self.assertEqual(r["store_to_poster_store"], 1)
        self.assertEqual(r["poster_reclear"], 1)
        self.assertEqual(r["poster_input_or_restore"], 1)
        self.assertNotIn("623", repr(r))
        for extra in ([], ["dodge: roles 4 incomplete"], [target.replace("623", "124")]):
            self.assertEqual(counts(extra)["following_unclassified"], 1)
        lines[lines.index("dodge: refs 4 2 1 0")] = "dodge: refs 4 2 0 0"
        self.assertNotIn("store_to_compositor_sampler", counts([target]))
        for bad in ("0 0 623 1", "623 1 623 1", "623 2 0 0", "623 4 0 0", "623 32 0 0"):
            with self.assertRaises(ValueError):
                counts([f"dodge: roles 4 {bad} 0 0 0 0"])

    def test_poster_next_use_needs_one_surface_and_unbroken_history(self):
        touches = [Touch(997000, 1010000, (1001000,))]
        ls = [line for line in scene() if "dodge: refs" not in line]
        refs = ["dodge: refs 2 1 0 0", "dodge: refs 3 1 1 0", "dodge: refs 4 1 1 0"]
        trace = Timeline(ls + refs, touches)
        self.assertEqual(trace.poster_references(997000, 1000000), {
            "single": 2, "next_poster": 1, "job_us_next_poster": 6000,
            "next_compositor": 1, "job_us_next_compositor": 4000})
        # Fence 3 is missing; don't jump to a later apparent match.
        trace = Timeline(ls + [refs[0], "dodge: refs 4 1 2 0"], touches)
        self.assertEqual(trace.poster_references(997000, 999000),
                         {"single": 1, "next_unknown": 1, "job_us_next_unknown": 6000})
        trace = Timeline(ls + ["dodge: refs 2 2 0 0", *refs[1:]], touches)
        self.assertEqual(trace.poster_references(997000, 999000), {"unclassified": 1})

    def test_private_access_groups_keep_contact_and_scene_edges_separate(self):
        times = [Touch(100, 180, (115, 154)), Touch(210, 310, (236, 289))]
        counts = "64 2 320 4 12 20 5 4 7 1 144000 36000 96000 36000"
        rows = [f"[backboardd 33] dodge: AIR access v1 {seq} {a} {b} {counts}"
                for seq, a, b in [(1, 50, 115), (2, 115, 160), (3, 160, 231),
                                  (5, 251, 295), (6, 295, 340)]]
        stats = access_stats(rows + rows[-2:], times)
        self.assertEqual(stats["boundary_groups_excluded"], 2)
        self.assertEqual(stats["interior_groups_missing"], 1)
        self.assertEqual(stats["scene_with_gaps"]["duration_us"], 160)
        self.assertEqual(stats["scene_with_gaps"]["pair_kib"], 108000)
        self.assertEqual(stats["single_contact_groups"]["flushes"], 128)
        self.assertEqual(stats["single_contact_groups"]["incomplete"], 4)
        self.assertIsNone(profile(scene(), 7, "glide")["air_access"])
        for bad in (rows[0].replace("64 2", "64 65"), rows[0].replace("36000", "88000"),
                    rows[0].replace("12 20 5", "12 20 13"), rows[1].replace("115", "114"),
                    rows[1].replace("115", "116"), rows[1].replace(" 2 115", " 1 115")):
            with self.assertRaises(ValueError):
                access_stats([rows[0], bad], times)

    def test_fetch_uses_matching_timed_groups_and_counts_incomplete_windows(self):
        contacts = [Touch(110, 210, ()), Touch(260, 440, ())]
        rows = [f"[backboardd 33] dodge: AIR access v1 {n} {a} {b} 64 2 40 3 9 6 4 1 1 0 28000 0 0 0"
                for n, a, b in [(1, 80, 120), (2, 120, 200), (3, 200, 270), (4, 270, 340), (5, 340, 450)]]
        fetch = "[backboardd 33] dodge: AIR fetch v1 {} 6 2 1 1 2 5 4 2"
        trace = rows + [fetch.format(n) for n in (1, 2, 2, 3, 5, 6)]
        report = access_stats(trace, contacts)
        self.assertEqual([(r["group"], r["contact"], r["incomplete"]) for r in report["fetch"]],
                         [(2, 1, 2), (3, None, 2)])
        self.assertEqual(report["fetch_groups_missing"], 1)
        self.assertEqual(report["fetch_untimed_excluded_in_trace"], 1)
        self.assertEqual(access_stats(trace, [Touch(500, 600, ())])["fetch"], [])
        for bad in ("6 2 1 1 2 5 4 1", "6 2 1 1 2 5 4 65", "6 2 1 1 5 5 4 2",
                    "6 2 1 3 2 5 4 2", "7 2 1 1 2 7 4 2", "6 2 1 1 2 5 4", "6 2 1 1 2 5 5 2"):
            with self.assertRaisesRegex(ValueError, "fetch"):
                access_stats(rows + ["dodge: AIR fetch v1 2 " + bad], contacts)
        for conflict in (fetch.format(2).replace("33]", "34]"), fetch.format(2).replace("6 2", "7 2")):
            with self.assertRaises(ValueError):
                access_stats(trace + [conflict], contacts)
        v2 = "dodge: AIR fetch v2 2 6 2 1 1 2 5 4 2 9 2 3 5 1 2"
        self.assertEqual(access_stats(rows + [v2], contacts)["fetch"][0]["view_slots"], 3)
        for bad in (v2.replace("9 2 3", "7 2 3"), v2.replace("5 1 2", "5 2 2"), fetch.format(3)):
            with self.assertRaises(ValueError):
                access_stats(rows + [v2, bad], contacts)

    def test_fp16_lifetimes_cross_groups_and_preserve_pending_layouts(self):
        touch = [Touch(100, 510, (120, 220))]
        groups = [f"dodge: AIR access v1 {i} {i*100} {i*100+100} 64 0 22 0 0 0 0 0 0 0 0 0 0 0"
                  for i in range(1, 5)]
        a = "dodge: AIR fp16 v1 1 1 4 150 3 108000 0 0 1 36000 0 0 0 72000"
        b = "dodge: AIR fp16 v1 2 1 0 0 0 0 1 36000 0 0 1 27000 25000 36000"
        d = "dodge: AIR fp16 v1 4 1 0 0 0 0 0 0 1 36000 0 0 0 0"
        s = access_stats(groups + [d, a, a, b], touch)
        self.assertEqual(s["fp16_groups_missing"], 1)
        self.assertEqual([r["pending_end_kib"] for r in s["fp16"]], [72000, 36000, 0])
        self.assertEqual(s["fp16"][1]["peak_back_us"], 25000)
        self.assertNotIn("fp16", access_stats(groups, touch))
        for bad in (b.replace("25000", "28000"), b.replace("36000", "8000"),
                    b.replace("2 1 0", "2 0 0"), b.replace("25000 36000", "25000 0")):
            with self.assertRaisesRegex(ValueError, "AIR fp16"):
                access_stats(groups + [a, bad], touch)

    def test_follow_outcomes_require_the_same_complete_observation_group(self):
        touch = [Touch(100, 300, (120, 220))]
        counts = "64 0 180 40 35 35 18 10 6 10 800000 200000 200000 0"
        rows = [f"dodge: AIR access v1 1 90 110 {counts}", f"dodge: AIR access v1 2 110 180 {counts}",
                f"dodge: AIR access v1 3 180 260 {counts}"]
        follow = "dodge: AIR follow v1 2 10 3 1 1 2 1 1 1 60000 40000"
        stats = access_stats(rows + [follow, follow, follow.replace("v1 2", "v1 1")], touch)
        s = stats["single_contact_groups"]
        self.assertEqual((s["pairs"], s["follow_pairs"], s["pairs_without_follow_record"]), (20, 10, 10))
        self.assertEqual((s["next_read"], s["ended_before_next_use"], s["follow_pending"]), (3, 2, 1))
        self.assertEqual((s["next_read_kib"], s["ended_before_next_use_kib"]), (60000, 40000))
        for bad in (follow.replace("10 3", "10 2"), follow.replace("10 3", "11 4"),
                    follow.replace("60000", "160001"), follow.replace("40000", "16000")):
            with self.assertRaisesRegex(ValueError, "AIR follow"):
                access_stats(rows + [bad], touch)

    def test_first_use_only_matches_real_source_and_clips_overlap(self):
        lines = [s.replace("1001000 997500 998000", "1001000 1006000 1007000")
                  .replace("backboardd at 1000000", "backboardd at 1005000") for s in scene()]
        record = "dodge: scratch 4 3 1 37748736 998000 1004000"
        result = profile(lines + [record, record], 7, "glide")
        self.assertEqual(result["gpu"]["first_use"],
                         {"records": 1, "buffers": 3, "overwritten": 1, "longest_us": 6000})
        source = result["tail"][0]["gpu"]["source"]["first_use"]
        self.assertEqual(source["capacity_bytes"], 37748736)
        self.assertEqual(source["pre_swap_overlap_us"], 3000)
        missing = profile(lines + ["dodge: scratch 4 0 1 0 0 0"], 7, "glide")
        self.assertIsNone(missing["tail"][0]["gpu"]["source"]["first_use"]["longest_us"])
        unrelated = profile(lines + [record.replace("scratch 4", "scratch 15")], 7, "glide")
        self.assertNotIn("first_use", unrelated["tail"][0]["gpu"]["source"])
        self.assertIsNone(unrelated["gpu"]["first_use"])

    def test_reject_invalid_first_use_records(self):
        for record in ("4 0 1 9000000 1 2", "4 2 0 9000000 950000 1000001",
                       "4 1 0 8192 900000 990000", "2 1 0 9000000 900000 995000"):
            with self.assertRaisesRegex(ValueError, "first-use"):
                profile(scene() + ["dodge: scratch " + record], 7, "glide")

    def test_map_phases_need_the_exact_longest_allocation(self):
        lines = scene() + ["dodge: scratch 4 2 0 37748736 994000 1000000"]
        times = "dodge: map v1 4 994000 997000 997000 998300 999900 1000000"
        stats = profile(lines + [times, times], 7, "glide")
        phases = stats["tail"][0]["gpu"]["source"]["first_use"]["phases"]
        self.assertEqual(phases, {"before_relock_us": 3000, "relock_us": 0, "reserve_handle_us": 1300,
                                  "map_pages_us": 1600, "publish_finish_us": 100})
        self.assertEqual(stats["gpu"]["first_use"]["longest_per_submit_phases"], dict(phases, samples=1))
        v2 = times.replace("v1", "v2")
        segmented = profile(lines + [v2 + " 132"], 7, "glide")
        self.assertEqual(segmented["gpu"]["first_use"]["longest_per_submit_phases"],
                         dict(phases, samples=1, segmented_samples=1, physical_segments=132, mapped_pages=9216))
        self.assertEqual(segmented["tail"][0]["gpu"]["source"]["first_use"]["physical_segments"], 132)
        with self.assertRaisesRegex(ValueError, "clock"):
            Timeline([v2 + " 132"], [Touch(10, 20, (11, 15))])
        for bad in (times.replace("994000", "993999"), times.replace("998300", "996000"),
                    times.replace("1000000", "999999"), times.replace("v1 4", "v1 3"),
                    v2, v2 + " 0", v2 + " 9217", times + " 12"):
            with self.assertRaisesRegex(ValueError, "mapping"):
                profile(lines + [bad], 7, "glide")

    def test_wire_costs_only_partition_the_matching_allocation(self):
        lines = scene() + ["dodge: scratch 4 2 0 37748736 994000 1000000",
                           "dodge: map v2 4 994000 997000 997000 998300 999900 1000000 132"]
        wire = "dodge: wire v1 4 994000 994113 994200 994217 996997"
        stats = profile(lines + [wire, wire], 7, "glide")
        use = stats["tail"][0]["gpu"]["source"]["first_use"]
        parts = use["inside_before_relock"]
        self.assertEqual(parts["prepare_us"], 2780)
        self.assertEqual(sum(parts.values()), use["phases"]["before_relock_us"])
        self.assertEqual(stats["gpu"]["first_use"]["inside_before_relock"], dict(parts, samples=1))
        self.assertNotIn("inside_before_relock", profile(lines, 7, "glide")["gpu"]["first_use"])
        for bad in (wire.replace("994000", "994001"), wire.replace("996997", "997001"),
                    wire.replace("994200", "994222"), wire.replace("v1 4", "v1 3")):
            with self.assertRaisesRegex(ValueError, "wiring"):
                profile(lines + [bad], 7, "glide")

    def test_paging_is_same_thread_inside_exact_prepare_not_unclaimed_wall_time(self):
        lines = scene() + ["dodge: scratch 4 2 0 37748736 994000 1000000",
                           "dodge: map v2 4 994000 997000 997000 998300 999900 1000000 132"]
        wire = "dodge: wire v1 4 994000 994113 994200 994217 996997"
        observation = "dodge: paging v1 4 994217 996997 1001 3 1920 1122 870 200 1500 2000"
        stats = profile(lines + [wire, observation, observation], 7, "glide")
        use = stats["tail"][0]["gpu"]["source"]["first_use"]["inside_prepare"]
        self.assertEqual((use["prepare_us"], use["thread_us"], use["page_wait_us"]), (2780, 1001, 1920))
        self.assertEqual(stats["gpu"]["first_use"]["inside_prepare"],
                         dict(samples=1, below_wake_before=1, with_page_wait=1, prepare_us=2780,
                              page_wait_calls=3, page_wait_us=1920, thread_samples=1, thread_us=1001))
        touch = Touch(994217, 996997, ())
        coverage = [Touch(1000000, 1050000, ())]
        tr = Timeline(lines + [wire, observation.replace("1001", "4000")], coverage)
        self.assertIsNone(tr.preparations(touch)[0]["paging"]["thread_us"])
        self.assertFalse(tr.preparations(Touch(touch.down + 1, touch.up, ())))
        self.assertIsNone(Timeline(lines + [wire], coverage).preparations(touch)[0]["paging"])
        with self.assertRaisesRegex(ValueError, "paging"):
            profile(lines + [observation], 7, "glide")
        for a, b in (("994217", "994216"), ("996997", "996998"), ("3 1920", "0 1920"),
                     ("1920", "2782"), ("1500", "2000"), ("1122", "4294967295")):
            with self.assertRaisesRegex(ValueError, "paging"):
                profile(lines + [wire, observation.replace(a, b)], 7, "glide")

    def test_turns_use_gap_start_and_independent_job_start(self):
        # Two cycles, one complete Today-side reversal. Both endpoints
        # resemble this reversal modulo one second, but neither is a turn.
        t = Touch(1000000, 3000000, (1000000, 1016500, 1470000, 1486500,
                                     1969999, 1986499, 2119999, 2136499, 2970000, 2986500))
        trace = Timeline(["tl: R clock ao 90000 mach 91000",
                          *job(1, "backboardd", 980000, 990000, 996000),
                          *job(2, "backboardd", 1950000, 1970000, 1977000),
                          *job(3, "backboardd", 2119000, 2120000, 2128000),
                          *job(4, "backboardd", 3010000, 3020000, 3030000)], [t])
        groups = reversal_stats(t, trace, 2)
        self.assertEqual(sum(g["intervals"] for g in groups.values()), 9)
        self.assertEqual([groups[k]["between_16_17ms"] for k in ("today", "interior", "outside")],
                         [1, 1, 3])
        self.assertEqual(groups["today"]["compositor"]["median_us"], 7000)
        self.assertEqual(groups["outside"]["compositor"]["median_us"], 8000)
        self.assertIsNone(reversal_stats(t, Timeline([], [t]), 2)["today"]["compositor"])

    def test_opening_keeps_cold_pull_and_missing_second_separate(self):
        touches = [
            Touch(100, 150000, (101, 120100)),
            Touch(200000, 400000, (200010, 390000)),
            Touch(500000, 600000, (500110, 575000)),
            Touch(700000, 760000, (710000, 720000)),
            Touch(800000, 900000, (810000,)),
            Touch(910000, 990000, (911000, 925000)),
        ]
        tail = [{"end_us": 390000}, {"end_us": 575000}]
        stats = opening_stats(touches, tail, Timeline([], touches))
        self.assertEqual(stats["first"]["second_us"], 120000)
        self.assertEqual(stats["first_gap_in_tail"], 1)
        self.assertEqual(stats["repeats"], 2)
        self.assertEqual(stats["second_us"], {"count": 1, "median": 75000, "at_least_75ms": 1})
        self.assertIsNone(stats["busy_us"]["median"])

    def test_transfer_gates_and_partial_poster_overlap(self):
        report = profile(scene(), 7, "glide")
        self.assertNotIn("private-name", str(report))
        gpu = report["gpu"]
        self.assertEqual(gpu["contact_busy_pct"], 20)
        self.assertEqual(gpu["compositor"]["poster_us"], 8000)
        self.assertEqual(gpu["compositor"]["prior_surface_match"], 1)
        self.assertEqual(gpu["compositor"]["poster_not_started"], 1)
        frame, = report["tail"]
        self.assertEqual(sum(frame["stages"].values()), 20000)
        self.assertEqual(frame["gpu"]["during_wait_us"],
                         {"MercuryPosterExtension": 7000, "backboardd": 2000})
        self.assertEqual(frame["gpu"]["unassigned_us"], 1000)
        source = frame["gpu"]["source"]
        self.assertEqual((source["fence"], source["eop_to_ready_us"]), (4, 1000))
        self.assertEqual(source["history"]["previous"][0]["fence"], 2)
        self.assertEqual(source["history"]["unresolved"], 1)

    def test_missing_records_never_replaced_by_nearest_job(self):
        old = [line for line in scene() if not line.startswith(("dodge: source", "dodge: refs", "dodge: ao"))]
        report = profile(old, 7, "glide")
        self.assertIsNone(report["tail"][0]["gpu"]["source"])
        self.assertEqual(report["gpu"]["compositor"]["prior_surface_unknown"], 1)
        bare = [line for line in old if not line.startswith(("tl:", "dodge: stages"))]
        report = profile(bare, 7, "glide")
        self.assertIsNone(report["gpu"])
        self.assertEqual(report["tail"][0]["gap_us"], 20000)
        self.assertIsNone(report["tail"][0]["stages"])

    def test_reject_corrupt_timeline(self):
        future = [line.replace("24 6 4", "24 6 5") for line in scene()]
        with self.assertRaisesRegex(ValueError, "readiness"):
            profile(future, 7, "glide")
        for bad in (["dodge: source 90 1021000 24 6 5"], ["dodge: ao 996000 998000 998001"],
                    ["dodge: refs 4 0 1 0"], job(3, "backboardd", 999001, 1004000, 1008000),
                    ["dodge: GPU recovery completed"]):
            with self.assertRaises(ValueError):
                profile(scene() + bad, 7, "glide")
        for prefix in ("tl: Q 3 ", "tl: R 4 ", "tl: R 5 ", "tl: R clock"):
            with self.assertRaises(ValueError):
                profile([s for s in scene() if not s.startswith(prefix)], 7, "glide")

    def test_idle_gap_and_simultaneous_waiters(self):
        lines = ["tl: R clock ao 1 mach 1001",
                 *job(1, "other", 4000, 4100, 5000),
                 *job(2, "MercuryPosterExtension", 7000, 9000, 24000),
                 *job(3, "backboardd", 10000, 24000, 25000),
                 *job(4, "backboardd", 11000, 25000, 26000),
                 *job(5, "other", 32000, 33000, 34000)]
        touches = [Touch(8000, 12000, (9000,)), Touch(22000, 31000, (27000,))]
        result = Timeline(lines, touches).contact_stats(touches)
        self.assertEqual(result["contact_gpu_us"]["MercuryPosterExtension"], 5000)
        self.assertEqual(result["compositor"]["poster_us"], 27000)
        self.assertEqual(result["compositor"]["over_one_beat"], 2)
