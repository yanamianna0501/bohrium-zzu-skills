"""Standard-library regression tests for the nanopublication skill."""

import copy
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from uuid import uuid4

sys.dont_write_bytecode = True

EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from nanopub_builder import dataset, iri, to_jsonld, to_rdf_text, triple
from nanopub_records import Invalid, Sources, check_records, dump_json, parse_json, read_json
from rdf_profile import Parser, verify_export


class NanopubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sample = read_json(EXAMPLES / "sample_nanopubs_20.json")
        cls.sources = Sources(EXAMPLES / "synthetic_source.json")
        cls.graphs = dataset(cls.sample)

    def setUp(self):
        self.temp = EXAMPLES / f".selftest-{uuid4().hex}"
        self.temp.mkdir()
        self.addCleanup(self.clean_test_dir)

    def clean_test_dir(self):
        target = self.temp.resolve()
        self.assertEqual(target.parent, EXAMPLES)
        self.assertEqual(target, self.temp)
        shutil.rmtree(target)

    def write_json(self, name, payload):
        path = self.temp / name
        path.write_text(dump_json(payload), encoding="utf-8")
        return path

    def cli(self, script, *args, success=True):
        run = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)],
                             capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        if success:
            self.assertEqual(run.returncode, 0, run.stderr)
            return json.loads(run.stdout)
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        return run.stderr

    def draft(self, index=0):
        record = copy.deepcopy(self.sample[index])
        del record["identifier"]
        return record

    def test_all_twenty_examples_and_source_locations(self):
        records, warnings, matches = check_records(self.sample, self.sources)
        self.assertEqual(len(records), 20)
        self.assertEqual(len({record["identifier"] for record in records}), 20)
        self.assertEqual(records, self.sample)
        self.assertEqual(warnings, [])
        self.assertEqual((matches.count("exact"), matches.count("normalized")), (20, 1))
        stage = self.temp / "case_example"
        stage.mkdir()
        for name in ("case.json", "example_result.json", "sample_nanopubs_20.json"):
            shutil.copyfile(EXAMPLES / name, stage / name)
        shutil.copyfile(EXAMPLES / "sample_nanopubs_20_trig.txt", stage / "sample_nanopubs_20.trig")
        demo = self.cli("verify_nanopub.py", "--case", stage / "case.json", "--result",
                        stage / "example_result.json", "--source", EXAMPLES / "synthetic_source.json")
        self.assertEqual(demo["exports_checked"], ["json", "trig"])
        self.assertEqual(demo["nanopubs"], 20)

    def test_jsonld_trig_and_turtle_cli_generation_and_round_trip(self):
        out = self.temp / "export"
        report = self.cli("nanopub_builder.py", EXAMPLES / "sample_nanopubs_20.json", "--source",
                          EXAMPLES / "synthetic_source.json", "--out-dir", out, "--formats",
                          "JSON-LD", "TriG", "Turtle")
        self.assertEqual(report["nanopubs"], 20)
        self.assertEqual(len(read_json(out / "nanopubs.jsonld")["@graph"]), 80)
        self.assertEqual((out / "nanopubs.trig").read_bytes(), (EXAMPLES / "sample_nanopubs_20_trig.txt").read_bytes())
        report = self.cli("verify_nanopub.py", "--records", out / "nanopubs.json", "--source",
                          EXAMPLES / "synthetic_source.json", "--jsonld", out / "nanopubs.jsonld",
                          "--trig", out / "nanopubs.trig", "--turtle", out / "nanopubs.ttl")
        self.assertEqual(report["exports_checked"], ["jsonld", "trig", "turtle"])
        self.assertEqual(report["warnings"], [])

    def test_stable_identifier_and_controlled_relation(self):
        draft = self.draft()
        draft["assertion"]["relation"] = "降低"
        records, _, _ = check_records([draft], self.sources, building=True)
        self.assertEqual(records[0]["identifier"], self.sample[0]["identifier"])
        draft["confidence_basis"] += " 限于此次观测。"
        modified, _, _ = check_records([draft], self.sources, building=True)
        self.assertNotEqual(modified[0]["identifier"], records[0]["identifier"])
        draft["identifier"] = records[0]["identifier"]
        with self.assertRaisesRegex(Invalid, "digest"):
            check_records([draft], self.sources, building=True)
        del draft["identifier"]
        draft["assertion"]["relation"] = "implies worldwide applicability"
        with self.assertRaisesRegex(Invalid, "uncontrolled relation"):
            check_records([draft], building=True)

    def test_oversized_compound_assertion_warns(self):
        draft = self.draft()
        draft["assertion"]["subject"] = "过滤器甲 and " + ("the entire multi-stage filtration system " * 8).strip()
        draft["assertion"]["evidence_terms"] = {"subject": "过滤器甲"}
        _, warnings, _ = check_records([draft], self.sources, building=True)
        self.assertTrue(any("overbroad" in note for note in warnings))
        self.assertTrue(any("compound" in note for note in warnings))

    def test_missing_provenance_and_identifier(self):
        record = copy.deepcopy(self.sample[0])
        del record["provenance"]["version"]
        with self.assertRaisesRegex(Invalid, "provenance missing fields: version"):
            check_records([record])
        record = self.draft()
        with self.assertRaisesRegex(Invalid, "missing fields: identifier"):
            check_records([record])

    def test_inference_basis_and_duplicate_evidence(self):
        record = self.draft(19)
        del record["inference_basis"]
        with self.assertRaisesRegex(Invalid, "inference_basis must be nonempty"):
            check_records([record], self.sources, building=True)
        record = self.draft(19)
        record["additional_evidence"].append({key: copy.deepcopy(record[key])
                                              for key in ("evidence_location", "evidence_snippet")})
        with self.assertRaisesRegex(Invalid, "duplicate evidence"):
            check_records([record], self.sources, building=True)

    def test_evidence_source_and_location_mismatch(self):
        record = self.draft()
        record["evidence_snippet"] += " Excerpt absent from source."
        with self.assertRaisesRegex(Invalid, "snippet does not match"):
            check_records([record], self.sources, building=True)
        record = self.draft()
        record["evidence_location"]["page"] = 9
        with self.assertRaisesRegex(Invalid, "source location not found"):
            check_records([record], self.sources, building=True)

    def test_direct_conflicts_are_rejected(self):
        draft = self.draft()
        draft["assertion"]["relation"] = "increases"
        with self.assertRaisesRegex(Invalid, "relation conflicts"):
            check_records([draft], self.sources, building=True)
        draft = self.draft(16)
        draft["assertion"]["polarity"] = "affirmed"
        with self.assertRaisesRegex(Invalid, "polarity conflicts"):
            check_records([draft], self.sources, building=True)
        draft = self.draft(6)
        draft["assertion"]["object"] = "15 mV"
        draft["assertion"]["evidence_terms"] = {"object": "12.5 mV"}
        with self.assertRaisesRegex(Invalid, "quantities conflict"):
            check_records([draft], self.sources, building=True)

    def test_direction_and_polarity_are_scoped_to_the_claim(self):
        draft = self.draft(5)
        assertion = draft["assertion"]
        assertion["subject"], assertion["object"] = assertion["object"], assertion["subject"]
        with self.assertRaisesRegex(Invalid, "comparison direction conflicts"):
            check_records([draft], self.sources, building=True)
        draft = self.draft(5)
        draft["evidence_snippet"] = "Estimator F was outperformed by Estimator G on the validation split."
        with self.assertRaisesRegex(Invalid, "comparison direction conflicts"):
            check_records([draft], building=True)
        draft = self.draft(1)
        draft["evidence_snippet"] = "At 45° incidence, Coating B increased haze while surface reflectance was unchanged."
        with self.assertRaisesRegex(Invalid, "relation conflicts"):
            check_records([draft], building=True)
        draft["evidence_snippet"] = "At 45° incidence, Coating B did not increase haze but increased surface reflectance."
        record, warnings, _ = check_records([draft], building=True)
        self.assertEqual(len(record), 1)
        self.assertFalse(any("relation support" in warning for warning in warnings))
        draft["assertion"]["polarity"] = "negated"
        draft["evidence_snippet"] = "Coating B increased surface reflectance at 45° incidence under no load."
        with self.assertRaisesRegex(Invalid, "lacks a direct negation cue"):
            check_records([draft], building=True)
        draft = self.draft(3)
        draft["assertion"]["relation"] = "causes"
        draft["evidence_snippet"] += " The experiment did not establish what causes the association."
        with self.assertRaisesRegex(Invalid, "relation conflicts"):
            check_records([draft], building=True)

    def test_source_boundaries_and_offsets(self):
        path = self.temp / "source.txt"
        sentence = "Sensor G measured 12.5 mV"
        path.write_text(f"{sentence}. {sentence}.\nSensor G measured 12.50 mV.", encoding="utf-8")
        sources = Sources(path)
        record = self.draft(6)
        record["evidence_snippet"] = sentence
        record["assertion"]["qualifiers"] = []
        record["evidence_location"] = {"source_id": "source.txt", "line_start": 1, "line_end": 1}
        with self.assertRaisesRegex(Invalid, "ambiguous"):
            check_records([record], sources, building=True)
        record["evidence_location"].update(char_start=0, char_end=len(sentence))
        self.assertEqual(check_records([record], sources, building=True)[2], ["exact"])
        record["evidence_snippet"] = "Sensor G measured 12.5"
        record["evidence_location"] = {"source_id": "source.txt", "line_start": 2, "line_end": 2}
        with self.assertRaisesRegex(Invalid, "snippet does not match"):
            check_records([record], sources, building=True)

    def test_source_isolation_and_rdf_attribution(self):
        draft = self.draft(19)
        additional = draft["additional_evidence"][0]
        additional["evidence_location"]["source_id"] = "supplement"
        primary = {"location": draft["evidence_location"], "text": draft["evidence_snippet"]}
        same_coordinates = {"location": {**additional["evidence_location"], "source_id": primary["location"]["source_id"]},
                            "text": additional["evidence_snippet"]}
        manifest = {"status": "readable", "segments": [primary, same_coordinates]}
        path = self.write_json("sources.json", manifest)
        with self.assertRaisesRegex(Invalid, "source location not found.*supplement"):
            check_records([draft], Sources(path), building=True)
        manifest["segments"].append({"location": additional["evidence_location"], "text": additional["evidence_snippet"]})
        path = self.write_json("sources.json", manifest)
        records, _, matches = check_records([draft], Sources(path), building=True)
        self.assertEqual(matches, ["exact", "exact"])
        root = records[0]["identifier"]
        graph = dataset(records)[root + "#Provenance"]
        self.assertIn(triple(root + "#evidence-1", "prov:wasDerivedFrom", iri(root + "#paper")), graph)
        self.assertIn(triple(root + "#evidence-2", "prov:wasDerivedFrom", iri(root + "#source-2")), graph)
        self.assertNotIn(triple(root + "#evidence-2", "prov:wasDerivedFrom", iri(root + "#paper")), graph)

    def test_anchor_and_numeric_truncation_guards(self):
        path = self.temp / "source.txt"
        path.write_bytes("🧪\r\nLabel T was 8 % here. Sensor G measured 0.5 mV.".encode("utf-8"))
        sources = Sources(path)
        draft = self.draft(18)
        draft["assertion"]["qualifiers"] = []
        start = len("🧪\r\n")
        snippet = "Label T was 8 % here."
        base = {"source_id": path.name, "char_start": start}
        draft["evidence_snippet"] = snippet
        draft["assertion"]["object"] = "8 %"
        draft["evidence_location"] = {**base, "char_end": start + len(snippet)}
        self.assertEqual(check_records([draft], sources, building=True)[2], ["exact"])
        for snippet in ("Label T was 8", "Label T was 8 ", ".5 mV", "5 mV"):
            draft["evidence_snippet"] = snippet
            offset = sources.plain_text.index(snippet)
            for location in ({"line_start": 2, "line_end": 2},
                             {"char_start": offset, "char_end": offset + len(snippet)}):
                with self.subTest(snippet=snippet, location=location):
                    draft["evidence_location"] = {"source_id": path.name, **location}
                    with self.assertRaisesRegex(Invalid, "snippet does not match"):
                        check_records([draft], sources, building=True)
        for location, error in (
            ({"section": "Results"}, "needs a page"),
            ({"line_start": 1}, "both endpoints"),
            ({"page": "0"}, "invalid locator page"),
            ({"page": "\ud800"}, "Unicode surrogate"),
        ):
            with self.subTest(location=location):
                draft["evidence_location"] = {"source_id": path.name, **location}
                with self.assertRaisesRegex(Invalid, error):
                    check_records([draft], building=True)

    def test_direct_evidence_terms_cannot_mask_conflicts(self):
        draft = self.draft()
        for cue in ("降低", "降低出口浊度"):
            draft["assertion"].update(relation="increases", evidence_terms={"relation": cue})
            with self.subTest(cue=cue), self.assertRaisesRegex(Invalid, "relation conflicts"):
                check_records([draft], self.sources, building=True)
        draft = self.draft(1)
        draft["evidence_snippet"] = "Coating B did not significantly increase surface reflectance at 45° incidence."
        with self.assertRaisesRegex(Invalid, "polarity conflicts"):
            check_records([draft], building=True)
        draft = self.draft(1)
        draft["evidence_snippet"] = "Coating B increased surface"
        draft["additional_evidence"] = [{"evidence_snippet": "reflectance at 45° incidence.",
                                         "evidence_location": {"source_id": "other", "page": 1}}]
        with self.assertRaisesRegex(Invalid, "lacks assertion object"):
            check_records([draft], building=True)
        draft = self.draft(1)
        draft["assertion"].update(subject="Coating 25", evidence_terms={"subject": "Coating B"})
        with self.assertRaisesRegex(Invalid, "quantities conflict"):
            check_records([draft], self.sources, building=True)

    def test_rdf_syntax_rejects_bad_tokens_and_delimiters(self):
        trig = (EXAMPLES / "sample_nanopubs_20_trig.txt").read_text(encoding="utf-8")
        defects = [
            trig.replace("@prefix np:", "@prefix missing:", 1),
            trig.replace(" np:hasAssertion ", " unused:hasAssertion ", 1),
            trig.replace(" .\n}", " ,\n}", 1),
            trig.replace(" .\n}", "\n}", 1),
            trig.replace(" .\n}", " ;\n}", 1),
            trig.replace(" {\n", " (\n", 1),
            trig.replace('"降低"', '"降低', 1) + '"\n',
            trig.replace(" np:hasAssertion", "\u00a0np:hasAssertion", 1),
            trig.rstrip()[:-1],
        ]
        for malformed in defects:
            with self.subTest(defect=len(malformed) - len(trig)):
                with self.assertRaises(Invalid):
                    verify_export(malformed, "trig", self.graphs)
        ttl = '@prefix ex: <https://example.org/> .\nex:s ex:p "x", "y" ; ex:q ex:o .\n'
        self.assertEqual(len(Parser(ttl).parse("turtle")), 3)
        with self.assertRaises(Invalid):
            Parser(ttl.replace(', "y"', ",")).parse("turtle")
        with self.assertRaises(Invalid):
            Parser(ttl.replace("ex:s ", "ex:-s ")).parse("turtle")

    def test_rdf_semantic_tampering_and_missing_graph_are_rejected(self):
        changed = dict(self.graphs)
        changed.pop(next(iter(changed)))
        with self.assertRaisesRegex(Invalid, "four named graphs"):
            verify_export(to_jsonld(changed), "jsonld", self.graphs)
        trig = to_rdf_text(self.graphs, "trig").replace("出口浊度", "历史温度", 1)
        with self.assertRaisesRegex(Invalid, "triples differ"):
            verify_export(trig, "trig", self.graphs)

    def test_case_id_contract_types_and_artifact_requirements(self):
        case = {"case_id": "single", "output_contract": {
            "schema": {"type": "object", "required": ["stats"], "properties": {
                "stats": {"type": "object", "required": ["retained"], "properties": {"retained": "integer"}}
            }}, "required_fields": ["review.state"], "formats": ["JSON-LD"]
        }}
        result = {"case_id": "different", "status": "success", "boundaries": [],
                  "nanopubs": self.sample[:1], "stats": {"retained": 1}, "review": {"state": "checked"}}
        case_path = self.write_json("case.json", case)
        for updates, expected in [
            ({}, "case_id differs"),
            ({"case_id": "single", "stats": {}}, "missing field: retained"),
            ({"case_id": "single", "stats": {"retained": True}}, "must be integer"),
            ({"case_id": "single", "review": {}}, "missing field: review.state"),
            ({"case_id": "single"}, "missing requested export formats"),
            ({"case_id": "single", "artifacts": {"jsonld": "../outside.jsonld"}}, "invalid relative artifact path"),
        ]:
            with self.subTest(expected=expected):
                result_path = self.write_json("result.json", {**result, **updates})
                error = self.cli("verify_nanopub.py", "--case", case_path, "--result", result_path,
                                 "--source", EXAMPLES / "synthetic_source.json", success=False)
                self.assertIn(expected, error)

    def test_scan_without_text_layer_degrades_honestly(self):
        source = self.write_json("scan.json", {"status": "unreadable", "segments": [],
                                              "reason": "Scanned PDF has no text layer; OCR unavailable."})
        claims = self.write_json("claims.json", [])
        self.cli("nanopub_builder.py", claims, "--source", source, "--out-dir", self.temp)
        case_path = self.write_json("case.json", {"case_id": "scan-example", "output_contract": {
            "formats": ["TriG", "JSON-LD"], "required_fields": ["nanopubs", "status", "reason", "boundaries"]
        }})
        result = {"case_id": "scan-example", "status": "unable", "nanopubs": [],
                  "reason": "No reliable text layer or OCR.", "boundaries": ["Page images need human transcription."],
                  "artifacts": {"trig": "nanopubs.trig", "jsonld": "nanopubs.jsonld"}}
        result_path = self.write_json("result.json", result)
        report = self.cli("verify_nanopub.py", "--case", case_path, "--result", result_path, "--source", source)
        self.assertEqual((report["status"], report["nanopubs"]), ("unable", 0))
        self.assertEqual(report["exports_checked"], ["jsonld", "trig"])
        claims = self.write_json("claims.json", self.sample[:1])
        error = self.cli("nanopub_builder.py", claims, "--source", source, "--out-dir", self.temp, success=False)
        self.assertIn("no text layer", error)

    def test_status_requires_source_limitations_and_each_missing_metadata_field(self):
        case = self.write_json("case.json", {"case_id": "review", "output_contract": {}})
        source_path = EXAMPLES / "synthetic_source.json"
        draft = self.draft()
        draft["provenance"].update(authors=None, year=None)
        records, _, _ = check_records([draft], self.sources, building=True)
        result = {"case_id": "review", "status": "success", "nanopubs": records, "boundaries": ["作者未报告"]}
        path = self.write_json("result.json", result)
        error = self.cli("verify_nanopub.py", "--case", case, "--result", path, "--source", source_path, success=False)
        self.assertIn("metadata year", error)
        result.update(nanopubs=self.sample[:1], boundaries=[])
        self.write_json("result.json", result)
        error = self.cli("verify_nanopub.py", "--case", case, "--result", path, success=False)
        self.assertIn("source verification without --source", error)
        source = self.write_json("partial.json", {"status": "partial", "segments": self.sources.segments[:1],
                                                  "reason": "Only the first segment is available."})
        error = self.cli("verify_nanopub.py", "--case", case, "--result", path, "--source", source, success=False)
        self.assertIn("success would overstate coverage", error)
        result.update(status="partial", reason="Missing other pages", nanopubs=records,
                      boundaries=["作者和年份未报告。可人工接管其余页。"])
        self.write_json("result.json", result)
        self.assertEqual(self.cli("verify_nanopub.py", "--case", case, "--result", path,
                                  "--source", source)["status"], "partial")

    def test_schema_types_counts_and_optional_nested_fields(self):
        base = {"case_id": "contract", "status": "success", "nanopubs": self.sample[:1],
                "boundaries": ["Verified against source pages; no text manifest."],
                "stats": {"flag": 1}}
        for case_fields, error in (
            ({"schema": {"properties": {"stats": {"const": {"flag": True}}}}}, "contract constant"),
            ({"schema": {"properties": {"stats": {"enum": [{"flag": True}]}}}}, "contract enum"),
            ({"schema": {"properties": {"stats": {"additionalProperties": {"type": "boolean"}}}}},
             "must have type"),
            ({"schema": {"properties": {"nanopubs": {"maxItems": 0}}}}, "violates maxItems"),
            ({"schema": {"required": ["stats.flag"]}}, "missing field: stats.flag"),
            ({"fields": [{"name": "stats.flag", "required": False, "type": "boolean"}]}, "must have type"),
            ({"fields": {"stats.flag": {"required": False, "type": "boolean"}}}, "must have type"),
        ):
            with self.subTest(case_fields=case_fields):
                case = self.write_json("case.json", {"case_id": "contract", "output_contract": case_fields})
                path = self.write_json("result.json", base)
                message = self.cli("verify_nanopub.py", "--case", case, "--result", path, success=False)
                self.assertIn(error, message)
        with self.assertRaisesRegex(Invalid, "finite range"):
            parse_json('{"bad":1e999}')

    def test_export_must_stay_in_result_directory(self):
        case = self.write_json("case.json", {"case_id": "export", "output_contract": {"formats": ["TriG"]}})
        folder = self.temp / "output"
        folder.mkdir()
        result = self.write_json("output/result.json", {"case_id": "export", "status": "success",
            "nanopubs": self.sample[:1], "boundaries": ["Verified against source pages; no text manifest."]})
        trig = self.temp / "outside.trig"
        trig.write_text(to_rdf_text(dataset(self.sample[:1]), "trig"), encoding="utf-8")
        error = self.cli("verify_nanopub.py", "--case", case, "--result", result, "--trig", trig, success=False)
        self.assertIn("artifact escapes result directory", error)
    def test_empty_plain_text_layer_cannot_support_a_claim(self):
        path = self.temp / "empty.txt"
        path.write_text(" \n\f", encoding="utf-8")
        sources = Sources(path)
        self.assertEqual(sources.status, "unreadable")
        with self.assertRaisesRegex(Invalid, "no readable text layer"):
            check_records(self.sample[:1], sources)


if __name__ == "__main__":
    unittest.main(verbosity=2)
