"""Run offline regression tests for the translation skill."""

from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import segment_and_glossary as segment
from verify_translation import audit, load_object, restore_draft


@contextmanager
def scratch_directory():
    folder = EXAMPLES / f".translation-selftest-{uuid4().hex}"
    folder.mkdir()
    try:
        yield folder
    finally:
        for file in folder.iterdir():
            file.unlink()
        folder.rmdir()


class TranslationSelfTest(unittest.TestCase):
    def setUp(self):
        self.case = load_object(EXAMPLES / "case.json")
        self.result = load_object(EXAMPLES / "example_result.json")
        self.manifest = segment.build_manifest(EXAMPLES / "source.md")

    def paragraph(self, pid):
        return next(row for row in self.result["paragraphs"] if row["sec_p_idx"] == pid)

    def report(self):
        return audit(self.case, self.manifest, self.result)

    def assert_rejected(self, code, pid=None):
        report = self.report()
        self.assertFalse(report["passed"])
        self.assertTrue(any(
            error["code"] == code and (pid is None or error.get("sec_p_idx") == pid)
            for error in report["errors"]
        ), report)

    def test_aligned_example_and_glossary(self):
        self.assertEqual(self.manifest["status"], "ready")
        self.assertEqual(self.manifest["counts"], {
            "heading": 3, "paragraph": 2, "caption": 1, "formula": 1, "reference": 1,
        })
        self.assertEqual(self.manifest["glossary_candidates"], [{
            "source": "Low-Pass Filter", "acronym": "LPF", "first_id": "S1_P02", "definition_count": 1,
        }])
        body = self.manifest["paragraphs"][1]
        self.assertEqual([(item["kind"], item["text"]) for item in body["protected_spans"]], [
            ("quantity", "12 mg/kg"), ("citation", "[1-3]"), ("formula", "$x_t$"),
            ("quantity", "p < 0.05"),
        ])
        self.assertIn("⟦LTS1_P02_04⟧", body["protected_source"])
        report = self.report()
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["coverage"], {"source_paragraphs": 8, "translated_paragraphs": 8})
        self.assertEqual(report["warnings"], [])

    def test_missing_paragraph(self):
        del self.result["paragraphs"][1]
        self.assert_rejected("missing_paragraph_id", "S1_P02")

    def test_extra_duplicate_order_and_source_anchor(self):
        rows = self.result["paragraphs"]
        rows[0], rows[1] = rows[1], rows[0]
        rows.append(deepcopy(rows[0]))
        rows.append({**rows[0], "sec_p_idx": "S9_P09"})
        rows[0]["source"] = rows[1]["source"]
        rows[0]["locator"]["line_start"] = 999
        for code in ("extra_paragraph_id", "duplicate_paragraph_id", "paragraph_order_mismatch",
                     "source_text_mismatch", "source_locator_mismatch"):
            with self.subTest(code=code):
                self.assert_rejected(code)

    def test_changed_quantities(self):
        for old, new in (("12 mg/kg", "13 mg/kg"), ("12 mg/kg", "12 g/kg"),
                         ("p < 0.05", "p > 0.05"), ("p < 0.05", "p < 0.5")):
            row = self.paragraph("S1_P02")
            original = row["translation"]
            with self.subTest(old=old, new=new):
                row["translation"] = original.replace(old, new)
                self.assert_rejected("quantity_mismatch", "S1_P02")
            row["translation"] = original
        row = self.paragraph("S2_P02")
        row["translation"] = row["translation"].replace("5%", "5")
        self.assert_rejected("quantity_mismatch", "S2_P02")

    def test_scientific_notation_as_single_quantity(self):
        values = ["1.2e-3", "2.0 × 10⁻³", "3.0 × 10^-3", "5.0 × 10^3", "3 μg m⁻²"]
        value = "；".join(values)
        self.assertEqual([item["text"] for item in segment.protected_spans(value)], values)
        self.assertEqual(segment.normalized_quantity(values[1]), "2.0×10^-3")
        paragraphs = segment.segment_pages(["The noise was 1.2e-3."], "source.md", False)
        original = paragraphs[0]
        self.manifest["paragraphs"] = paragraphs
        self.result["paragraphs"] = [{
            **original, "translation": "噪声为 1.2e-2。", "notes": "保留量值。",
        }]
        self.assert_rejected("quantity_mismatch", original["sec_p_idx"])

    def test_product_unit_does_not_collapse_into_prefixed_unit(self):
        rows = segment.segment_pages(["The product is 10 m s."], "source.md", False)
        self.manifest["paragraphs"] = rows
        self.result["paragraphs"] = [{**rows[0], "translation": "乘积为 10 ms。", "notes": "量值。"}]
        self.assert_rejected("quantity_mismatch", rows[0]["sec_p_idx"])
        self.assertEqual(segment.normalized_quantity("10 m s"), segment.normalized_quantity("10 m·s"))
        self.assertEqual(segment.normalized_quantity("12 mg / kg"), segment.normalized_quantity("12mg/kg"))
        self.assertEqual([s["text"] for s in segment.protected_spans("p != 0.05 and 10 kDa")],
                         ["p != 0.05", "10 kDa"])

    def test_glossary_drift_and_conflicting_locks(self):
        row = self.paragraph("S2_P02")
        row["translation"] = row["translation"].replace("低通滤波器", "低频过滤设备")
        self.assert_rejected("term_drift", "S2_P02")
        self.result["glossary"].append({"source": "low-pass filter", "target": "低频过滤设备"})
        self.assert_rejected("conflicting_glossary_term")

    def test_citation_loss_number_change_and_formula_change(self):
        row = self.paragraph("S1_P02")
        original = row["translation"]
        for old, new, code in (("[1-3]", "", "citation_mismatch"),
                               ("[1-3]", "[1-4]", "citation_mismatch"),
                               ("$x_t$", "$z_t$", "formula_mismatch")):
            with self.subTest(code=code, new=new):
                row["translation"] = original.replace(old, new)
                self.assert_rejected(code, "S1_P02")
        row = self.paragraph("S2_P02")
        row["translation"] = row["translation"].replace("(Sample, 2020)", "")
        self.assert_rejected("citation_mismatch", "S2_P02")

    def test_relation_warnings_are_reviewable(self):
        row = self.paragraph("S2_P02")
        row["translation"] = "低通滤波器一定使噪声降低 5%，因此我们观察到基线变化 (Sample, 2020)。"
        report = self.report()
        self.assertTrue(report["passed"], report)
        warnings = report["warnings"]
        self.assertIn("potential_overstatement", {warning["code"] for warning in warnings})
        self.assertIn("added_causal_cue", {warning["code"] for warning in warnings})
        self.assertEqual({warning["cue"] for warning in warnings if warning["code"] == "relation_cue_missing"},
                         {"negation", "hedge", "contrast"})

    def test_contract_and_metadata(self):
        self.result["case_id"] = "different"
        self.result["output_contract"]["required"].remove("glossary")
        del self.paragraph("S1_P01")["notes"]
        for code in ("case_id_mismatch", "output_contract_mismatch", "contract_field_missing"):
            with self.subTest(code=code):
                self.assert_rejected(code)
        self.case.pop("case_id")
        self.case.pop("output_contract")
        self.result.update(case_id=None, output_contract=None)
        self.assert_rejected("case_id_unavailable")
        self.assert_rejected("output_contract_unavailable")

    def test_distinct_working_and_official_contract_fields(self):
        self.case["output_contract"] = {"required": ["alignments"], "fields": {"alignments": "array"}}
        official = {"case_id": self.case["case_id"], "output_contract": self.case["output_contract"],
                    "alignments": deepcopy(self.result["paragraphs"])}
        mapping = {"paragraphs": "alignments"}
        report = audit(self.case, self.manifest, self.result, official, field_map=mapping)
        self.assertTrue(report["passed"], report)
        official["alignments"][0]["translation"] = "错误的译文"
        report = audit(self.case, self.manifest, self.result, official, field_map=mapping)
        self.assertIn({"code": "official_content_mismatch", "field": "paragraphs", "path": "$.alignments"},
                      report["errors"])
        report = audit(self.case, self.manifest, self.result, official)
        self.assertIn({"code": "official_field_missing", "field": "paragraphs", "path": "$.paragraphs"},
                      report["errors"])
        official["alignments"] = "incorrect format"
        report = audit(self.case, self.manifest, self.result, official, field_map=mapping)
        self.assertIn({"code": "contract_field_type", "path": "$.alignments", "expected": ["array"]},
                      report["errors"])

    def test_shorthand_array_items_and_invalid_metadata(self):
        self.case["output_contract"]["properties"]["numbers"] = {"type": "array", "items": "integer"}
        self.result["output_contract"] = deepcopy(self.case["output_contract"])
        self.result["numbers"] = [True]
        self.assertIn({"code": "contract_field_type", "path": "$.numbers[0]", "expected": ["integer"]},
                      self.report()["errors"])
        self.case["output_contract"] = self.result["output_contract"] = "unknown contract"
        self.assert_rejected("invalid_output_contract")

    def test_baseline_source_isolation_and_tampering(self):
        self.case["source_file"] = "different/input.md"
        self.assert_rejected("case_source_mismatch")
        self.case["source_file"] = "attachments/source.md"
        self.assertTrue(self.report()["passed"])
        row = self.manifest["paragraphs"][1]
        row["protected_spans"].clear()
        self.paragraph("S1_P02")["translation"] = "遗漏了公式和数字。"
        self.assert_rejected("invalid_manifest_protection", "S1_P02")
        row["locator"]["source"] = "unrelated.md"
        self.paragraph("S1_P02")["locator"] = deepcopy(row["locator"])
        self.assert_rejected("invalid_manifest_locator", "S1_P02")
        row["locator"]["source"] = "source.md"
        row["locator"]["line_start"] = 0
        self.assert_rejected("invalid_manifest_locator", "S1_P02")
        self.manifest["paragraphs"].append(deepcopy(row))
        self.assert_rejected("invalid_manifest_paragraph")

    def test_heading_and_reference_structure(self):
        self.paragraph("S1_P01")["translation"] = "## 方法"
        self.assert_rejected("heading_level_mismatch", "S1_P01")
        reference = self.paragraph("S3_P02")
        reference["translation"] = reference["translation"].replace("Sample, A.", "Other, B.")
        self.assert_rejected("reference_text_mismatch", "S3_P02")

    def test_invalid_acronym_cannot_disable_check(self):
        self.result["glossary"][0]["target_acronym"] = None
        self.assert_rejected("invalid_glossary_acronym")
        self.result["glossary"][0]["first_id"] = "S9_P01"
        self.assert_rejected("invalid_glossary_anchor")

    def test_partial_status_requires_honest_gap_details(self):
        self.paragraph("S1_P02")["translation"] = "   "
        self.assert_rejected("invalid_translation", "S1_P02")
        self.assert_rejected("status_overclaims_completion")
        self.paragraph("S1_P02")["translation"] = None
        self.result["status"] = {"state": "partial", "reason": "缺段"}
        self.assert_rejected("missing_handoff")
        self.manifest["status"] = "partial"
        self.manifest["issues"].append({"code": "page_without_readable_text", "page": 1})
        self.result["limitations"].append({"code": "page_without_readable_text", "page": True})
        self.assert_rejected("unreported_source_issue")

    def test_cross_page_and_image_boundaries(self):
        with scratch_directory() as folder:
            path = folder / "paged.txt"
            path.write_text("# Methods\n\nThe run continued\f"
                            "until the end.\n\n[图片公式无法解析]", encoding="utf-8")
            self.manifest = segment.build_manifest(path)
        self.assertEqual(self.manifest["status"], "partial")
        _, body, _ = self.manifest["paragraphs"]
        self.assertEqual(body["source"], "The run continued\nuntil the end.")
        self.assertEqual((body["locator"]["page_start"], body["locator"]["page_end"]), (1, 2))
        self.assertEqual(self.manifest["issues"][0]["code"], "unresolved_source_content")

    def test_empty_and_unparseable_inputs(self):
        del self.result["glossary"][0]["first_id"]
        with scratch_directory() as folder:
            for name, value, code in [
                ("empty.txt", b"", "empty_input"),
                ("bad.txt", b"\xff\xfe\x00", "input_unreadable"),
                ("image.png", b"not a text source", "unsupported_format"),
            ]:
                with self.subTest(source=name):
                    path = folder / name
                    path.write_bytes(value)
                    self.manifest = segment.build_manifest(path)
                    self.case["source_file"] = name
                    self.assertEqual(self.manifest["status"], "undetermined")
                    self.assertEqual(self.manifest["issues"][0]["code"], code)
                    self.result.update(paragraphs=[], limitations=self.manifest["issues"],
                                       status={"state": "undetermined", "reason": code,
                                               "handoff": "提供可读源文件。"})
                    report = self.report()
                    self.assertTrue(report["passed"], report)
                    self.result["status"]["state"] = "success"
                    self.assert_rejected("status_overclaims_completion")

    def test_scanned_pdf_and_verified_text_fallback(self):
        with scratch_directory() as folder:
            pdf = folder / "scan.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            with patch.object(segment, "extract_pdf_fitz", return_value=(["", ""], [], [])), \
                    patch.object(segment, "extract_pdf_pypdf", side_effect=ImportError):
                manifest = segment.build_manifest(pdf)
                self.assertEqual(manifest["status"], "undetermined")
                self.assertEqual([item["page"] for item in manifest["issues"]], [1, 2])
                fallback = folder / "transcript.txt"
                fallback.write_text("# Abstract\n\nFirst page reviewed.\fSecond page reviewed.",
                                    encoding="utf-8")
                manifest = segment.build_manifest(pdf, fallback)
                self.assertEqual(manifest["status"], "ready")
                self.assertEqual(manifest["extraction"], "text_fallback")
                self.assertEqual(manifest["paragraphs"][-1]["locator"]["page_start"], 2)

    def test_invalid_fallback_preserves_known_pdf_pages(self):
        with scratch_directory() as folder:
            pdf = folder / "scan.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            fallback = folder / "transcript.txt"
            pages = ["First page starts", "", "and third page ends."]
            with patch.object(segment, "extract_pdf_fitz", return_value=(pages.copy(), [], [])), \
                    patch.object(segment, "extract_pdf_pypdf", side_effect=ImportError):
                for content, code in (("Only one page.", "transcript_page_count_mismatch"),
                                      ("", "transcript_without_readable_text"),
                                      ("\x00", "transcript_unreadable")):
                    with self.subTest(code=code):
                        fallback.write_text(content, encoding="utf-8")
                        manifest = segment.build_manifest(pdf, fallback)
                        self.assertEqual(manifest["status"], "partial")
                        self.assertEqual([p["locator"]["page_start"] for p in manifest["paragraphs"]], [1, 3])
                        self.assertEqual([p["locator"]["page_end"] for p in manifest["paragraphs"]], [1, 3])
                        self.assertIn({"code": "page_without_readable_text", "page": 2}, manifest["issues"])
                        self.assertIn(code, {item["code"] for item in manifest["issues"]})
                fallback.write_text("\fVerified second page.\f", encoding="utf-8")
                manifest = segment.build_manifest(pdf, fallback)
                self.assertEqual(manifest["status"], "ready")
                self.assertEqual([p["locator"]["page_start"] for p in manifest["paragraphs"]], [1, 2, 3])
            fallback.write_text("One verified page.", encoding="utf-8")
            with patch.object(segment, "extract_pdf_fitz", return_value=([""], [], [])), \
                    patch.object(segment, "extract_pdf_pypdf", side_effect=ImportError):
                manifest = segment.build_manifest(pdf, fallback)
            self.assertEqual(manifest["paragraphs"][0]["locator"]["page_start"], 1)
            with patch.object(segment, "extract_pdf_fitz", return_value=(["", ""], [], [])), \
                    patch.object(segment, "extract_pdf_pypdf", side_effect=ImportError):
                manifest = segment.build_manifest(pdf, fallback)
            self.assertEqual(manifest["status"], "partial")
            self.assertIsNone(manifest["paragraphs"][0]["locator"]["page_start"])
            transcript = segment.build_manifest(fallback, source_label="scan.pdf")
            self.assertEqual(transcript["source_file"], "scan.pdf")
            self.assertIsNone(transcript["paragraphs"][0]["locator"]["page_start"])

    def test_display_formula_uses_its_own_delimiter(self):
        body = r"$$" + "\n" + r"x + \]" + "\n" + r"y $$" + "\n\nNext paragraph."
        rows = segment.segment_pages([body], "source.md", False)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["protected_spans"][0]["text"], body.split("\n\n")[0])

    def test_pdf_blocks_that_cross_the_gutter(self):
        def line(x, y, value):
            return {"bbox": (x, y, x + 70, y + 12), "spans": [{"text": value}]}

        mixed = [
            {"type": 0, "lines": [line(330, 80, "Right first"), line(30, 80, "Left first")]},
            {"type": 0, "lines": [line(330, 130, "Right second"), line(30, 130, "Left second")]},
        ]
        blocks = list(segment.pdf_text_blocks(mixed, 600))
        ordered, columns = segment.blocks_in_order(blocks, 600)
        self.assertTrue(columns)
        self.assertEqual([block[4] for block in ordered],
                         ["Left first", "Left second", "Right first", "Right second"])

    def test_placeholder_restore_and_collision(self):
        row = self.paragraph("S1_P02")
        original = row["translation"]
        for span in self.manifest["paragraphs"][1]["protected_spans"]:
            row["translation"] = row["translation"].replace(span["text"], span["placeholder"], 1)
        self.assert_rejected("unrestored_placeholder", "S1_P02")
        restore_draft(self.manifest, self.result)
        self.assertEqual(row["translation"], original)
        foreign = self.manifest["paragraphs"][2]["protected_spans"][0]["placeholder"]
        row["translation"] = original.replace("12 mg/kg", foreign)
        restore_draft(self.manifest, self.result)
        self.assertIn(foreign, row["translation"])
        self.assert_rejected("unrestored_placeholder", "S1_P02")
        protected, spans = segment.protect("Keep ⟦LT01⟧ and 4%.")
        self.assertEqual(spans[0]["placeholder"], "⟦LLT01⟧")
        self.assertIn("⟦LT01⟧", protected)
        rows = segment.segment_pages(["Keep ⟦LT01⟧ and 4%."], "source.md", False)
        self.manifest["paragraphs"] = rows
        self.result["paragraphs"] = [{**rows[0], "translation": "保留 4%。", "notes": "原文有标记。"}]
        self.assert_rejected("source_placeholder_missing", rows[0]["sec_p_idx"])

    def test_cli_writes_json_and_markdown_and_keeps_honest_gaps(self):
        with scratch_directory() as folder:
            manifest = folder / "manifest.json"
            draft = folder / "draft.json"
            report = folder / "audit.json"
            final = folder / "result.json"
            markdown = folder / "bilingual.md"
            segmented = subprocess.run(
                [sys.executable, str(SCRIPTS / "segment_and_glossary.py"),
                 str(EXAMPLES / "source.md"), "-o", str(manifest)], capture_output=True, check=False,
            )
            self.assertEqual(segmented.returncode, 0, segmented.stderr)
            command = [
                sys.executable, str(SCRIPTS / "verify_translation.py"), "--case", str(EXAMPLES / "case.json"),
                "--manifest", str(manifest), "--result", str(draft), "--report", str(report),
                "--write-result", str(final), "--markdown", str(markdown),
            ]
            segment.write_json(draft, self.result)
            complete = subprocess.run(command, capture_output=True, check=False)
            self.assertEqual(complete.returncode, 0, complete.stderr)
            self.assertTrue(load_object(report)["passed"])
            self.assertEqual(load_object(final), self.result)
            self.assertEqual(markdown.read_text(encoding="utf-8"),
                             (EXAMPLES / "example_bilingual.md").read_text(encoding="utf-8"))

            self.paragraph("S2_P02")["translation"] = None
            self.paragraph("S2_P02")["notes"] = "待翻译结果段。"
            self.result["status"] = {"state": "partial", "reason": "缺少结果段译文",
                                     "handoff": "补译 S2_P02。"}
            segment.write_json(draft, self.result)
            partial = subprocess.run(command, capture_output=True, check=False)
            self.assertEqual(partial.returncode, 1, partial.stderr)
            self.assertEqual(load_object(final)["status"]["state"], "partial")
            self.assertIn("此段译文待补", markdown.read_text(encoding="utf-8"))

            case_path = folder / "case.json"
            official_path = folder / "official.json"
            custom_case = {**self.case, "output_contract": {"fields": {"alignments": "array"}}}
            official = {"case_id": custom_case["case_id"], "output_contract": custom_case["output_contract"],
                        "alignments": self.result["paragraphs"], "status": self.result["status"]}
            segment.write_json(case_path, custom_case)
            segment.write_json(official_path, official)
            command[command.index("--case") + 1] = str(case_path)
            custom = subprocess.run(command + ["--contract-result", str(official_path),
                                               "--contract-field", "paragraphs=alignments"],
                                    capture_output=True, check=False)
            self.assertEqual(custom.returncode, 1, custom.stderr)
            self.assertEqual([item["code"] for item in load_object(report)["errors"]], ["missing_translation"])
            self.assertEqual(load_object(final), official)

            case_path.write_text('{"case_id":', encoding="utf-8")
            result = subprocess.run(command, capture_output=True, check=False)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(load_object(report)["errors"][0]["code"], "case_input_unreadable")
            recovered = load_object(final)
            self.assertIsNone(recovered["case_id"])
            self.assertIsNone(recovered["output_contract"])
            self.assertEqual(recovered["status"]["state"], "partial")
            self.assertEqual(recovered["paragraphs"], self.result["paragraphs"])
            self.assertIn("案例 JSON 无法读取", markdown.read_text(encoding="utf-8"))

            segment.write_json(case_path, self.case)
            command[command.index("--write-result") + 1] = str(draft)
            original = draft.read_bytes()
            collision = subprocess.run(command, capture_output=True, check=False)
            self.assertEqual(collision.returncode, 2, collision.stderr)
            self.assertEqual(draft.read_bytes(), original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
