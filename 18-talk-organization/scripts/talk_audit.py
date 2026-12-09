#!/usr/bin/env python3
"""Independently audit the frozen case, physical PPTX, evidence, and rendered previews."""

from __future__ import annotations

import argparse
from decimal import Decimal
import json
from pathlib import Path
import re
import sys
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

sys.dont_write_bytecode = True

from talk_common import (
    DIVIDER_TITLE, OVERCLAIM, as_minutes, case_asset, frozen_constraints, norm_space, read_json,
    read_source, scoped_path, write_json, validate_output_contract,
)
from talk_physical import inspect_geometry, inspect_pptx_slides, master_signatures
from talk_render import audit_previews

MAIN_ROLES = {"cover", "main"}
CONTENT_ROLES = MAIN_ROLES | {"backup"}
WEAK_EVIDENCE = {"moderate_conditional", "preliminary", "unverified"}
QUALIFIERS = re.compile(r"\b(?:preliminary|untested|unverified|pilot|conditional|limited|may)\b|初步|尚未|局限", re.I)
NUMERIC = re.compile(r"(?<![\w.])[-−+]?\d+(?:,\d{3})*(?:\.\d+)?(?:\s*%)?(?!\d|\.\d)")
DASHES = str.maketrans("−–—", "---")


def evidence_text(text: str) -> str:
    text = re.sub(r"(?<=\w)-[ \t]*\n[ \t]*(?=[a-z])", "", text)
    return norm_space(text).translate(DASHES)


def numeric_facts(text: str) -> set:
    facts = set()
    for match in NUMERIC.finditer(text):
        token = match.group().replace(",", "").replace(" ", "")
        facts.add((Decimal(token.rstrip("%")), token.endswith("%")))
    return facts


def audit_evidence(input_dir: Path, slides: list, qa: list, excluded: set[Path]) -> list[dict]:
    issues = []
    sources = {}

    def verify(anchors, context):
        excerpts = []
        if not isinstance(anchors, list) or not anchors:
            issues.append({"code": "unanchored_slide", **context})
            return excerpts
        for anchor in anchors:
            if not isinstance(anchor, dict):
                issues.append({"code": "incomplete_anchor", **context})
                continue
            name = anchor.get("source_file") or anchor.get("source_ref")
            quote = anchor.get("quote")
            locator, page = anchor.get("locator"), anchor.get("page")
            if not isinstance(name, str) or not isinstance(quote, str) or not evidence_text(quote):
                issues.append({"code": "incomplete_anchor", **context})
                continue
            if anchor.get("source_ref") not in (None, name) or anchor.get("source_file") not in (None, name):
                issues.append({"code": "anchor_source_conflict", **context})
                continue
            try:
                path = scoped_path(input_dir, name)
                if path in excluded:
                    raise ValueError("The supplied plan is not research material")
                if path not in sources:
                    sources[path] = read_source(input_dir, name)[0]
                pages = sources[path]
            except (OSError, ValueError) as exc:
                issues.append({"code": "source_file_unavailable", "source_file": name,
                               "message": str(exc), **context})
                continue
            if path.suffix.lower() == ".pdf":
                if type(page) is not int or not 1 <= page <= len(pages):
                    issues.append({"code": "invalid_pdf_anchor_page", "source_file": name, **context})
                    continue
                page_text = pages[page - 1]
                if not page_text.strip():
                    issues.append({"code": "source_page_text_unavailable", "source_file": name,
                                   "page": page, **context})
                    continue
            else:
                page_text = pages[0]
                if not isinstance(locator, str) or not locator.strip():
                    issues.append({"code": "anchor_locator_missing", "source_file": name, **context})
            cleaned = evidence_text(quote)
            if cleaned not in evidence_text(page_text):
                issues.append({"code": "quote_not_in_source", "source_file": name, "quote": quote, **context})
            else:
                excerpts.append(cleaned)
        return excerpts

    def calibrate(texts, strength, excerpts, context):
        scrubbed = [evidence_text(text) for text in texts if isinstance(text, str)]
        support = "\n".join(excerpts)
        supported = numeric_facts(support)
        for text in scrubbed:
            overclaim = OVERCLAIM.search(text)
            if overclaim and (strength != "strong_empirical" or QUALIFIERS.search(support)
                              or overclaim.group().casefold() not in support.casefold()):
                issue = {"code": "overclaim_detected", "strength": strength, "token": overclaim.group(), **context}
                if issue not in issues:
                    issues.append(issue)
            if excerpts:
                missing = numeric_facts(text) - supported
                if missing:
                    facts = [f"{amount}{'%' if pct else ''}" for amount, pct in sorted(missing)]
                    issue = {"code": "claim_number_not_in_anchors", "numbers": facts, **context}
                    if issue not in issues:
                        issues.append(issue)

    for row in slides:
        role = row.get("role")
        if role not in CONTENT_ROLES:
            continue
        context = {"slide_index": row.get("slide_index")}
        anchors = row.get("source_anchors")
        claim = row.get("claim")
        strength = row.get("evidence_strength")
        if not isinstance(strength, str) or strength not in {"strong_empirical", *WEAK_EVIDENCE}:
            issues.append({"code": "evidence_strength_invalid", **context})
        texts = [claim, row.get("conditions")]
        for field in ("bullets", "physical_texts"):
            if isinstance(row.get(field), list):
                texts.extend(row[field])
        for field in ("figures", "tables"):
            visuals = row.get(field)
            if isinstance(visuals, list):
                for visual in visuals:
                    if isinstance(visual, dict):
                        texts.append(visual.get("caption"))
        # A non-assertive cover may simply identify the talk.
        descriptive_cover = role == "cover" and strength == "unverified"
        excerpts = verify(anchors, context) if anchors or not descriptive_cover else []
        if descriptive_cover and not excerpts and any(
            numeric_facts(evidence_text(text)) or OVERCLAIM.search(text) for text in texts if isinstance(text, str)
        ):
            issues.append({"code": "unanchored_cover_claim", **context})
        calibrate(texts, strength, excerpts, context)

    for i, item in enumerate(qa, 1):
        context = {"qa_index": i, "slide_index": item.get("qa_slide")}
        excerpts = verify(item.get("source_anchors"), context)
        answers = item.get("answer_points")
        if isinstance(answers, list):
            calibrate(answers, item.get("evidence_strength", "moderate_conditional"), excerpts, context)
    return issues


def reconcile(physical: list, result: dict, frozen: dict) -> tuple[list, list, dict]:
    issues = []
    manifest = result.get("slides_manifest")
    if not isinstance(manifest, list) or any(not isinstance(row, dict) for row in manifest):
        issues.append({"code": "invalid_slides_manifest"})
        manifest = []
    if len(manifest) != len(physical):
        issues.append({"code": "physical_slide_count_mismatch", "physical": len(physical), "manifest": len(manifest)})

    main = 0
    backup = 0
    divider_count = 0
    qa_section_started = False
    notes_seen = set()
    total = Decimal(0)
    rows = []
    for actual in physical:
        i, role, time = actual["slide_index"], actual["role"], actual["time"]
        context = {"slide_index": i}
        if actual["hidden"]:
            issues.append({"code": "hidden_slide", **context})
        if role in MAIN_ROLES:
            tier = "main"
            main += 1
            if divider_count or (role == "cover") != (i == 1):
                issues.append({"code": "physical_slide_order_invalid", **context})
            if time is None or time <= 0:
                issues.append({"code": "invalid_main_duration", **context})
            else:
                total += time
            notes = norm_space(actual["notes"]).casefold()
            visible = [norm_space(line).casefold() for text in actual["texts"] for line in text.splitlines() if line.strip()]
            if not notes:
                issues.append({"code": "speaker_notes_missing", **context})
            elif notes in notes_seen:
                issues.append({"code": "speaker_notes_reused", **context})
            elif notes in visible or notes == " ".join(visible):
                issues.append({"code": "notes_verbatim_duplicate", **context})
            notes_seen.add(notes)
        elif role in {"divider", "backup", "qa"}:
            tier = "backup"
            backup += 1
            if time != 0:
                issues.append({"code": "invalid_backup_duration", **context})
            if role == "divider":
                divider_count += 1
                if not main or divider_count != 1 or DIVIDER_TITLE not in actual["titles"]:
                    issues.append({"code": "invalid_backup_divider", **context})
            elif not divider_count or (role == "backup" and qa_section_started):
                issues.append({"code": "physical_slide_order_invalid", **context})
            qa_section_started |= role == "qa"
        else:
            tier = None
            issues.append({"code": "physical_slide_role_missing", **context})
        if not (actual["texts"] or actual["pictures"] or actual["graphics"]):
            issues.append({"code": "blank_slide", **context})
        if i > len(manifest):
            continue
        row = manifest[i - 1]
        if (type(row.get("slide_index")) is not int or row["slide_index"] != i
                or row.get("slide_id") != actual["slide_id"]):
            issues.append({"code": "physical_slide_identity_mismatch", **context})
        if row.get("deck_tier") != tier or row.get("role") != role:
            issues.append({"code": "physical_slide_tier_mismatch", **context})
        if row.get("layout") != actual["layout"]:
            issues.append({"code": "physical_slide_layout_mismatch", **context})
        try:
            matches_time = as_minutes(row.get("time_min")) == time
        except ValueError:
            matches_time = False
        if not matches_time:
            issues.append({"code": "physical_slide_time_mismatch", **context})
        claim = row.get("claim")
        if not isinstance(claim, str) or norm_space(claim) not in map(norm_space, actual["titles"]):
            issues.append({"code": "physical_slide_claim_mismatch", **context})
        if role in MAIN_ROLES:
            reported_notes = row.get("speaker_notes")
            if not isinstance(reported_notes, str) or norm_space(reported_notes) != norm_space(actual["notes"]):
                issues.append({"code": "speaker_notes_manifest_mismatch", **context})
        for key, actual_key in (("figures", "pictures"), ("tables", "tables")):
            items = row.get(key, [])
            if not isinstance(items, list) or (row.get("source_slide") is None and len(items) != actual[actual_key]):
                issues.append({"code": "physical_visual_count_mismatch", "kind": key, **context})
        if row.get("source_slide") is None:
            expected_bullets = row.get("bullets", [])
            actual_lines = {norm_space(line) for text in actual["texts"] for line in text.splitlines()}
            if not isinstance(expected_bullets, list) or any(norm_space(str(line)) not in actual_lines
                                                              for line in expected_bullets):
                issues.append({"code": "physical_slide_content_mismatch", **context})
        rows.append({**row, "role": role, "slide_index": i,
                     "physical_texts": [*actual["texts"], *actual.get("table_texts", [])]})

    if divider_count != 1:
        issues.append({"code": "backup_divider_count_mismatch", "actual": divider_count})
    if not main:
        issues.append({"code": "main_deck_empty"})
    if "max_slides" in frozen and main > frozen["max_slides"]:
        issues.append({"code": "slide_budget_exceeded", "main_slides": main, "max_slides": frozen["max_slides"]})
    if "duration_min" in frozen and total > as_minutes(frozen["duration_min"]):
        issues.append({"code": "duration_budget_exceeded", "allocated_min": float(total),
                       "duration_min": frozen["duration_min"]})
    metrics = {"physical_slides": len(physical), "main_slides": main, "backup_slides": backup,
               "total_allocated_min": float(total)}
    reported = result.get("talk_constraints")
    if not isinstance(reported, dict):
        reported = {}
    for key, actual in (("main_slide_count", main), ("backup_slide_count", backup),
                        ("total_allocated_min", float(total))):
        if type(reported.get(key)) not in (int, float) or reported[key] != actual:
            issues.append({"code": "physical_slide_summary_mismatch", "field": key, "actual": actual})
    return issues, rows, metrics


def check_qa(items, physical, rows) -> tuple[list, list]:
    issues = []
    if not isinstance(items, list) or not items or any(not isinstance(q, dict) for q in items):
        return [{"code": "qa_preparation_invalid"}], []
    content_pages = {slide["slide_index"] for slide in physical if slide["role"] in CONTENT_ROLES}
    qa_pages = {slide["slide_index"]: slide for slide in physical if slide["role"] == "qa"}
    seen = set()
    for i, item in enumerate(items, 1):
        link, page = item.get("supporting_slide"), item.get("qa_slide")
        if type(link) is not int or link not in content_pages:
            issues.append({"code": "qa_invalid_slide_ref", "qa_index": i, "supporting_slide": link})
        if type(page) is not int or page not in qa_pages or page in seen:
            issues.append({"code": "physical_qa_slide_mismatch", "qa_index": i})
            continue
        seen.add(page)
        actual = qa_pages[page]
        q, answers = item.get("question"), item.get("answer_points")
        row = next((row for row in rows if row["slide_index"] == page), {})
        visible = {norm_space(line) for text in actual["texts"] for line in text.splitlines()}
        if (not isinstance(q, str) or norm_space(q) not in map(norm_space, actual["titles"])
                or not isinstance(answers, list) or not answers or any(
                    not isinstance(answer, str) or not answer.strip() or norm_space(answer) not in visible
                    for answer in answers
                ) or f"Supporting slide {link}" not in visible or link not in actual["internal_links"]
                or row.get("qa_index") != i
                or row.get("source_anchors") != item.get("source_anchors", [])):
            issues.append({"code": "physical_qa_content_mismatch", "qa_index": i})
    if seen != set(qa_pages):
        issues.append({"code": "physical_qa_count_mismatch", "actual": len(qa_pages)})
    return issues, items


def check_assets(input_dir, deck, case, record, rows) -> list:
    issues = []
    record = record if isinstance(record, dict) else {}
    actual_masters = master_signatures(deck)
    if len(actual_masters) != record.get("master_count") or not actual_masters:
        issues.append({"code": "physical_master_count_mismatch", "actual": len(actual_masters)})
    for names in (("template_file", "template", "template_path"),
                  ("starting_deck", "starting_deck_file", "starting_pptx")):
        frozen = case_asset(case, *names)
        reported = record.get(names[0])
        if frozen and not reported:
            issues.append({"code": "frozen_asset_mismatch", "field": names[0]})
        if not (frozen or reported):
            continue
        try:
            source = scoped_path(input_dir, frozen or reported)
            if frozen and reported and source != scoped_path(input_dir, reported):
                issues.append({"code": "frozen_asset_mismatch", "field": names[0]})
            if not all(signature in actual_masters for signature in master_signatures(source)):
                issues.append({"code": "source_master_missing", "field": names[0]})
            if names[0] == "starting_deck":
                seed_slides = inspect_pptx_slides(source)
                seen = set()
                for row in rows:
                    index = row.get("source_slide")
                    if index is not None and (type(index) is not int or not 1 <= index <= len(seed_slides)
                                              or index in seen or seed_slides[index - 1]["slide_id"]
                                              != row.get("slide_id")):
                        issues.append({"code": "starting_slide_identity_mismatch",
                                       "slide_index": row["slide_index"]})
                    if type(index) is int:
                        seen.add(index)
        except (OSError, ValueError, KeyError, BadZipFile, ParseError) as exc:
            issues.append({"code": "asset_check_failed", "field": names[0], "message": str(exc)})
    return issues


def audit_talk(input_dir: Path, pptx_path: Path, result_path: Path,
               *, excluded_sources: set[Path] | None = None) -> dict:
    issues, warnings, unavailable = [], [], []
    metrics = {"physical_slides": 0, "main_slides": 0, "backup_slides": 0, "total_allocated_min": 0}
    try:
        case = read_json(input_dir / "case.json")
    except (OSError, ValueError) as exc:
        case = {}
        issues.append({"code": "case_invalid", "message": str(exc)})
    try:
        result = read_json(result_path)
    except (OSError, ValueError) as exc:
        result = {}
        issues.append({"code": "result_invalid", "message": str(exc)})
    try:
        issues.extend(validate_output_contract(result, case, result_path.parent))
    except (TypeError, ValueError, AttributeError) as exc:
        issues.append({"code": "case_contract_invalid", "message": str(exc)})
    frozen, errors = frozen_constraints(case)
    issues.extend(errors)
    reported = result.get("talk_constraints")
    reported = reported if isinstance(reported, dict) else {}
    for key, expected in frozen.items():
        if (reported.get(key) != expected or type(reported.get(key)) is bool
                or (key == "max_slides" and type(reported.get(key)) is not int)):
            issues.append({"code": "frozen_constraint_mismatch", "field": key, "expected": expected})
    if "goal" in reported and "report_goal" in frozen and reported["goal"] != frozen["report_goal"]:
        issues.append({"code": "frozen_constraint_mismatch", "field": "goal", "expected": frozen["report_goal"]})

    rows = []
    try:
        physical = inspect_pptx_slides(pptx_path)
    except (OSError, ValueError, KeyError, ParseError, BadZipFile) as exc:
        physical = []
        issues.append({"code": "missing_pptx" if not pptx_path.is_file() else "invalid_pptx", "message": str(exc)})
        manifest = result.get("slides_manifest")
        if isinstance(manifest, list):
            rows = [row for row in manifest if isinstance(row, dict)]
    else:
        errors, rows, metrics = reconcile(physical, result, frozen)
        issues.extend(errors)
        try:
            issues.extend(check_assets(input_dir, pptx_path, case, result.get("template_record"), rows))
            geometry_errors, geometry_notes = inspect_geometry(pptx_path)
            issues.extend(geometry_errors)
            for item in geometry_notes:
                (unavailable if item["code"] == "geometry_unavailable" else warnings).append(item)
        except Exception as exc:
            issues.append({"code": "geometry_check_failed", "message": str(exc)})
        exports = result.get("exports")
        errors, limits = audit_previews(pptx_path, result_path.parent,
                                        exports if isinstance(exports, dict) else {}, len(physical))
        issues.extend(errors)
        unavailable.extend(limits)

    qa_errors, qa = check_qa(result.get("qa_preparation"), physical, rows)
    issues.extend(qa_errors)
    issues.extend(audit_evidence(input_dir, rows, qa, excluded_sources or set()))
    return {"status": "failed" if issues else "partial" if unavailable else "passed",
            "case_id": case.get("case_id"), **metrics, "qa_items": len(qa),
            "issues": issues, "warnings": warnings, "unavailable": unavailable}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--pptx", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = audit_talk(args.input_dir, args.pptx, args.result)
    if args.report:
        write_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return {"passed": 0, "failed": 1, "partial": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
