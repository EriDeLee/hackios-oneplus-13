import unittest

from driver_profile import report
from frame_profile import COMPOSITOR, POSTER


BB = "[backboardd 33] dodge: "
WP = "say 42 MercuryPosterExtension: [MercuryPosterExtension 42] dodge: "
TAKE = WP + "IR3 schedule 1 instructions 645/642 nops 20/17 ss 60/58 sy 70/69 single 92/89 cost 321 us"
DRAW = WP + "poster stage 1 1440x3168 count 21600 instructions 642 nops 17 preamble 8 regs 14 width 64 tex 6 sfu 32 ss 58 sy 69"
MESH = WP + "AIR mesh 512 u16 480 indices 11059200 total 2048 peak 14 us"
TALLY = "[backboardd 33] annibaledrm[33]: calls in 4002 ms, selector:calls/us 0x46:24/1280 0x7e:3/60"


class DriverTests(unittest.TestCase):
    def test_loop_observation_is_not_a_selected_schedule(self):
        line = WP + "IR3 loop v1 2441 1130 2430 1119 800 460 33 80 820 480 33 85 500"
        result = report([line])
        self.assertFalse(result["ir3_comparisons"])
        trial, = result["ir3_loop_trials"]
        self.assertEqual(trial["original"]["loop_nops"], 460)
        self.assertEqual(trial["diagnostic_only"]["loop_nops"], 480)
        with self.assertRaises(ValueError):
            report([line.replace("820 480", "820 900")])

    def test_compare_rejections_cost_cpu_too(self):
        rejected = TAKE.replace("schedule 1", "schedule 0").replace("70/69", "70/99").replace("321", "800")
        stats = report([TAKE, rejected])["ir3_comparisons"][POSTER]
        self.assertEqual((stats["reported"], stats["adopted"], stats["extra_compile_us"]), (2, 1, 1121))
        self.assertEqual((stats["nops_removed"], stats["sy_estimate_reduction"]), (3, 1))
        self.assertEqual(stats["single_estimate_reduction"], 3)
        self.assertEqual(stats["max_extra_us"], 800)
        for bad in ("70/99", "70/71"):
            with self.assertRaises(ValueError):
                report([TAKE.replace("70/69", bad)])

    def test_dense_and_periodic_are_separate_from_complete_mesh_groups(self):
        other = DRAW.replace("stage 1 ", "stage 509 ")
        values = report([DRAW, DRAW, other, MESH, MESH, MESH[:-7]])
        stage, = values["poster_stage_shapes"]
        self.assertEqual((stage["first_32"], stage["periodic"], stage["elements"]), (1, 1, 21600))
        self.assertEqual(values["poster_mesh"], {"draws": 1024, "u16": 960, "u32": 64, "indices": 22118400,
                                                 "total_us": 4096, "mean_us": 4.0, "peak_us": 14})
        self.assertEqual(values["incomplete_lines"], {"driver": 1})
        for bad in (other.replace("509", "510"), DRAW.replace("642", "643"), MESH.replace("480", "513"),
                    MESH.replace("2048", "9"), DRAW.replace("64 tex", "128 tex"), DRAW.replace(WP, BB)):
            with self.assertRaises(ValueError):
                report([DRAW, bad])

    def test_calls_and_milestones_are_different_units(self):
        memory = BB + "Metal memory queries 8 active 42000 KiB"
        bindings = BB + "AIR stages 8192 vertex 5000 direct 4812 plain 8182"
        values = report([memory, memory.replace("8 active 42000", "16 active 33000"), bindings,
                         BB + "surface close retries 4", BB + "surface close retries 8",
                         TALLY, TALLY, TALLY.replace("backboardd", "private-process"), TALLY[:-3]])
        self.assertNotIn("private-process", str(values))
        self.assertEqual(values["driver_calls"][COMPOSITOR]["surface"], {"calls": 6, "us": 120})
        self.assertEqual(values["compositor_memory"], {"query_milestone": 16, "max_sampled_active_kib": 42000})
        self.assertEqual(values["close_retry_milestone"][COMPOSITOR], 8)
        self.assertEqual(values["compositor_bindings"]["direct"], 4812)
        self.assertIsNone(values["poster_mesh"])
        self.assertEqual(values["incomplete_lines"], {"tally": 1})
        for bad in (TALLY + " 0x46:3/60", memory.replace("8 active", "3 active"),
                    bindings.replace("4812", "6000"), BB + "surface close retries 7"):
            with self.assertRaises(ValueError):
                report([bad])

    def test_eligible_draws_do_not_imply_a_narrow_binding(self):
        layout = BB + ("AIR native 8192 masked 8100 shader 8100 eligible 8074 bound 6945 "
                       "initialized 8162 fp16 8192 imported 0 views 0")
        group = report([layout, layout])["native_two_target_draws"]
        self.assertEqual((group["draws"], group["eligible"], group["bound"]), (16384, 16148, 13890))
        with self.assertRaises(ValueError):
            report([layout.replace("6945", "8075")])

    def test_pressure_reports_count_returns_but_not_idle_bytes_twice(self):
        unavailable = BB + "cold images v1 1 4294967295 0 0 0 0 0 11 us"
        a = BB + "cold images v1 2 19328 20 23552 15360 4 8192 230 us"
        b = BB + "cold images v1 3 3648 16 15360 7168 1 7168 170 us"
        values = report([a, b, unavailable, a])["cold_images"]
        self.assertEqual(values, {"reports": 3, "unknown_pressure": 1, "below_384_mib": 2,
                                  "max_examined": 20, "max_sampled_idle_kib": 23552,
                                  "max_sampled_cold_kib": 15360, "returned_objects": 5,
                                  "returned_kib": 15360, "reported_cost_us": 411, "max_cost_us": 230})
        for bad in (a.replace("19328", "24576"), a.replace("8192", "9216"),
                    b.replace("16 15360", "1 7168"), b.replace("v1 3", "v1 2"),
                    b.replace(" 1 7168", " 0 7168")):
            with self.assertRaises(ValueError):
                report([a, bad])
