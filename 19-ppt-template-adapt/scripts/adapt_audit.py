"""Independently audit the case result, editable OOXML, sources and real previews."""

import argparse
from collections import Counter
from copy import deepcopy
from pathlib import Path
import re
import sys
from zipfile import BadZipFile
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
from evidence_checks import Sources
from layout_checks import check_slide, png_has_content
from pptx_structure import REL_EMBED, Package, shape_id, shapes, template_inventory, xfind
from template_common import (InputError, contract_errors, deck_constraints, executable, file_hash,
                             normalized, optional, pdf_pages, publish_result, read_json, run_tool,
                             sha, text_pages, under, update_run_status, write_json)
from adapt_deck import FOOTER_PROMPTS, ROLE_ALIASES, seed_footer_values


class Audit:
    def __init__(self):
        self.findings = []
        self.details = {}

    def emit(self, level, code, text, slide=None):
        self.findings.append({"level": level, "code": code, "slide": slide, "detail": text})

    def error(self, code, text, slide=None):
        self.emit("error", code, text, slide)

    def warn(self, code, text, slide=None):
        self.emit("warning", code, text, slide)

    def summary(self):
        errors = sum(row["level"] == "error" for row in self.findings)
        return {"status": "failed" if errors else "passed", "errors": errors,
                "warnings": len(self.findings) - errors, "findings": self.findings, "details": self.details}


def layout_at(inventory, indexes):
    master, layout = indexes
    return inventory["masters"][master]["layouts"][layout]


def fingerprint_inventory(inventory):
    return [(master["fingerprint"], [layout["fingerprint"] for layout in master["layouts"]])
            for master in inventory["masters"]]


FONT_STYLES = re.compile(r"(?:psmt|ps|mt|regular|book|normal|medium|bold|italic|oblique|"
                         r"semibold|demibold|light|rom(an)?|identityh)+$", re.IGNORECASE)


def font_key(value):
    value = re.sub(r"^[A-Z]{6}\+", "", value.lstrip("/"))
    key = re.sub(r"[\W_]", "", value.casefold())
    return FONT_STYLES.sub("", key) or key


def font_matches(expected, observed):
    expected = font_key(expected)
    observed = font_key(observed)
    return expected == observed or (len(expected) >= 5 and observed.startswith(expected)
                                    and observed[len(expected):] in {"sc", "tc", "jp", "kr", "cn", "hk"})


def installed_fonts():
    tool = executable("fc-list")
    if not tool:
        return None, None
    text = run_tool([tool, "-f", "%{family}\n%{postscriptname}\n"])
    return {name.strip() for line in text.splitlines() for name in line.split(",") if name.strip()}, "fc-list"


def embedded_fonts(pdf_path):
    tool = executable("pdffonts")
    if tool:
        try:
            value = run_tool([tool, str(pdf_path)])
            return sorted({line.split()[0] for line in value.splitlines()[2:] if line.strip()}), "pdffonts"
        except InputError:
            pass
    pdf = optional("pypdf")
    if not pdf:
        return None, None
    try:
        reader = pdf.PdfReader(pdf_path)
    except pdf.errors.PyPdfError as exc:
        raise InputError(f"could not inspect fonts in PDF: {exc}") from exc
    fonts, seen = set(), set()

    def scan(resources):
        if not resources:
            return
        resources = resources.get_object()
        if id(resources) in seen:
            return
        seen.add(id(resources))
        for item in resources.get("/Font", {}).get_object().values() if "/Font" in resources else []:
            font = item.get_object()
            if font.get("/BaseFont"):
                fonts.add(str(font["/BaseFont"]).lstrip("/"))
        for item in resources.get("/XObject", {}).get_object().values() if "/XObject" in resources else []:
            scan(item.get_object().get("/Resources"))

    for page in reader.pages:
        scan(page.get("/Resources"))
    return sorted(fonts), "pypdf"


def audit_fonts(audit, demanded, pdf):
    font_details = {"expected": [], "pdf_fonts": None}
    audit.details["fonts"] = font_details
    try:
        installed, font_bin = installed_fonts()
    except (OSError, ValueError) as exc:
        installed, font_bin = None, None
        audit.warn("font_discovery", str(exc))
    if installed is None:
        audit.warn("font_discovery", "fc-list unavailable; installed font families were not verified")
    try:
        exported, render_bin = embedded_fonts(pdf) if pdf else (None, None)
    except (OSError, ValueError) as exc:
        exported, render_bin = None, None
        audit.warn("pdf_font_probe", str(exc))
    if pdf and exported is None:
        audit.warn("pdf_font_probe", "neither pdffonts nor pypdf could list the PDF fonts")
    for script, family in sorted(demanded):
        present = None if installed is None else any(font_matches(family, name) for name in installed)
        rendered = None if exported is None else any(font_matches(family, name) for name in exported)
        font_details["expected"].append({"script": script, "family": family,
                                         "installed": present, "seen_in_pdf": rendered})
        if present is False:
            audit.warn("font_missing", f"{script} theme family {family!r} was not found by fc-list")
        if rendered is False:
            audit.warn("font_substitution", f"{script} theme family {family!r} was not observed in PDF font names")
    font_details.update(font_discovery=font_bin, pdf_fonts=exported, pdf_font_probe=render_bin)


def audit_previews(audit, report, output, deck, count):
    rendering = report.get("render", {})
    if rendering.get("status") != "rendered":
        audit.error("render_missing", "real PDF and per-slide PNG previews are required for a complete run")
        return None
    pdf = under(output, rendering["pdf"])
    deck_hash = file_hash(deck)
    if rendering.get("from_deck_sha256") != deck_hash:
        audit.error("preview_freshness", "render was recorded against a different editable deck")
    if file_hash(pdf) != rendering.get("pdf_sha256"):
        audit.error("preview_integrity", "PDF digest differs from render manifest")
    deck_time = deck.stat().st_mtime_ns
    if pdf.stat().st_mtime_ns < deck_time:
        audit.error("preview_freshness", "PDF predates the editable deck")
    pages, counter = pdf_pages(pdf)
    pngs = rendering.get("pngs", [])
    sequence = [entry.get("page") for entry in pngs]
    if (pages != count or sequence != list(range(1, count + 1)) or rendering.get("page_count") != count
            or len({entry.get("file") for entry in pngs}) != count):
        audit.error("page_parity", f"actual deck={count}, PDF={pages}, PNG entries={sequence}")
    audit.details["pages"] = {"pptx": count, "pdf": pages, "png": len(pngs), "pdf_counter": counter}
    pdf_time = pdf.stat().st_mtime_ns
    for entry in pngs:
        number = entry.get("page")
        try:
            png = under(output, entry["file"])
            if png.suffix.casefold() != ".png" or file_hash(png) != entry.get("sha256"):
                audit.error("preview_integrity", "PNG format or digest differs from render manifest", number)
            if png.stat().st_mtime_ns < max(pdf_time, deck_time):
                audit.error("preview_freshness", "PNG predates its PDF or editable deck", number)
            if not png_has_content(png):
                audit.error("blank_png", "preview contains no detectable visual variation", number)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            audit.error("png_unreadable", str(exc), number)
    if pdf.suffix.casefold() != ".pdf":
        audit.error("render_format", "preview must be a PDF")
    return pdf


def audit_rendered_content(audit, pdf, manifest):
    if not pdf:
        return
    try:
        pages, extractor = text_pages(pdf)
        audit.details["pdf_text_extractor"] = extractor
        for page, record in zip(pages, manifest):
            if normalized(record.get("title", "")) not in normalized(page):
                audit.warn("rendered_title", "title was not recovered from PDF page text; inspect preview", record["number"])
            footer = record.get("footers", {}).get("ftr", {}).get("text")
            if footer and normalized(footer) not in normalized(page):
                audit.warn("rendered_footer", "footer was not recovered from PDF page text; inspect preview", record["number"])
    except (OSError, ValueError) as exc:
        audit.warn("rendered_text", str(exc))
    pypdf = optional("pypdf")
    if pypdf:
        try:
            for page, record in zip(pypdf.PdfReader(pdf).pages, manifest):
                if record.get("figures") and not page.images:
                    audit.warn("rendered_figure", "no PDF image object found on a figure slide; inspect preview", record["number"])
        except (AttributeError, OSError, ValueError, pypdf.errors.PyPdfError) as exc:
            audit.warn("rendered_figure", f"could not inspect PDF image objects: {exc}")


def check_constraints(audit, case, report, manifest, actual_count):
    constraints = deck_constraints(case)
    for key, fails in (("exact_slides", lambda value: actual_count != value),
                       ("min_slides", lambda value: actual_count < value),
                       ("max_slides", lambda value: actual_count > value)):
        if key in constraints and fails(constraints[key]):
            audit.error("slide_count", f"{key}={constraints[key]}, actual={actual_count}")
    if constraints.get("audience") and normalized(report.get("audience") or "") != normalized(constraints["audience"]):
        audit.error("audience", "manifest does not identify the required audience")
    if "duration_min" in constraints:
        duration = [entry.get("duration_seconds") for entry in manifest if entry.get("role") != "backup"]
        if not duration or any(type(seconds) not in (int, float) or not 0 < seconds for seconds in duration):
            audit.error("duration", "each main slide needs a positive duration_seconds")
        elif sum(duration) > constraints["duration_min"] * 60:
            audit.error("duration", f"planned {sum(duration)}s exceeds {constraints['duration_min']} min")


def check_migration(audit, starting_path, report, manifest):
    if not starting_path:
        if any(record.get("source_slide") is not None for record in manifest):
            audit.error("starting_slide", "manifest claims migration without a starting deck")
        return
    if file_hash(starting_path) != report.get("starting_deck_sha256"):
        audit.error("starting_integrity", "starting deck digest differs from run manifest")
    with Package(starting_path) as original:
        old = template_inventory(original)["slides"]
        for record in manifest:
            origin = record.get("source_slide")
            if origin is None:
                continue
            if type(origin) is not int or not 1 <= origin <= len(old):
                audit.error("starting_slide", f"invalid source slide {origin!r}", record.get("number"))
                continue
            if not record.get("changes"):
                audit.error("migration_log", "migrated slide needs a change record", record["number"])
            original_slide = old[origin - 1]
            actual_shapes = {shape["id"] for shape in original_slide["elements"]}
            if not set(record.get("source_shape_ids", [])).issubset(actual_shapes):
                audit.error("starting_shape", "manifest includes a nonexistent starting shape", record["number"])
            for figure in record.get("figures", []):
                source_shape = figure.get("source_shape_id")
                if source_shape is None or figure.get("file"):
                    continue
                element = next((shape for shape in shapes(original.xml(original_slide["part"]))
                                if shape_id(shape) == source_shape), None)
                blip = xfind(element, "p:blipFill/a:blip")
                key = blip.get(REL_EMBED) if blip is not None else None
                relation = original.rels(original_slide["part"]).get(key)
                if (not relation or relation[0] != "image" or relation[2] != "Internal" or
                        sha(original.zip.read(relation[1])) != figure.get("image_sha256")):
                    audit.error("starting_figure", "image differs from its claimed starting-deck source shape",
                                record["number"])
    origins = {record.get("source_slide") for record in manifest}
    omissions = {item.get("source_slide") for item in report.get("starting_omissions", []) if item.get("reason")}
    if set(range(1, len(old) + 1)) - origins - omissions:
        audit.error("starting_coverage", "some starting slides have no destination or explained omission")


def audit_package(audit, case, result, args):
    report = result.get("adaptation")
    if not isinstance(report, dict) or not report.get("deck"):
        audit.error("editable_missing", "no editable deck is reported")
        return
    if report.get("generation_issues"):
        audit.error("generation_partial", "; ".join(report["generation_issues"]))
    root = args.input_root or args.case.parent
    output = args.result.resolve().parent
    manifest = report.get("slides", [])
    deck = under(output, report["deck"])
    target_path = under(root, args.template or report["target"])
    if file_hash(target_path) != report.get("target_sha256") or report.get("target") != (args.template or report["target"]):
        audit.error("target_integrity", "target template path or digest differs from run manifest")
    if deck.suffix.casefold() != ".pptx" or file_hash(deck) != report.get("deck_sha256"):
        audit.error("deck_integrity", "editable deck suffix or digest differs from run manifest")
    sources = Sources(root, report.get("sources", []), audit.error)
    starting_path = args.starting_deck or report.get("starting_deck")
    check_migration(audit, under(root, starting_path) if starting_path else None, report, manifest)
    if args.plan:
        intended = read_json(args.plan)
        if set(intended.get("sources", [])) != set(sources.inventory):
            audit.error("source_plan_mismatch", "declared sources differ from the adaptation plan")
    else:
        intended = None
    demanded = set()
    with Package(target_path) as target_package, Package(deck) as actual_package:
        target = template_inventory(target_package)
        seed_footers = seed_footer_values(target)
        actual = template_inventory(actual_package)
        if not target["masters"] or fingerprint_inventory(target) != fingerprint_inventory(actual):
            audit.error("master_inheritance", "deck master/layout/theme registry differs from target package")
        if actual["dimensions_emu"] != target["dimensions_emu"]:
            audit.error("deck_dimensions", "slide dimensions differ from target presentation")
        if actual["first_slide_number"] != target["first_slide_number"]:
            audit.error("footer_consistency", "presentation starting slide number changed")
        count = len(actual["slides"])
        check_constraints(audit, case, report, manifest, count)
        if not count or [slide.get("number") for slide in manifest] != list(range(1, count + 1)):
            audit.error("manifest_coverage", "slide manifest must cover every slide in order")
        if intended is not None and len(intended.get("slides", [])) != count:
            audit.error("plan_coverage", "slide count differs from the supplied adaptation plan")
        footer_values = {}
        for observed, record in zip(actual["slides"], manifest):
            number = observed["number"]
            def issue(code, text):
                audit.error(code, text, number)

            def warn(code, text):
                audit.warn(code, text, number)

            indexes = observed["layout"]
            actual_layout = layout_at(actual, indexes)
            expected_layout = layout_at(target, record["layout"])
            if indexes != record["layout"] or actual_layout["fingerprint"] != expected_layout["fingerprint"]:
                issue("layout_mismatch", f"slide references {indexes}, expected target layout {record['layout']}")
            actual_master = actual["masters"][indexes[0]]
            expected_master = target["masters"][record["layout"][0]]
            if (actual_master["fingerprint"] != expected_master["fingerprint"] or
                    record.get("master_fingerprint") != expected_master["fingerprint"]):
                issue("master_inheritance", "slide master does not match the planned target master")
            if record.get("layout_fingerprint") != expected_layout["fingerprint"]:
                issue("layout_mismatch", "recorded layout signature differs from target")
            if intended is not None and number <= len(intended["slides"]):
                planned = intended["slides"][number - 1]
                role = ROLE_ALIASES.get(planned.get("role"), planned.get("role"))
                selector = planned.get("layout", intended.get("role_layouts", {}).get(role))
                if record.get("role") != role or (selector is not None and selector not in
                                                   (indexes, actual_layout["name"])):
                    issue("layout_mismatch", "actual layout or role differs from the explicit plan")
                if planned.get("source_slide") != record.get("source_slide"):
                    issue("starting_slide", "actual migration source differs from the plan")
                if "title" in planned and record.get("title") != planned["title"]:
                    issue("title_mismatch", "recorded slide title differs from the plan")
            footer_policy = expected_layout["footer_policy"]
            for kind in footer_policy.keys() & {"ftr", "dt"}:
                footer = footer_policy[kind]["text"]
                footer = seed_footers.get(tuple(record["layout"]), {}).get(kind, footer)
                if kind == "ftr" and intended is not None and intended.get("footer") is not None:
                    footer = intended["footer"]
                if footer and footer.strip().casefold() not in FOOTER_PROMPTS:
                    actual_footer = record.get("footers", {}).get(kind, {}).get("text")
                    if actual_footer != footer:
                        issue("footer_consistency", f"{kind} does not match the target or requested footer")
            note = "\n".join(observed["notes"]).strip()
            if not note or note != record.get("notes", "").strip():
                issue("speaker_notes", "speaker notes are empty or differ from recorded notes")
            elif normalized(note) == normalized(record.get("title", "")):
                warn("speaker_notes", "notes repeat the title")
            if record.get("issues"):
                issue("slide_partial", "; ".join(record["issues"]))
            sources.check(record, issue)
            themes = actual_master["themes"] + actual_layout.get("theme_overrides", [])
            fonts = {}
            for theme in themes:
                fonts.update(theme["fonts"])
            checked = dict(record, display_number=target["first_slide_number"] + number - 1)
            check_slide(actual_package, observed["part"], actual_layout["part"], checked, expected_layout,
                        actual["dimensions_emu"], fonts, issue, warn, demanded)
            if footer := record.get("footers", {}).get("ftr"):
                key = tuple(indexes)
                if key in footer_values and footer_values[key] != footer["text"]:
                    issue("footer_consistency", "footer text changes between pages using the same layout")
                footer_values[key] = footer["text"]
    try:
        pdf = audit_previews(audit, report, output, deck, count)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        audit.error("render_unreadable", str(exc))
        pdf = None
    audit_fonts(audit, demanded, pdf)
    audit_rendered_content(audit, pdf, manifest)


def finalize(case, path, result, summary):
    report = result.get("adaptation")
    report = report if isinstance(report, dict) else {}
    base = report.get("input_uncertainties", []) + report.get("generation_issues", [])
    warnings = [finding["detail"] for finding in summary["findings"] if finding["level"] == "warning"]
    errors = [finding["detail"] for finding in summary["findings"] if finding["level"] == "error"]
    reasons = list(dict.fromkeys(base + errors + warnings))
    status = "success" if not errors else "partial" if report.get("deck") else "failed"
    result["adaptation"] = report | {"status": status, "uncertainties": reasons, "audit": summary}
    update_run_status(result, status, reasons)
    publish_result(case, path, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--input-root", type=Path)
    parser.add_argument("--target", "--template", dest="template")
    parser.add_argument("--starting-deck")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--contract-only", action="store_true")
    parser.add_argument("--finalize", action="store_true", help="write the independent verdict to result.json")
    parser.add_argument("--strict-fonts", action="store_true", help="fail on detected missing or substituted theme fonts")
    args = parser.parse_args()
    audit = Audit()
    result = case = None
    try:
        case, result = read_json(args.case), read_json(args.result)
        payload = result
        sidecar = args.result.with_name("adaptation_manifest.json")
        if not args.contract_only and isinstance(result, dict) and "adaptation" not in result and sidecar.is_file():
            metadata = read_json(sidecar)
            if metadata.get("case_id") != result.get("case_id"):
                audit.error("manifest_case_id", "adaptation manifest case_id differs from result")
            result = deepcopy(result)
            result["adaptation"] = metadata.get("adaptation")
        proposed = payload
        report = result.get("adaptation") if isinstance(result, dict) else None
        if args.finalize and isinstance(report, dict) and report.get("deck") and "run_status" in payload:
            proposed = deepcopy(payload)
            if isinstance(proposed["run_status"], dict):
                proposed["run_status"]["status"] = "success"
            else:
                proposed["run_status"] = "success"
        for violation in contract_errors(case, proposed, args.result.resolve().parent):
            audit.error("output_contract", violation)
        if not args.contract_only and isinstance(case, dict) and isinstance(result, dict):
            audit_package(audit, case, result, args)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, BadZipFile, ET.ParseError) as exc:
        audit.error("unreadable_input", str(exc))
    if args.strict_fonts:
        for finding in audit.findings:
            if finding["code"] in {"font_missing", "font_substitution"}:
                finding["level"] = "error"
    summary = audit.summary()
    if args.finalize and not args.contract_only and isinstance(case, dict) and isinstance(result, dict):
        finalize(case, args.result, result, summary)
    if args.report:
        write_json(args.report, summary)
    print(f"audit: {summary['status']} ({summary['errors']} errors, {summary['warnings']} warnings)")
    if summary["findings"]:
        counts = Counter(row["code"] for row in summary["findings"])
        print("  " + ", ".join(f"{code}={counts[code]}" for code in sorted(counts)))
    return int(summary["errors"] > 0)


if __name__ == "__main__":
    sys.exit(main())
