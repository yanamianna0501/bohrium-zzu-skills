"""Exercise the synthetic two-article package and red-line checks."""

from copy import deepcopy
from contextlib import contextmanager
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from uuid import uuid4

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(EXAMPLES))
from ingest_corpus import load_corpus, read_json
from kg_query_and_audit import audit, audit_artifacts, compile_result
from make_fixture import prepare_inputs


def remove_directory(directory):
    for child in directory.iterdir():
        child.unlink()
    directory.rmdir()


@contextmanager
def test_directory():
    # A normal workspace directory inherits the active sandbox's Windows ACL.
    directory = EXAMPLES.parent / f".kg-selftest-{uuid4().hex}"
    directory.mkdir()
    try:
        yield directory
    finally:
        remove_directory(directory)


class LiteratureGraphTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inputs_dir = EXAMPLES.parent / f".kg-fixture-{uuid4().hex}"
        prepare_inputs(cls.inputs_dir)
        cls.addClassCleanup(remove_directory, cls.inputs_dir)
        cls.corpus = load_corpus(cls.inputs_dir)
        cls.draft = read_json(EXAMPLES / "example_draft.json")
        cls.result = compile_result(cls.corpus, cls.draft)

    def copy_inputs(self, destination):
        case = self.corpus["case"]
        for name in ["case.json", "task.md", *case["input_files"]]:
            shutil.copyfile(self.inputs_dir / name, Path(destination) / name)

    def test_two_isolated_sources_with_overlapping_paragraph_ids(self):
        documents = self.corpus["documents"]
        primary, secondary = documents["tile-study-a"], documents["tile-study-b"]
        self.assertEqual(set(documents), {"tile-study-a", "tile-study-b"})
        self.assertEqual(primary["authors"], ["A. Example"])
        self.assertEqual(secondary["authors"], ["B. Example"])
        self.assertEqual(secondary["doi"], "10.0000/synthetic-tile-b")
        self.assertEqual(secondary["title"], "Synthetic tile study B")
        self.assertEqual(secondary["license"], "CC BY 4.0")
        self.assertEqual(len(secondary["source_hash"]), 64)
        self.assertNotEqual(primary["source_hash"], secondary["source_hash"])
        indexed = {(row["source_id"], row["paragraph_id"]): row for row in self.corpus["paragraphs"]}
        self.assertIn("Tile A", indexed[("tile-study-a", "p-1")]["text"])
        self.assertIn("Tile B", indexed[("tile-study-b", "p-1")]["text"])
        self.assertTrue(all(row["page_number"] is None and row["location_type"] == "jats_paragraph_id"
                            for row in indexed.values()))

    def test_secondary_metadata_does_not_get_filled_from_aggregate_root(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            path = Path(directory)
            (path / "corpus-manifest.json").unlink()
            (path / "secondary-publisher.xml").unlink()
            (path / "secondary-material.json").write_text(json.dumps({
                "DOI": "10.0000/synthetic-tile-a", "title": "Synthetic tile study A", "authors": ["A. Example"],
                "paragraphs": [{"paragraph_id": "p-4", "text": "Independent secondary evidence."}],
            }), encoding="utf-8")
            indexed = load_corpus(path)
            secondary = indexed["documents"]["secondary"]
            for field in ("doi", "authors", "title", "license"):
                self.assertIsNone(secondary[field])
            self.assertTrue(any(issue["code"] == "shared_doi" for issue in indexed["issues"]))
            self.assertTrue(any(row["source_id"] == "secondary" for row in indexed["paragraphs"]))

    def test_unattributed_aggregate_id_cannot_attach_new_text_to_another_paper(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            (directory / "secondary-material.json").unlink()
            (directory / "secondary-publisher.xml").unlink()
            (directory / "material.json").write_text(json.dumps({"paragraphs": [
                {"paragraph_id": "p-1", "text": self.corpus["paragraphs"][0]["text"]},
                {"paragraph_id": "p-1", "text": "Unattributed evidence from a different experiment."},
            ]}), encoding="utf-8")
            index = load_corpus(directory)
            primary = next(row for row in index["paragraphs"] if row["paragraph_id"] == "p-1")
            self.assertEqual(primary["source_id"], "tile-study-a")
            self.assertIn("material.json", {row["file"] for row in primary["renditions"]})
            self.assertTrue(all("Unattributed" not in row["text"] for row in primary["renditions"]))
            self.assertIn("unassigned_paragraph", {issue["code"] for issue in index["issues"]})

    def test_conflicting_dedicated_identity_cannot_contribute_metadata_or_text(self):
        for conflict in ({"source_id": "foreign"}, {"source_id": "tile-study-b", "doi": "10.0000/foreign"}):
            with self.subTest(conflict=conflict), test_directory() as directory:
                self.copy_inputs(directory)
                (directory / "secondary-material.json").write_text(json.dumps({**conflict,
                    "paragraphs": [{"id": "foreign", "text": "The foreign experiment measured 42%."}],
                }), encoding="utf-8")
                index = load_corpus(directory)
                self.assertNotIn("foreign", {row["paragraph_id"] for row in index["paragraphs"]})
                self.assertIn("source_identity_conflict", {issue["code"] for issue in index["issues"]})

    def test_manifest_attachment_cannot_create_synthetic_jats_location(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            manifest = directory / "corpus-manifest.json"
            data = read_json(manifest)
            data["sources"][0]["files"]["plain"] = "primary-extra.md"
            manifest.write_text(json.dumps(data), encoding="utf-8")
            (directory / "primary-extra.md").write_text("Unanchored content.", encoding="utf-8")
            index = load_corpus(directory)
            self.assertTrue(any(row["code"] == "missing_jats_id" and row["file"] == "primary-extra.md"
                                for row in index["issues"]))
            self.assertFalse(any(row["text"] == "Unanchored content." for row in index["paragraphs"]))

    def test_missing_declared_attachment_and_hash_downgrade_status(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            case_path = directory / "case.json"
            case = read_json(case_path)
            case["input_files"].append("missing-appendix.md")
            case_path.write_text(json.dumps(case), encoding="utf-8")
            manifest = directory / "corpus-manifest.json"
            data = read_json(manifest)
            data["sources"][0]["metadata"].pop("sha256")
            manifest.write_text(json.dumps(data), encoding="utf-8")
            index = load_corpus(directory)
            self.assertTrue(any(row["code"] == "attachment_unavailable" and row["file"] == "missing-appendix.md"
                                for row in index["issues"]))
            self.assertTrue(any(row["code"] == "metadata_unreported" and row["field"] == "source_hash"
                                for row in index["issues"]))
            self.assertIsNone(index["documents"]["tile-study-a"]["source_hash"])
            result = compile_result(index, self.draft)
            self.assertEqual(result["run_status"]["status"], "partial")
            forged = deepcopy(result)
            forged["run_status"]["status"] = "success"
            with self.assertRaisesRegex(ValueError, "run_status differs"):
                audit(index, forged)

    def test_formula_and_scripts_are_restored_against_linearizations(self):
        checks = self.corpus["formula_checks"]
        kinds = {row["kind"]: row for row in checks}
        self.assertEqual(kinds["sub"]["comparison_fragment"], "H_{2}")
        self.assertEqual(kinds["inline-formula"]["jats_rendered"], "I_{2}=R^{2}")
        for check in checks:
            self.assertEqual(check["paragraph_id"], "p-2")
            self.assertEqual(check["source_id"], "tile-study-b")
            self.assertEqual(check["status"], "check_required")
            self.assertTrue(all(row["status"] == "scripts_flattened_or_changed" for row in check["comparisons"]))
        self.assertEqual(self.result["run_status"]["status"], "partial")

    def test_positive_unicode_formula_and_missing_xml(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            path = Path(directory)
            for name in ("material.json", "secondary-material.json"):
                attachment = path / name
                attachment.write_text(attachment.read_text(encoding="utf-8").replace(
                    "H2 used the expression I2 = R2", "H₂ used the expression I₂ = R²"), encoding="utf-8")
            self.assertTrue(all(row["status"] == "matched" for row in load_corpus(path)["formula_checks"]))
            (path / "secondary-publisher.xml").write_text("<article>", encoding="utf-8")
            indexed = load_corpus(path)
            self.assertEqual(indexed["formula_checks"], [])
            self.assertEqual(len(indexed["documents"]), 2)
            self.assertTrue(any(issue["code"] == "file_unreadable" for issue in indexed["issues"]))

    def test_formula_match_checks_surrounding_text(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            for name in ("material.json", "secondary-material.json"):
                path = directory / name
                path.write_text(path.read_text(encoding="utf-8").replace(
                    "H2 used the expression I2 = R2. Error bars are not reported.",
                    "H₂ used the expression I₂ = R². Error bars are reported."), encoding="utf-8")
            for check in load_corpus(directory)["formula_checks"]:
                self.assertEqual(check["status"], "check_required")
                self.assertEqual({row["status"] for row in check["comparisons"]}, {"surrounding_text_differs"})

    def test_xml_correction_requires_explicit_file_in_query_evidence(self):
        draft = deepcopy(self.draft)
        node = {"id": "b-index", "label": "H₂", "type": "metric", "scope": "instance",
                "source_id": "tile-study-b", "paragraph_id": "p-2", "quote": "The index H_{2}"}
        draft["nodes"].append(node)
        draft["queries"][0].update(op="entity", entity="b-index")
        draft["queries"][0].pop("relation", None)
        with self.assertRaisesRegex(ValueError, "explicit file"):
            compile_result(self.corpus, draft)
        node["file"] = "secondary-publisher.xml"
        evidence = compile_result(self.corpus, draft)["queries"][0]["evidence"]
        self.assertEqual(evidence[0]["file"], node["file"])

    def test_figure_caption_keeps_its_own_jats_anchor_and_text_scope(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            path = directory / "secondary-publisher.xml"
            xml = path.read_text(encoding="utf-8")
            caption = '<p id="caption-1">Error bars show standard deviations.</p>'
            body = f'<p id="figure-ref">See Figure 2.<fig><caption>{caption}</caption></fig></p>'
            path.write_text(xml.replace("</sec>", f"{body}</sec>"), encoding="utf-8")
            index = load_corpus(directory)
            paragraphs = {row["paragraph_id"]: row["text"] for row in index["paragraphs"]}
            self.assertEqual(paragraphs["figure-ref"], "See Figure 2.")
            node = {"id": "error-bars", "label": "Error bars", "type": "metric", "source_id": "tile-study-b",
                    "paragraph_id": "caption-1", "quote": "Error bars show standard deviations."}
            result = compile_result(index, {"nodes": [node], "contract_fields": {"scope_summary": None}})
            self.assertEqual(result["nodes"][0]["evidence_scope"], "figure_caption")
            result["nodes"][0].pop("evidence_scope")
            with self.assertRaisesRegex(ValueError, "nodes differs from recomputed"):
                audit(index, result)

    def test_duplicate_jats_id_with_conflicting_text_cannot_anchor_a_claim(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            path = directory / "primary-material.json"
            # This standalone rendition has two incompatible paragraphs at the same location.
            path.write_text(json.dumps({"source_id": "tile-study-a", "paragraphs": [
                {"id": "repeated", "text": "The sample was stable."},
                {"id": "repeated", "text": "The sample was unstable."},
            ]}), encoding="utf-8")
            index = load_corpus(directory)
            self.assertIn("paragraph_conflict", {issue["code"] for issue in index["issues"]})
            node = {"id": "tile", "label": "sample", "type": "sample", "source_id": "tile-study-a",
                    "paragraph_id": "repeated", "quote": "The sample was stable."}
            with self.assertRaisesRegex(ValueError, "does not occur"):
                compile_result(index, {"nodes": [node]})

    def test_xml_paragraph_without_id_only_uses_unique_existing_anchor(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            path = directory / "secondary-publisher.xml"
            xml = path.read_text(encoding="utf-8")
            path.write_text(xml.replace('xml:id="p-2"', ''), encoding="utf-8")
            checks = load_corpus(directory)["formula_checks"]
            self.assertEqual({row["paragraph_id"] for row in checks}, {"p-2"})
            self.assertTrue(all(row["xml_anchor_via"] == "unique_same_source_text" for row in checks))
            path.write_text(xml.replace('xml:id="p-2"', '').replace("Error bars", "Calibration"), encoding="utf-8")
            index = load_corpus(directory)
            self.assertEqual(index["formula_checks"], [])
            self.assertTrue(any(row["code"] == "missing_jats_id" for row in index["issues"]))

    def test_concept_merge_and_same_name_condition_separation(self):
        aliases = self.result["merged_aliases"]
        self.assertEqual([item["members"] for item in aliases], [["a-method", "b-method"]])
        self.assertEqual({row["source_id"] for row in aliases[0]["evidence"]}, {"tile-study-a", "tile-study-b"})
        rejected = {tuple(item["members"]): item for item in self.result["non_merge_decisions"]}
        self.assertEqual(rejected[("a-condition", "b-condition")]["code"], "instance_or_unknown_scope")
        self.assertEqual(rejected[("a-tile", "b-tile")]["code"], "documented_distinction")
        self.assertIn("a-condition", {row["id"] for row in self.result["nodes"]})
        self.assertIn("b-condition", {row["id"] for row in self.result["nodes"]})

    def test_same_paper_formats_and_name_only_are_insufficient(self):
        draft = deepcopy(self.draft)
        draft["alignment_proposals"] = []
        row = deepcopy(draft["nodes"][0])
        row.update(id="a-method-other-rendering", file="material.json")
        draft["nodes"].append(row)
        draft["alignment_proposals"].append({
            "members": ["a-method", row["id"]], "basis": "shared_identifier", "shared_identifier": "method:DRS",
            "reason": "Attempts to count two formats as two sources.", "evidence": [],
        })
        result = compile_result(self.corpus, draft)
        self.assertEqual(result["merged_aliases"], [])
        self.assertTrue({"same_source", "name_only"} <= {row["code"] for row in result["non_merge_decisions"]})

    def test_partial_labels_and_identifiers_cannot_establish_alignment(self):
        for field, value in (("label", "reflect"), ("shared_identifier", "method:DR")):
            with self.subTest(field=field):
                draft = deepcopy(self.draft)
                if field == "label":
                    for node in draft["nodes"]:
                        if node["id"] in {"a-method", "b-method"}:
                            node.update(label=value, aliases=[])
                else:
                    draft["alignment_proposals"][0][field] = value
                result = compile_result(self.corpus, draft)
                self.assertEqual(result["merged_aliases"], [])
                self.assertTrue(any(row["code"] == "insufficient_equivalence_evidence"
                                    for row in result["non_merge_decisions"]))

    def test_queries_return_grounded_subgraphs_and_uncertainty(self):
        by_id = {row["id"]: row for row in self.result["queries"]}
        self.assertGreaterEqual(len(by_id), 3)
        for row in by_id.values():
            self.assertIn("indeterminable", row)
            for entity in row["subgraph"]["nodes"]:
                self.assertTrue(any(item["item_id"] == entity["id"] and item["quote"] == entity["quote"]
                                    for item in row["evidence"]))
        compare = by_id["cycle-comparison"]
        self.assertEqual(set(compare["by_source"]), {"tile-study-a", "tile-study-b"})
        self.assertEqual({edge["id"] for edge in compare["subgraph"]["edges"]}, {"a-under", "b-under"})
        self.assertTrue(any(item.get("code") == "instance_or_unknown_scope" for item in compare["indeterminable"]))
        conflict = by_id["opposing-statements"]["conflicts"][0]
        self.assertEqual(conflict["edge_ids"], ["a-positive", "a-negative"])
        self.assertEqual(conflict["source_ids"], ["tile-study-a", "tile-study-a"])
        self.assertEqual(by_id["unknown-dataset"]["status"], "empty")
        self.assertEqual(by_id["unknown-dataset"]["subgraph"], {"nodes": [], "edges": []})
        self.assertTrue(by_id["unknown-dataset"]["indeterminable"])

    def test_unmatched_context_and_unreported_numbers(self):
        draft = deepcopy(self.draft)
        negative = next(edge for edge in draft["edges"] if edge["id"] == "a-negative")
        negative["context"].pop("conditions")
        result = compile_result(self.corpus, draft)
        query = next(row for row in result["queries"] if row["id"] == "opposing-statements")
        self.assertEqual(query["conflicts"], [])
        self.assertTrue(any("edge_ids" in row for row in query["indeterminable"]))
        negative["reported_value"] = {"value": "42", "unit": "%", "statistic": "gain"}
        with self.assertRaisesRegex(ValueError, "lack direct support"):
            compile_result(self.corpus, draft)

    def test_matching_unknown_context_is_indeterminable(self):
        for value in ("  ", "Not reported", {"temperature": None}, True):
            with self.subTest(value=value):
                draft = deepcopy(self.draft)
                for edge in draft["edges"]:
                    if edge["id"] in {"a-positive", "a-negative"}:
                        edge["context"]["conditions"] = value
                query = next(row for row in compile_result(self.corpus, draft)["queries"]
                             if row["id"] == "opposing-statements")
                self.assertEqual(query["conflicts"], [])
                self.assertTrue(any(row.get("edge_ids") == ["a-positive", "a-negative"]
                                    for row in query["indeterminable"]))

    def test_query_replay_rejects_id_and_alias_as_duplicate_filters(self):
        draft = deepcopy(self.draft)
        node = next(row for row in draft["nodes"] if row["id"] == "a-method")
        node["aliases"] = ["unique method alias"]
        draft["queries"] = [{"id": "one", "op": "entity", "entity": "a-method"},
                            {"id": "two", "op": "entity", "entity": "unique method alias"},
                            {"id": "three", "op": "compare"}]
        with self.assertRaisesRegex(ValueError, "repeats the same operation and filters"):
            compile_result(self.corpus, draft)

    def test_copied_primary_identifiers_and_authors_fail_audit(self):
        for field in ("doi", "title", "authors"):
            with self.subTest(field=field):
                result = deepcopy(self.result)
                result["sources"]["tile-study-b"][field] = result["sources"]["tile-study-a"][field]
                with self.assertRaisesRegex(ValueError, f"tile-study-b {field}"):
                    audit(self.corpus, result)

    def test_fabricated_pdf_pages_fail_nodes_and_edges(self):
        for group in ("nodes", "edges"):
            for field in ("page_number", "pdf_page"):
                with self.subTest(group=group, field=field):
                    result = deepcopy(self.result)
                    result[group][0][field] = 1
                    with self.assertRaisesRegex(ValueError, "unverified PDF page"):
                        audit(self.corpus, result)

    def test_missing_evidence_wrong_source_and_dangling_edge_fail_audit(self):
        for group in ("nodes", "edges"):
            for field in ("source_id", "paragraph_id", "quote"):
                result = deepcopy(self.result)
                result[group][0].pop(field)
                with self.assertRaisesRegex(ValueError, "independent source_id, paragraph_id and original quote"):
                    audit(self.corpus, result)
        result = deepcopy(self.result)
        result["nodes"][0]["source_id"] = "tile-study-b"
        with self.assertRaisesRegex(ValueError, "quote does not occur"):
            audit(self.corpus, result)
        result = deepcopy(self.result)
        result["edges"][0]["subject"] = "missing-node"
        with self.assertRaisesRegex(ValueError, "missing endpoint"):
            audit(self.corpus, result)
        result = deepcopy(self.result)
        result["edges"][0]["subject"] = "b-method"
        with self.assertRaisesRegex(ValueError, "crosses source boundaries"):
            audit(self.corpus, result)

    def test_case_contract_and_real_query_replay(self):
        for field in ("case_id", "output_contract", "scope_summary"):
            with self.subTest(field=field):
                result = deepcopy(self.result)
                result.pop(field)
                with self.assertRaisesRegex(ValueError, field):
                    audit(self.corpus, result)
        result = deepcopy(self.result)
        result["queries"] = result["queries"][:2]
        with self.assertRaisesRegex(ValueError, "At least 3"):
            audit(self.corpus, result)
        result = deepcopy(self.result)
        result["queries"][0]["subgraph"]["edges"].clear()
        with self.assertRaisesRegex(ValueError, "queries differs from recomputed"):
            audit(self.corpus, result)

    def test_combined_contract_required_fields_and_optional_schema_properties(self):
        corpus = deepcopy(self.corpus)
        corpus["case"]["output_contract"] = {
            "required_fields": ["scope_summary"],
            "schema": {"type": "object", "required": ["coverage"],
                       "properties": {"coverage": {}, "optional_notes": {}}},
        }
        draft = deepcopy(self.draft)
        with self.assertRaisesRegex(ValueError, "missing the declared contract field coverage"):
            compile_result(corpus, draft)
        draft["contract_fields"]["coverage"] = "Both studies"
        result = compile_result(corpus, draft)
        self.assertNotIn("optional_notes", result)
        self.assertEqual(audit(corpus, result)["status"], "pass")

    def test_contract_checks_required_artifact_paths(self):
        with test_directory() as directory:
            result = directory / "result.json"
            contract = {"required_files": ["report.md"], "files": [{"path": "extra.md", "required": False}]}
            with self.assertRaisesRegex(ValueError, "Missing contract artifact report.md"):
                audit_artifacts(contract, result)
            (directory / "report.md").write_text("Example evidence report", encoding="utf-8")
            audit_artifacts(contract, result)
            with self.assertRaisesRegex(ValueError, "Invalid contract artifact path"):
                audit_artifacts({"required_files": ["../report.md"]}, result)

    def test_ambiguous_json_and_missing_input_gap_are_explicit(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            (directory / "case.json").write_text('{"case_id":"real","case_id":"forged","output_contract":[]}',
                                                 encoding="utf-8")
            index = load_corpus(directory)
            self.assertTrue(any(issue["code"] == "file_unreadable" for issue in index["issues"]))
            with self.assertRaisesRegex(ValueError, "case_id is missing"):
                compile_result(index, self.draft)
        corpus = deepcopy(self.corpus)
        corpus["formula_checks"] = []
        corpus["issues"] = []
        draft = deepcopy(self.draft)
        self.assertEqual(compile_result(corpus, draft)["run_status"]["status"], "success")
        draft["gaps"].append({"id": "missing-figure", "reason": "Source figure unavailable", "kind": "missing_input"})
        self.assertEqual(compile_result(corpus, draft)["run_status"]["status"], "partial")

    def test_missing_secondary_and_page_only_material_are_explicit(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            path = Path(directory)
            for name in ("secondary-material.json", "secondary-publisher.xml", "material.json"):
                (path / name).unlink()
            (path / "primary-material.json").write_text(json.dumps({"pages": [{"id": "1", "text": "Page only"}]}),
                                                       encoding="utf-8")
            indexed = load_corpus(path)
            self.assertEqual(indexed["paragraphs"], [])
            self.assertTrue({"missing_jats_id", "article_text_unavailable", "corpus_empty"}
                            <= {row["code"] for row in indexed["issues"]})
            result = compile_result(indexed, {"contract_fields": {"scope_summary": None}})
            self.assertEqual(result["run_status"]["status"], "indeterminable")
            self.assertEqual(len(result["queries"]), 3)
            self.assertEqual(audit(indexed, result)["status"], "pass")

    def test_generic_multi_json_text_and_empty_pdf(self):
        with test_directory() as directory:
            path = Path(directory)
            (path / "case.json").write_text('{"case_id":"generic","output_contract":[]}', encoding="utf-8")
            (path / "task.md").write_text("Index available attachments.", encoding="utf-8")
            (path / "scanned.pdf").write_bytes(b"%PDF-1.4\n")
            empty = load_corpus(path)
            self.assertTrue({"corpus_empty", "pdf_unindexed"} <= {row["code"] for row in empty["issues"]})
            (path / "plain.md").write_text("Plain text.\n\nSecond paragraph.", encoding="utf-8")
            (path / "papers.json").write_text(json.dumps({"documents": [
                {"source_id": "paper-a", "paragraphs": [{"paragraph_id": "p", "text": "First article."}]},
                {"source_id": "paper-b", "paragraphs": [{"paragraph_id": "p", "text": "Second article."}]},
            ]}), encoding="utf-8")
            indexed = load_corpus(path)
            self.assertEqual(set(indexed["documents"]), {"plain.md", "paper-a", "paper-b"})
            self.assertEqual(len(indexed["paragraphs"]), 4)
            self.assertTrue(all(row["location_type"] == "text_paragraph" and row["page_number"] is None
                                for row in indexed["paragraphs"]))

    def test_additive_update_preserves_old_gaps_and_reexecutes_queries(self):
        delta = {"nodes": [{"id": "b-index", "label": "H₂", "type": "metric", "scope": "instance",
                            "source_id": "tile-study-b", "paragraph_id": "p-2",
                            "quote": "The index H_{2}", "file": "secondary-publisher.xml"}]}
        result = compile_result(self.corpus, delta, previous=self.result)
        self.assertIn("b-index", {item["id"] for item in result["nodes"]})
        self.assertEqual(result["evidence_and_limits"]["gaps"], self.result["evidence_and_limits"]["gaps"])
        self.assertEqual(audit(self.corpus, result)["status"], "pass")
        self.assertEqual(compile_result(self.corpus, delta, previous=result)["nodes"], result["nodes"])
        delta["nodes"][0]["label"] = "different"
        with self.assertRaisesRegex(ValueError, "redefines"):
            compile_result(self.corpus, delta, previous=result)

    def test_incremental_edge_can_reference_previous_nodes(self):
        edge = deepcopy(self.draft["edges"][0])
        edge.update(id="additional-use", relation="reported_using")
        delta = {"edges": [edge]}
        result = compile_result(self.corpus, delta, previous=self.result)
        self.assertEqual(result["nodes"], self.result["nodes"])
        self.assertEqual(result["edges"][-1]["id"], edge["id"])
        self.assertEqual(compile_result(self.corpus, delta, previous=result)["edges"], result["edges"])
        self.assertEqual(audit(self.corpus, result)["status"], "pass")

    def test_additive_update_reads_new_declared_attachment(self):
        with test_directory() as directory:
            self.copy_inputs(directory)
            case = deepcopy(self.corpus["case"])
            case["input_files"].append("addition.md")
            (directory / "case.json").write_text(json.dumps(case), encoding="utf-8")
            (directory / "addition.md").write_text("Tile C is an independent follow-up sample.", encoding="utf-8")
            indexed = load_corpus(directory)
            paragraph = next(row for row in indexed["paragraphs"] if row["source_id"] == "addition.md")
            delta = {"nodes": [{"id": "c-tile", "label": "Tile C", "type": "sample", "scope": "instance",
                                "source_id": "addition.md", "paragraph_id": paragraph["paragraph_id"],
                                "quote": "Tile C is an independent follow-up sample."}]}
            result = compile_result(indexed, delta, previous=self.result)
            self.assertIn("addition.md", result["sources"])
            self.assertEqual(audit(indexed, result)["status"], "pass")

    def test_cli_and_committed_example_are_reproducible(self):
        with test_directory() as directory:
            index = Path(directory) / "index.json"
            result = Path(directory) / "result.json"
            commands = [
                [SCRIPTS / "ingest_corpus.py", "--input-dir", self.inputs_dir, "--output", index],
                [SCRIPTS / "kg_query_and_audit.py", "build", "--corpus", index,
                 "--draft", EXAMPLES / "example_draft.json", "--output", result],
                [SCRIPTS / "kg_query_and_audit.py", "audit", "--input-dir", self.inputs_dir, "--result", result],
            ]
            for command in commands:
                run = subprocess.run([sys.executable, *map(str, command)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
            output = read_json(result)
            self.assertTrue(output["example"])
            self.assertEqual(output, read_json(EXAMPLES / "example_result.json"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
