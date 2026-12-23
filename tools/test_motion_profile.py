import unittest

import gesture_timing as timing
from motion_profile import motion, pull_end
from frame_profile import Timeline
from test_frame_profile import job


def tap():
    return ["dodge-test: begin 10", "dodge-test: action-id 1",
            "dodge-test: down-us 1000000", "dodge-test: up-us 1070000",
            "dodge-test: touch-worst-us 0",
            "dodge: shown 5 8 12 5 990000 15000 65000 60000 11000",
            "dodge: stages 9 990000 996000 997000 999000 1000000 1005000 1000000",
            "dodge: stages 11 1070000 1100000 1101000 1119000 1120000 1130000 1070000",
            "dodge-test: observed-us 1970500", "dodge-test: complete 10",
            "dodge: shown 6 13 14 2 1275000 800000"]


class MotionTests(unittest.TestCase):
    def test_release_frame_already_requested_before_lift(self):
        # One contact frame finishes exactly at lift, then an in-flight one.
        data = [l.replace("1100000 1101000", "1069000 1071000") for l in tap()]
        data += ["dodge: stages 12 1130000 1133000 1134000 1135000 1136000 1141000 1100000",
                 "dodge: producer v1 1 4 1060000 1138000 1140000 0 0 0",
                 "tl: R clock ao 90000 mach 91000", "dodge: ao 996000 997000 997001",
                 *job(1, "backboardd", 960000, 975000, 980000),
                 *job(2, "SpringBoard", 1110000, 1120000, 1122000),
                 *job(3, "backboardd", 1131000, 1132000, 1137000),
                 *job(4, "Other", 1980000, 1990000, 2000000)]
        def release(lines):
            return motion(lines, 10, "action-settings")["actions"][0]["tap_release"]
        row = release(data)
        self.assertTrue(row["first_in_flight"])
        self.assertEqual((row["first_new_submit_us"], row["first_new_completion_us"]), (63000, 71000))
        self.assertEqual(sum(row["wall_us"].values()), 63000)
        self.assertEqual(row["queue_reports"], [
            dict(client="SpringBoard", from_lift_us=40000, words=42, busy_in_window_us=2000),
            dict(client="backboardd", from_lift_us=61000, words=42, busy_in_window_us=1000)])
        self.assertEqual(row["sampled_main_turns"][0]["pre_ca_overlap_us"], 63000)
        self.assertEqual(row["springboard_thread_windows"], [])
        missing = release([l for l in data if "stages 11 " not in l])
        self.assertNotIn("wall_us", missing)
        self.assertIsNone(missing["first_new_completion_us"])
        with self.assertRaises(ValueError):
            release([l.replace("11 1070000", "11 1069999") for l in data])

    def test_late_pull_crossing_release_uses_confirmed_source_and_clipped_commit(self):
        t = timing.Touch(1000000, 1450000, (1100000, 1340000, 1382000))
        post = (1490000, 1502000)
        lines = ["tl: R clock ao 90000 mach 91000", "dodge: ao 996000 997000 997001",
                 *job(1, "backboardd", 960000, 975000, 980000),
                 *job(2, "backboardd", 1370000, 1372000, 1378000),
                 *job(3, "backboardd", 1460000, 1461000, 1462000),
                 *job(4, "Other", 1460500, 1462000, 1463000),
                 *job(5, "backboardd", 1461000, 1463000, 1465000),
                 *job(6, "backboardd", 1463000, 1465000, 1473000),
                 *job(7, "Other", 1540000, 1541000, 1542000),
                 "dodge: source 14 1490000 1 1 6",
                 "dodge: stages 14 1382000 1470000 1471000 1474000 1478000 1490000 1465000"]
        spans = [timing.Touch(t.down, 1510000, t.frames + post)]
        trace = Timeline(lines, spans)
        rows = {r["end_us"]: r for r in timing.slow_frames(lines, spans)}
        gaps = [(24 * 1371000, 0, [24 * a for a in (1372000, 1373000, 1457000, 1458000, 1465000, 1466000)])]
        calls = [{"functions": {"intervals_ticks": [(24 * lo, 24 * hi)]}}
                 for lo, hi in [(1371000, 1402000), (1390000, 1412000), (1465000, 1479000), (1480000, 1489000)]]
        s = pull_end(t, post, rows, trace, gaps, calls)
        pair = s["longest_from_320ms"]
        self.assertEqual(pair, s["across_lift"])
        self.assertEqual((pair["interval_us"], pair["after_lift_us"]), (108000, 40000))
        self.assertEqual(pair["before_swap_commits"]["observed_us"]["record"], 75000)
        self.assertEqual(pair["before_swap_functions"], {"calls_intersecting": 3, "observed_union_us": 35000})
        self.assertNotIn("before_swap_functions", pull_end(t, post, rows, trace, gaps)["across_lift"])
        self.assertEqual(sum(pair["before_swap_wall_us"].values()), 88000)
        tail = pair["compositor_ending_at_source"]
        self.assertEqual([j["fence"] for j in tail], [3, 5, 6])
        self.assertEqual(tail[0]["since_previous_q_us"], 90000)
        self.assertNotIn("stages", pull_end(t, post, {}, trace, gaps)["across_lift"])
        self.assertNotIn("across_lift", pull_end(t, (), rows, trace, gaps))
        self.assertNotIn("longest_from_320ms", pull_end(timing.Touch(t.down, t.up, t.frames[:1]),
                                                      post, {}, trace, gaps))

    def test_backdrop_request_keeps_nested_render_and_prior_warmup_separate(self):
        def stamp(n, warm, start, end, count, render, valid, same):
            return (f"say 29 SpringBoard: dodge: backdrop v1 {n} {warm} 14 {start*24} {end*24} "
                    f"{count} {render*24} {valid} {same}")
        initial = stamp(1, 1, 400000, 625000, 1, 221000, 1, 0)
        held = stamp(2, 0, 1010000, 1012000, 0, 0, 1, 1)
        cold = stamp(3, 0, 1180000, 1420000, 1, 231000, 1, 0)
        spill = stamp(4, 0, 1940000, 1980000, 1, 39000, 1, 0)
        def parse(*lines):
            return motion(tap() + list(lines), 10, "action-settings")
        r = parse(cold, initial, held, held, spill)
        self.assertEqual(r["backdrop_warmup_before_scene"][0]["lookup_us"], 225000)
        a, b = r["actions"][0]["backdrop"]
        self.assertTrue(a["same_image_as_warmup"])
        self.assertEqual((b["lookup_us"], b["render_inside_lookup_us"]), (240000, 231000))
        self.assertFalse(parse(held)["actions"][0]["backdrop"][0]["warmup_recorded"])
        self.assertNotIn("backdrop", parse()["actions"][0])
        for bad in (stamp(3, 0, 1011000, 1100000, 0, 0, 0, 0), stamp(3, 0, 1460000, 1560000, 1, 100001, 1, 0),
                    stamp(3, 1, 1460000, 1560000, 0, 0, 1, 0), stamp(3, 0, 1460000, 1560000, 0, 0, 0, 1),
                    cold.replace("29 SpringBoard", "30 SpringBoard")):
            with self.assertRaisesRegex(ValueError, "backdrop"):
                parse(initial, held, bad)
        for bad in (stamp(1, 1, 400000, 625000, 0, 0, 0, 0),
                    stamp(3, 1, 1180000, 1420000, 1, 231000, 1, 0),
                    "say 28 SpringBoard: dodge: producer v1 1 1 1010000 1010010 1020000 0 0 0"):
            with self.assertRaisesRegex(ValueError, "backdrop"):
                parse(bad, held)

    def test_backdrop_overlap_keeps_partial_ticks_and_other_clients_separate(self):
        rows = ["say 29 SpringBoard: dodge: producer v1 1 2 1100000 1110000 1140000 0 0 0",
                "say 30 Preferences: dodge: producer v1 2 2 1100000 1120000 1170000 0 0 0",
                "say 29 SpringBoard: dodge: backdrop v1 1 0 14 26400012 27360024 0 0 1 0",
                "annibalemetal[backboardd 33]: dodge: compositor gap v1 6 0 " + " ".join(
                    str(t * 24) for t in (1090000, 1130000, 1130000, 1135000, 1135000, 1136000, 1137000))]
        row, = motion(tap() + rows, 10, "action-settings")["actions"][0]["backdrop"]
        self.assertEqual(row["begin_from_lift_us"], 30000.5)
        self.assertEqual(row["main_turn_overlap"], [dict(sequence=2, pre_ca_us=9999.5, ca_band_us=30000)])
        self.assertEqual(row["compositor_overlap"]["observed_us"]["before_request"], 29999.5)
        self.assertEqual(row["compositor_overlap"]["unobserved_us"], 3001)

    def test_first_swap_only_counts_the_matched_pre_request_interval(self):
        gap = "annibalemetal[backboardd 33]: dodge: compositor gap v1 7 0 " + " ".join(
            str(t * 24) for t in (995000, 1002000, 1002500, 1003000, 1006000, 1010000, 1015000))
        self.assertNotIn("before_first_swap", motion(tap() + [gap], 10, "action-settings")["actions"][0])
        lines = [l.replace("996000 997000 999000 1000000", "1004000 1004001 1004002 1004003") for l in tap()]
        phase = motion(lines + [gap], 10, "action-settings")["actions"][0]["before_first_swap"]
        self.assertEqual(phase["interval_us"], 4000)
        self.assertEqual(phase["observed_us"]["before_request"], 2000)
        self.assertEqual(phase["observed_us"]["enter_commit"], 1000)
        self.assertEqual(phase["unobserved_us"], 0)

    def test_compositor_recording_can_begin_before_previous_commit_finishes(self):
        def stamp(i, deferred, *marks):
            ticks = " ".join(str(24 * n) for n in marks)
            return f"annibalemetal[backboardd 33]: dodge: compositor gap v1 {i} {deferred} {ticks}"
        a = stamp(10, 0, 998000, 1010000, 1011000, 1015000, 1016000, 1020000, 1025000)
        b = stamp(11, 0, 1025000, 1013000, 1014000, 1032000, 1034000, 1038000, 1040000)
        d = stamp(13, 1, 1045000, 1046000, 1047000, 1055000, 1060000, 1062000, 1079000)
        action, = motion(tap() + [d, b, a, b], 10, "action-settings")["actions"]
        gap, = action["long_gap_commits"]
        self.assertEqual(gap["observed_us"], dict(before_request=5000, acquire_slot=1000, record=11000,
                                                  enter_commit=3000, replay=8000, flush=7000))
        self.assertEqual((gap["interval_us"], gap["deferred_us"], gap["unobserved_us"]), (65000, 25000, 5000))
        for bad in (b.replace(" 33]", " 41]"), b.replace("24600000", "24599999"), a.replace(" 10 0 ", " 12 0 ")):
            with self.assertRaises(ValueError):
                motion(tap() + [a, bad], 10, "action-settings")

    def test_recording_needs_matching_process_buffer_and_both_edges(self):
        gap = "annibalemetal[backboardd 33]: dodge: compositor gap v1 7 0 " + " ".join(
            str(t * 24) for t in (999000, 1000000, 1001000, 1041000, 1043000, 1046000, 1048000))
        record = ("annibalemetal[backboardd 33]: dodge: record v1 7 24024000 24984000 6200 "
                  "2 720000 1 24000 0 0 0 0 0 0 9 72000 0 0 0 0 0 0")
        def parse(*rows):
            return motion(tap() + [gap, *rows], 10, "action-settings")["actions"][0].get("recordings", [])
        r, = parse(record, record)
        self.assertEqual((r["wall_us"], r["thread_us"], r["unclassified_us"]), (40000, 6200, 6000))
        self.assertEqual(r["calls"]["texture"], {"count": 2, "wall_us": 30000})
        self.assertFalse(parse(record.replace("33]", "34]")))
        self.assertFalse(parse(record.replace("v1 7", "v1 8")))
        self.assertIsNone(parse(record.replace("6200", "45000"))[0]["thread_us"])
        for bad in (record.replace("24024000", "24024001"), record.replace("24984000", "24984001"),
                    record.replace("2 720000", "0 720000"), record.replace("720000", "960001")):
            with self.assertRaisesRegex(ValueError, "recording"):
                parse(bad)

    def test_slow_textures_pair_only_nested_requests_from_the_recording_thread(self):
        prefix = "annibalemetal[backboardd 33]: dodge: "
        gap = prefix + "compositor gap v1 7 0 " + " ".join(
            str(t * 24) for t in (999000, 1000000, 1001000, 1041000, 1043000, 1046000, 1048000))
        record = prefix + "record v1 7 24024000 24984000 6200 3 720000 " + "0 0 " * 8
        a = prefix + "texture v1 7 469 1 3 24050000 24530000 1440 3168 115 5 1 37470208"
        b = prefix + "texture v1 7 469 3 3 24600000 24840000 1440 3168 80 5 0 18759680"
        req = "[backboardd 33] dodge: make v1 469 24053000 24528000 37470208 1"
        def parse(*lines):
            action, = motion(tap() + [gap, record, *lines], 10, "action-settings")["actions"]
            return action["recordings"][0]["slow_textures"]
        s = parse(b, a, req, req, req.replace("469", "470"), req.replace("33]", "44]"),
                  req.replace("24053000 24528000", "24529000 24837000"))
        self.assertEqual(s["unobserved"], 1)
        self.assertEqual([len(r["observed_slow_requests"]) for r in s["calls"]], [1, 0])
        self.assertTrue(s["calls"][0]["private_fp16"])
        for bad in (b.replace("24600000", "24529000"), b.replace("469", "478"),
                    b.replace("24840000", "24840001"), b.replace("3 3", "3 4"),
                    b.replace("80 5 0", "80 5 1")):
            with self.assertRaisesRegex(ValueError, "texture"):
                parse(a, bad)

    def test_icon_close_overlaps_only_the_idle_part_before_queue(self):
        icon = "annibalemetal[iconservicesagent 88]: "
        commit = icon + "tl: cb 2209 encode 93424 refresh 500 flush 223 at 1120000"
        draw = icon + "dodge: icon draw v1 2209 8 24024000 26880000"
        # Close 1060..1110 ms, release gap 1070..1130. The preceding
        # job ends at 1074 ms and the next one queues at 1100 ms.
        close = "[iconservicesagent 88] dodge: icon expiry v1 0 100 8 25440000 26640000"
        trace = ["tl: R clock ao 90000 mach 91000", "dodge: ao 996000 997000 997001",
                 *job(1, "backboardd", 960000, 975000, 992000),
                 *job(2, "Preferences", 1065000, 1069000, 1074000),
                 *job(3, "iconservicesagent", 1100000, 1105000, 1118000),
                 *job(4, "Other", 1980000, 1990000, 2000000)]
        def result(rows):
            return motion(tap() + rows, 10, "action-settings")["actions"][0]
        old = result([commit, commit])["icon_service"]
        self.assertEqual(old["commit_reports"][0]["report_relative_us"], 120000)
        self.assertFalse(old["timed_draws"])
        row = result(trace + [commit, draw, close, close, close.replace("100 8", "100 9")])
        self.assertEqual(row["first_submission"]["iconservicesagent"]["queued_us"], 100000)
        timed, = row["icon_service"]["timed_draws"]
        self.assertEqual((timed["close_in_lift_gap_us"], timed["close_in_lift_gap_before_q_us"]), (40000, 26000))
        self.assertNotIn("close_in_lift_gap_before_q_us",
                         result([draw, close])["icon_service"]["timed_draws"][0])
        self.assertNotIn("close_in_lift_gap_us", result([draw])["icon_service"]["timed_draws"][0])
        self.assertIsNone(result([commit.replace("1120000", "930000")])["icon_service"])

    def test_cpu_time_is_not_wall_time_or_an_inference_from_a_stack(self):
        def sample(t, cpu, state=1, gesture=4, phase=2, began=1084000, cost=12):
            return (f"say 29 SpringBoard: dodge: turn 38 at {t} cpu1 {gesture} {phase} "
                    f"{began} {cost} {cpu} {state} libsystem_kernel.dylib+0x12")
        def windows(*rows):
            return motion(tap() + list(rows), 10, "action-settings")["actions"][0]["springboard_thread_windows"]
        a = sample(1122000, 520000)
        b = sample(1138000, 520300, 3)
        c = sample(1154000, 536100)
        result = windows(c, a, b, a)
        self.assertEqual([w["cpu_us"] for w in result], [300, 15800])
        self.assertEqual(result[0]["wall_us"], 16000)
        self.assertEqual(result[0]["states"], ["runnable", "waiting"])
        self.assertEqual(result[1]["phase"], "short_release")
        self.assertNotIn("dylib", str(result))
        for bad in (sample(1138000, 0, 0), sample(1138000, 519000), sample(1138000, 540000),
                    sample(1138000, 520300, gesture=5), sample(1138000, 520300, phase=1),
                    sample(1138000, 520300, began=1100000), sample(1138000, 520300, cost=1001),
                    sample(1200000, 520300), sample(1970000, 520300)):
            self.assertFalse(windows(a, bad))
        with self.assertRaises(ValueError):
            windows(a, sample(1122000, 5000))

    def test_main_thread_work_clipped_at_edges_and_bar_is_inclusive(self):
        a = "dodge: producer v1 1 4 990000 1004000 1019000 2 11000 5"
        b = "dodge: producer v1 2 1 1960000 1980000 2100000 0 0 0"
        c = "dodge: producer v1 1 5 2300000 2312000 2320000 1 400 0"
        result = motion(tap() + [a, b, c, a, "dodge-display: SpringBoard main loop timing ready"],
                        10, "action-settings")
        self.assertEqual(result["observer_markers"], ["SpringBoard"])
        sb, app = result["actions"][0]["sampled_main_turns"]
        self.assertEqual((sb["client"], sb["start_relative_us"], sb["pre_ca_overlap_us"],
                          sb["ca_band_overlap_us"], sb["layout_us"], sb["suppressed_before"]),
                         ("SpringBoard", -10000, 4000, 15000, 11000, 5))
        self.assertEqual((app["pre_ca_overlap_us"], app["ca_band_overlap_us"]), (10000, 0))
        for bad in (a.replace("11000", "33000"), a.replace("1 4", "1 5"),
                    b.replace(" 0 0 0", " 0 2 0"), b.replace("1960000", "1990000")):
            with self.assertRaises(ValueError):
                motion(tap() + [a, bad], 10, "action-settings")

    def test_release_edge_not_an_internal_interval_or_proof_of_launch(self):
        result = motion(tap(), 10, "action-settings")
        action, = result["actions"]
        self.assertTrue(action["first_transfer"]["in_flight"])
        self.assertEqual(action["touch"]["transfers"], 2)
        post = action["post"]
        self.assertEqual((post["transfers"], post["first_us"], post["edge_gap_us"]), (3, 60000, 60000))
        self.assertEqual(post["edge_stages"]["before_swap_us"], 30000)
        self.assertEqual(post["internal_gaps"], 2)
        self.assertEqual(post["longest_us"], 134000)
        self.assertNotIn("worst_stages", post)
        self.assertNotIn("first_submission", action)
        self.assertNotIn("low_1_fps", result)

    def test_gpu_edges_use_submission_clock_not_client_order(self):
        trace = ["tl: R clock ao 90000 mach 91000",
                 *job(1, "Preferences", 960000, 975000, 992000),
                 *job(2, "backboardd", 996000, 997000, 1003000),
                 *job(3, "SpringBoard", 1001500, 1004000, 1015000),
                 *job(4, "Preferences", 1065000, 1069000, 1074000),
                 *job(5, "backboardd", 1100000, 1105000, 1118000),
                 *job(6, "Other", 1980000, 1990000, 2000000)]
        a, = motion(tap() + trace, 10, "action-settings")["actions"]
        self.assertEqual(a["first_submission"]["Preferences"], {"queued_us": 65000, "retired_us": 74000})
        self.assertEqual(a["first_submission"]["backboardd"]["queued_us"], 100000)
        self.assertEqual(a["touch"]["gpu_us"]["Preferences"], 1000)
        self.assertEqual(a["post"]["gpu_us"]["Preferences"], 4000)

    def test_switcher_separates_stationary_hold(self):
        lines = ["dodge-test: begin 11", "dodge-test: action-id 3", "dodge-test: drag-stop-us 1280000",
                 "dodge-test: down-us 1000000", "dodge-test: up-us 1560000",
                 "dodge-test: touch-worst-us 0", "dodge-test: observed-us 2460100",
                 "dodge-test: complete 11", "dodge: shown 5 3 8 6 990000 20000 270000 125000 155000 1000000"]
        a, = motion(lines, 11, "action-switcher")["actions"]
        self.assertEqual([a[k]["transfers"] for k in ("touch", "hold", "post")], [2, 2, 0])
        self.assertEqual(a["hold"]["edge_gap_us"], 125000)
        self.assertIsNone(a["post"]["longest_us"])
        with self.assertRaisesRegex(ValueError, "hold"):
            motion([s.replace("1280000", "1280001") for s in lines], 11, "action-switcher")

    def test_reject_missing_tail_contamination_wrong_scene_and_replay(self):
        for bad in (tap()[:-1], tap()[0:1] + tap()[2:], tap()[:1] + ["dodge-test: begin 11"] + tap()[1:],
                    tap() + tap(), [s.replace("1970500", "1900000") for s in tap()],
                    [s.replace("shown 6", "shown 7") for s in tap()]):
            with self.assertRaises(ValueError):
                motion(bad, 10, "action-settings")
        for wrong in ("action-resume", "glide"):
            with self.assertRaises(ValueError):
                motion(tap(), 10, wrong)
        with self.assertRaises(ValueError):
            timing.capture(tap(), 10, "glide")

    def test_menu_and_longer_switcher_hold_are_not_old_actions(self):
        lines = ["dodge-test: begin 1", "dodge-test: action-id 16", "dodge-test: drag-stop-us 1340000",
                 "dodge-test: down-us 1000000", "dodge-test: up-us 1990000",
                 "dodge-test: touch-worst-us 0", "dodge-test: observed-us 2890100",
                 "dodge-test: complete 1", "dodge: shown 1 1 5 5 990000 30000 420000 720000 1000000"]
        a, = motion(lines, 1, "action-switcher-hold")["actions"]
        self.assertEqual([a[k]["transfers"] for k in ("touch", "hold", "post")], [1, 1, 1])
        with self.assertRaises(ValueError):
            timing.capture(lines, 1, "action-switcher")
        with self.assertRaisesRegex(ValueError, "hold"):
            timing.capture([s.replace("1340000", "1350000") for s in lines], 1, "action-switcher-hold")
        eased = [s.replace("action-id 16", "action-id 17") for s in lines]
        with self.assertRaises(ValueError):
            timing.capture(eased, 1, "action-switcher-hold")
        a, = motion(eased, 1, "action-switcher-ease")["actions"]
        self.assertEqual([a[k]["transfers"] for k in ("touch", "hold", "post")], [1, 1, 1])
        lines[1:3] = ["dodge-test: action-id 15"]
        lines[3] = "dodge-test: up-us 1750000"
        touch, = timing.capture(lines, 1, "action-icon-menu")
        self.assertEqual(touch.up - touch.down, 750000)
        with self.assertRaises(ValueError):
            timing.capture(lines, 1, "action-settings")

    def test_contact_score_excludes_every_release_frame(self):
        lines = ["dodge-test: begin 2"]
        for i in range(8):
            when = 1_000_000 + i * 900_000
            lines += [f"dodge-test: down-us {when}", f"dodge-test: up-us {when + 300000}",
                      f"dodge: shown {i+1} 5 9 5 {when-1} 10001 10000 300000 200000"]
        lines += ["dodge-test: complete 2", "dodge: shown 9 1 1 1 9000000"]
        values = motion(lines, 2, "notices-eight")["actions"]
        self.assertEqual([v["post"]["transfers"] for v in values], [2] * 8)
        self.assertEqual([v["direction"] for v in values], ["pull", "dismiss"] * 4)
        self.assertEqual(timing.summary(timing.capture(lines, 2, "notices-eight"))["low_1_fps"], 100)
        with self.assertRaisesRegex(ValueError, "another contact"):
            motion(lines, 2, "notices-eight", 600000)
