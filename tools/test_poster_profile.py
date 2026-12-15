import unittest

from frame_profile import Timeline
from gesture_timing import Touch
from poster_profile import poster_passes
from test_driver_profile import DRAW, WP
from test_frame_profile import scene


LINK = WP + "poster link v1 1 2 4 97001"
RANGE = WP + "poster range v1 1 5100123 300000 400000"
NEXT = "dodge: roles 3 97001 7 0 0 0 0 0 0"


def measure(extra, next_role=NEXT):
    lines = [s for s in scene() if "dodge: refs" not in s]
    lines += ["dodge: refs 2 1 0 0", "dodge: refs 3 1 1 0", "dodge: refs 4 2 1 0",
              "dodge: roles 2 97001 6 0 0 0 0 0 0", next_role,
              "dodge: roles 4 289 1 97001 1 0 0 0 0", *extra]
    return poster_passes(lines, Timeline(lines, [Touch(997000, 1010000, ())]),
                         [Touch(997000, 998000, ())], 12000)


class PassTests(unittest.TestCase):
    def test_pm4_comparison_names_one_draw_not_a_whole_pass(self):
        packet = WP + "PM4 shadow v1 1 2 21600 1"
        def sample(*lines):
            return measure([LINK, RANGE, DRAW, *lines])["linked_passes"][0]["sampled_packet"]
        self.assertIsNone(sample(packet.replace("v1 1", "v1 509"), packet.replace("42]", "63]")))
        self.assertEqual(sample(packet, packet), {"result": "matched", "index_bytes": 2})
        self.assertEqual(sample(packet[:-1] + "2")["result"], "different")
        with self.assertRaises(ValueError):
            sample(packet.replace("21600", "8640"))

    def test_two_passes_on_one_fence_have_independent_clocks(self):
        link = WP + "poster link v1 509 2 2 0"
        stamp = WP + "poster range v1 509 880000 0 35000"
        stage = DRAW.replace("stage 1 ", "stage 509 ").replace("1440x3168", "720x1584")
        result = measure([LINK, RANGE, DRAW, LINK, RANGE, link, stamp, stage])
        a, b = result["linked_passes"]
        self.assertFalse(result["excluded"])
        self.assertEqual((a["draws_in_pass"], a["pass_ns"], a["queued_during"]), (4, 5100123, "touch"))
        self.assertEqual(a["next_output_use"], "poster_store_and_sample")
        self.assertEqual((b["sampling"], b["stage_sample"]["width"], b["pass_ns"]), ("periodic", 720, 880000))
        self.assertIsNone(b["next_output_use"])
        self.assertNotIn("97001", str(result))
        self.assertNotIn(" 42]", str(result))
        over = measure([LINK, RANGE, DRAW, link, stamp.replace("880000", "950000"), stage])
        self.assertEqual(over, {"linked_passes": [], "excluded": {"outside_job_budget": 2}})

    def test_exact_sample_and_surface_required(self):
        self.assertIsNone(measure([DRAW, RANGE]))
        self.assertEqual(measure([LINK, RANGE])["excluded"], {"missing_stage": 1})
        self.assertEqual(measure([LINK, DRAW])["excluded"], {"missing_range": 1})
        missing = WP + "poster range v1 1 incomplete"
        self.assertEqual(measure([LINK, DRAW, missing])["excluded"], {"incomplete_range": 1})
        unknown, = measure([LINK, DRAW, RANGE], NEXT.replace("97001", "23"))["linked_passes"]
        self.assertEqual(unknown["next_output_use"], "unknown")
        a, = measure([LINK.replace("1 2 4", "1 3 4"), DRAW,
                      RANGE.replace("5100123", "3100123")])["linked_passes"]
        self.assertEqual((a["queued_during"], a["next_output_use"]), ("post", "compositor_sampler"))
        for bad in (LINK.replace("1 2 4", "1 4 4"), LINK.replace("1 2 4", "1 2 0"),
                    RANGE.replace("5100123", "51000"), RANGE.replace("v1 1", "v1 504"),
                    LINK.replace("v1 1 2", "v1 1 3")):
            with self.assertRaises(ValueError):
                measure([DRAW, RANGE, LINK, bad])
