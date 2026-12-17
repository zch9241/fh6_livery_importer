"""Synthetic preview inputs only. No FH6 installation, save or GPU is required."""
import hashlib
import json
import math
import struct
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from livery_app import ASSETS, HOME_UI, Launcher
from livery_preview import PreviewTool, catalogue, local_path, read_source
from livery_preview.artwork import LAYER, artwork, projections, read_placements, shape_name, transform_layer
from livery_preview.assets import Package, Reader, bundle, find_car, media_directory
from livery_preview.models import IDENTITY, Mesh, Part, caliper_color, multiply
from livery_preview.scene import CALIPER, Packet, geometry, material, select_parts, tire
from livery_preview.wheels import TABLE, stock_wheels, wheel_corner
from livery_vinyls import ArtworkReader, LiveryPayload, Placement, read_livery_payload, with_livery_author
from test_review_liveries import make_header, make_livery, vinyl_group, vinyl_record


def noop():
    pass


def rotated_group(children, angle, *, scale_y=None, **options):
    group = bytearray(vinyl_group(children, **options))
    struct.pack_into("<f", group, 12, angle)
    group[16] |= 0x20
    if scale_y is not None:
        group[16] |= 0x10
        group[17:17] = struct.pack("<f", scale_y)
    return bytes(group)


class PreviewArtworkTests(unittest.TestCase):
    def test_group_rotation_moves_origin_and_axes_without_rotating_siblings_or_root(self):
        def sample(angle):
            child = rotated_group([vinyl_record(101)], angle, x=10, y=-7, scale=2)
            root = rotated_group([child, vinyl_record(102)], 180, x=20, group_bitmap=b"\1")
            return read_livery_payload(make_livery([root]), 42)

        payload = sample(90)
        layers, _ = read_placements(payload)
        for value, expected in zip(layers[0].transform, (4, -3, 0, -2, 2, 0), strict=True):
            self.assertAlmostEqual(value, expected)
        for value, expected in zip(transform_layer(layers[0], (9, 12, 0, 1)), (12, 16, -2, 0, 0, -2), strict=True):
            self.assertAlmostEqual(value, expected)
        self.assertEqual(layers[1].transform, (2, 3, 1, 0, 0, 1))
        # Changing the renderer must not change historical matching or generation results.
        self.assertEqual(payload.analyze(fingerprints=True), sample(0).analyze(fingerprints=True))
        reader = ArtworkReader(payload.artwork_data(), ordered=True)
        self.assertEqual(reader.read(), payload.read_vinyls())
        self.assertEqual(reader.placements, layers)

    def test_nested_rotation_reflection_anisotropic_scale_and_skew(self):
        shape = struct.pack("<BH6f4sB", 2, 101, 90, 2, 3, 2, 5, .5, b"rgba", 1)
        child = rotated_group([shape], -90, x=5, y=2, scale=.5, scale_y=2)
        parent = rotated_group([child], 90, x=100, y=-50, scale=-2, scale_y=3, group_bitmap=b"\1")
        raw = make_livery([vinyl_group([parent], group_bitmap=b"\1")])
        layers, _ = read_placements(read_livery_payload(raw, 42))
        self.assertTrue(layers[0].mask)
        for value, expected in zip(layers[0].transform, (97, -72, 0, -7.5, -8, -10), strict=True):
            self.assertAlmostEqual(value, expected)

    def test_ordered_layers_inherit_mask_and_leave_fingerprints_intact(self):
        group = bytearray(vinyl_group([vinyl_record(102)], x=6, y=7, scale=-2, lead=b"\1"))
        group[16] |= 0x40
        raw = make_livery([vinyl_group([vinyl_record(101), group], group_bitmap=b"\2", x=10),
                           vinyl_group([vinyl_record(0x800C)])])
        payload = read_livery_payload(raw, 42)
        expected = payload.read_vinyls()
        layers, warnings = read_placements(payload)
        self.assertFalse(warnings)
        self.assertEqual(payload.read_vinyls(), expected)
        self.assertEqual([(p.shape, p.surface, p.mask) for p in layers],
                         [(101, 0, False), (102, 0, True), (0x800C, 1, False)])
        self.assertEqual(layers[0].transform[:2], (2, 3))
        self.assertEqual(layers[1].transform, (2, 1, -2, 0, 0, -2))
        self.assertEqual((expected.total, expected.masks, expected.logos), (3, 1, 1))

    def test_basis_and_rotated_panel(self):
        shape = struct.pack("<BH6f4sB", 2, 101, 90, 3, 7, 2, 5, .5, b"rgba", 1)
        payload = read_livery_payload(make_livery([vinyl_group([shape])]), 42)
        layers, _ = read_placements(payload)
        actual = transform_layer(layers[0], (4, 5, 0, 1))
        for value, expected in zip(actual, (-3, 8, -2, -2.5, 0, -5), strict=True):
            self.assertAlmostEqual(value, expected)

    def test_no_partial_result_on_error(self):
        raw = make_livery([vinyl_group([vinyl_record(101), vinyl_record(102, x=math.nan)])])
        with self.assertRaises(ValueError):
            read_placements(read_livery_payload(raw, 42))

    def test_empty_window_variant_requires_verified_counts_and_keeps_strict_matching(self):
        payload = read_livery_payload(make_livery([vinyl_group([vinyl_record(101)])]), 42)
        raw = bytearray(payload.data)
        end = len(raw) - 52
        raw[end-46+16] = 0x80
        raw[end-23+16] = 0xA0
        raw.insert(end, 1)
        struct.pack_into("<I", raw, 30, 19)
        struct.pack_into("<I", raw, 47, end + 1 - 51)
        struct.pack_into("<I", raw, end + 5, 1)
        layers, warnings = read_placements(LiveryPayload(raw))
        self.assertEqual(len(layers), 1)
        self.assertTrue(warnings)
        with self.assertRaises(ValueError):
            LiveryPayload(raw).read_vinyls()
        raw[end+5] = 2
        with self.assertRaises(ValueError):
            read_placements(LiveryPayload(raw))

    def test_paint_metadata_and_bgra(self):
        raw = bytearray(read_livery_payload(make_livery([]), 42).data)
        struct.pack_into("<I", raw, 30, 19)
        raw[-4:] = struct.pack("<I", 1)
        raw += b"yrvl" + bytes(8) + struct.pack("<BBH6x", 1, 2, 1)
        raw += struct.pack("<QBB4sB4sII", 95, 0, 1, bytes([1, 2, 3, 255]), 0, b"rgba", 8, 14)
        raw += bytes(4) + b"yrvl"
        self.assertEqual(LiveryPayload(raw).paint_records(), {95: ([3, 2, 1], None, 8, 14)})
        with self.assertRaises(ValueError):
            LiveryPayload(raw[:-1]).paint_records()

    def test_projection_ownership_and_glass_overlap(self):
        xml = (b'<m><Front valid="true" xorigin="1" yorigin="2"/>'
               b'<glass_left valid="true" xorigin="0" yorigin="3" rotation="90"/></m>')
        package = Mock()
        package.read.return_value = xml
        masks = [Image.frombytes("L", (4, 1), bytes(values)) for values in
                 ((255, 128, 0, 127), (255, 0, 255, 0))]
        with patch("livery_preview.artwork.swatch", side_effect=masks):
            frames, owner = projections(package, noop)
        self.assertEqual(owner.tobytes(), bytes([1 | 16 | 32, 1 | 16, 10 | 32, 0]))
        self.assertAlmostEqual(frames[9][-1], 1)

    def test_empty_missing_and_layer_packet(self):
        args = (Path("media"), Mock())
        frame = ({0: (0, 0, 1, 0)}, Image.new("L", (4, 4)))
        with (patch("livery_preview.artwork.projections", return_value=frame),
              patch("livery_preview.artwork.Package"), patch("livery_preview.artwork.meshes") as meshes):
            self.assertEqual(artwork(*args, [], Packet(), noop)["drawn"], 0)
            mesh = Mock(indices=[0, 1, 2])
            mesh.vectors.return_value = [(0., 0., 1.), (1., 0., 1.), (1., 1., 1.)]
            meshes.return_value = [mesh]
            layers = [Placement(surface, key, (1, 2, 1, 0, 0, 1), b"abcd", True)
                      for surface, key in [(0, 101), (0, 99), (8, 101)]]
            out = Packet()
            result = artwork(*args, layers, out, noop)
            self.assertEqual((result["total"], result["drawn"], result["missing"], result["absent"]),
                             (3, 1, [99], ["glass_top"]))
            pos, length = result["layers"]
            self.assertEqual(length, 32)
            self.assertEqual(LAYER.unpack_from(out.data, pos), (101, 17, 1, 2, 1, 0, 0, 1, *b"cbad"))
            data = out.finish({"art": result})
            length, = struct.unpack_from("<I", data)
            self.assertEqual(length % 4, 0)
            self.assertEqual(json.loads(data[4:4 + length])["version"], 1)

    def test_model_vertices_normals_and_uv(self):
        packed = struct.pack("<6h2H", 32767, 0, -32767, 0, 0, 32767, 65535, 0)
        attrs = {("position", 0): (packed, 0, 16, 13), ("normal", 0): (packed, 8, 16, 37),
                 ("texcoord", 3): (packed, 12, 16, 35)}
        mesh = Mesh("", "", IDENTITY, [0], attrs, (2, 1, 3), (0, 1, 1), (.5, 1., .25, .5))
        self.assertEqual(next(mesh.vectors()), (2, 1, -2, 0, 0, 1, 1.5, .25))
        self.assertEqual(multiply(IDENTITY, IDENTITY), IDENTITY)
        self.assertEqual([shape_name(i) for i in (101, 2240, 2401, 2501, 3840, 0x800C)],
                         ["A_01", "U_80", "V_51", "KK_01", "XX_40", "decal012"])
        self.assertEqual(shape_name(2000), "T_01")
        self.assertEqual(shape_name(3000), "PP_01")
        self.assertIsNone(shape_name(100))

    def test_body_conversion_restricts_kits(self):
        def option(key, parent=-1, stock=False):
            return dict(key=key, stock=stock, factory=False, parent=parent, level=1)
        kits = {9: [option(10, 1), option(11, 2), option(12)], 2: [option(2), option(1, stock=True)]}
        self.assertEqual(select_parts(kits, {})[0], {2: 1, 9: 10})
        selected, options = select_parts(kits, {"2": 2, "9": 10})
        self.assertEqual(selected, {2: 2, 9: 11})
        self.assertEqual([c["key"] for c in options[9]], [11, 12])


class PreviewWheelTests(unittest.TestCase):
    def test_bundled_stock_specs_and_units(self):
        rows = json.loads(TABLE.read_text("utf-8"))
        codes = [key for key in rows if not key.startswith("_")]
        self.assertGreaterEqual(len(codes), 705)
        for code in codes:
            self.assertIsNotNone(stock_wheels(code), code)
        self.assertIsNone(stock_wheels("_default"))
        self.assertIsNone(stock_wheels("TOY_Scallop_27"))
        spec = stock_wheels("tOy_SCALLOP_26")
        self.assertEqual((spec.front.label, spec.rear.label), ("265/35 R20", "325/30 R20"))
        for axle, expected in [(spec.front, (.265, .254, .34675)), (spec.rear, (.325, .254, .3515))]:
            for actual, wanted in zip(axle.dimensions, expected):
                self.assertAlmostEqual(actual, wanted)
            points, _ = tire(*axle.dimensions)
            self.assertAlmostEqual(max(p[0] for p in points) - min(p[0] for p in points), expected[0])
            self.assertAlmostEqual(max(math.hypot(p[1], p[2]) for p in points), expected[2])

    def test_bad_specs_do_not_supply_default_or_partial_axles(self):
        row = json.loads(TABLE.read_text("utf-8"))["TOY_Scallop_26"]
        bad = {str(i): dict(row, rear=dict(row["rear"], width=value))
               for i, value in enumerate([0, -1, None, True, "255", math.nan, math.inf])}
        data = dict(bad, known=row, broken={"front": row["front"]}, ABC=row, abc=row, _default=row)
        with patch("livery_preview.wheels.TABLE") as table:
            table.read_text.return_value = json.dumps(data)
            self.assertIsNotNone(stock_wheels("known"))
            for code in [*bad, "broken", "abc", "new"]:
                self.assertIsNone(stock_wheels(code))
        with patch("livery_preview.wheels.TABLE") as table:
            table.read_text.side_effect = FileNotFoundError()
            self.assertIsNone(stock_wheels("known"))

    def test_corner_selection_and_special_axles(self):
        self.assertEqual(wheel_corner("hublf"), "lf")
        self.assertEqual(wheel_corner("spindlerm"), "rm")
        self.assertIsNone(wheel_corner("inboardrotorlf"))
        wheels = stock_wheels("MER_G63AMG6X6_14")
        self.assertIs(wheels.axle("lm"), wheels.rear)
        self.assertEqual(stock_wheels("PEE_P50_62").rear.center("lr", IDENTITY)[12], 0)

    @staticmethod
    def assemble(code):
        def part(folder, bone, x, y):
            transform = IDENTITY[:12] + (x, y, -1.3, 1.)
            return Part("scene/" + folder, transform, bone, {}, 0, ())

        def mesh(slot):
            m = Mock(material=slot, bone=IDENTITY, indices=[0, 1, 2], caliper_rgb=None)
            m.vectors.return_value = [(x, 0, 0, 0, 1, 0, 0, 0) for x in (-.05, 0, .05)]
            return [m]

        parts = [part("body", "<root>", 0, 0), part("brakes/calipers/a", "hublr", -.68, .21),
                 part("brakes/rotors/a", "spindlelr", -.70, .20), part("wheels/a", "spindlelr", -.83, .20),
                 part("wheels/a__slod", "spindlelr", -.83, .20)]
        package = Mock(path=Path("example.zip"))
        package.read.return_value = b""
        with (patch("livery_preview.scene.car_parts", return_value=(code, "", parts, {})),
              patch("livery_preview.scene.meshes", side_effect=map(mesh, ["carpaint", "caliper_paint_rear",
                                                                         "steel", "rim", "rim"]))):
            return geometry(package, {}, 0, {}, Packet(), noop)

    def test_wheel_rim_disc_and_caliper_move_together(self):
        model = self.assemble("TOY_Scallop_26")
        self.assertEqual(model["tires"]["rear"], "325/30 R20")
        self.assertFalse(model["warnings"])
        self.assertEqual([d["material"][0] for d in model["draws"]],
                         ["paint", "metal", "metal", "tire", "rim", "rim"])
        _, caliper, rotor, tyre, rim, _ = [d["model"] for d in model["draws"]]
        self.assertAlmostEqual(tyre[12], -.84)
        self.assertAlmostEqual(tyre[13], .2265)
        self.assertEqual(tyre[14], -1.3)
        self.assertAlmostEqual(rim[0], .325)
        self.assertAlmostEqual(rim[5], .254 / .1397)
        self.assertAlmostEqual(rim[12] + .5 * rim[0], tyre[12])
        self.assertAlmostEqual(rotor[12] - .05, tyre[12])
        self.assertAlmostEqual(caliper[12] - rotor[12], .02)
        self.assertAlmostEqual(caliper[13] - rotor[13], .01)

    def test_new_car_still_has_estimated_tires(self):
        model = self.assemble("unknown")
        self.assertIsNone(model["tires"])
        self.assertIn("估算", model["warnings"][0])
        self.assertEqual(sum(d["material"][0] == "tire" for d in model["draws"]), 1)

    def test_caliper_linear_color_and_truncated_parameters(self):
        scalar = struct.pack("<BBIBB16xf", 3, 4, 10, 0, 2, .5)
        color = struct.pack("<BBIBIB16x4f", 3, 4, 0x53A946B6, 1, 7, 1, .6583748, .02518686, .00604883, 1.)
        def read(block):
            header = struct.pack("<6s10xI4sBBH4I", b"burG\x01\x01", 1, b"RPTM", 2, 0, 0, 0, 44,
                                 len(block), len(block))
            return caliper_color(header + block)
        self.assertEqual(read(b"\x02" + scalar + color), [212, 44, 18])
        self.assertIsNone(read(b"\x01" + color[:-1]))
        self.assertIsNone(read(b"\x01" + scalar + color))
        self.assertIsNone(read(b"\x01\x04" + color[1:]))

    def test_caliper_color_priority_respects_explicit_bindings(self):
        part = Part("scene/brakes/calipers/test", IDENTITY, "hublf", {}, 0, ())
        slot = "caliper_paint_front"
        mesh = Mock(material=slot + "|test", caliper_rgb=[212, 44, 18])
        paints = {CALIPER: ([127, 127, 127], None, -1, 1)}
        self.assertEqual(material(part, mesh, paints, [], False)[1], [212, 44, 18])
        part.bindings[slot] = CALIPER
        self.assertEqual(material(part, mesh, paints, [], False)[1], [127, 127, 127])
        part.bindings.clear()
        mesh.caliper_rgb = None
        self.assertEqual(material(part, mesh, paints, [], False)[1], [127, 127, 127])
        mesh.material = "steel"
        self.assertIsNone(material(part, mesh, paints, [], False)[1])


class PreviewToolTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.save = self.root / "ContainersRoot"
        self.folder = self.save / "Livery_0042_20261213000001"
        self.folder.mkdir(parents=True)
        self.body = self.folder / "C_livery"
        self.body.write_bytes(make_livery([]))
        (self.folder / "header").write_bytes(make_header("日出"))
        self.media = self.root / "media"
        (self.media / "Cars").mkdir(parents=True)
        (self.media / "Livery/Vinyls").mkdir(parents=True)
        self.source = {"save": str(self.save), "copy": True}
        self.request = dict(game=str(self.root), file=str(self.body), id=str(uuid.uuid4()))

    def test_catalogue_flat_and_folder_stale_snapshot(self):
        flat = self.save / "Livery_0042_20261213000002.C_livery"
        flat.write_bytes(self.body.read_bytes())
        result = catalogue(self.source)
        self.assertEqual([e["title"] for e in result["entries"]], ["日出", flat.stem])
        source = dict(self.source, key=flat.stem, revision=result["revision"])
        self.assertEqual(read_source(source)[0].metadata()["carid"], 42)
        flat.write_bytes(make_livery([vinyl_group([vinyl_record(101)])]))
        with self.assertRaisesRegex(ValueError, "存档已变化"):
            read_source(source)
        with self.assertRaisesRegex(ValueError, "目录名无效"):
            read_source(dict(source, key="../" + flat.stem))

    def test_card_rejects_changed_body(self):
        source = dict(self.request, body_sha256=hashlib.sha256(self.body.read_bytes()).hexdigest())
        self.assertEqual(read_source(source)[1], "日出")
        self.body.write_bytes(make_livery([vinyl_group([vinyl_record(101)])]))
        with self.assertRaisesRegex(ValueError, "涂装内容已变化"):
            read_source(source)

    def test_standalone_and_strict_write_validation(self):
        standalone = self.root / "日出.C_livery"
        standalone.write_bytes(self.body.read_bytes())
        self.assertEqual(read_source({"file": str(standalone)})[1], "日出")
        other = self.root / "Livery_0043_20261213000002.C_livery"
        other.write_bytes(self.body.read_bytes())
        with self.assertRaisesRegex(ValueError, "车型 ID"):
            read_source({"file": str(other)})
        with self.assertRaisesRegex(ValueError, "车型 ID"):
            with_livery_author(self.body.read_bytes(), None, "00" * 8)
        for bad in ("../C_livery", "", r"\\host\share\C_livery", str(self.root / "file:C_livery")):
            with self.assertRaises(ValueError):
                local_path(bad)

    def test_read_only_packages_and_bad_assets(self):
        archive = self.media / "Cars/TEST.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("test.carbin", struct.pack("<B18xI4x", 7, 42))
        self.assertEqual(media_directory(self.root), self.media)
        self.assertEqual(find_car(self.media, 42, noop), archive)
        with Package(archive) as package:
            for bad in ("../TEST.carbin", "/x", r"C:\x"):
                with self.assertRaises(ValueError):
                    package.read(bad)
            with self.assertRaises(ValueError):
                package.read("TEST.carbin", 1)
        with self.assertRaisesRegex(ValueError, "车辆 ID 88"):
            find_car(self.media, 88, noop)
        with self.assertRaises(ValueError):
            list(bundle(b"bad"))
        with self.assertRaises(ValueError):
            Reader(bytes(2)).number()
        self.assertEqual(list((self.media / "Cars").iterdir()), [archive])

    def test_cancel_and_reuse_request(self):
        tool = PreviewTool()
        before = self.body.read_bytes()

        def cancel(media, payload, lod, chosen, check, title):
            tool.cancel(self.request["id"])
            check()

        with patch("livery_preview.render_packet", side_effect=cancel):
            with self.assertRaisesRegex(ValueError, "取消"):
                tool.load(self.request)
        self.assertFalse(tool.pending)
        with patch("livery_preview.render_packet", return_value=b"ok"):
            self.assertEqual(tool.load(self.request), b"ok")
        for fields in ({"lod": True}, {"lod": 4}, {"parts": {"9": "1"}}, {"id": "bad"}):
            with self.assertRaises(ValueError):
                tool.load(dict(self.request, **fields))
        self.assertEqual(self.body.read_bytes(), before)

    def test_browser_routes_and_origin(self):
        launcher = Launcher(Mock(directory=self.root), None, Mock())
        handler = Mock()
        handler.read_json.return_value = self.request
        handler.same_origin.return_value = False
        launcher.post(handler, "api/preview-3d/load")
        self.assertEqual(handler.json_response.call_args.args[0], 403)
        handler.same_origin.return_value = True
        with patch("livery_preview.render_packet", return_value=b"image"):
            launcher.post(handler, "api/preview-3d/load")
        handler.respond.assert_called_once_with(200, "application/octet-stream", b"image")
        for name in ("preview.html", "preview.css", "preview.js", "livery-renderer.js"):
            self.assertTrue((HOME_UI / ASSETS[name][0]).read_bytes())
