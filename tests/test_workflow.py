"""Offline tests. Everything is synthesized in a temporary directory."""

import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from math import pi
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cad_to_pdf as cli
import frames
import selection
from pack import package

SCAN = (
    "R\tA3\t0\t0\t420\t0\t420\t297\t0\t297\t\n"
    "I\tA3\t500\t0\t1\t1\t0\tH2\t\n"
    "I\tA3\t0\t0\t1\t1\t0\tH1\t\n"
    "A\tH2\tTITLE\tNorth Plan\t\n"
    "R\t\t0\t-400\t420\t-400\t420\t-103\t0\t-103\t\n"
    "R\t\t5\t-395\t415\t-395\t415\t-108\t5\t-108\t\n"
    "T\t350\t-300\t示例平面图\t\n"
    "X\tMissingReference\t\n"
)


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        scan = self.root / "items.tsv"
        scan.write_text(SCAN, encoding="utf-8")
        self.sheets, self.refs = frames.detect(scan)
        self.profile = selection.validate(
            {
                "rows": "1",
                "expected": 2,
                "row_names": ["平面"],
                "column_names": ["东", "西"],
                "titles": {"1:2": "入口"},
            }
        )

    @staticmethod
    def args(*values):
        return cli.parse_args(["example.dwg", *values])

    def select(self, *values):
        return selection.choose(self.sheets, self.args(*values), self.profile, "样本")

    def test_sort_and_nested_borders(self):
        self.assertEqual(
            [(s["row"], s["col"], s["title"]) for s in self.sheets],
            [(1, 1, ""), (1, 2, "North Plan"), (2, 1, "示例平面图")],
        )
        self.assertEqual(self.refs, ["MissingReference"])
        self.assertEqual(self.sheets[-1]["box"], (0, -400, 420, -103))

    def test_segments_rotation_and_mirror(self):
        data = [(420, 0, 0, 0), (0, 0, 0, 297), (420, 297, 420, 0), (420, 297, 0, 297)]
        (box,) = frames.by_lines(data)
        self.assertEqual(frames.transform(box, (0, 0, 1, 1, pi / 2)), (-297, 0, 0, 420))
        self.assertEqual(frames.transform(box, (0, 0, -1, 1, 0)), (-420, 0, 0, 297))
        self.assertIsNone(frames.transform(box, (0, 0, 1, 1, pi / 4)))

    def test_profile_and_explicit_scope(self):
        self.assertEqual(
            [s["name"] for s in self.select()], ["01_样本_东_平面", "02_样本_入口"]
        )
        self.assertEqual(len(self.select("--all")), 3)
        self.assertEqual(len(self.select("--columns", "1")), 2)
        self.assertEqual(len(self.select("--rows", "2", "--columns", "1")), 1)
        order = self.select("--sheets", "2:1,1:2", "--expected", "2")
        self.assertEqual([s["title"] for s in order], ["入口", "示例平面图"])
        self.assertNotIn("name", self.sheets[1])

    def test_explicit_titles_must_cover_selection(self):
        self.profile["titles"] = {"1:1": "东面", "2:1": "西面"}
        with self.assertRaisesRegex(ValueError, "1:2"):
            self.select("--require-titles")
        self.profile["titles"]["1:2"] = "西面"
        self.assertEqual(
            [s["title"] for s in self.select("--require-titles")], ["东面", "西面"]
        )

    def test_stop_before_printing(self):
        for args in (
            ("--rows", "1-2", "--columns", "1-2"),
            ("--rows", "1,3"),
            ("--expected", "9"),
            ("--sheets", "1:3"),
            ("--rows", "1-"),
            ("--columns", "0"),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.select(*args)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.args("--sheets", "1:1", "--all")

    def test_untrusted_titles_and_duplicate_names(self):
        for item in self.sheets:
            item["title"] = "../../Example/plan"
        items = frames.label(self.sheets, "/../" * 30 + "图" * 50)
        for item in items:
            self.assertIn("第", item["name"])
            self.assertNotIn("/", item["name"])
            self.assertLess(len((item["name"] + ".pdf").encode()), 256)
        self.assertEqual(len({x["name"] for x in items}), 3)
        for invalid in (
            {"titles": {"1:0": "X"}},
            {"command": "ignored"},
            {"rows": ""},
            {"expected": False},
        ):
            with self.assertRaises(ValueError):
                selection.validate(invalid)

    def test_exact_local_profile(self):
        sample = self.root / "sample.bin"
        sample.write_bytes(b"synthetic only")
        fingerprint = hashlib.sha256(sample.read_bytes()).hexdigest()
        config = self.root / (fingerprint + ".json")
        config.write_text(json.dumps(self.profile), encoding="utf-8")
        with patch.object(selection, "PROFILES", self.root):
            self.assertEqual(
                selection.read_profile(sample, self.args()), (self.profile, "local")
            )
            self.assertEqual(
                selection.read_profile(sample, self.args("--no-profile")), ({}, "none")
            )
            sample.write_bytes(b"revised")
            self.assertEqual(selection.read_profile(sample, self.args()), ({}, "none"))
            self.assertEqual(
                selection.read_profile(sample, self.args("--profile", str(config))),
                (self.profile, "explicit"),
            )

    @unittest.skipIf(sys.platform == "win32", "POSIX file locking")
    def test_inspect_never_prints(self):
        (self.root / "progress").write_text(
            "started\nscanned\ndone 0\n", encoding="utf-8"
        )
        warnings = []
        found, selected = cli.process(
            self.root,
            self.args("--inspect"),
            self.profile,
            "样本",
            lambda _: None,
            warnings,
        )
        self.assertEqual((len(found), len(selected)), (3, 2))
        self.assertIn("MissingReference", warnings[0])
        self.assertEqual((self.root / "plan").read_text(), "0\n")

    @unittest.skipIf(sys.platform == "win32", "POSIX file locking")
    def test_count_mismatch_sends_no_plot_request(self):
        (self.root / "progress").write_text("started\nscanned\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            cli.process(
                self.root,
                self.args("--expected", "8"),
                self.profile,
                "样本",
                lambda _: None,
                [],
            )
        self.assertFalse((self.root / "plan").exists())

    def make_pages(self, blank=False, repeated=False):
        for i in (1, 2):
            with fitz.open() as doc:
                page = doc.new_page(width=1191, height=842)
                if not blank:
                    layer = doc.add_ocg("Example")
                    page.draw_rect((12, 12, 1178, 829), oc=layer)
                    page.insert_text(
                        (40, 50),
                        "Sheet " + str(1 if repeated else i),
                        fontsize=24,
                        oc=layer,
                    )
                doc.save(self.root / f"p{i}.pdf")
        dest = self.root / "published"
        dest.mkdir()
        warnings = package(self.root, dest, "样本", self.select(), lambda _: None)
        return dest, warnings

    def test_pdf_layers_bookmarks_and_zip(self):
        dest, warnings = self.make_pages()
        self.assertEqual(warnings, [])
        with fitz.open(next(dest.glob("*.pdf"))) as doc:
            self.assertEqual(
                (len(doc), len(doc.get_toc()), len(doc.get_ocgs())), (2, 3, 1)
            )
            self.assertIn("Sheet 2", doc[1].get_text())
        with zipfile.ZipFile(next(dest.glob("*.zip"))) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.namelist(), [s["name"] + ".pdf" for s in self.select()])

    def test_duplicate_page_warning(self):
        _, warnings = self.make_pages(repeated=True)
        self.assertEqual(len(warnings), 1)

    def test_empty_sheet_rejected(self):
        with self.assertRaisesRegex(ValueError, "空白"):
            self.make_pages(blank=True)


if __name__ == "__main__":
    unittest.main()
