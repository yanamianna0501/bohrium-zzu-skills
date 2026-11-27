#!/usr/bin/env python3
"""Run the skill's synthetic regression cases without network access."""

import codecs
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path


EXAMPLES = Path(__file__).resolve().parent
SCRIPT = EXAMPLES.parent / "scripts" / "polish_diff_audit.py"
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPT.parent))
import polish_diff_audit as auditor


def edit(original, revised):
    return {"original": original, "revised": revised, "edit_type": "Test edit", "rationale": "Synthetic change for audit testing."}


def codes(report):
    return {item["code"] for item in report["issues"]}


@contextmanager
def sample_file(data):
    with tempfile.NamedTemporaryFile(dir=EXAMPLES, delete=False) as temporary:
        temporary.write(data)
    path = Path(temporary.name)
    try:
        yield path
    finally:
        path.unlink()


class PolishAuditTests(unittest.TestCase):
    def setUp(self):
        self.source = auditor.read_text(EXAMPLES / "manuscript.txt")[0]
        self.result = auditor.read_json(EXAMPLES / "example_result.json")
        self.case = auditor.read_json(EXAMPLES / "case.json")
        self.glossary = auditor.read_json(EXAMPLES / "glossary.json")

    def audit_pair(self, source, revised, rows=(), edits=None):
        case = {"case_id": "pair", "output_contract": ["polished_text", "edits"]}
        result = {"case_id": "pair", "polished_text": revised, "edits": [edit(source, revised)] if edits is None else edits,
                  "status": "success", "status_reason": "Synthetic audit case.", "limits": "Synthetic test."}
        return auditor.audit(source, result, case, rows, evidence_field="limits")

    def mutate_example(self, old, new, row):
        changed = copy.deepcopy(self.result)
        changed["polished_text"] = changed["polished_text"].replace(old, new, 1)
        changed["edits"][row]["revised"] = changed["edits"][row]["revised"].replace(old, new, 1)
        return auditor.audit(self.source, changed, self.case, self.glossary)

    def run_cli(self, *arguments):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, arguments)], cwd=EXAMPLES,
                              capture_output=True, text=True, encoding="utf-8", check=False)

    def test_complete_example_and_cli(self):
        process = self.run_cli("audit", "--source", "manuscript.txt", "--case", "case.json",
                               "--glossary", "glossary.json", "--result", "example_result.json")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        report = json.loads(process.stdout)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["edits_aligned"], 4)
        self.assertEqual(report["protected_entity_count"], 8)
        self.assertEqual(report["edit_evidence"][2]["line"], 3)

    def test_qualifier_escalation(self):
        report = self.mutate_example("may support", "proves", 1)
        self.assertEqual(report["status"], "failed")
        self.assertIn("qualifier_drift", codes(report))

    def test_every_protected_entity_type(self):
        for old, new, row, kind in (
            ("12.5 ms ", "", 0, "quantity"), (" ms", " s", 0, "quantity"), ("p = 0.04", "p < 0.04", 0, "statistic"),
            (" [1]", "", 0, "citation"), ("Fig. 2", "Fig. 3", 0, "reference"), ("Table 1", "Table 2", 0, "reference"),
            ("T_2 - T_1", "T_2 + T_1", 2, "formula"), ("synthetic-note", "other-note", 2, "citation"),
            ("reference protocol", "baseline protocol", 0, "protected_span"),
        ):
            with self.subTest(old=old, new=new):
                report = self.mutate_example(old, new, row)
                self.assertEqual(report["status"], "failed")
                self.assertIn(kind, {item["entity_type"] for item in report["issues"] if item["code"] == "protected_entity_drift"})
                self.assertEqual(report["edits_aligned"], 4)

    def test_entities_cannot_move_between_sentences(self):
        original = "The first run is recorded [1]. The second is recorded."
        revised = "The first run is recorded. The second is recorded [1]."
        edits = [edit("The first run is recorded [1].", "The first run is recorded."),
                 edit("The second is recorded.", "The second is recorded [1].")]
        report = self.audit_pair(original, revised, edits=edits)
        self.assertEqual({item.get("edit") for item in report["issues"] if item["code"] == "protected_entity_drift"}, {1, 2})

    def test_protected_order_overlapping_literals_and_statistic_units(self):
        report = self.audit_pair("See Fig. 2 at 4 ms.", "At 4 ms, see Fig. 2.")
        self.assertIn("protected_entity_order", codes(report))
        report = self.audit_pair("Radius r = 4 mm was recorded.", "Radius r = 4 cm was recorded.")
        self.assertIn("protected_entity_drift", codes(report))
        spans = auditor.entities("ababa", ["aba"])
        self.assertEqual([(span.start, span.end) for span in spans], [(0, 3), (2, 5)])

    def test_display_math_panel_references_and_measured_ranges(self):
        formula = "\\begin{align*}\nx &= 2\n\\end{align*}"
        source = f"The expression is {formula}, as given in (Fig.2A). The mass ranged from 1 mg to 3 mg."
        report = auditor.inspect_source(source, [], {})
        observed = {(span["kind"], span["text"]) for span in report["protected_entities"]}
        self.assertTrue({("formula", formula), ("reference", "Fig.2A"), ("quantity", "1 mg to 3 mg")} <= observed)
        report = self.audit_pair("The mass ranged from 1 mg to 3 mg.", "The mass was 1 mg or 3 mg.")
        self.assertIn("protected_entity_drift", codes(report))

    def test_negation_and_causal_relation_drift(self):
        report = self.mutate_example("does not prove", "does prove", 1)
        self.assertIn("negation_drift", codes(report))
        report = self.audit_pair("Condition X correlated with the response.", "Condition X caused the response.")
        self.assertIn("relation_drift", codes(report))

    def test_retained_negation_changes_clause(self):
        source = "The process improved accuracy but did not reduce latency."
        revised = "The process did not improve accuracy but reduced latency."
        self.assertIn("marker_scope_drift", codes(self.audit_pair(source, revised)))

    def test_glossary_conflict(self):
        rows = self.glossary + [{"source": "Scheduling Setting", "target": "timing policy"}]
        report = auditor.inspect_source(self.source, rows, self.case)
        conflict = next(item for item in report["issues"] if item["code"] == "glossary_conflict")
        self.assertEqual(conflict["targets"], ["scheduler configuration", "timing policy"])
        self.assertEqual(conflict["original_sentences"], [2, 4])
        self.assertEqual(report["status"], "failed")
        report = auditor.audit(self.source, self.result, self.case, rows)
        self.assertTrue({"glossary_conflict", "glossary_conflict_status", "glossary_conflict_edit"} <= codes(report))
        safe = copy.deepcopy(self.result)
        for index in (3, 1):
            row = safe["edits"].pop(index)
            safe["polished_text"] = safe["polished_text"].replace(row["revised"], row["original"])
            safe["evidence_and_limits"]["sentence_locations"].pop(index)
        safe.update(status="partial", status_reason="Glossary conflicts affect source sentences 2 and 4.")
        report = auditor.audit(self.source, safe, self.case, rows)
        self.assertEqual(report["status"], "passed", report["issues"])

    def test_glossary_cross_sentence_residual_and_missing_mention(self):
        report = auditor.audit(self.source, {**self.result, "polished_text": self.source, "edits": []}, self.case, self.glossary)
        residual = next(item for item in report["issues"] if item["code"] == "term_inconsistent")
        self.assertEqual(residual["count"], 2)
        report = self.audit_pair("The scheduling setting remained fixed.", "The parameter remained fixed.", self.glossary)
        self.assertIn("term_coverage", codes(report))

    def test_glossary_prefers_the_complete_approved_phrase(self):
        rows = [{"source": "model", "target": "statistical model"}]
        report = self.audit_pair("The model was fit.", "The statistical model was fitted.", rows)
        self.assertEqual(report["status"], "passed", report["issues"])

    def test_unlogged_changes_and_invalid_edits(self):
        changed = copy.deepcopy(self.result)
        changed["edits"].pop()
        self.assertIn("unlogged_change", codes(auditor.audit(self.source, changed, self.case, self.glossary)))
        changed = copy.deepcopy(self.result)
        changed["edits"][0].pop("rationale")
        self.assertIn("edit_fields", codes(auditor.audit(self.source, changed, self.case, self.glossary)))
        changed = copy.deepcopy(self.result)
        changed["edits"][0]["original"] = "the latency made a record of"
        self.assertIn("edit_alignment", codes(auditor.audit(self.source, changed, self.case, self.glossary)))

    def test_duplicate_sentences_are_located_by_unchanged_context(self):
        source = "Delay was measured. Delay was measured.\r\n"
        revised = "Delay was measured. Latency was measured.\r\n"
        report = self.audit_pair(source, revised, edits=[edit("Delay was measured.", "Latency was measured.")])
        self.assertEqual(report["status"], "passed", report["issues"])
        self.assertEqual(report["edit_evidence"][0]["original_sentences"], [2, 2])

    def test_sentence_split_and_overbroad_group(self):
        report = self.audit_pair("Delay was measured and accuracy was assessed.", "Delay was measured. Accuracy was assessed.")
        self.assertEqual(report["status"], "passed", report["issues"])
        self.assertEqual(report["edit_evidence"][0]["revised_sentences"], [1, 2])
        report = self.audit_pair("Delay was measured. Accuracy was assessed.", "Latency was measured. Accuracy was estimated.")
        self.assertIn("edit_group_too_broad", codes(report))

    def test_split_and_merge_preserve_paragraph_boundaries(self):
        merged = "Delay was measured and accuracy was assessed."
        split = "Delay was measured.\r\n \r\nAccuracy was assessed."
        for original, revised in ((merged, split), (split, merged)):
            self.assertIn("edit_paragraph_boundary", codes(self.audit_pair(original, revised)))

    def test_contract_id_required_fields_and_nested_types(self):
        changed = copy.deepcopy(self.result)
        changed["case_id"] = 1
        changed["status"] = "complete"
        changed["evidence_and_limits"] = []
        changed.pop("status_reason")
        report = auditor.audit(self.source, changed, self.case, self.glossary)
        self.assertTrue({"case_id", "contract_required", "contract_enum", "contract_type"} <= codes(report))
        case = {"case_id": 1, "output_contract": {"result.json": {"fields": {"main": {"type": "object"}}}}}
        result = {"case_id": 1, "main": [{"body": self.source, "changes": [], "limits": "Full scope.",
                                          "state": "ok", "reason": "No changes needed."}]}
        case["output_contract"] = {"properties": {"main": {"type": "array", "items": {
            "properties": {"state": {"enum": ["ok"]}}}}}}
        report = auditor.audit(self.source, result, case, [], "/main/0/body", "/main/0/changes",
                               "/main/0/limits", "/main/0/state", "/main/0/reason")
        self.assertEqual(report["status"], "passed", report["issues"])

    def test_contract_checks_unvisited_schema_and_shorthand_types(self):
        case = {"case_id": self.case["case_id"], "output_contract": {"fields": {
            "polished_text": "integer", "optional": {"type": "array", "items": {"pattern": "unsupported"}}
        }, "required_fields": ["polished_text"]}}
        report = auditor.audit(self.source, self.result, case, self.glossary)
        self.assertTrue({"contract_type", "contract_unsupported"} <= codes(report))

    def test_default_status_and_evidence_do_not_disappear_without_schema(self):
        case = {"case_id": self.case["case_id"]}
        result = {**self.result, "status": "made-up", "status_reason": " ", "evidence_and_limits": {}}
        report = auditor.audit(self.source, result, case, self.glossary)
        self.assertTrue({"result_status", "status_reason", "result_evidence"} <= codes(report))
        self.assertEqual(auditor.audit(self.source, self.result, case, self.glossary)["status"], "passed")

    def test_evidence_locations_follow_aligned_source_sentences(self):
        for missing in (False, True):
            result = copy.deepcopy(self.result)
            if missing:
                result["evidence_and_limits"].pop("sentence_locations")
            else:
                result["evidence_and_limits"]["sentence_locations"][1] = "paragraph 9, sentence 9"
            report = auditor.audit(self.source, result, self.case, self.glossary)
            self.assertIn("evidence_locations", codes(report))

    def test_scope_and_partial_claims(self):
        case = {**self.case, "allow_rewrite": False}
        self.assertIn("rewrite_scope", codes(auditor.audit(self.source, self.result, case, self.glossary)))
        unchanged = {**self.result, "polished_text": self.source, "edits": [], "status_reason": "Review only."}
        self.assertEqual(auditor.audit(self.source, unchanged, case, self.glossary)["status"], "passed")
        claimed = {**self.result, "status": "partial", "evidence_and_limits": {"unprocessed_sentences": [2]}}
        self.assertIn("unprocessed_edit", codes(auditor.audit(self.source, claimed, self.case, self.glossary)))
        claimed["edits"] = [row for index, row in enumerate(claimed["edits"], 1) if index != 2]
        row = self.result["edits"][1]
        claimed["polished_text"] = self.result["polished_text"].replace(row["revised"], row["original"])
        claimed["evidence_and_limits"]["sentence_locations"] = ["paragraph 1, sentence 1", "paragraph 2, sentence 1",
                                                               "paragraph 2, sentence 2"]
        self.assertEqual(auditor.audit(self.source, claimed, self.case, self.glossary)["status"], "passed")
        claimed["status"] = "success"
        self.assertIn("unprocessed_status", codes(auditor.audit(self.source, claimed, self.case, self.glossary)))
        self.assertIn("status_content", codes(auditor.audit(self.source, {**self.result, "status": "unable"}, self.case, self.glossary)))

    def test_cli_binds_attachments_and_rejects_destructive_report_alias(self):
        with sample_file(b"Other manuscript.") as path:
            wrong_source = self.run_cli("inspect", "--source", path.name, "--case", "case.json")
            self.assertEqual(wrong_source.returncode, 2, wrong_source.stdout + wrong_source.stderr)
            self.assertIn("snapshot differs", wrong_source.stdout)
            alias = self.run_cli("inspect", "--source", path.name, "--report", path.name)
            self.assertEqual(alias.returncode, 2, alias.stdout + alias.stderr)
            self.assertEqual(path.read_bytes(), b"Other manuscript.")
        with sample_file(b"{}") as path:
            wrong_glossary = self.run_cli("inspect", "--source", "manuscript.txt", "--case", "case.json", "--glossary", path.name)
            self.assertEqual(wrong_glossary.returncode, 2, wrong_glossary.stdout + wrong_glossary.stderr)
            self.assertIn("glossary differs", wrong_glossary.stdout)
        implicit = self.run_cli("audit", "--source", "manuscript.txt", "--case", "case.json", "--result", "example_result.json")
        self.assertEqual(implicit.returncode, 0, implicit.stdout + implicit.stderr)

    def test_empty_and_garbled_source(self):
        for source, expected in (("  \n", "empty_source"), ("x\ufffdy", "garbled_source"), ("cafÃ©", "garbled_source")):
            with self.subTest(expected=expected):
                report = auditor.audit(source, self.result, self.case, self.glossary)
                self.assertEqual(report["status"], "unable_to_audit")
                self.assertIn(expected, codes(report))
                self.assertIn("source_unavailable_claim", codes(report))
        with sample_file(b"\xff\x80\xfe") as path:
            process = self.run_cli("inspect", "--source", path.name)
            self.assertEqual(process.returncode, 2, process.stdout + process.stderr)
            self.assertIn("input_error", codes(json.loads(process.stdout)))

    def test_mixed_scripts_math_delimiters_and_units(self):
        source = ("中文参见图1。日本語では式を使う。 See Fig. S2 and Table IV. "
                  r"Use \(r=1\) and \citep[see][p.~2]{key}, with P < .001 and 4.0 μmol·L⁻¹.")
        with sample_file(codecs.BOM_UTF16_LE + source.encode("utf-16-le")) as path:
            process = self.run_cli("inspect", "--source", path.name)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            report = json.loads(process.stdout)
        self.assertEqual(report["source_encoding"], "utf-16")
        self.assertEqual(set(report["language_profile"]["candidates"]), {"en_candidate", "han_zh_or_ja", "ja_candidate"})
        self.assertTrue(report["language_profile"]["mixed_script"])
        self.assertEqual(report["sentence_count"], 4)
        observed = {span["text"] for span in report["protected_entities"]}
        self.assertTrue({"图1", "Fig. S2", "Table IV", r"\(r=1\)", r"\citep[see][p.~2]{key}",
                         "P < .001", "4.0 μmol·L⁻¹"} <= observed)
        self.assertIn("math_delimiter", codes(auditor.inspect_source(r"Incomplete \[x=1", [], {})))

    def test_long_input_preserves_repeated_unchanged_text(self):
        prefix = "Delay was measured. " * 2500
        report = self.audit_pair(prefix + "Delay was measured.", prefix + "Latency was measured.",
                                 edits=[edit("Delay was measured.", "Latency was measured.")])
        self.assertEqual(report["status"], "passed", report["issues"])
        self.assertEqual(report["edit_evidence"][0]["original_sentences"], [2501, 2501])


if __name__ == "__main__":
    unittest.main(verbosity=2)
