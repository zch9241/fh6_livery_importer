import unittest

from livery_generation import Shape, color_steps
from livery_vinyls import read_livery_payload
from test_review_liveries import make_livery, vinyl_group, vinyl_record


def mosaic(size=300, colors=60, complex_count=0):
    # Same RGB throughout. Only alpha varies.
    return [vinyl_record(500 if i < complex_count else 101, bgra=bytes((1, 2, 3, i % colors)))
            for i in range(size)]


def scattered(size=300, run=4):
    return [vinyl_record(500, x=(i // run) % 2, y=(i // run) % 2, bgra=bytes((i // run % 2, 0, 0, 255)))
            for i in range(size)]


def groups(*items):
    return vinyl_group(list(items), group_bitmap=bytes([(1 << len(items)) - 1]))


def analyze(*surfaces):
    return read_livery_payload(make_livery(list(surfaces)), 42).analyze(fingerprints=False)[1]


class GenerationTests(unittest.TestCase):
    def test_mosaic_boundaries_and_zero_layers(self):
        self.assertEqual(analyze()["reason"], "no_layers")
        for shapes in (mosaic(299), mosaic(colors=59), mosaic(complex_count=16)):
            self.assertEqual(analyze(vinyl_group(shapes))["status"], "clear")
        result = analyze(vinyl_group(mosaic(complex_count=15)))
        self.assertEqual((result["status"], result["version"], result["reason"]), ("possible", 10, "mosaic"))
        self.assertEqual((result["simple_ratio"], result["color_ratio"]), (.95, .2))
        self.assertEqual((result["slot"], result["runs"], result["step"]), (None, 1, 0))

    def test_filtered_shapes_and_inherited_mask_do_not_affect_fingerprints(self):
        masked = bytearray(vinyl_group(mosaic()))
        masked[16] = 0x40
        text = [vinyl_record(k * 100 + i) for k in (13, 15, 17, 19, 25, 27, 29, 31, 33, 35, 37)
                for i in (1, 140)]
        excluded = text + [vinyl_record(0x8001), vinyl_record(101)[:-1] + b"\1"]
        self.assertEqual(analyze(vinyl_group(excluded))["reason"], "no_match")
        data = make_livery([groups(bytes(masked)), vinyl_group(excluded + mosaic(299))])
        payload = read_livery_payload(data, 42)
        vinyls, result = payload.analyze(fingerprints=True)
        self.assertEqual(vinyls, payload.read_vinyls())
        self.assertEqual((result["status"], result["eligible"]), ("clear", 299))
        self.assertEqual(analyze(vinyl_group([vinyl_record(1300), vinyl_record(1441)]))["eligible"], 2)

    def test_nested_slots_surface_and_bare_boundaries(self):
        part = vinyl_group(mosaic(150))
        self.assertEqual(analyze(part, part)["status"], "clear")
        self.assertEqual(analyze(groups(part, part))["status"], "clear")
        nested = groups(groups(part, part))
        result = analyze(vinyl_group(), nested)
        self.assertEqual((result["surface"], result["slot"], result["count"]), (1, 0, 300))
        bitmap = (1 << 150).to_bytes(38, "little")
        mixed = vinyl_group(mosaic(150) + [part] + mosaic(150), group_bitmap=bitmap)
        result = analyze(mixed)
        self.assertEqual((result["status"], result["slot"], result["count"]), ("possible", None, 300))

    def test_scatter_only_checks_first_largest_filtered_real_group(self):
        jumps = vinyl_group(scattered())
        flat = vinyl_group([vinyl_record(500)] * 300)
        self.assertEqual(analyze(jumps)["status"], "clear")
        self.assertEqual(analyze(groups(flat, jumps))["status"], "clear")
        self.assertEqual(analyze(groups(vinyl_group(scattered(run=5))))["status"], "clear")
        result = analyze(groups(vinyl_group([vinyl_record(1301)] * 301), jumps, flat))
        self.assertEqual((result["reason"], result["slot"], result["mean_run"]), ("scattered_order", 1, 4))
        self.assertEqual(result["runs"], 75)
        self.assertGreater(result["step"], .1)
        self.assertEqual(analyze(groups(jumps), flat)["reason"], "scattered_order")

    def test_scatter_world_translation_and_run_median(self):
        # Child groups carry all translations. Local placement centers are identical.
        groups_of_four = [vinyl_group([vinyl_record(500, bgra=bytes((i % 2, 0, 0, 0)))] * 4,
                                      x=i % 2, y=i % 2) for i in range(75)]
        nested = vinyl_group(groups_of_four, group_bitmap=b"\xff" * 9 + b"\x07", lead=b"\0")
        self.assertEqual(analyze(groups(nested))["reason"], "scattered_order")
        shapes = [Shape(500, bytes((i, 0, 0, 0)), max(i - 10, 0), max(i - 10, 0)) for i in range(21)]
        self.assertEqual(color_steps(shapes[:19]), (19, 0))
        self.assertAlmostEqual(color_steps(shapes)[1], 2 ** .5 / 10)
        self.assertEqual(color_steps([s._replace(x=0, y=0) for s in shapes])[1], 0)

    def test_evidence_priority_and_first_equal_rank(self):
        varied = vinyl_group(mosaic(colors=90))
        result = analyze(groups(vinyl_group(scattered(320)), vinyl_group(mosaic()), varied), varied)
        self.assertEqual((result["reason"], result["surface"], result["slot"]), ("mosaic", 0, 2))
        self.assertEqual(result["colors"], 90)
