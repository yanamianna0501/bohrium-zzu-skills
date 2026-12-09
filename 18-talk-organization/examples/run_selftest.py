#!/usr/bin/env python3
"""Text-only fixtures. Build all office, image, and PDF artifacts in a temporary directory."""

from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
ROOT = EXAMPLES.parent
sys.path.insert(0, str(ROOT / "scripts"))

from talk_audit import audit_evidence, audit_talk, reconcile
from talk_common import frozen_constraints, optional_module, read_json, read_source, validate_output_contract, write_json
from talk_physical import NS, inspect_pptx_slides
from talk_render import render_pptx, renderers


def require(condition, details):
    if not condition:
        raise AssertionError(details)


def check_codes(issues, *expected):
    actual = {issue["code"] for issue in issues}
    require(set(expected) <= actual, f"Expected {expected}, got {issues}")


def cli(script, *args, expected=0, bare=False):
    flags = ["-S"] if bare else []
    result = subprocess.run([sys.executable, *flags, str(ROOT / "scripts" / script), *map(str, args)],
                            capture_output=True, text=True, encoding="utf-8", timeout=180)
    require(result.returncode == expected, result.stdout + result.stderr)
    return result.stdout


def prepare(work):
    inputs, outputs = work / "input", work / "output"
    inputs.mkdir(parents=True)
    outputs.mkdir()
    for name in ("case.json", "task.md", "research_brief.md"):
        shutil.copyfile(EXAMPLES / name, inputs / name)
    return inputs, outputs


def build(inputs, outputs, plan, render=True, bare=False, expected=0):
    plan_path = outputs.parent / "plan.json"
    write_json(plan_path, plan)
    deck, result = outputs / "talk_deck.pptx", outputs / "result.json"
    cli("talk_organizer.py", "build", "--input-dir", inputs, "--plan", plan_path, "--pptx", deck,
        "--result", result, *(["--render"] if render else []), expected=expected, bare=bare)
    return deck, result, read_json(result)


def pure_checks(work):
    inputs, outputs = prepare(work)
    case = read_json(inputs / "case.json")
    frozen, invalid = frozen_constraints(case)
    require(not invalid and frozen["duration_min"] == 8, (frozen, invalid))
    contract = {"required_fields": ["delivery.previews[].path"],
                "schema": {"required": ["delivery"], "properties": {"delivery": {
                    "type": "object", "required": ["previews"], "properties": {"previews": {
                        "type": "array", "minItems": 1, "items": {
                            "type": "object", "required": ["path", "page"],
                            "properties": {"page": {"type": "integer", "minimum": 1}}}}}}}},
                "required_files": [{"path": "../input/case.json"}]}
    result = {"case_id": "spoofed", "output_contract": deepcopy(contract),
              "delivery": {"previews": [{"page": True}, {"path": "b.png", "page": 0}]}}
    result["output_contract"]["required_fields"] = []
    errors = validate_output_contract(result, {"case_id": "frozen", "output_contract": contract}, outputs)
    check_codes(errors, "case_id_mismatch", "output_contract_mutated", "missing_contract_field",
                "contract_type_mismatch", "contract_value_mismatch", "missing_contract_file")
    reference_contract = {"schema": {"$defs": {"page": {"type": "integer"}},
                                    "properties": {"page": {"$ref": "#/$defs/page"}}}}
    case_with_ref = {"case_id": "frozen", "output_contract": reference_contract}
    require(not validate_output_contract({**case_with_ref, "page": 1}, case_with_ref), "Local $ref failed")
    check_codes(validate_output_contract({**case_with_ref, "page": True}, case_with_ref), "contract_type_mismatch")

    (inputs / "decoy.md").write_text("Different source reports 99% and an unrelated quote.", encoding="utf-8")
    evidence = [{"slide_index": 2, "role": "main", "claim": "Pilot always improves by 99%",
                 "evidence_strength": "preliminary", "source_anchors": [
                     {"source_file": "decoy.md", "locator": "First line",
                      "quote": "reduced 30-minute peak surge RMSE by 21 %"},
                     {"source_file": "research_brief.md", "locator": "First paragraph",
                      "quote": "reduced 30-minute peak surge RMSE by 21 %"},
                     {"source_file": "absent.md", "locator": "First line", "quote": "universally"}]}]
    check_codes(audit_evidence(inputs, evidence, [], set()), "quote_not_in_source",
                "source_file_unavailable", "overclaim_detected", "claim_number_not_in_anchors")

    # Minimal raw OOXML package exercises the stdlib physical reader independently of python-pptx.
    probe_deck = outputs / "timing-fixture.pptx"
    with ZipFile(probe_deck, "w") as package:
        namespace = " ".join(f'xmlns:{prefix}="{uri}"' for prefix, uri in NS.items())
        package.writestr("ppt/presentation.xml", f'<p:presentation {namespace}><p:sldIdLst>'
                         '<p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>')
        package.writestr("ppt/_rels/presentation.xml.rels",
                         '<Relationships><Relationship Id="rId1" Type="office/slide" '
                         'Target="slides/slide1.xml"/></Relationships>')
        package.writestr("ppt/slides/slide1.xml",
                         f'<p:sld {namespace}><p:cSld name="talk-organizer:cover:9">'
                         '<p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Pilot report</a:t></a:r>'
                         '</a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>')
    bad_result = {"slides_manifest": [], "talk_constraints": {"max_slides": 90, "duration_min": 90}}
    findings, _, metrics = reconcile(inspect_pptx_slides(probe_deck), bad_result, frozen)
    check_codes(findings, "physical_slide_count_mismatch", "duration_budget_exceeded", "speaker_notes_missing")
    require(metrics["physical_slides"] == 1 and metrics["total_allocated_min"] == 9, metrics)

    cli("talk_organizer.py", "probe", "--input-dir", inputs, "--output", outputs / "probe.json",
        "--probe-out", outputs / "inventory.json", bare=True)
    _, _, missing = build(inputs, outputs, read_json(EXAMPLES / "talk_plan.json"), bare=True, expected=1)
    require(missing["run_status"]["status"] == "indeterminate" and not missing["editable_sources"]
            and "python-pptx" in missing["run_status"]["reasons"][0], missing)
    with patch("talk_render.renderers", return_value=(None, None)):
        require("soffice" in render_pptx(outputs / "missing.pptx", outputs)["errors"][0],
                "Missing LibreOffice was not reported")
    (inputs / "broken.pdf").write_bytes(b"%PDF-broken")
    with patch("talk_common.optional_module", return_value=None), patch("talk_common.shutil.which", return_value=None):
        try:
            read_source(inputs, "broken.pdf")
        except ValueError as exc:
            require("pypdf or pdftotext" in str(exc), exc)
        else:
            raise AssertionError("Missing PDF text backends were not reported")
    print("PASS stdlib audit: frozen timing, physical slide identities, recursive contract and scoped evidence")
    print("PASS missing dependencies: python-pptx, LibreOffice and PDF text extraction")


def pptx_edit(source, destination, edit):
    from pptx import Presentation
    presentation = Presentation(source)
    edit(presentation)
    presentation.save(destination)


def full_checks(work):
    from PIL import Image, ImageDraw
    from pptx import Presentation
    from pptx.util import Inches, Pt

    inputs, outputs = prepare(work)
    plan = read_json(EXAMPLES / "talk_plan.json")
    case = read_json(inputs / "case.json")

    template = Presentation()
    template.slide_width, template.slide_height = Inches(13.333), Inches(7.5)
    master = template.slide_masters[0]
    master._element.cSld.set("name", "Synthetic target master")
    divider = next(layout for layout in master.slide_layouts if "Section Header" in layout.name)
    divider._element.cSld.set("name", "Scientific Section Divider")
    base = work / "base.pptx"
    template.save(base)
    with ZipFile(base) as original, ZipFile(inputs / "master.potx", "w") as potx:
        for item in original.infolist():
            content = original.read(item)
            if item.filename == "[Content_Types].xml":
                content = content.replace(b"presentationml.presentation.main+xml",
                                          b"presentationml.template.main+xml")
            potx.writestr(item, content)
    case["template_file"] = "master.potx"
    write_json(inputs / "case.json", case)

    plot = Image.new("RGB", (520, 260), "white")
    draw = ImageDraw.Draw(plot)
    draw.rectangle((80, 30, 190, 229), fill="#367db0")
    draw.rectangle((310, 72, 420, 229), fill="#1e685c")
    plot.save(inputs / "comparison.png")
    plan["main_slides"][1]["figure"] = {"file": "comparison.png", "caption": "Pilot comparison"}
    plan["main_slides"][1]["table"] = {"rows": [["Metric", "Change"], ["RMSE", "21%"]], "caption": "Pilot result"}

    # Pillow creates a real image-only PDF; Poppler assembles a genuine searchable research PDF from a slide.
    blank_scan = Image.new("RGB", (320, 240), "white")
    blank_scan.save(inputs / "scan.pdf")
    pdf_source = Presentation()
    source_slide = pdf_source.slides.add_slide(pdf_source.slide_layouts[6])
    source_slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1)).text = (
        "Multi-year generalization across arid basins remains preliminary and untested.")
    pdf_seed = work / "source.pptx"
    pdf_source.save(pdf_seed)
    pdf_render = render_pptx(pdf_seed, work)
    require(not pdf_render["errors"], pdf_render)
    shutil.copyfile(pdf_render["pdf"], inputs / "research.pdf")
    page_text, _ = read_source(inputs, "research.pdf")
    require("remains preliminary and untested" in " ".join(page_text[0].split()), page_text)
    with patch("talk_common.optional_module", return_value=None):
        require(read_source(inputs, "research.pdf")[1] == "pdftotext", "Poppler PDF fallback did not run")
    scan, _ = read_source(inputs, "scan.pdf")
    require(scan and not any(page.strip() for page in scan), scan)
    for item in (plan["main_slides"][3], plan["qa_preparation"][0]):
        item["source_anchors"][0].update(source_file="research.pdf", page=1)

    deck, result_path, result = build(inputs, outputs, plan)
    require(result["run_status"]["status"] == "success", result["run_status"])
    actual = Presentation(deck)
    require(len(actual.slides) == 8 and len(result["exports"]["pngs"]) == 8, result["exports"])
    require(actual.slides[4].slide_layout.name == "Scientific Section Divider", result["slides_manifest"][4])
    require(any(sh.has_table for sh in actual.slides[1].shapes) and
            inspect_pptx_slides(deck)[1]["pictures"] == 1, "Media missing from physical slide")
    require(result["qa_preparation"][1]["supporting_slide"] == 6, result["qa_preparation"])
    require(inspect_pptx_slides(deck)[7]["internal_links"] == [6], "Missing physical Q&A slide link")
    report = audit_talk(inputs, deck, result_path)
    require(report["status"] == "passed", report)
    print("PASS build: POTX, PDF evidence, figure, native table, distinct notes and physical Q&A")
    print("PASS render: 8 PPTX slides, 8 PDF pages and 8 PNGs with independent pixel parity")

    starting = Presentation(base)
    starting.slide_masters[0]._element.cSld.set("name", "Synthetic starting master")
    spare = starting.slides.add_slide(starting.slide_layouts[1])
    spare.shapes.title.text = "Prune this unrelated page"
    specs = [plan["backup_slides"][0], plan["main_slides"][2], plan["main_slides"][0]]
    for row in specs:
        seed = starting.slides.add_slide(starting.slide_layouts[1])
        seed.shapes.title.text = row["claim"]
        seed.placeholders[1].text = row["bullets"][0]
        # Use the authored seed's actual presentation sizes in the compact title/content layout.
        seed.shapes.title.text_frame.paragraphs[0].runs[0].font.size = Pt(24)
        seed.placeholders[1].text_frame.paragraphs[0].runs[0].font.size = Pt(17)
    starter = inputs / "starting.pptx"
    starting.save(starter)
    starter_id_order = [slide.slide_id for slide in starting.slides]
    adapted_plan = deepcopy(plan)
    adapted_plan["main_slides"][0]["source_slide"] = 4
    adapted_plan["main_slides"][2]["source_slide"] = 3
    adapted_plan["backup_slides"][0]["source_slide"] = 2
    case["starting_deck"] = "starting.pptx"
    write_json(inputs / "case.json", case)
    adapted_output = work / "adapted"
    adapted, adapted_result, adaptation = build(inputs, adapted_output, adapted_plan)
    if adaptation["run_status"]["status"] != "success":
        raise AssertionError(audit_talk(inputs, adapted, adapted_result))
    edited = Presentation(adapted)
    require(len(edited.slides) == 8 and [edited.slides[i].slide_id for i in (0, 2, 5)] ==
            [starter_id_order[i] for i in (3, 2, 1)], adaptation["change_record"])
    require([master._element.cSld.get("name") for master in edited.slide_masters] ==
            ["Synthetic starting master", "Synthetic target master"], adaptation["template_record"])
    require(edited.slides[2].placeholders[1].text == specs[1]["bullets"][0] and
            all(slide.slide_id != starter_id_order[0] for slide in edited.slides), adaptation["change_record"])
    print("PASS adapt: reordered and pruned starting deck, retained original slides and both masters")

    case.pop("starting_deck")
    write_json(inputs / "case.json", case)
    bad_result = deepcopy(result)
    bad_result["case_id"] = "other"
    bad_result["talk_constraints"].update(duration_min=80, max_slides=40, audience="lab_meeting", report_goal="Other goal")
    bad_result["slides_manifest"][0]["time_min"] = 0
    bad_result["slides_manifest"][1]["deck_tier"] = "backup"
    bad_result["slides_manifest"][2]["claim"] = "Always yields 96% improvement"
    bad_result["slides_manifest"][2]["source_anchors"][0]["source_file"] = "research.pdf"
    bad_result["slides_manifest"][2]["source_anchors"][0]["page"] = 1
    bad_result["qa_preparation"][0]["supporting_slide"] = 99
    bad_path = outputs / "bad.json"
    write_json(bad_path, bad_result)
    case["constraints"].update(duration_min=6, max_slides=3)
    write_json(inputs / "case.json", case)
    with patch("talk_audit.audit_previews", return_value=([], [])):
        report = audit_talk(inputs, deck, bad_path)
        check_codes(report["issues"], "case_id_mismatch", "frozen_constraint_mismatch",
                    "duration_budget_exceeded", "slide_budget_exceeded", "physical_slide_time_mismatch",
                    "physical_slide_tier_mismatch", "physical_slide_claim_mismatch", "quote_not_in_source",
                    "overclaim_detected", "qa_invalid_slide_ref", "physical_qa_content_mismatch")
        require({issue["field"] for issue in report["issues"] if issue["code"] == "frozen_constraint_mismatch"} >=
                {"audience", "report_goal", "duration_min", "max_slides"}, report)
    rejected, _, checkpoint = build(inputs, work / "rejected", plan, expected=1)
    require(not rejected.exists() and "case.json" in checkpoint["run_status"]["reasons"][0], checkpoint)

    bad_deck = outputs / "geometry-faults.pptx"

    def inject_geometry(prs):
        first, second = prs.slides[0], prs.slides[1]
        first._element.cSld.set("name", "talk-organizer:cover:0")
        first.notes_slide.notes_text_frame.text = ""
        second.notes_slide.notes_text_frame.text = prs.slides[2].notes_slide.notes_text_frame.text
        box = second.shapes.add_textbox(Inches(13.3), Inches(.6), Inches(.55), Inches(.24))
        run = box.text_frame.paragraphs[0].add_run()
        run.text = "overflowing" * 20
        run.font.size = Pt(7)
        prs.slide_masters[0]._element.cSld.set("name", "Unexpected replacement master")
        prs.slides._sldIdLst.remove(prs.slides._sldIdLst[-1])

    pptx_edit(deck, bad_deck, inject_geometry)
    with patch("talk_audit.audit_previews", return_value=([], [])):
        report = audit_talk(inputs, bad_deck, result_path)
        check_codes(report["issues"], "physical_slide_count_mismatch", "invalid_main_duration",
                    "speaker_notes_missing", "speaker_notes_reused", "shape_out_of_bounds",
                    "font_too_small", "text_box_overflow", "physical_qa_slide_mismatch", "source_master_missing")

    # Replace page 1 with a white raster and backdate the PDF/PNG independently.
    preview = outputs / result["exports"]["pngs"][0]
    with Image.open(preview) as img:
        size = img.size
    Image.new("RGB", size, "white").save(preview)
    pdf = outputs / result["exports"]["pdf"]
    old = deck.stat().st_mtime_ns - 2_000_000_000
    for path in (pdf, preview):
        os.utime(path, ns=(old, old))
    report = audit_talk(inputs, deck, result_path)
    check_codes(report["issues"], "blank_preview", "png_pdf_parity_mismatch", "stale_pdf_export", "stale_png_export")
    # A different real PDF with matching PNG still cannot stand in for the final deck.
    shutil.copyfile(pdf_render["pdf"], pdf)
    shutil.copyfile(pdf_render["pngs"][0], preview)
    report = audit_talk(inputs, deck, result_path)
    check_codes(report["issues"], "pdf_page_count_mismatch", "pdf_pptx_parity_mismatch")
    print("PASS faults: case/contract drift, timing, notes, evidence, Q&A, fonts, overflow and previews")


def package_checks():
    files = [path for path in ROOT.rglob("*") if ".git" not in path.relative_to(ROOT).parts
             and (path.is_file() or path.is_symlink())]
    require(len(files) <= 50, f"Too many files: {len(files)}")
    total = 0
    for path in files:
        require(not path.is_symlink(), f"Symlink in submission: {path}")
        raw = path.read_bytes()
        require(len(raw) <= 500_000 and b"\0" not in raw, f"Oversized or binary file: {path}")
        raw.decode("utf-8")
        total += len(raw)
    require(total <= 2_000_000, f"Submission total is too large: {total}")
    print("PASS Harbor package: UTF-8 text only, within file and byte limits")


def main():
    # The bundled headless build is needed on hosts whose desktop LibreOffice requires a GUI.
    bundled = Path(sys.prefix).parent / "bin" / "override"
    if (bundled / "soffice").is_file():
        os.environ["PATH"] = os.pathsep.join((str(bundled), os.environ.get("PATH", os.defpath)))
    with tempfile.TemporaryDirectory(prefix="talk-org-test-") as directory:
        work = Path(directory)
        pure_checks(work / "stdlib")
        if optional_module("pptx") is None:
            print("SKIP full pipeline: python-pptx unavailable")
        else:
            require(all(renderers()) and optional_module("PIL.Image") is not None,
                    "Full pipeline requires Pillow, LibreOffice and Poppler")
            full_checks(work / "full")
    package_checks()
    print("SELFTEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
