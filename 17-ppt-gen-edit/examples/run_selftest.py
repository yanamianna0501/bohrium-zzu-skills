#!/usr/bin/env python3
"""Run audits without optional libraries, then exercise native PowerPoint and real previews when available."""

from __future__ import annotations

import copy
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
ROOT = EXAMPLES.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from ppt_edit_audit import audit_deck_edit
from ppt_edit_common import find_command, optional_module, pdf_text_pages, read_json, write_json
from ppt_preview import rasterize, render_pptx, verify_previews
from pptx_package import DECK_TYPE, NS, TEMPLATE_TYPE, inspect_pptx_slides

ANCHOR = {"source_file": "materials.md", "quote": "Baseline result is 118 °C.", "data": [118]}
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
REL_TYPE = NS["r"]


def xml(tag, content):
    declarations = " ".join(f'xmlns:{prefix}="{uri}"' for prefix, uri in NS.items())
    return f"<{tag} {declarations}>{content}</{tag}>"


def relationships(*entries):
    rows = "".join(f'<Relationship Id="{key}" Type="{REL_TYPE}/{kind}" Target="{target}"/>'
                   for key, kind, target in entries)
    return f'<Relationships xmlns="{REL}">{rows}</Relationships>'


def minimal_package(path, *, order=(256, 257), geometry=0, bold=0, media=b"original", layout="L", master="M", notes="Original notes"):
    """Write a minimal OOXML audit fixture with no Office dependencies."""
    body = (
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Body"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{geometry}" y="0"/><a:ext cx="4000000" cy="1200000"/></a:xfrm></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr sz="1400" b="{bold}"/>'
        '<a:t>Baseline result is 118 °C.</a:t></a:r></a:p></p:txBody></p:sp>'
    )
    ids = "".join(f'<p:sldId id="{i}" r:id="rId{i}"/>' for i in order)
    parts = {
        "_rels/.rels": relationships(("rId1", "officeDocument", "ppt/presentation.xml")),
        "ppt/presentation.xml": xml("p:presentation", f'<p:sldIdLst>{ids}</p:sldIdLst><p:sldSz cx="9144000" cy="6858000"/>'),
        "ppt/_rels/presentation.xml.rels": relationships(*((
            f"rId{i}", "slide", f"slides/slide{i}.xml") for i in order)),
        "ppt/layouts/layout.xml": xml("p:sldLayout", f'<p:cSld name="{layout}"><p:spTree/></p:cSld>'),
        "ppt/layouts/_rels/layout.xml.rels": relationships(("rId1", "slideMaster", "../master.xml")),
        "ppt/master.xml": xml("p:sldMaster", f'<p:cSld name="{master}"><p:spTree/></p:cSld>'),
        "ppt/notes.xml": xml("p:notes", '<p:cSld><p:spTree><p:sp><p:nvSpPr><p:nvPr><p:ph type="body"/>'
                             f'</p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>{notes}</a:t></a:r>'
                             '</a:p></p:txBody></p:sp></p:spTree></p:cSld>'),
        "ppt/media/image.png": media,
    }
    for i in order:
        parts[f"ppt/slides/slide{i}.xml"] = xml("p:sld", f"<p:cSld><p:spTree>{body}</p:spTree></p:cSld>")
        parts[f"ppt/slides/_rels/slide{i}.xml.rels"] = relationships(
            ("rId1", "slideLayout", "../layouts/layout.xml"),
            ("rId2", "notesSlide", "../notes.xml"), ("rId3", "image", "../media/image.png"))
    with ZipFile(path, "w") as z:
        for name, content in parts.items():
            z.writestr(name, content)


def synthetic_pdf(path, pages):
    """Materialize a small PDF with known text/page order for extraction and negative tests."""
    kids = " ".join(f"{4 + i * 2} 0 R" for i in range(len(pages)))
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 720 540] "
                       f"/Contents {5 + i * 2} 0 R /Resources << /Font << /F1 3 0 R >> >> >>")
        stream = f"BT /F1 24 Tf 45 485 Td ({text}) Tj ET" if text else ""
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    data = bytearray(b"%PDF-1.4\n")
    entries = ["0000000000 65535 f \n"]
    for i, obj in enumerate(objects, 1):
        entries.append(f"{len(data):010d} 00000 n \n")
        data.extend(f"{i} 0 obj\n{obj}\nendobj\n".encode("ascii"))
    xref = len(data)
    data.extend(f"xref\n0 {len(entries)}\n{''.join(entries)}trailer\n<< /Size {len(entries)} /Root 1 0 R >>\n"
                f"startxref\n{xref}\n%%EOF\n".encode("ascii"))
    path.write_bytes(data)


class Fixtures(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="ppt-edit-test-")
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.input = self.tmp / "input"
        self.input.mkdir()
        self.deck = self.tmp / "deck.pptx"
        self.result = self.tmp / "result.json"

    def cli(self, script, *args, env=None):
        return subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)],
                              text=True, capture_output=True, timeout=120, env=env)

    def assert_ok(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def audit(self, source=None, plan=None):
        return audit_deck_edit(self.input, self.deck, self.result, source, edit_plan=plan)

    def codes(self, source=None, plan=None):
        return {issue["code"] for issue in self.audit(source, plan)["issues"]}


class PurePythonTests(Fixtures):
    def setUp(self):
        super().setUp()
        self.case = {"case_id": "local-audit", "output_contract": {
            "required_fields": ["delivery.slides[*].evidence.quote"],
            "required_files": ["deck.pptx"],
            "schema": {"properties": {"delivery": {"required": ["slides"], "properties": {
                "slides": {"type": "array", "minItems": 1, "items": {
                    "required": ["evidence"], "properties": {"evidence": {
                        "required": ["quote"], "properties": {"quote": {"type": "string", "minLength": 1}}}}}}}}}},
        }}
        self.payload = {**self.case, "delivery": {"slides": [{"evidence": {"quote": "Verified"}}]},
                        "exports": {"pptx": self.deck.name}, "slide_count": 2,
                        "slides_manifest": [{"slide_index": i, "slide_id": 255 + i, "source_anchors": [ANCHOR]}
                                            for i in (1, 2)]}
        write_json(self.input / "case.json", self.case)
        write_json(self.result, self.payload)
        (self.input / "materials.md").write_text("Baseline result is 118 °C. The second result is 184 °C.", encoding="utf-8")
        (self.input / "other.md").write_text("This source reports 1180 and 19.", encoding="utf-8")
        minimal_package(self.deck)

    def test_contract_and_file_scoped_anchors(self):
        self.assertEqual(self.codes(), {"missing_previews"})
        wrong = copy.deepcopy(self.payload)
        wrong["case_id"] = "other"
        wrong["delivery"]["slides"].extend([{"evidence": {"quote": 9}}, {"evidence": {}}])
        wrong["slides_manifest"][0]["source_anchors"] = [
            {"source_file": "missing.md", "quote": "Baseline result is 118 °C."},
            {"source_file": "other.md", "quote": "Baseline result is 118 °C.", "data": [118]},
        ]
        wrong["slides_manifest"][1]["source_anchors"] = []
        write_json(self.result, wrong)
        self.assertTrue({"case_id_mismatch", "missing_contract_field", "invalid_contract_type",
                         "quote_not_in_source", "data_not_in_source", "source_file_unavailable",
                         "missing_source_anchors"} <= self.codes())

    def test_ooxml_fidelity_and_slide_identity(self):
        source = self.tmp / "source.pptx"
        shutil.copyfile(self.deck, source)
        self.payload["deck_diff"] = {"operations": [], "changed_slides": [], "untouched_slides": [1, 2],
                                     "before_slide_ids": [256, 257], "after_slide_ids": [256, 257]}
        write_json(self.result, self.payload)
        self.assertEqual(self.codes(source), {"missing_previews"})
        for fault in ({"geometry": 2000}, {"bold": 1}, {"media": b"substituted"}, {"notes": "New notes"},
                      {"layout": "Wrong layout"}, {"master": "Wrong master"}):
            with self.subTest(fault=fault):
                minimal_package(self.deck, **fault)
                report = self.audit(source)
                self.assertIn("untouched_slide_mutated", {i["code"] for i in report["issues"]})
                if "media" in fault:
                    self.assertNotEqual(inspect_pptx_slides(source)[0]["fidelity"]["media_sha256"],
                                        inspect_pptx_slides(self.deck)[0]["fidelity"]["media_sha256"])
        for order, expected in (((257, 256), "slide_id_alignment_mismatch"),
                                ((256,), "unexpected_slide_count"),
                                ((256, 257, 258), "unexpected_slide_count")):
            with self.subTest(order=order):
                minimal_package(self.deck, order=order)
                self.assertIn(expected, self.codes(source))
        minimal_package(self.deck, geometry=2000)
        self.payload["deck_diff"].update(operations=[{"op": "update_title", "slide_index": 1}], changed_slides=[1],
                                         untouched_slides=[2])
        write_json(self.result, self.payload)
        self.assertIn("edit_plan_mismatch", self.codes(source, {"operations": []}))
        minimal_package(self.deck, order=(256, 257, 258))
        self.payload["slide_count"] = 3
        self.payload["slides_manifest"].append({"slide_index": 3, "slide_id": 258, "source_anchors": [ANCHOR]})
        self.payload["deck_diff"].update(operations=[{"op": "add_slide", "slide_index": 3}], changed_slides=[3],
                                         untouched_slides=[1, 2], after_slide_ids=[256, 257, 258])
        write_json(self.result, self.payload)
        self.assertEqual(self.codes(source, {"operations": [{"op": "add_slide"}]}), {"missing_previews"})

    def test_pdf_page_ingestion_and_poppler_faults(self):
        if not (find_command("pdftotext") or optional_module("pypdf")):
            self.skipTest("pypdf and pdftotext unavailable")
        pdf = self.input / "paper.pdf"
        synthetic_pdf(pdf, ["Table 1 reports 118.", "Table 2 reports 184."])
        self.assertIn("Table 2 reports 184.", pdf_text_pages(pdf)[1])
        self.payload["slides_manifest"][1]["source_anchors"] = [
            {"source_file": "paper.pdf", "locator": {"page": 1}, "quote": "Table 2 reports 184.", "data": 184}]
        write_json(self.result, self.payload)
        self.assertTrue({"quote_not_in_source", "data_not_in_source"} <= self.codes())
        if not find_command("pdftoppm") or not (find_command("pdfinfo") or optional_module("pypdf")):
            return
        pdf = self.tmp / "deck.pdf"
        synthetic_pdf(pdf, ["Only one PDF page.", ""])
        pngs = rasterize(pdf, self.tmp / "page")
        self.payload["exports"].update(pdf=pdf.name, pngs=[p.name for p in pngs[::-1]])
        os.utime(pdf, (1, 1))
        write_json(self.result, self.payload)
        expected = {"stale_preview", "blank_preview_page", "preview_page_mismatch"}
        if find_command("pdffonts") or optional_module("pypdf"):
            expected.add("preview_font_not_embedded")
        self.assertTrue(expected <= self.codes())
        self.payload["exports"]["pngs"].pop()
        write_json(self.result, self.payload)
        self.assertIn("preview_page_count_mismatch", self.codes())

    def test_missing_dependencies_report_partial_output(self):
        blocker = self.tmp / "sitecustomize.py"
        blocker.write_text(
            "import importlib.abc, sys\n"
            "class Block(importlib.abc.MetaPathFinder):\n"
            "    def find_spec(self, fullname, path=None, target=None):\n"
            "        if fullname in {'pptx', 'PIL', 'pypdf'}:\n"
            "            raise ImportError(fullname + ' unavailable in self-test')\n"
            "sys.meta_path.insert(0, Block())\n", encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(self.tmp), "PYTHONDONTWRITEBYTECODE": "1"}
        inventory = self.tmp / "inventory.json"
        self.assert_ok(self.cli("ppt_gen_editor.py", "probe", "--input-dir", self.input, "--output",
                                self.result, "--inventory-out", inventory, env=env))
        self.assertFalse(read_json(inventory)["environment"]["python_modules"]["pptx"])
        proc = self.cli("ppt_gen_editor.py", "build", "--input-dir", self.input, "--spec",
                        EXAMPLES / "deck_spec.json", "--pptx", self.tmp / "absent.pptx", "--result", self.result, env=env)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(read_json(self.result)["run_status"]["status"], "indeterminate")
        self.assertFalse((self.tmp / "absent.pptx").exists())
        with patch("ppt_preview.find_command", return_value=None):
            self.assertTrue(render_pptx(self.deck, self.tmp)["errors"])

    def test_preview_metric_equivalent_fonts(self):
        if not find_command("pdftoppm") or not (find_command("pdfinfo") or optional_module("pypdf")):
            self.skipTest("Poppler rasterizer or PDF page counter unavailable")
        pdf = self.tmp / "deck.pdf"
        synthetic_pdf(pdf, ["First page.", "Second page."])
        self.payload["exports"].update(pdf=pdf.name, pngs=[p.name for p in rasterize(pdf, self.tmp / "page")])
        write_json(self.result, self.payload)
        equivalents = {
            "Arial": "ABCDEF+LiberationSans-BoldItalic",
            "Calibri": "BCDEFG+Carlito-Regular",
            "Times New Roman": "CDEFGH+LiberationSerif",
            "Cambria": "DEFGHI+Caladea-Bold",
            "Courier New": "EFGHIJ+LiberationMono-Italic",
        }
        slides = inspect_pptx_slides(self.deck)
        slides[0]["requested_fonts"] = list(equivalents)
        slides[1]["requested_fonts"] = ["Arial"]
        rendered = [(font, True) for font in equivalents.values()]
        exact = [("ABCDEF+ArialMT", True), (equivalents["Arial"], True)]
        with patch("ppt_edit_audit.inspect_pptx_slides", return_value=slides):
            with patch("ppt_preview.pdf_fonts", side_effect=[rendered, exact]):
                report = self.audit()
            expected = [{"font": font, "rendered_fonts": [name]} for font, name in equivalents.items()]
            self.assertEqual(report["status"], "passed", report)
            self.assertEqual(report["issues"], [])
            self.assertEqual(report["preview_fonts"][0]["font_substitutions"], expected)
            self.assertEqual(report["preview_fonts"][1]["font_substitutions"], [])
            self.assertEqual(report["warnings"], [
                {"code": "preview_font_metric_substitution", "slide_index": 1, **entry} for entry in expected])

            slides[0]["requested_fonts"].append("MissingFontSyntheticXYZ")
            rendered[0] = (equivalents["Arial"], False)
            with patch("ppt_preview.pdf_fonts", side_effect=[rendered, exact]):
                report = self.audit()
            self.assertEqual(report["status"], "failed")
            self.assertCountEqual(report["issues"], [
                {"code": "preview_font_substituted", "slide_index": 1, "font": "MissingFontSyntheticXYZ"},
                {"code": "preview_font_not_embedded", "slide_index": 1, "font": equivalents["Arial"]},
            ])

    def test_submission_is_utf8_text_only(self):
        paths = []
        for path in ROOT.rglob("*"):
            self.assertFalse(path.is_symlink(), path)
            if path.is_file():
                paths.append(path)
        self.assertLessEqual(len(paths), 50)
        self.assertLessEqual(sum(p.stat().st_size for p in paths), 2_000_000)
        for p in paths:
            self.assertLessEqual(p.stat().st_size, 500_000, p)
            self.assertNotIn("\0", p.read_text(encoding="utf-8"), p)


@unittest.skipUnless(optional_module("pptx"), "python-pptx unavailable")
class NativePowerPointTests(Fixtures):
    def setUp(self):
        super().setUp()
        from pptx import Presentation
        from pptx.oxml.ns import qn
        from pptx.util import Inches

        shutil.copyfile(EXAMPLES / "case.json", self.input / "case.json")
        shutil.copyfile(EXAMPLES / "materials.md", self.input / "materials.md")
        self.start = self.tmp / "start.pptx"
        raw = self.tmp / "template.pptx"
        prs = Presentation()
        prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
        prs.slide_layouts[1].name = "Synthetic academic layout"
        title_style = prs.slide_masters[0]._element.find(qn("p:txStyles")).find(qn("p:titleStyle"))
        title_style.find(qn("a:lvl1pPr")).find(qn("a:defRPr")).set("sz", "2400")
        prs.slides.add_slide(prs.slide_layouts[0])
        prs.save(str(raw))
        potx = self.input / "template.potx"
        with ZipFile(raw) as src, ZipFile(potx, "w") as dst:
            for name in src.namelist():
                data = src.read(name)
                dst.writestr(name, data.replace(DECK_TYPE.encode(), TEMPLATE_TYPE.encode()) if name == "[Content_Types].xml" else data)
        self.spec = read_json(EXAMPLES / "deck_spec.json")
        self.spec["template_file"] = potx.name
        self.spec["slides"][1]["layout_name"] = "Synthetic academic layout"
        self.spec["slides"][2].update(table={"rows": [["Cycles", "Retention"], [200, 91.5]]},
                                      chart=self.chart("bar", ["Baseline", "Filler"], [118, 184]))
        spec_path = self.tmp / "build.json"
        write_json(spec_path, self.spec)
        self.assert_ok(self.cli("ppt_gen_editor.py", "build", "--input-dir", self.input, "--spec", spec_path,
                                "--pptx", self.deck, "--result", self.result))
        self.assertEqual(len(read_json(self.result)["slides_manifest"]), 3)
        self.assertEqual(inspect_pptx_slides(self.deck)[1]["layout_name"], "Synthetic academic layout")
        inherited_size = Presentation(str(self.deck)).slides[1].shapes.title.text_frame.paragraphs[0].runs[0].font.size
        self.assertIsNone(inherited_size)
        self.assertEqual({o["kind"] for o in inspect_pptx_slides(self.deck)[2]["native_objects"].values()}, {"chart", "table"})

    @staticmethod
    def chart(kind, categories, values, **geom):
        return {"chart_type": kind, "categories": categories, "series": [{"name": "Result", "values": values}],
                "source_file": "materials.md", **geom}

    def make_edit(self):
        from PIL import Image
        from pptx import Presentation
        from pptx.util import Inches, Pt

        prs = Presentation(str(self.deck))
        slide = prs.slides[1]
        # Two identically worded shapes and two cross-run occurrences in the target.
        runs = ("Value: ther", "mal, then ther", "mal.")
        for name, x in (("Target", 0.75), ("Control", 4.1)):
            box = slide.shapes.add_textbox(Inches(x), Inches(3.7), Inches(3.2), Inches(0.48))
            box.name = name
            for index, value in enumerate(runs):
                run = box.text_frame.paragraphs[0].add_run()
                run.text = value
                run.font.name = "Arial"
                run.font.size = Pt(14)
                run.font.bold = index == 1
                run.font.italic = index == 2
            if name == "Target":
                self.shape_id = box.shape_id
                self.before_xml = [r._r.rPr.xml for r in box.text_frame.paragraphs[0].runs]
        image = self.tmp / "pixel.png"
        Image.new("RGB", (24, 24), "#3468AD").save(image)
        prs.slides[0].shapes.add_picture(str(image), Inches(0.4), Inches(0.4), Inches(0.4), Inches(0.4))
        prs.save(str(self.start))
        self.plan = {"operations": [
            {"op": "replace_text", "slide_index": 2, "shape_name": "Target", "shape_id": self.shape_id,
             "occurrence": 2, "old_text": "thermal", "new_text": "conductivity"},
            {"op": "replace_text", "slide_index": 2, "shape_id": self.shape_id, "occurrence": 1,
             "old_text": "thermal", "new_text": "heat"},
            {"op": "add_table", "slide_index": 2, "table": {"rows": [["Cycles", "Retention"], [200, 91.5]],
                                                          "left_in": 0.7, "top_in": 4.35, "width_in": 3.1, "height_in": 1.2}},
            {"op": "add_chart", "slide_index": 2, "chart": self.chart("line", ["Baseline", "Filler"], [118, 184],
                                             left_in=7.6, top_in=1.6, width_in=4.9, height_in=2.5)},
            {"op": "add_chart", "slide_index": 2, "chart": self.chart("scatter", [118, 184], [1.4, 91.5],
                                             left_in=7.6, top_in=4.2, width_in=4.9, height_in=2.5)},
            {"op": "update_notes", "slide_index": 2, "new_notes": "Explain the measured composite onset in context.",
             "source_anchors": [{"source_file": "materials.md", "quote": "reaches 1.4 mS/cm ionic conductivity at 60 °C.",
                                 "data": [1.4]}]},
        ]}
        path = self.tmp / "edit.json"
        write_json(path, self.plan)
        self.rollback = self.tmp / "rollback.pptx"
        return self.cli("ppt_gen_editor.py", "edit", "--input-dir", self.input, "--source-pptx", self.start,
                        "--edits", path, "--pptx", self.deck, "--backup-pptx", self.rollback,
                        "--render", "--result", self.result)

    def test_targeted_edit_native_tables_charts_and_rollback(self):
        from pptx import Presentation
        from pptx.enum.chart import XL_CHART_TYPE

        self.assert_ok(self.make_edit())
        result = read_json(self.result)
        after = Presentation(str(self.deck))
        shapes = after.slides[1].shapes
        target = next(s for s in shapes if s.name == "Target")
        control = next(s for s in shapes if s.name == "Control")
        self.assertEqual(target.text, "Value: heat, then conductivity.")
        self.assertEqual(control.text, "Value: thermal, then thermal.")
        self.assertEqual([r._r.rPr.xml for r in target.text_frame.paragraphs[0].runs], self.before_xml)
        self.assertEqual({s.chart.chart_type for s in shapes if s.has_chart},
                         {XL_CHART_TYPE.LINE_MARKERS, XL_CHART_TYPE.XY_SCATTER})
        self.assertTrue(any(s.has_table for s in shapes))
        self.assertEqual(self.start.read_bytes(), self.rollback.read_bytes())
        self.assertEqual(result["deck_diff"]["untouched_slides"], [1, 3])
        self.assertEqual(result["slides_manifest"][0]["source_anchors"], self.spec["slides"][0]["source_anchors"])
        self.assertEqual(len(result["slides_manifest"][1]["source_anchors"]), 2)
        report = self.audit(self.start, self.plan)
        self.assertEqual({i["code"] for i in report["issues"]} - {"missing_previews"}, set(), report)
        self.assertEqual(result["run_status"]["status"], "success" if result["exports"].get("pdf") else "partial")
        # Modify an actual embedded picture and flood an untouched text box.
        from pptx.util import Inches

        pic = next(s for s in after.slides[0].shapes if s.shape_type == 13)
        pic.part.related_part(pic._element.blip_rId)._blob += b"changed image bytes"
        extra = after.slides[0].shapes.add_textbox(Inches(0.3), Inches(0.5), Inches(0.6), Inches(0.15))
        extra.text = "Overflow example that cannot fit " * 10
        after.save(str(self.deck))
        self.assertTrue({"untouched_slide_mutated", "text_box_overflow"} <= self.codes(self.start, self.plan))

    def test_real_soffice_poppler_previews_and_faults(self):
        self.assert_ok(self.make_edit())
        payload = read_json(self.result)
        if not payload["exports"].get("pdf"):
            detail = "; ".join(payload["render_report"]["errors"])
            if not find_command("soffice") and not find_command("libreoffice"):
                self.skipTest(detail)
            if sys.platform == "darwin" and "soffice exited 1" in detail:
                with tempfile.TemporaryDirectory(prefix="ppt-ipc-", dir="/tmp") as directory:
                    with socket.socket(socket.AF_UNIX) as ipc:
                        try:
                            ipc.bind(str(Path(directory) / "socket"))
                        except PermissionError:
                            self.skipTest(f"{detail}; local UNIX socket bind denied")
            self.fail(detail)
        report = self.audit(self.start, self.plan)
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(len(payload["exports"]["pngs"]), 3)
        self.assertTrue(report["preview_fonts"][0]["rendered"])
        bad = copy.deepcopy(payload)
        bad["exports"]["pngs"].reverse()
        write_json(self.result, bad)
        self.assertIn("preview_page_mismatch", self.codes(self.start, self.plan))
        png = self.tmp / payload["exports"]["pngs"][0]
        os.utime(png, (1, 1))
        write_json(self.result, payload)
        self.assertIn("stale_preview", self.codes(self.start, self.plan))
        slide_info = inspect_pptx_slides(self.deck)
        slide_info[0]["requested_fonts"] = ["MissingFontSyntheticXYZ"]
        issues, _ = verify_previews(self.deck, self.tmp, payload["exports"], slide_info)
        self.assertIn("preview_font_substituted", {item["code"] for item in issues})


if __name__ == "__main__":
    unittest.main(verbosity=2)
