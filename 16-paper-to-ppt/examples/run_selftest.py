#!/usr/bin/env python3
"""Exercise Harbor checks with text cases and temporary PDF, POTX and PPTX fixtures."""

from __future__ import annotations

from argparse import Namespace
import copy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import zipfile

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from paper_ppt_common import (CT_NS, PRESENTATION_TYPE, TEMPLATE_TYPE, executable, extract_paper_inventory, optional,
                              read_json, render_pptx, validate_output_contract, write_json)
import paper_sources
from paper_to_ppt import cmd_build
from ppt_evidence_audit import audit_paper_ppt
from pptx_structure import NS

FULL = all(optional(m) is not None for m in ("pptx", "PIL.Image", "pypdf", "reportlab.pdfgen.canvas"))


def copy_text_case(directory):
    directory.mkdir()
    for name in ("case.json", "task.md", "paper.md", "slide_plan.json"):
        shutil.copyfile(EXAMPLES / name, directory / name)
    return read_json(directory / "slide_plan.json")


def options(directory, plan, render=False):
    write_json(directory / "input" / "slide_plan.json", plan)
    output = directory / "output"
    return Namespace(input_dir=directory / "input", plan=directory / "input" / "slide_plan.json",
                     pptx=output / "presentation.pptx", result=output / "result.json", out_dir=output, render=render)


def cli(args, script="paper_to_ppt.py"):
    return subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", timeout=90, check=False)


def build_cli(args):
    flags = ["--render"] if args.render else []
    return cli(["build", "--input-dir", args.input_dir, "--plan", args.plan, "--pptx", args.pptx,
                "--out-dir", args.out_dir, "--result", args.result, *flags])


def codes(report):
    return {item["code"] for item in report["issues"]}


def edit_package(source, destination, updates):
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as altered:
        for entry in original.infolist():
            data = original.read(entry)
            if entry.filename in updates:
                xml = ET.fromstring(data)
                updates[entry.filename](xml)
                data = ET.tostring(xml, encoding="utf-8", xml_declaration=True)
            altered.writestr(entry.filename, data)


def pure_pptx(path):
    """A minimal physical relationship graph for stdlib auditing."""
    p, a = NS["p"], NS["a"]
    package = {
        "[Content_Types].xml": f'<Types xmlns="{CT_NS}"><Override PartName="/ppt/presentation.xml" '
                               f'ContentType="{PRESENTATION_TYPE}"/></Types>',
        "ppt/presentation.xml":
            f'<p:presentation xmlns:p="{p}" xmlns:r="{NS["r"]}"><p:sldMasterIdLst><p:sldMasterId r:id="rM"/>'
            '</p:sldMasterIdLst><p:sldIdLst><p:sldId r:id="rS"/></p:sldIdLst>'
            '<p:sldSz cx="9144000" cy="6858000"/></p:presentation>',
        "ppt/slideMasters/slideMaster1.xml":
            f'<p:sldMaster xmlns:p="{p}" xmlns:r="{NS["r"]}"><p:cSld><p:spTree/></p:cSld>'
            '<p:sldLayoutIdLst><p:sldLayoutId r:id="rL"/></p:sldLayoutIdLst></p:sldMaster>',
        "ppt/slideLayouts/slideLayout1.xml": f'<p:sldLayout xmlns:p="{p}"><p:cSld name="Title"><p:spTree/></p:cSld></p:sldLayout>',
        "ppt/slides/slide1.xml":
            f'<p:sld xmlns:p="{p}" xmlns:a="{a}"><p:cSld><p:spTree><p:sp><p:txBody><a:bodyPr/>'
            '<a:p><a:r><a:t>Example claim</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>',
    }
    links = {
        "_rels/.rels": [("rP", "officeDocument", "ppt/presentation.xml")],
        "ppt/_rels/presentation.xml.rels": [("rM", "slideMaster", "slideMasters/slideMaster1.xml"),
                                             ("rS", "slide", "slides/slide1.xml")],
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": [("rL", "slideLayout", "../slideLayouts/slideLayout1.xml")],
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": [("rM", "slideMaster", "../slideMasters/slideMaster1.xml")],
        "ppt/slides/_rels/slide1.xml.rels": [("rL", "slideLayout", "../slideLayouts/slideLayout1.xml")],
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, xml in package.items():
            archive.writestr(name, xml)
        for name, entries in links.items():
            relationships = "".join(f'<Relationship Id="{rid}" Type="{NS["r"]}/{kind}" Target="{target}"/>'
                                    for rid, kind, target in entries)
            archive.writestr(name, f"<Relationships>{relationships}</Relationships>")


class PureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="paper-pure-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.plan = copy_text_case(self.directory / "input")

    def test_recursive_contract_and_case_id(self):
        case = read_json(self.directory / "input" / "case.json")
        contract = case["output_contract"]
        result = {"case_id": "wrong", "output_contract": contract, "editable_sources": [], "exports": {},
                  "slides_manifest": [{**slide, "slide_index": i} for i, slide in enumerate(self.plan["slides"], 1)],
                  "run_status": {"status": "partial"}}
        result["slides_manifest"][1]["slide_index"] = True
        result["slides_manifest"][2]["source_anchors"][0].pop("quote")
        faults = validate_output_contract(result, case, self.directory)
        self.assertIn(("case_id_mismatch", "case_id"), {(i["code"], i["field"]) for i in faults})
        self.assertIn(("contract_type_mismatch", "slides_manifest[1].slide_index"), {(i["code"], i["field"]) for i in faults})
        self.assertIn(("missing_contract_field", "slides_manifest[2].source_anchors[0].quote"),
                      {(i["code"], i["field"]) for i in faults})
        self.assertIn("missing_contract_file", {item["code"] for item in faults})

    def test_stdlib_physical_audit_rejects_cross_file_evidence(self):
        args = options(self.directory, self.plan)
        args.out_dir.mkdir()
        pure_pptx(args.pptx)
        (args.input_dir / "decoy.md").write_text("Example claim. Fig. 99. Decoy-only quotation.", encoding="utf-8")
        case = read_json(args.input_dir / "case.json")
        entry = {"slide_index": 1, "claim": "Example claim", "narrative_role": "title", "bullets": [],
                 "figure_ref": "Fig. 99", "speaker_notes": "Explain the context of the illustrative example",
                 "source_anchors": [{"source_file": "paper.md", "quote": "Decoy-only quotation."}]}
        report = {"case_id": case["case_id"], "output_contract": case["output_contract"], "slides_manifest": [entry],
                  "exports": {"pptx": args.pptx.name}, "audience": "Wrong audience", "duration_min": 7}
        write_json(args.result, report)
        audit = audit_paper_ppt(args.input_dir, args.pptx, args.result)
        self.assertEqual(audit["physical_slides_checked"], 1, audit)
        self.assertEqual(audit["physical_slides"][0]["layout_name"], "Title")
        self.assertTrue({"quote_not_in_source", "unknown_figure_ref", "slide_count_mismatch",
                         "duration_min_mismatch", "audience_mismatch", "missing_pdf_preview"} <= codes(audit), audit)
        entry["source_anchors"][0]["source_file"] = "ghost.md"
        write_json(args.result, report)
        self.assertIn("unknown_source_file", codes(audit_paper_ppt(args.input_dir, args.pptx, args.result)))

    def test_builder_enforces_three_case_constraints(self):
        self.plan["slides"].pop()
        self.plan["slides"][0]["duration_seconds"] = 1000
        self.plan["audience"] = "Unrelated audience"
        args = options(self.directory, self.plan)
        result = build_cli(args)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(args.pptx.exists())
        self.assertEqual({i["code"] for i in read_json(args.result)["run_status"]["reasons"]},
                         {"slide_count_mismatch", "duration_budget_exceeded", "audience_mismatch"})

    def test_missing_dependency_diagnostics_and_probe(self):
        args = options(self.directory, self.plan)
        probe = cli(["probe", "--input-dir", args.input_dir, "--output", args.result])
        self.assertEqual(probe.returncode, 0, probe.stdout + probe.stderr)
        self.assertEqual(read_json(args.result)["run_status"]["status"], "partial")
        if optional("pptx") is None:
            build = build_cli(args)
            self.assertNotIn("Traceback", build.stderr)
            self.assertEqual(build.returncode, 1)
        else:
            with patch("paper_to_ppt.optional", return_value=None), patch("builtins.print"):
                self.assertEqual(cmd_build(args), 1)
        self.assertEqual(read_json(args.result)["run_status"]["reasons"][0]["code"], "missing_dependency")
        (args.input_dir / "unreadable.pdf").write_bytes(b"not a PDF")
        with patch("paper_sources.optional", return_value=None), patch("paper_sources.executable", return_value=None):
            _, inv = extract_paper_inventory(args.input_dir)
        self.assertEqual(inv["source_issues"][0]["code"], "source_text_unavailable")
        self.assertIn("requires pypdf or pdftotext", inv["source_issues"][0]["details"][0])
        with patch("paper_ppt_common.executable", return_value=None):
            self.assertIn("soffice", render_pptx(args.pptx, args.out_dir)["errors"][0])


def make_full_inputs(input_dir):
    from PIL import Image, ImageDraw
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from reportlab.pdfgen import canvas

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    template = input_dir / "source.pptx"
    prs.slide_masters[0]._element.find("p:cSld", NS).set("name", "Synthetic Research Master")
    sample = prs.slides.add_slide(prs.slide_layouts[5])
    sample.shapes.title.text = "Old sample slide"
    footer = sample.shapes.add_textbox(Inches(0.6), Inches(6.9), Inches(5), Inches(0.4))
    run = footer.text_frame.paragraphs[0].add_run()
    run.text, run.font.name, run.font.size = "Research Group • Synthetic Template", "Liberation Sans", Pt(12)
    prs.slide_masters[0].shapes._spTree.append(copy.deepcopy(footer._element))
    prs.save(template)
    potx = input_dir / "template.potx"
    edit_package(template, potx, {"[Content_Types].xml": lambda xml: next(
        node for node in xml.findall(f"{{{CT_NS}}}Override") if node.get("PartName") == "/ppt/presentation.xml"
    ).set("ContentType", TEMPLATE_TYPE)})
    template.unlink()

    png = input_dir / "fig1_architecture.png"
    image = Image.new("RGB", (400, 200), "#e8f1fa")
    draw = ImageDraw.Draw(image)
    draw.rectangle((15, 20, 380, 176), outline="#1d4ed8", width=5)
    draw.text((100, 90), "Synthetic architecture", fill="#0f172a")
    image.save(png)

    pdf = canvas.Canvas(str(input_dir / "paper.pdf"), pagesize=(612, 792))
    for index, lines in enumerate((
        ["Low-Latency Edge Graph Compression for Sensor Streams",
         "Bluetooth links, causing 38 % battery overhead.",
         "As illustrated in Fig. 1, DeltaSketch updates only delta-exceeding edges on device."],
        ["DeltaSketch reduces transmission energy by 44.2 % while retaining 97.6 % F1 accuracy (Table 1).",
         "Table 1. Synthetic reported outcomes",
         "E = P x t (2)",
         "DeltaSketch assumes stationary sampling intervals and degrades under burst packet loss exceeding 15 %."],
    )):
        for i, line in enumerate(lines):
            pdf.drawString(46, 740 - i * 24, line)
        if index == 0:
            pdf.drawImage(str(png), 70, 455, 260, 130)
            pdf.drawString(70, 438, "Fig. 1. DeltaSketch edge architecture.")
        else:
            pdf.setFillColorRGB(0.13, 0.27, 0.55)
            pdf.rect(100, 525, 180, 100, fill=1)
        pdf.showPage()
    pdf.save()


@unittest.skipUnless(FULL, "full mode requires python-pptx, Pillow, pypdf and reportlab")
class FullTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Use the sandbox-compatible LibreOffice when it ships beside this Python runtime.
        override = Path(sys.executable).resolve().parents[2] / "bin" / "override"
        if (override / "soffice").is_file():
            cls.enterClassContext(patch.dict(os.environ, {"PATH": f"{override}{os.pathsep}{os.environ['PATH']}"}))
        temporary = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="paper-full-"))
        cls.directory = Path(temporary)
        cls.plan = copy_text_case(cls.directory / "input")
        make_full_inputs(cls.directory / "input")
        cls.plan.update(template_file="template.potx", latin_font="Liberation Sans")
        for slide, page in zip(cls.plan["slides"], (1, 1, 1, 2, 2)):
            slide["source_anchors"][0].update(source_file="paper.pdf", page=page)
        cls.plan["slides"][2].pop("image_file")
        cls.plan["slides"][2]["pdf_figure"] = {"source_file": "paper.pdf", "page": 1, "image_index": 1}
        cls.args = options(cls.directory, cls.plan, render=True)
        build = build_cli(cls.args)
        if build.returncode != 0:
            raise RuntimeError(build.stdout + build.stderr)
        cls.result = read_json(cls.args.result)
        if cls.result["run_status"]["status"] != "success":
            raise RuntimeError(build.stdout + build.stderr)

    def isolated(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory(prefix="paper-fault-"))
        base = Path(temporary)
        shutil.copytree(self.args.input_dir, base / "input")
        shutil.copytree(self.args.out_dir, base / "output")
        return options(base, copy.deepcopy(self.plan))

    def test_pdf_index_embedded_image_and_crop_fallback(self):
        media = self.directory / "media"
        inventory_file = self.directory / "inventory.json"
        probe = cli(["probe", "--input-dir", self.args.input_dir, "--output", self.directory / "checkpoint.json",
                     "--inventory-out", inventory_file, "--media-dir", media])
        self.assertEqual(probe.returncode, 0, probe.stdout + probe.stderr)
        inventory = read_json(inventory_file)["paper_inventory"]
        pages = inventory["sources"]["paper.pdf"]["pages"]
        self.assertEqual([page["page"] for page in pages], [1, 2])
        self.assertIn("Fig. 1", pages[0]["figures"])
        self.assertIn("Table 1", pages[1]["tables"])
        self.assertIn("Eq. 2", pages[1]["equations"])
        self.assertTrue(Path(pages[0]["embedded_images"][0]["path"]).is_file())
        path = self.args.input_dir / "paper.pdf"
        with patch("paper_sources.executable", return_value=None):
            read_pages, backend, errors = paper_sources.pdf_text(path)
        self.assertEqual((len(read_pages), backend, errors), (2, "pypdf", []))
        if executable("pdfimages"):
            with patch("paper_sources.optional", return_value=None):
                files, backend, errors = paper_sources.pdf_page_images(path, 1, media / "poppler-only")
            self.assertEqual((len(files), backend, errors), (1, "pdfimages", []))
        spec = {"source_file": "paper.pdf", "page": 2, "image_index": 1, "crop": [90, 155, 205, 120]}
        crop, backend = paper_sources.resolve_pdf_figure(self.args.input_dir, spec, media / "crop")
        self.assertEqual(backend, "pdftoppm_crop")
        from PIL import Image
        with Image.open(crop) as image:
            self.assertEqual(image.size, (410, 240))
            self.assertGreater(len(image.getcolors()), 1)

    def test_potx_master_media_notes_and_real_preview_parity(self):
        audit = audit_paper_ppt(self.args.input_dir, self.args.pptx, self.args.result)
        self.assertEqual(audit["status"], "passed", audit["issues"])
        self.assertEqual(self.result["template_used"], "template.potx")
        self.assertEqual(audit["physical_slides_checked"], 5)
        self.assertEqual(len(audit["physical_slides"][2]["images"]), 1)
        self.assertEqual(audit["physical_slides"][3]["tables"][0][2], ["F1", "97.6 %"])
        self.assertEqual(audit["previews"]["pdf_pages"], 5)
        self.assertEqual(audit["previews"]["png_count"], 5)
        self.assertTrue(audit["previews"]["rerendered"])
        self.assertEqual(len(audit["previews"]["fonts"]), 5)
        with zipfile.ZipFile(self.args.pptx) as archive:
            self.assertIn(b"a:ea", archive.read("ppt/slides/slide2.xml"))
        rendered, _, _ = paper_sources.pdf_text(self.args.out_dir / self.result["exports"]["pdf"])
        self.assertIn("Synthetic Template", rendered[1])

    def test_builder_reports_missing_image_and_bad_templates(self):
        with tempfile.TemporaryDirectory(prefix="paper-degradation-") as temp:
            directory = Path(temp)
            shutil.copytree(self.args.input_dir, directory / "input")
            plan = copy.deepcopy(self.plan)
            plan["slides"][2].pop("pdf_figure")
            plan["slides"][2]["image_file"] = "missing.png"
            for template in ("absent.potx", "invalid.potx"):
                with self.subTest(template=template):
                    (directory / "input" / "invalid.potx").write_bytes(b"not an Office archive")
                    plan["template_file"] = template
                    args = options(directory, plan)
                    run = build_cli(args)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    result = read_json(args.result)
                    self.assertEqual(result["run_status"]["status"], "partial")
                    self.assertEqual(result["template_requested"], template)
                    self.assertIsNone(result["template_used"])
                    self.assertIsNone(result["slides_manifest"][2]["image_fit"])
                    self.assertTrue({"template_fallback", "missing_media"} <=
                                    {issue["code"] for issue in result["run_status"]["reasons"]})

    def test_audit_rejects_wrong_pdf_page_and_forged_figure(self):
        args = self.isolated()
        result = read_json(args.result)
        result["slides_manifest"][2]["source_anchors"][0]["page"] = 2
        result["slides_manifest"][2]["figure_ref"] = "Fig. 99"
        result["slides_manifest"][3]["source_anchors"][0]["page"] = 3
        result["slides_manifest"][4]["duration_seconds"] = 1000
        result["audience"] = "Different audience"
        write_json(args.result, result)
        audit = audit_paper_ppt(args.input_dir, args.pptx, args.result)
        self.assertTrue({"quote_not_in_source", "invalid_pdf_source_page", "unknown_figure_ref",
                         "duration_budget_exceeded", "audience_mismatch"} <= codes(audit), audit["issues"])

    def test_audit_rejects_replaced_master_media_and_notes(self):
        args = self.isolated()
        target = args.pptx.with_name("tampered.pptx")

        def alter_master(xml):
            xml.find("p:cSld", NS).set("name", "Changed master")

        def remove_image(xml):
            tree = xml.find("p:cSld/p:spTree", NS)
            tree.remove(tree.find("p:pic", NS))

        def replace_table(xml):
            table = xml.find(".//a:tbl", NS)
            table.findall(".//a:t", NS)[-1].text = "10.2 %"

        def replace_notes(xml):
            for shape in xml.findall(".//p:sp", NS):
                ph = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
                if ph is not None and ph.get("type") == "body":
                    shape.find(".//a:t", NS).text = self.plan["slides"][1]["claim"]

        def long_text_and_missing_font(xml):
            run = xml.find(".//a:r", NS)
            run.find("a:t", NS).text = "Exceptionally long visible scientific claim " * 70
            run.find("a:rPr/a:latin", NS).set("typeface", "SyntheticFontThatCannotExist")

        edit_package(args.pptx, target, {
            "ppt/slideMasters/slideMaster1.xml": alter_master, "ppt/slides/slide3.xml": remove_image,
            "ppt/slides/slide4.xml": replace_table, "ppt/notesSlides/notesSlide2.xml": replace_notes,
            "ppt/slides/slide5.xml": long_text_and_missing_font,
        })
        os.replace(target, args.pptx)
        os.utime(args.pptx, None)
        audit = audit_paper_ppt(args.input_dir, args.pptx, args.result)
        self.assertTrue({"template_master_layout_mismatch", "template_layout_not_inherited", "missing_media",
                         "embedded_table_mismatch", "notes_verbatim_duplicate", "text_box_overflow",
                         "font_substitution", "stale_pdf_preview", "pptx_pdf_preview_mismatch"} <= codes(audit), audit["issues"])

    def test_audit_rejects_blank_wrong_order_and_stale_previews(self):
        from PIL import Image
        from pypdf import PdfReader, PdfWriter

        args = self.isolated()
        result = read_json(args.result)
        exports = result["exports"]
        pdf = args.out_dir / exports["pdf"]
        reader = PdfReader(pdf)
        writer = PdfWriter()
        for i, page in enumerate(reader.pages):
            if i == 1:
                writer.add_blank_page(width=page.mediabox.width, height=page.mediabox.height)
            else:
                writer.add_page(page)
        writer.write(pdf)
        pngs = exports["pngs"]
        path = args.out_dir / pngs[0]
        with Image.open(path) as image:
            dimensions = image.size
        Image.new("RGB", dimensions, "white").save(path)
        os.utime(path, (1000, 1000))
        pngs[2], pngs[3] = pngs[3], pngs[2]
        write_json(args.result, result)
        audit = audit_paper_ppt(args.input_dir, args.pptx, args.result)
        self.assertTrue({"blank_preview", "png_pdf_preview_mismatch", "stale_png_preview", "pdf_claim_missing",
                         "pptx_pdf_preview_mismatch"} <= codes(audit), audit["issues"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
