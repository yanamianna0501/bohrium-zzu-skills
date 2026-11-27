"""Run the synthetic Harbor workflow and negative checks without network access."""

import copy
import json
import shutil
import subprocess
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from extract_paper_skeleton import DocumentUnavailable, extract
from notes_common import FIELDS, load_json
from verify_notes import verify


def error_codes(report):
    return {item["code"] for item in report["errors"]}


@contextmanager
def scratch_folder():
    folder = EXAMPLES / (".notes-selftest-" + uuid4().hex)
    folder.mkdir()
    try:
        yield folder
    finally:
        resolved = folder.resolve()
        if resolved.parent != EXAMPLES or resolved != folder:
            raise RuntimeError("The temporary test directory moved outside the examples folder.")
        shutil.rmtree(resolved)


def image_only_pdf():
    """One valid one-page PDF containing a black pixel and no text operators."""
    stream = b"q 50 0 0 50 0 0 cm /Scan Do Q"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Resources "
        b"<< /XObject << /Scan 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
        b"/BitsPerComponent 8 /Filter /ASCIIHexDecode /Length 3 >>\nstream\n00>\nendstream",
    ]
    pdf = b"%PDF-1.4\n"
    offsets = [0]
    for index, content in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n" % index + content + b"\nendobj\n"
    xref = len(pdf)
    pdf += b"xref\n0 %d\n0000000000 65535 f \n" % len(offsets)
    pdf += b"".join(b"%010d 00000 n \n" % offset for offset in offsets[1:])
    return pdf + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(offsets), xref)


class SyntheticWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = load_json(EXAMPLES / "case.json")
        cls.sources = [extract(EXAMPLES / item["path"], item["paper_id"]) for item in cls.case["inputs"]]

    def setUp(self):
        self.result = load_json(EXAMPLES / "example_result.json")

    def test_native_headings_hierarchy_pages_captions_and_metrics(self):
        a, b = self.sources
        self.assertEqual([item["title"] for item in a["sections"]], [
            "补偿灯膜能否降低照度预测误差", "装置与测量目的", "台架试验", "误差计算", "误差与适用范围",
        ])
        self.assertEqual(a["sections"][3]["parent_id"], "s3")
        self.assertEqual(a["sections"][4]["paragraphs"][1]["page"], 2)
        self.assertEqual(b["sections"][2]["parent_id"], "s2")
        self.assertIsNone(b["sections"][2]["paragraphs"][0]["page"])
        self.assertEqual(a["figures"][0]["figure_id"], "table:1")
        self.assertEqual(b["figures"][0]["occurrences"][0]["kind"], "caption")
        self.assertTrue(any(x["para_id"] == "s5.p1" and "1.8" in x["text"] for x in a["metric_sentences"]))
        self.assertTrue(a["knowledge_slots"]["limitations"])
        self.assertTrue(any(x["kind"] == "source_definition" and x["canonical"] == "root mean square error"
                            for x in b["term_hints"]))

    def test_unified_cards_and_synonym_group(self):
        report = verify(self.case, self.result, self.sources)
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["coverage"]["b"]["section_alignment"], 1.0)
        self.assertEqual(report["coverage"]["a"]["reported_fields"], 5)
        self.assertEqual(len(self.result["knowledge_points"][0]["members"]), 2)

    def test_duplicate_alias_groups_are_rejected(self):
        groups = self.result["knowledge_points"]
        second = {**groups[0], "concept": "RMSE", "members": [groups[0]["members"].pop()]}
        groups.append(second)
        self.assertIn("duplicate_knowledge_group", error_codes(verify(self.case, self.result, self.sources)))

    def test_conflicting_abbreviation_is_not_merged(self):
        sources = copy.deepcopy(self.sources)
        sources[0]["term_hints"].append({"alias": "RMSE", "canonical": "radial measurement sensor ensemble",
                                         "kind": "source_definition"})
        self.assertIn("invalid_note_concept", error_codes(verify(self.case, self.result, sources)))

    def test_missing_anchor_missing_limitations_and_judgment_are_rejected(self):
        card = self.result["paper_cards"][0]
        del card["notes"][0]["anchors"]
        del card["notes"][1]["judgment_source"]
        del card["comparison_fields"]["limitations"]
        report = verify(self.case, self.result, self.sources)
        self.assertFalse(report["ok"])
        self.assertTrue({"missing_verified_anchor", "missing_comparison_field", "invalid_judgment_source"} <= error_codes(report))

    def test_wrong_page_or_object_and_generic_claim(self):
        notes = self.result["paper_cards"][0]["notes"]
        notes[3]["anchors"][0]["page"] = 1
        notes[3]["anchors"][0]["figure_id"] = "fig:1"
        notes[3]["statement"] = "结果良好。"
        report = verify(self.case, self.result, self.sources)
        self.assertTrue({"invalid_anchor", "unsupported_generic_claim"} <= error_codes(report))

    def test_bare_page_and_quote_must_select_a_unique_paragraph(self):
        result_note = self.result["paper_cards"][0]["notes"][3]
        result_note["anchors"][0] = {"page": 2, "quote": "恒温"}
        result_note["statement"] = "研究讨论了恒温条件。"
        sources = copy.deepcopy(self.sources)
        sources[0]["sections"][4]["paragraphs"][0]["text"] += "（恒温）"
        report = verify(self.case, self.result, sources)
        self.assertTrue(any(item["code"] == "invalid_anchor" and "ambiguous" in item["detail"]
                            for item in report["errors"]))

    def test_unquoted_number_and_reordered_section(self):
        card = self.result["paper_cards"][0]
        card["notes"][3]["statement"] = "补偿模型的均方根误差为3.8 lx。"
        card["sections"][3]["parent_id"] = "s2"
        card["sections"].reverse()
        report = verify(self.case, self.result, self.sources)
        self.assertTrue({"unquoted_number", "section_order_or_scope", "section_metadata_mismatch"} <= error_codes(report))

    def test_pending_judgment_must_have_a_reason_and_a_partial_status(self):
        note = self.result["paper_cards"][0]["notes"][0]
        note["judgment_source"] = "needs_human_confirmation"
        report = verify(self.case, self.result, self.sources)
        self.assertTrue({"missing_review_reason", "field_claim_needs_review", "overstated_run_status"} <= error_codes(report))
        note["review_reason"] = "需要核查恒温箱是否属于拟推广使用场景。"
        self.result["paper_cards"][0]["comparison_fields"]["research_question"] = {
            "status": "uncertain", "reason": "仍待核查推广场景。", "note_ids": ["question"],
        }
        self.result["run_status"] = {"status": "partial", "reason": "推广场景需人工确认。",
                                     "next_step": "核查 A 篇装置与测量目的。"}
        report = verify(self.case, self.result, self.sources)
        self.assertTrue(report["ok"], report["errors"])

    def test_contract_id_required_fields_and_value_types(self):
        self.result["case_id"] = "wrong"
        self.result["boundaries"] = ""
        del self.result["knowledge_points"]
        report = verify(self.case, self.result, self.sources)
        self.assertIn("case_id_mismatch", error_codes(report))
        invalid_fields = {x["at"] for x in report["errors"] if x["code"] == "output_contract_violation"}
        self.assertEqual(invalid_fields, {"result.boundaries", "result.knowledge_points"})

    def test_contract_separate_result_and_notes(self):
        case = {"case_id": self.case["case_id"], "output_contract": {
            "required_fields": {"artifact": "string", "optional": {"type": "string", "required": False}},
        }}
        submission = {"case_id": case["case_id"], "artifact": "notes.json"}
        report = verify(case, submission, self.sources, notes=self.result)
        self.assertIn("missing_result_status", error_codes(report))
        submission["run_status"] = self.result["run_status"]
        report = verify(case, submission, self.sources, notes=self.result)
        self.assertTrue(report["ok"], report["errors"])
        case["output_contract"] = {
            "type": "object", "properties": {"case_id": {"type": "string"}, "artifact": {"type": "string"}},
            "additionalProperties": False,
        }
        del submission["run_status"]
        self.assertTrue(verify(case, submission, self.sources, notes=self.result)["ok"])
        case["output_contract"]["properties"]["run_status"] = {"type": "string"}
        submission["run_status"] = "success"
        self.assertTrue(verify(case, submission, self.sources, notes=self.result)["ok"])
        case["output_contract"] = {"schema": {"type": "object", "anyOf": []}}
        self.assertIn("unsupported_output_contract", error_codes(verify(case, submission, self.sources, notes=self.result)))

    def test_omitted_attachment_even_when_output_contract_allows_one_card(self):
        case = {**self.case, "output_contract": ["paper_cards"]}
        self.result["paper_cards"].pop()
        self.result["knowledge_points"][0]["members"].pop()
        self.result["boundaries"].pop()
        self.assertIn("case_inventory_mismatch", error_codes(verify(case, self.result, self.sources[:1])))

    def test_wrong_source_bytes_under_correct_paper_ids(self):
        sources = copy.deepcopy(self.sources)
        sources[0]["source_sha256"], sources[1]["source_sha256"] = (
            sources[1]["source_sha256"], sources[0]["source_sha256"],
        )
        report = verify(self.case, self.result, sources, case_folder=EXAMPLES)
        self.assertEqual({item["at"] for item in report["errors"] if item["code"] == "source_digest_mismatch"},
                         {"case.inputs.a", "case.inputs.b"})

    def test_converted_index_keeps_original_attachment_binding(self):
        with scratch_folder() as folder:
            original = folder / "original.md"
            original.write_bytes(b"\xef\xbb\xbf" + (EXAMPLES / "paper-a.md").read_bytes())
            source = extract(EXAMPLES / "paper-a.md", "a", original_source=original)
            self.assertNotEqual(source["source_sha256"], source["original_sha256"])
            case = copy.deepcopy(self.case)
            case["inputs"][0]["path"] = str(original)
            report = verify(case, self.result, [source, self.sources[1]], case_folder=EXAMPLES)
            self.assertIn("unreported_source_issue", error_codes(report))
            self.result["boundaries"].append({"paper_id": "a", "source_issue": "converted_source",
                                              "page": None, "reason": "移除 BOM，核对全文。"})
            report = verify(case, self.result, [source, self.sources[1]], case_folder=EXAMPLES)
            self.assertTrue(report["ok"], report["errors"])

    def test_anchor_source_and_raw_length(self):
        anchors = self.result["paper_cards"][0]["notes"][0]["anchors"]
        anchors[0]["paper_id"] = "b"
        anchors.append({**anchors[0], "paper_id": "a", "quote": " " * 321 + anchors[0]["quote"]})
        report = verify(self.case, self.result, self.sources)
        self.assertEqual(sum(item["code"] == "invalid_anchor" for item in report["errors"]), 2)

    def test_partial_numeric_token_cannot_support_a_machine_claim(self):
        note = self.result["paper_cards"][0]["notes"][3]
        note["statement"] = "补偿模型的均方根误差为 1 lx。"
        note["anchors"][0]["quote"] = "补偿模型均方根误差为 1"
        self.assertIn("unquoted_number", error_codes(verify(self.case, self.result, self.sources)))

    def test_invalid_figure_occurrence_cannot_bind_unrelated_passage(self):
        sources = copy.deepcopy(self.sources)
        sources[0]["figures"][0]["occurrences"][0]["para_id"] = "s5.p2"
        self.assertIn("invalid_figure_occurrence", error_codes(verify(self.case, self.result, sources)))

    def test_unreported_field_must_declare_scope_and_cannot_link_findings(self):
        field = self.result["paper_cards"][0]["comparison_fields"]["main_findings"]
        field.update(status="not_reported", reason="说明")
        report = verify(self.case, self.result, self.sources)
        self.assertTrue({"missing_reviewed_scope", "contradictory_field_status"} <= error_codes(report))
        field["reviewed_scope"] = "s5 的两个段落"
        codes = error_codes(verify(self.case, self.result, self.sources))
        self.assertNotIn("missing_reviewed_scope", codes)
        self.assertIn("contradictory_field_status", codes)

    def test_inconsistent_result_status_and_unresolved_boundary(self):
        self.result["boundaries"][0]["requires_review"] = True
        self.assertIn("overstated_run_status", error_codes(verify(self.case, self.result, self.sources)))
        notes = copy.deepcopy(self.result)
        notes["run_status"] = {"status": "partial", "reason": "图表待核实"}
        report = verify(self.case, self.result, self.sources, notes=notes)
        self.assertTrue({"run_status_mismatch", "invalid_run_status"} <= error_codes(report))
        notes["run_status"]["next_step"] = "复核 A 篇第 2 页表 1。"
        self.result["run_status"] = notes["run_status"]
        self.assertTrue(verify(self.case, self.result, self.sources, notes=notes)["ok"])

    def test_partial_without_gap_and_malformed_enums(self):
        self.result["run_status"] = {"status": "partial", "reason": "完成", "next_step": "复核"}
        self.assertIn("inconsistent_run_status", error_codes(verify(self.case, self.result, self.sources)))
        self.result["run_status"]["status"] = []
        self.result["paper_cards"][0]["notes"][0]["judgment_source"] = {}
        report = verify(self.case, self.result, self.sources)
        self.assertTrue({"invalid_run_status", "invalid_judgment_source"} <= error_codes(report))

    def test_nested_contract_is_checked_when_branch_has_no_values(self):
        schema = {"type": "object", "properties": {"optional": {"items": {"anyOf": []}}}}
        case = {**self.case, "output_contract": {"schema": schema}}
        self.assertIn("unsupported_output_contract", error_codes(verify(case, self.result, self.sources)))

    def test_a_papers_custom_abbreviation_does_not_supply_bs_definition(self):
        sources = copy.deepcopy(self.sources)
        sources[0]["term_hints"].append({"kind": "source_definition", "alias": "PE",
                                         "canonical": "prediction error"})
        self.result["paper_cards"][0]["notes"][3]["concept"] = "PE"
        self.result["paper_cards"][1]["notes"][3]["concept"] = "PE"
        self.result["knowledge_points"][0]["concept"] = "prediction error"
        self.assertIn("invalid_group_member", error_codes(verify(self.case, self.result, sources)))

    def test_synthesis_requires_cross_paper_members_and_comparison_conditions(self):
        group = self.result["knowledge_points"][0]
        group["synthesis"] = "两篇研究在不同条件下给出相反方向的结果。"
        self.assertIn("unsupported_synthesis", error_codes(verify(self.case, self.result, self.sources)))
        group["comparison_basis"] = "指标相同，温度条件与对照不同。"
        self.assertTrue(verify(self.case, self.result, self.sources)["ok"])

    def test_cli_workflow_and_negative_exit_status(self):
        with scratch_folder() as folder:
            commands = [sys.executable, str(SCRIPTS / "verify_notes.py"), "--case", str(EXAMPLES / "case.json")]
            for item in self.case["inputs"]:
                path = folder / (item["paper_id"] + ".json")
                subprocess.run([sys.executable, str(SCRIPTS / "extract_paper_skeleton.py"),
                                str(EXAMPLES / item["path"]), "--paper-id", item["paper_id"],
                                "-o", str(path)], check=True, capture_output=True)
                commands.extend(("--skeleton", str(path)))
            passed = subprocess.run(commands + ["--result", str(EXAMPLES / "example_result.json")],
                                    check=True, capture_output=True)
            self.assertTrue(json.loads(passed.stdout)["ok"])
            broken = folder / "broken.json"
            broken.write_text("{}", encoding="utf-8")
            failed = subprocess.run(commands + ["--result", str(broken)], check=False, capture_output=True)
            self.assertEqual(failed.returncode, 1)
            self.assertFalse(json.loads(failed.stdout)["ok"])


def unavailable_result(paper_id, source_issue, page=None):
    fields = {field: {"status": "uncertain", "reason": "该附件没有可核验的文本。"} for field in FIELDS}
    return {
        "case_id": "unavailable",
        "paper_cards": [{"paper_id": paper_id, "sections": [], "comparison_fields": fields, "notes": []}],
        "knowledge_points": [],
        "boundaries": [{"paper_id": paper_id, "source_issue": source_issue, "page": page, "reason": "需补充授权可读副本。"}],
        "run_status": {"status": "unable_to_determine", "reason": "该附件没有可核验的文本。",
                       "next_step": "补充授权可读副本。"},
    }


class InputBoundaries(unittest.TestCase):
    def setUp(self):
        scratch = scratch_folder()
        self.folder = scratch.__enter__()
        self.addCleanup(scratch.__exit__, None, None, None)

    def test_json_sections_retain_hierarchy_and_explicit_pages(self):
        path = self.folder / "paper.json"
        path.write_text(json.dumps({"sections": [
            {"title": "Custom native heading", "page": 8, "paragraphs": ["The first indexed paragraph."],
             "children": [{"title": "A second layer", "paragraphs": [{"text": "The next paragraph.", "page": 9}]}]},
        ]}), encoding="utf-8")
        result = extract(path, "doc")
        self.assertEqual(result["status"], "success")
        parent, child = result["sections"]
        self.assertEqual(child["parent_id"], parent["sec_id"])
        self.assertEqual([parent["paragraphs"][0]["page"], child["paragraphs"][0]["page"]], [8, 9])

    def test_json_missing_page_and_text_without_headings(self):
        path = self.folder / "paper.json"
        path.write_text(json.dumps({"pages": [{"text": "A full paragraph."}, {"page": 2, "text": "  "}]}),
                        encoding="utf-8")
        result = extract(path, "doc")
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["sections"][0]["title"])
        self.assertEqual(result["sections"][0]["paragraphs"][0]["page"], 1)
        self.assertIn({"code": "json_page_without_text", "page": 2, "requires_review": True}, result["issues"])

    def test_bad_and_duplicate_json_page_do_not_hide_later_pages(self):
        path = self.folder / "paper.json"
        path.write_text(json.dumps({"pages": [
            {"page": 1, "text": "First"}, {"page": False, "text": "Invalid"},
            {"page": 1, "text": "Duplicate"}, {"page": 4, "text": "Fourth"},
        ]}), encoding="utf-8")
        result = extract(path, "doc")
        self.assertEqual(result["status"], "partial")
        self.assertEqual([part["page"] for part in result["sections"][0]["paragraphs"]], [1, 4])
        self.assertTrue({"invalid_json_page_number", "duplicate_json_page_number"}
                        <= {issue["code"] for issue in result["issues"]})

    def test_explicit_empty_text_page_is_a_boundary(self):
        path = self.folder / "paper.txt"
        path.write_text("First page\f\fThird page\f", encoding="utf-8")
        result = extract(path, "doc")
        self.assertEqual(result["status"], "partial")
        self.assertEqual([part["page"] for part in result["sections"][0]["paragraphs"]], [1, 3])
        blank_pages = [issue["page"] for issue in result["issues"] if issue["code"] == "text_page_without_text"]
        self.assertEqual(blank_pages, [2])

    def test_invalid_json_number_and_unicode_are_structured_extraction_failures(self):
        path = self.folder / "paper.json"
        for document in ('{"text":"A", "value": 1e999}', '{"text":"\\ud800"}'):
            with self.subTest(document=document):
                path.write_text(document, encoding="utf-8")
                self.assertEqual(extract(path, "doc")["status"], "unable_to_determine")

    def test_empty_input_serializes_and_verifies_as_unavailable(self):
        path = self.folder / "empty.md"
        path.touch()
        source = extract(path, "empty")
        self.assertEqual(source["status"], "unable_to_determine")
        self.assertEqual(source["sections"], [])
        case = {"case_id": "unavailable", "output_contract": ["case_id", "run_status"]}
        result = unavailable_result("empty", "empty_input")
        report = verify(case, result, [source])
        self.assertTrue(report["ok"], report["errors"])
        result["run_status"]["status"] = "success"
        result["boundaries"].clear()
        report = verify(case, result, [source])
        self.assertTrue({"overstated_run_status", "unreported_source_issue"} <= error_codes(report))

    def test_unreadable_source_cannot_report_a_field_absence(self):
        source = extract(self.folder / "missing.md", "empty")
        case = {"case_id": "unavailable", "output_contract": ["case_id", "run_status"],
                "inputs": [{"paper_id": "empty", "path": "missing.md"}]}
        result = unavailable_result("empty", "input_missing")
        self.assertTrue(verify(case, result, [source], case_folder=self.folder)["ok"])
        result["paper_cards"][0]["comparison_fields"]["limitations"].update(
            status="not_reported", reviewed_scope="全文",
        )
        self.assertIn("missing_reviewed_scope", error_codes(verify(case, result, [source])))

    def test_missing_backend_and_restricted_pdf_degrade_without_invention(self):
        path = self.folder / "paper.pdf"
        path.write_bytes(image_only_pdf())
        with patch("extract_paper_skeleton.pymupdf_pages", side_effect=ImportError), \
             patch("extract_paper_skeleton.pypdf_pages", side_effect=ImportError), \
             patch("extract_paper_skeleton.shutil.which", return_value=None):
            result = extract(path, "restricted")
            self.assertEqual(result["status"], "unable_to_determine")
            self.assertEqual(result["issues"][0]["code"], "pdf_backend_unavailable")
        with patch("extract_paper_skeleton.pymupdf_pages", side_effect=DocumentUnavailable("pdf_encrypted_or_restricted")), \
             patch("extract_paper_skeleton.pypdf_pages") as fallback:
            result = extract(path, "restricted")
            self.assertEqual(result["issues"][0]["code"], "pdf_encrypted_or_restricted")
            self.assertEqual(result["status"], "unable_to_determine")
            self.assertEqual(result["sections"], [])
            fallback.assert_not_called()

    def test_real_image_only_pdf_and_absence_of_text_backend(self):
        path = self.folder / "scanned.pdf"
        path.write_bytes(image_only_pdf())
        result = extract(path, "scanned")
        self.assertEqual(result["status"], "unable_to_determine")
        self.assertEqual(result["figures"], [])
        issue = result["issues"][0]
        if result["backend"]:
            self.assertEqual((issue["code"], issue["page"]), ("pdf_page_without_text", 1))
        else:
            self.assertEqual(issue["code"], "pdf_backend_unavailable")

    def test_real_pdf_encryption_columns_and_page_budget_when_available(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("PyMuPDF is needed to generate this synthetic PDF.")
        plain = self.folder / "columns.pdf"
        protected = self.folder / "protected.pdf"
        restricted = self.folder / "copy-restricted.pdf"
        with fitz.open() as document:
            page = document.new_page()
            page.insert_text((40, 60), "Left first")
            page.insert_text((350, 60), "Right first")
            page.insert_text((40, 90), "Left second")
            page.insert_text((350, 90), "Right second")
            document.new_page().insert_text((50, 60), "Second page body")
            document.save(plain)
            document.save(protected, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="fixture-only")
            document.save(restricted, encryption=fitz.PDF_ENCRYPT_AES_256,
                          owner_pw="fixture-owner", permissions=0)
        result = extract(plain, "columns", max_pages=1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["page_count"], 2)
        self.assertEqual(result["pages_read"], 1)
        self.assertEqual([item["text"] for item in result["sections"][0]["paragraphs"]],
                         ["Left first", "Left second", "Right first", "Right second"])
        self.assertEqual(extract(protected, "protected")["issues"][0]["code"], "pdf_encrypted_or_restricted")
        self.assertEqual(extract(restricted, "restricted")["issues"][0]["code"], "pdf_encrypted_or_restricted")


if __name__ == "__main__":
    unittest.main(verbosity=2)
