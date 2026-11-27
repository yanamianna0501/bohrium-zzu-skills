"""Run local tests using only the synthetic writing materials."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lit_matrix_builder import build_index, load_sources, parse_bibtex, parse_literature_markdown, read_json
from verify_intro_rw import audit, author_aliases, check_citations


class IntroRelatedWorkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = read_json(EXAMPLES / "case.json")
        cls.literature = read_json(EXAMPLES / "literature.json")
        cls.manuscript = read_json(EXAMPLES / "manuscript_facts.json")

    def setUp(self):
        self.result = read_json(EXAMPLES / "example_result.json")
        self.index = self.make_index()

    def make_index(self):
        return build_index(
            self.case,
            [("literature.json", self.literature)],
            [("manuscript_facts.json", self.manuscript)],
        )

    def assert_blocked(self, gate, message=None):
        report = audit(self.case, self.index, self.result)
        self.assertFalse(report["passed"], report)
        self.assertTrue(report["gates"][gate], report)
        if message is not None:
            self.assertIn(message, " ".join(report["gates"][gate]))

    def test_matrix_groups_metadata_and_located_facts(self):
        self.assertEqual(self.index["status"], "success")
        self.assertEqual({group["dimension"] for group in self.index["groups"]},
                         {"problem", "method", "dataset", "metric", "limitation"})
        shared_limit = next(group for group in self.index["groups"]
                            if group["dimension"] == "limitation")
        self.assertEqual(shared_limit["cite_keys"], ["Aster2022", "Reed2024"])
        self.assertIn("No held-out depot opening", shared_limit["reason"])
        paper = self.index["literature"]["Reed2024"]
        self.assertEqual((paper["cite_key"], paper["authors"], paper["year"], paper["source"]),
                         ("Reed2024", ["Sam Reed", "Tomi Vale"], "2024", "Synthetic Logistics Series"))
        self.assertEqual(self.index["evidence"]["R1"]["kind"], "table")
        self.assertEqual(self.index, self.make_index())

    def test_bibtex_markdown_and_manuscript_headings(self):
        bib = parse_bibtex(
            '@article(Demo2024, title={An {Exact} Record}, author="A. Doe and B. Han", '
            'year=2024, journal={Synthetic Series})'
        )
        notes = parse_literature_markdown(
            "## Demo2024\n- method: weighted mean\n"
            "- limitation: L1 | Section 4 | Held-out locations were omitted.\n"
        )
        index = build_index(self.case, [("notes.md", notes), ("refs.bib", bib)], [
            ("manuscript.md", "# Article\n## Methods\n### Feature weights\nWeights sum to one.\n"
             "## Results\nTable 1. MAE is 8.4.\n"),
        ])
        paper = index["literature"]["Demo2024"]
        self.assertEqual(paper["title"], "An {Exact} Record")
        self.assertEqual(paper["authors"], ["A. Doe", "B. Han"])
        self.assertEqual(paper["method"], ["weighted mean"])
        self.assertEqual(paper["limitations"][0]["locator"], "Section 4")
        self.assertEqual(index["evidence"]["manuscript.md:L4"]["kind"], "method")
        self.assertEqual(index["evidence"]["manuscript.md:L6"]["kind"], "table")

    def test_conflicting_metadata_and_ambiguous_fact_ids(self):
        index = build_index(self.case, [
            ("original.json", self.literature),
            ("conflict.json", [{"cite_key": "Aster2022", "year": 2099}]),
        ], [("ambiguous.json", {"facts": [
            self.manuscript["facts"][0],
            {**self.manuscript["facts"][0], "excerpt": "Conflicting fragment."},
        ]})])
        self.assertNotIn("Aster2022", index["literature"])
        self.assertNotIn("M1", index["evidence"])
        self.assertEqual(index["status"], "partial")

    def test_duplicate_id_is_blocked_even_when_one_anchor_is_incomplete(self):
        fact = self.manuscript["facts"][0]
        incomplete = dict(fact, locator="")
        index = build_index(self.case, manuscript_inputs=[
            ("complete.json", [fact]), ("incomplete.json", [incomplete]),
        ])
        self.assertNotIn(fact["evidence_id"], index["evidence"])
        self.assertIn(f"ambiguous evidence_id {fact['evidence_id']}", index["issues"])
        literature = deepcopy(self.literature)
        limitations = literature["records"][0]["limitations"]
        limitations.append(dict(limitations[0], locator=""))
        index = build_index(self.case, literature_inputs=[("library.json", literature)])
        self.assertEqual(index["literature"]["Aster2022"]["limitations"], [])

    def test_same_named_manuscripts_get_distinct_sources(self):
        files = [EXAMPLES / folder / "draft.md" for folder in ("one", "two")]
        issues = []
        with patch.object(Path, "read_text", return_value="## Methods\nA weighted mean was used.\n"):
            sources = list(load_sources([*files, files[0]], "manuscript", issues))
        index = build_index(self.case, manuscript_inputs=sources)
        self.assertEqual(issues, [])
        self.assertEqual({entry["source"] for entry in index["evidence"].values()},
                         {"1:draft.md", "2:draft.md"})

    def test_fenced_examples_and_planned_sections_are_not_manuscript_evidence(self):
        index = build_index(self.case, manuscript_inputs=[("draft.md", (
            "## Related work and methods\nPrior authors used weighted means.\n"
            "## Expected results\n### Results by site\nTable 1. MAE is expected to be 7.0.\n"
            "## Notes\n~~~markdown\n## Results\nTable 2. Example data.\n~~~\n"
            "## Results\nTable 3. Measured MAE is 8.4.\n"
        ))])
        excerpts = [entry["excerpt"] for entry in index["evidence"].values()]
        self.assertEqual(excerpts, ["Table 3. Measured MAE is 8.4."])

    def test_duplicate_source_fields_and_unexpanded_bibtex_macro_are_rejected(self):
        path = self.temp_file(".json")
        path.write_text('{"author":"A","author":"B"}', encoding="utf-8")
        issues = []
        self.assertEqual(list(load_sources([path], "literature", issues)), [])
        self.assertIn("duplicate JSON field", issues[0])
        with self.assertRaisesRegex(ValueError, "duplicate BibTeX field"):
            parse_bibtex("@article{Demo, author={A}, AUTHOR={B}}")
        with self.assertRaisesRegex(ValueError, "expand BibTeX macros"):
            parse_bibtex("@article{Demo, journal=unresolvedVenue}")
        with self.assertRaisesRegex(ValueError, "duplicate Markdown field"):
            parse_literature_markdown("## Demo\n- year: 2024\n- year: 2025")

    def test_complete_draft_passes(self):
        report = audit(self.case, self.index, self.result)
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["status"], "success")
        self.assertEqual(report["cited_keys"], ["Aster2022", "Reed2024"])

    def test_cliche_openings_in_english_and_chinese(self):
        original = self.result["introduction"]
        for sentence in ("近年来，物流技术蓬勃发展并受到广泛关注。",
                         "In recent years, depot forecasting has received increasing attention."):
            with self.subTest(sentence=sentence):
                self.result["introduction"] = "# Introduction\n\n" + sentence + "\n\n" + original
                self.assert_blocked("background", "generic opening")

    def test_chronological_catalog_without_comparison(self):
        self.result["related_work"] = (
            "In 2022, fixed-radius pooling was introduced [@Aster2022]. "
            "In 2024, a depot-specific approach was proposed [@Reed2024]."
        )
        self.result["comparisons"] = []
        self.assert_blocked("comparisons", "chronological summaries")
        self.result["comparisons"] = [{
            "claim": self.result["related_work"],
            "group_ids": ["G2", "G3"], "cite_keys": ["Aster2022", "Reed2024"],
        }]
        self.assert_blocked("comparisons", "comparative sentence")

    def test_comparison_must_list_every_cited_work(self):
        extra = dict(self.index["literature"]["Aster2022"], cite_key="Rook2025", year="2025")
        self.index["literature"]["Rook2025"] = extra
        row = self.result["comparisons"][0]
        original_claim = row["claim"]
        row["claim"] = original_claim.replace("[@Aster2022]", "[@Aster2022; @Rook2025]")
        self.result["related_work"] = self.result["related_work"].replace(original_claim, row["claim"])
        self.assert_blocked("comparisons", "needs two cited works")

    def test_fabricated_citations_in_supported_formats(self):
        original = self.result["related_work"]
        self.result["reference_order"] = ["Aster2022", "Reed2024"]
        for citation in ("[@Reed2024; @Imaginary2021]", r"\cite{Reed2024,Imaginary2021}",
                         "[1, 3]", "(Aster, 2022; Fiction et al., 2021)",
                         "Fiction (2021, p. 4)", "(Aster, 2022, 2023, 2025)",
                         r"\parencites{Reed2024}[12]{Imaginary2021}", r"\cite{Imaginary2021"):
            with self.subTest(citation=citation):
                self.result["related_work"] = f"{original} Another evaluation {citation}."
                self.assert_blocked("citations")

    def test_exact_citations_and_ambiguous_author_year(self):
        library = dict(self.index["literature"])
        order = ["Aster2022", "Reed2024"]
        for citation in ("[@Aster2022; @Reed2024]", r"\parencite[see][42]{Aster2022,Reed2024}",
                         r"\parencites{Aster2022}[12]{Reed2024}",
                         "[1–2]", "(Aster, 2022; Reed & Vale, 2024)",
                         "Aster (2022) and Reed et al. (2024, p. 4)"):
            with self.subTest(citation=citation):
                keys, errors = check_citations(citation, order, author_aliases(library), library)
                self.assertEqual(keys, set(order))
                self.assertEqual(errors, [])
        library["OtherAster2022"] = dict(library["Aster2022"], authors=["Emery Aster"])
        _, errors = check_citations("(Aster, 2022)", order, author_aliases(library), library)
        self.assertTrue(errors)

    def test_evidence_backed_gap_requires_exact_located_support(self):
        self.result["research_gaps"][0]["support"][0]["locator"] = "Imaginary locator"
        self.assert_blocked("evidence_and_contract", "unverified limitation")
        self.result["research_gaps"][0]["support"] = []
        self.assert_blocked("evidence_and_contract", "requires located literature support")

    def test_gap_requires_support_in_each_occurrence(self):
        gap = self.result["research_gaps"][0]
        self.result["introduction"] = (
            f"{gap['claim']} [@Aster2022]\n\n{gap['claim']} [@Reed2024]\n\n"
            + self.result["introduction"].split("\n\n")[1]
        )
        self.assert_blocked("evidence_and_contract", "citation absent from gap paragraph")

    def test_matching_empty_anchors_and_cross_role_anchors_fail(self):
        support = self.result["research_gaps"][0]["support"][0]
        entry = self.index["literature"][support["cite_key"]]["limitations"][0]
        anchor = self.result["contribution_alignment"][0]["evidence"][0]
        fact = self.index["evidence"][anchor["evidence_id"]]
        for field in ("locator", "excerpt"):
            with self.subTest(field=field):
                original = entry[field], fact[field]
                entry[field] = support[field] = ""
                self.assert_blocked("evidence_and_contract", "unverified limitation")
                entry[field] = support[field] = original[0]
                fact[field] = anchor[field] = ""
                self.assert_blocked("evidence_and_contract", "unverified manuscript anchor")
                fact[field] = anchor[field] = original[1]
        anchor.update(evidence_id=entry["id"], source="literature.json",
                      locator=entry["locator"], excerpt=entry["excerpt"])
        self.assert_blocked("evidence_and_contract", "unverified manuscript anchor")

    def test_planned_contribution_and_truncated_claim_fail(self):
        contribution = self.result["contributions"][0]
        old_claim = contribution["claim"]
        contribution["claim"] = "We plan to test an alternative approach."
        self.result["introduction"] = self.result["introduction"].replace(old_claim, contribution["claim"])
        self.assert_blocked("evidence_and_contract", "planned contribution")
        contribution["claim"] = "We plan to test an alternative approac"
        self.assert_blocked("evidence_and_contract", "contribution statement missing")

    def test_author_judgment_requires_visible_qualification(self):
        claim = "We hypothesize that travel time is a useful proxy for service overlap."
        self.result["introduction"] += "\n\n" + claim
        judgment = {
            "gap_id": "GAP2", "claim": claim, "reasoning": "Working assumption to test.",
            "classification": "author_judgment", "qualification": "We hypothesize", "support": [],
        }
        self.result["research_gaps"].append(judgment)
        self.assertTrue(audit(self.case, self.index, self.result)["passed"])
        judgment["qualification"] = "useful proxy"
        self.assert_blocked("evidence_and_contract", "visible qualification")

    def test_rejects_unaligned_contribution_and_altered_evidence(self):
        rows = self.result["contribution_alignment"]
        empirical = rows.pop()
        self.assert_blocked("evidence_and_contract", "one alignment row")
        rows.append(empirical)
        empirical["evidence"][1]["excerpt"] = "An invented numerical result."
        self.assert_blocked("evidence_and_contract", "unverified manuscript anchor")
        empirical["evidence"].pop()
        self.assert_blocked("evidence_and_contract", "requires a result")

    def test_result_must_preserve_case_id_and_contract_fields(self):
        original = deepcopy(self.result)
        self.result["case_id"] = "different-case"
        self.assert_blocked("evidence_and_contract", "case_id: must match")
        self.result = deepcopy(original)
        self.result["output_contract"]["required"] = []
        self.assert_blocked("evidence_and_contract", "output_contract: must match")
        self.result = original
        self.result.pop("related_work")
        self.assert_blocked("evidence_and_contract", "result.related_work: missing")

    def test_empty_library_and_honest_status(self):
        for materials, status in (
            ([("manuscript_facts.json", self.manuscript)], "partial"), ([], "indeterminate"),
        ):
            with self.subTest(status=status):
                self.index = build_index(self.case, [("empty.json", [])], materials)
                self.assertEqual(self.index["status"], status)
                self.assertIn("no usable literature records", self.index["issues"])
                self.assert_blocked("citations")
                result = {
                    "case_id": self.case["case_id"], "output_contract": self.case["output_contract"],
                    "status": status, "introduction": "", "related_work": "", "comparisons": [],
                    "research_gaps": [], "contributions": [], "contribution_alignment": [],
                    "limitations": ["No literature is available."], "status_reason": "Source coverage is incomplete.",
                    "handoff": "Provide located literature excerpts.",
                }
                report = audit(self.case, self.index, result)
                self.assertTrue(report["passed"], report)
                self.assertEqual(report["status"], status)

    def test_partial_requires_limitations_and_no_material_requires_empty_sections(self):
        self.index = build_index(self.case)
        self.result.update(
            status="indeterminate", introduction="", related_work="", limitations=[],
            comparisons=[], research_gaps=[], contributions=[], contribution_alignment=[],
            status_reason="No material was available.", handoff="Supply the manuscript and literature.",
        )
        self.assert_blocked("evidence_and_contract", "at least one limitation")
        self.result.update(limitations=["No usable material."], introduction="Unsourced paragraph.")
        self.assert_blocked("evidence_and_contract", "sections must be empty")

    def test_partial_related_work_requires_supplied_citation(self):
        self.result.update(
            status="partial", related_work="Prior work estimates demand for known sites.",
            status_reason="The section needs source anchors.", handoff="Check source protocols.",
            comparisons=[],
        )
        self.assert_blocked("citations", "related work requires a citation")

    def test_success_cannot_hide_unresolved_index_issues_or_invalid_contract(self):
        self.index["status"] = "partial"
        self.index["issues"] = ["Some anchors could not be indexed."]
        self.assert_blocked("evidence_and_contract", "unresolved input issues")
        self.index["status"] = "success"
        self.index["issues"] = []
        case = dict(self.case, output_contract=None)
        self.index["output_contract"] = self.result["output_contract"] = None
        report = audit(case, self.index, self.result)
        self.assertFalse(report["passed"])
        self.assertIn("success requires a case_id and a valid output_contract",
                      report["gates"]["evidence_and_contract"])

    def test_missing_case_fields_and_manuscript_with_no_text(self):
        path = self.temp_file(".txt")
        issues = []
        sources = list(load_sources([path], "manuscript", issues))
        index = build_index({}, manuscript_inputs=sources, input_issues=issues)
        self.assertEqual(index["status"], "indeterminate")
        self.assertEqual(index["evidence"], {})
        self.assertIn("case_id missing", index["issues"])
        self.assertIn("output_contract missing", index["issues"])
        self.assertTrue(any("no recognizable manuscript" in issue for issue in index["issues"]))

    def test_cli_build_and_verify(self):
        index, invalid = (self.temp_file(".json") for _ in range(2))
        builder = subprocess.run(
            [sys.executable, str(SCRIPTS / "lit_matrix_builder.py"), "--case", str(EXAMPLES / "case.json"),
             "--literature", str(EXAMPLES / "literature.json"),
             "--manuscript", str(EXAMPLES / "manuscript_facts.json"), "--output", str(index)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(builder.returncode, 0, builder.stderr)
        self.assertEqual(read_json(index), self.index)
        command = [sys.executable, str(SCRIPTS / "verify_intro_rw.py"), "--case", str(EXAMPLES / "case.json"),
                   "--index", str(index), "--result"]
        result = subprocess.run(
            command + [str(EXAMPLES / "example_result.json")],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertTrue(json.loads(result.stdout)["passed"])
        self.result["related_work"] += " Extra [@Unlisted2025]."
        invalid.write_text(json.dumps(self.result), encoding="utf-8")
        result = subprocess.run(command + [str(invalid)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(json.loads(result.stdout)["passed"])

    def temp_file(self, suffix):
        with tempfile.NamedTemporaryFile(
            prefix=".intro-rw-", suffix=suffix, dir=EXAMPLES, delete=False,
        ) as handle:
            path = Path(handle.name)
        self.addCleanup(path.unlink)
        return path


if __name__ == "__main__":
    unittest.main(verbosity=2)
