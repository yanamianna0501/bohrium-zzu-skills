#!/usr/bin/env python3
"""Run unit tests and available PDF backend integrations against synthetic inputs."""

from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import gettempdir
import unittest
from uuid import uuid4

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from make_fixture import blank_pdf, encrypted_pdf, synthetic_pdf
from pdf_layout_extract import finish_pages, reading_order, table_covers_line, text_issue
from pdf_tables import table_formats


HAVE_FITZ = bool(importlib.util.find_spec("pymupdf") or importlib.util.find_spec("fitz"))
HAVE_PLUMBER = bool(importlib.util.find_spec("pdfplumber"))
HAVE_PYPDF = bool(importlib.util.find_spec("pypdf"))


class FilesTest(unittest.TestCase):
    def setUp(self):
        temporary_parent = Path(gettempdir()).resolve()
        self.root = temporary_parent / f"lit-pdf-selftest-{uuid4().hex}"
        self.root.mkdir()
        if self.root.resolve().parent != temporary_parent:
            raise RuntimeError("test directory outside the temporary directory")
        self.addCleanup(shutil.rmtree, self.root)

    def write_json(self, name, obj):
        path = self.root / name
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return path

    def extract(self, data, backend="auto"):
        pdf = self.root / "synthetic.pdf"
        pdf.write_bytes(data)
        output = self.root / "layout.json"
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS / "pdf_layout_extract.py"), str(pdf), "--out",
             str(output), "--backend", backend], capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(output.read_text(encoding="utf-8"))


class LayoutTests(FilesTest):
    def assert_geometric_extraction(self, backend):
        result = self.extract(synthetic_pdf(), backend)
        self.assertEqual(result["page_count"], 3)
        self.assertEqual(result["status"], "partial")
        first, second, raster = result["pages"]
        self.assertEqual(first["column_count"], 2)
        order = [block["text"].split(":")[0] for block in first["blocks"] if "text" in block]
        self.assertEqual(order[2:11], [
            "Left one", "Left two", "Right one", "Right two", "Methods",
            "Left three", "Left four", "Right three", "Right four",
        ])
        self.assertEqual(first["blocks"][-3]["kind"], "caption")
        self.assertEqual((first["printed_page"], second["printed_page"]), ("41", "42"))
        self.assertTrue(first["printed_page_differs"])
        for page in (first, second):
            self.assertNotIn("Synthetic Layout Journal", [block.get("text") for block in page["blocks"]])
            self.assertIn("Synthetic Layout Journal", [block["text"] for block in page["removed_marginalia"]])
            ids = [block["block_id"] for block in page["blocks"] + page["removed_marginalia"]]
            self.assertEqual(len(ids), len(set(ids)))
        table, = [block["table"] for block in first["blocks"] if block["kind"] == "table"]
        self.assertEqual(table["rows"], [["Synthetic measurements", None], ["Group", "Value"], ["Alpha", "7"]])
        self.assertEqual(table["merged_cells"], [{"row": 0, "column": 0, "rowspan": 1, "colspan": 2}])
        self.assertEqual(table["uncertain_cells"], [])
        self.assertIn('colspan="2"', table["html"])
        self.assertIn("| Alpha | 7 |", table["markdown"])
        self.assertEqual(raster["status"], "unreadable")
        self.assertEqual(raster["reason"], "zero_text_layer_image_page")
        self.assertEqual(raster["blocks"], [])
        self.assertGreater(len(raster["unreadable_regions"]), 0)

    @unittest.skipUnless(HAVE_FITZ or HAVE_PLUMBER, "requires an optional geometric PDF backend")
    def test_auto_two_columns_margins_and_merged_table(self):
        self.assert_geometric_extraction("auto")

    @unittest.skipUnless(HAVE_FITZ, "the published example uses PyMuPDF anchors")
    def test_published_example_round_trips_against_fixture(self):
        self.extract(synthetic_pdf(), "fitz")
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS / "verify_parse_output.py"),
             "--case", str(EXAMPLES / "case.json"), "--result", str(EXAMPLES / "example_result.json"),
             "--manifest", str(self.root / "layout.json")],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    @unittest.skipUnless(HAVE_PLUMBER, "requires pdfplumber")
    def test_pdfplumber_two_columns_margins_and_merged_table(self):
        self.assert_geometric_extraction("pdfplumber")

    @unittest.skipUnless(HAVE_PYPDF, "requires pypdf")
    def test_pypdf_reports_missing_coordinates_and_scan_text(self):
        manifest = self.extract(synthetic_pdf(), "pypdf")
        self.assertEqual(manifest["status"], "partial")
        self.assertIn("coordinates_unavailable", manifest["pages"][0]["limits"])
        self.assertIsNone(manifest["pages"][0]["blocks"][0]["bbox"])
        self.assertEqual(manifest["pages"][2]["blocks"], [])

    def test_three_columns(self):
        blocks = [
            {"block_id": f"p1_b{index}", "kind": "text", "text": f"{x}:{y}", "bbox": [x, y, x + 145, y + 12]}
            for index, (x, y) in enumerate([(x, y) for y in (100, 120, 140) for x in (420, 30, 225)], 1)
        ]
        ordered, cuts = reading_order(blocks, 600)
        self.assertEqual(len(cuts), 2)
        self.assertEqual([block["column"] for block in ordered], [1] * 3 + [2] * 3 + [3] * 3)

    def test_blank_empty_damaged_and_encrypted(self):
        for data in (b"", b"corrupt PDF bytes", b"%PDF-1.4\ntruncated", blank_pdf(), encrypted_pdf()):
            for backend in ("auto", "stdlib"):
                with self.subTest(prefix=data[:20], backend=backend):
                    result = self.extract(data, backend)
                    self.assertIn(result["status"], {"partial", "indeterminate"})
                    self.assertFalse(any(page["blocks"] for page in result["pages"]))
                    if data == encrypted_pdf():
                        self.assertTrue(result["encrypted"])
                        self.assertEqual(result["reason"], "encrypted_pdf")

    def test_stdlib_uses_hints_without_asserting_page_count(self):
        manifest = self.extract(synthetic_pdf(), "stdlib")
        self.assertEqual(manifest["status"], "indeterminate")
        self.assertEqual(manifest["probe"]["page_count_hint"], 3)
        self.assertIsNone(manifest["page_count"])
        self.assertEqual(manifest["pages"], [])

    def test_table_rendering_escapes_text_and_marks_uncertainty(self):
        markdown, html = table_formats([["a|<b>", "x\ny", None]], [], [{"row": 0, "column": 2}])
        self.assertIn("a&#124;&lt;b&gt;", markdown)
        self.assertIn("x<br>y", markdown)
        self.assertIn("[unresolved]", markdown)
        self.assertIn('data-boundary="uncertain"', html)
        self.assertNotIn("<b>", html)

    def test_font_issue_preserves_normal_math(self):
        self.assertIsNone(text_issue("α₁ = β²"))
        self.assertEqual(text_issue("A\ufffd\ufffd\x00"), "suspect_font_encoding")
        self.assertEqual(text_issue("(cid:1)(cid:2)"), "suspect_font_encoding")

    def test_table_deduplication_requires_complete_text_lines(self):
        table = {"rows": [["Net loss\n(USD)", "7"]]}
        self.assertTrue(table_covers_line(table, "(USD)"))
        self.assertTrue(table_covers_line(table, "Net loss (USD) 7"))
        self.assertFalse(table_covers_line(table, "loss"))

    def test_degenerate_page_size_does_not_crash_marginalia_pass(self):
        page = {"page": 1, "width": 0, "height": 0, "printed_page": None, "pdf_page_label": None,
                "images": [], "limits": [], "blocks": [{"kind": "text", "text": "A", "bbox": [0, 0, 0, 0]}]}
        finish_pages([page])
        self.assertEqual(page["blocks"][0]["text"], "A")
        self.assertIsNone(page["printed_page_differs"])


class ValidatorTests(FilesTest):
    def setUp(self):
        super().setUp()
        self.case = self.write_json("case.json", {"case_id": "demo", "output_contract": [
            "sections", {"name": "tables", "type": "array"},
        ]})
        self.layout = self.write_json("layout.json", {
            "source_id": "synthetic.pdf", "page_count": 2, "status": "partial",
            "pages": [
                {"page": 1, "status": "readable", "printed_page": "11", "blocks": [{"block_id": "p1_b1"}],
                 "removed_marginalia": [
                     {"block_id": "p1_b2", "text": "Synthetic header", "marginalia_reason": "repeated_margin_text"},
                 ]},
                {"page": 2, "status": "unreadable", "printed_page": None, "blocks": [],
                 "unreadable_regions": [{"block_id": "p2_b1", "bbox": [0, 0, 40, 60]}]},
            ],
        })
        self.good = {
            "case_id": "demo",
            "sections": [{"page": 1, "block_id": "p1_b1", "text": "Synthetic body"}],
            "tables": [],
            "status": "partial",
            "status_reason": "Page 2 is an image.",
            "handoff": ["Read page 2 visually."],
            "parse_audit": {"pages": [
                {"source_id": "synthetic.pdf", "page": 1, "status": "readable", "printed_page": "11", "printed_page_differs": True,
                 "block_ids": ["p1_b1"]},
                {"source_id": "synthetic.pdf", "page": 2, "status": "unreadable", "reason": "Image page",
                 "printed_page": None, "printed_page_differs": None, "block_ids": ["p2_b1"],
                 "regions": [{"block_id": "p2_b1", "bbox": [0, 0, 40, 60]}]},
            ]},
        }

    def validate(self, payload, case=True, manifests=None):
        result = self.write_json("result.json", payload)
        command = [sys.executable, str(SCRIPTS / "verify_parse_output.py"),
                   "--result", str(result)]
        for manifest in manifests if manifests is not None else [self.layout]:
            command.extend(("--manifest", str(manifest)))
        if case:
            command.extend(("--case", str(self.case)))
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=False)
        return completed.returncode, json.loads(completed.stdout)

    def assert_rejected(self, result, expected, manifests=None):
        code, report = self.validate(result, manifests=manifests)
        self.assertNotEqual(code, 0, report)
        self.assertIn(expected, {item["code"] for item in report["errors"]})

    def test_valid_result_and_optional_case(self):
        for use_case in (True, False):
            code, report = self.validate(self.good, use_case)
            self.assertEqual(code, 0, report)
            self.assertTrue(report["ok"])
            self.assertEqual(report["metrics"]["contract_fields_present"], 2 if use_case else 0)

    def test_missing_case_id_or_contract_field(self):
        for key, expected in [("case_id", "missing_or_invalid_case_id"), ("tables", "missing_contract_field")]:
            with self.subTest(key=key):
                incomplete = deepcopy(self.good)
                del incomplete[key]
                code, report = self.validate(incomplete)
                self.assertNotEqual(code, 0, report)
                self.assertIn(expected, {item["code"] for item in report["errors"]})

    def test_blocks_unreadable_transcription_and_bad_anchor(self):
        result = deepcopy(self.good)
        result["sections"].extend([
            {"page": 2, "block_id": "p2_b1", "text": "fabricated text"},
            {"page": 1, "block_id": "P1-B4", "text": "bad anchor"},
            {"page": 1, "block_id": "p1_b2", "text": "Synthetic header"},
        ])
        code, report = self.validate(result)
        self.assertNotEqual(code, 0)
        self.assertTrue({"unsupported_content_on_unreadable_page", "invalid_block_anchor",
                         "unknown_or_removed_block_anchor"} <= {item["code"] for item in report["errors"]})
        self.assertEqual(report["warnings"][0]["code"], "possible_repeated_marginalia")

    def test_blocks_missing_page_and_false_success(self):
        result = deepcopy(self.good)
        result["parse_audit"]["pages"].pop()
        result["status"] = "success"
        code, report = self.validate(result)
        self.assertNotEqual(code, 0)
        self.assertTrue({"incomplete_page_coverage", "success_conflicts_with_extraction_limits"}
                        <= {item["code"] for item in report["errors"]})

    def test_checks_evidence_arrays_even_without_parent_page(self):
        result = deepcopy(self.good)
        result["sections"] = [{
            "text": "Supported by a readable block.",
            "evidence": [{"source_id": "synthetic.pdf", "page": 1, "block_ids": ["p1_b1"]}],
        }]
        code, report = self.validate(result)
        self.assertEqual(code, 0, report)
        result["sections"][0]["evidence"].append(
            {"source_id": "synthetic.pdf", "page": 2, "block_ids": ["p2_b1"]})
        code, report = self.validate(result)
        self.assertNotEqual(code, 0)
        self.assertIn("unsupported_content_on_unreadable_page", {item["code"] for item in report["errors"]})

    def test_rejects_sections_and_paragraphs_without_their_own_anchors(self):
        for sections in (
            [{"text": "Paragraph missing both page and block_id."}],
            [{"heading": "Unanchored section"}],
            ["Bare section"],
            [{"page": 1, "text": "Page but no block ID", "block_ids": []}],
            [{"page": 1, "block_id": "p1_b1", "paragraphs": [{"text": "Only inherited page."}]}],
            [{"page": 1, "block_id": "p1_b1", "paragraphs": ["Bare paragraph"]}],
        ):
            with self.subTest(sections=sections):
                result = deepcopy(self.good)
                result["sections"] = sections
                self.assert_rejected(result, "page_content_missing_block_anchor")
        result["sections"] = [{"block_id": "p1_b1", "text": "Block but no page"}]
        self.assert_rejected(result, "invalid_pdf_page")

    def test_evidence_requires_explicit_page_source_and_block(self):
        for missing, expected in [("page", "invalid_pdf_page"), ("source_id", "unknown_or_missing_source_id"),
                                  ("block_ids", "page_content_missing_block_anchor")]:
            with self.subTest(missing=missing):
                reference = {"source_id": "synthetic.pdf", "page": 1, "block_ids": ["p1_b1"]}
                del reference[missing]
                result = deepcopy(self.good)
                result["sections"] = [{"source_id": "synthetic.pdf", "page": 1, "text": "Text",
                                       "evidence": [reference]}]
                self.assert_rejected(result, expected)
        result["sections"][0]["evidence"] = [42, {"source_id": "synthetic.pdf", "page": 1, "block_id": "p1_b1"}]
        self.assert_rejected(result, "invalid_evidence")

    def test_unknown_page_count_requires_source_record_and_preserves_probe(self):
        probe = {"status": "header_found", "page_count_hint": 3, "encryption_hint": True}
        unknown_manifest = self.write_json("unknown_layout.json", {
            "source_id": "locked.pdf", "page_count": None, "status": "indeterminate",
            "reason": "encrypted_pdf", "pages": [], "probe": probe,
        })
        locked_result = {
            "case_id": "demo", "sections": [], "tables": [],
            "status": "indeterminate", "status_reason": "Encrypted PDF.",
            "handoff": ["Provide unlocked PDF."],
            "parse_audit": {"pages": []},
        }
        manifests = [unknown_manifest]
        self.assert_rejected(locked_result, "missing_unknown_page_count_source_record", manifests)
        entry = {"source_id": "locked.pdf", "page_count": None, "reason": "encrypted_pdf"}
        locked_result["parse_audit"]["sources"] = [entry]
        self.assert_rejected(locked_result, "source_probe_mismatch", manifests)
        entry["probe"] = probe
        code, report = self.validate(locked_result, manifests=manifests)
        self.assertEqual(code, 0, report)
        locked_result["parse_audit"]["sources"].append(entry)
        self.assert_rejected(locked_result, "invalid_or_duplicate_source_record", manifests)

    def test_unreadable_attachment_with_known_page_count_requires_source_record(self):
        scanned = self.write_json("scan.json", {
            "source_id": "scan.pdf", "status": "indeterminate", "page_count": 1,
            "pages": [{"page": 1, "status": "unreadable", "blocks": []}],
        })
        result = deepcopy(self.good)
        result["parse_audit"]["pages"].append({
            "source_id": "scan.pdf", "page": 1, "status": "unreadable", "reason": "Image only",
            "printed_page": None, "printed_page_differs": None, "block_ids": [], "page_range": [1, 1],
        })
        result["sections"][0]["source_id"] = "synthetic.pdf"
        manifests = [self.layout, scanned]
        self.assert_rejected(result, "missing_unreadable_source_record", manifests)
        entry = {"source_id": "scan.pdf", "page_count": 1, "reason": "No readable text on page 1."}
        result["parse_audit"]["sources"] = [entry]
        code, report = self.validate(result, manifests=manifests)
        self.assertEqual(code, 0, report)
        result["sections"][0]["source_id"] = "scan.pdf"
        self.assert_rejected(result, "unsupported_content_on_unreadable_page", manifests)
        entry["page_count"] = True
        self.assert_rejected(result, "invalid_source_record", manifests)

    def test_inventory_rejects_missing_source_and_invalid_region_extent(self):
        result = deepcopy(self.good)
        del result["parse_audit"]["pages"][0]["source_id"]
        result["parse_audit"]["pages"][1]["regions"][0]["bbox"] = [0, 0, 40, 59]
        self.assert_rejected(result, "unknown_or_missing_source_id")
        self.assert_rejected(result, "invalid_region_location")

    def test_missing_attachment_cannot_be_omitted_from_manifest_set(self):
        case = json.loads(self.case.read_text(encoding="utf-8"))
        case["attachments"] = ["synthetic.pdf", {"path": "subdir/synthetic.pdf"}]
        self.write_json("case.json", case)
        self.assert_rejected(self.good, "missing_attachment_manifest")

    def test_only_complete_manifests_can_support_success(self):
        manifest = json.loads(self.layout.read_text(encoding="utf-8"))
        manifest["status"] = "success"
        self.write_json("layout.json", manifest)
        result = deepcopy(self.good)
        result["status"] = "success"
        self.assert_rejected(result, "success_conflicts_with_extraction_limits")

    def test_requires_declared_companion_and_valid_table_structure(self):
        result = deepcopy(self.good)
        result["document_file"] = "document.md"
        self.assert_rejected(result, "missing_companion_listing")
        (self.root / "document.md").write_text("Page 1 [p1_b1]", encoding="utf-8")
        result["parse_audit"]["companions"] = ["document.md"]
        rows = [["Both", None], ["", "B"]]
        merges = [{"row": 0, "column": 0, "rowspan": 1, "colspan": 2}]
        markdown, html = table_formats(rows, merges, [])
        table = {"page": 1, "block_id": "p1_b1", "rows": rows, "merged_cells": merges,
                 "uncertain_cells": [], "markdown": markdown, "html": html}
        result["tables"] = [table]
        code, report = self.validate(result)
        self.assertEqual(code, 0, report)
        table["markdown"] = "A description in place of the table."
        self.assert_rejected(result, "invalid_markdown_table")
        table["markdown"] = markdown
        table["html"] = html.replace(' colspan="2"', "")
        self.assert_rejected(result, "invalid_html_table")
        table["rows"][0][1] = "Conflicting value"
        self.assert_rejected(result, "invalid_table_merge")

    def test_contract_checks_simple_type_in_field_mapping(self):
        self.write_json("case.json", {"case_id": "demo", "output_contract": {"tables": "array"}})
        result = deepcopy(self.good)
        result["tables"] = {}
        self.assert_rejected(result, "contract_type_mismatch")

    def test_partial_needs_delivered_content_and_companion_anchors_are_checked(self):
        result = deepcopy(self.good)
        result["sections"] = []
        self.assert_rejected(result, "status_without_delivered_content")
        result["parse_audit"]["companions"] = ["document.json"]
        self.write_json("document.json", {"sections": [{"text": "Unanchored companion content"}]})
        self.assert_rejected(result, "page_content_missing_block_anchor")
        self.write_json("document.json", {"sections": self.good["sections"]})
        code, report = self.validate(result)
        self.assertEqual(code, 0, report)
        result["status"] = "indeterminate"
        self.assert_rejected(result, "indeterminate_with_readable_content")

    def test_switching_sources_cannot_inherit_another_pdf_page(self):
        second = self.write_json("second.json", {
            "source_id": "other.pdf", "status": "success", "page_count": 1,
            "pages": [{"page": 1, "status": "readable", "blocks": [{"block_id": "p1_b1"}]}],
        })
        result = deepcopy(self.good)
        section = result["sections"][0]
        section["source_id"] = "synthetic.pdf"
        paragraph = {"source_id": "other.pdf", "block_id": "p1_b1", "text": "Other document."}
        section["paragraphs"] = [paragraph]
        result["parse_audit"]["pages"].append({
            "source_id": "other.pdf", "page": 1, "status": "readable",
            "printed_page": None, "printed_page_differs": None, "block_ids": ["p1_b1"],
        })
        manifests = [self.layout, second]
        self.assert_rejected(result, "invalid_pdf_page", manifests)
        paragraph["page"] = 1
        code, report = self.validate(result, manifests=manifests)
        self.assertEqual(code, 0, report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
