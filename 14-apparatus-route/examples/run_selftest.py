#!/usr/bin/env python3
"""Exercise the Harbor route workflow with synthetic inputs and real renderers when available."""

from __future__ import annotations

import copy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from route_audit import audit_route
from route_common import indexed_ids, parse_svg, read_json, sha256_file, validate_output_contract, write_json
from route_edit import svg_fingerprints
from route_exports import probe_environment, render_svg
from route_sources import Evidence


def make_pdf(path, pages):
    """Write a minimal PDF fixture with plain ASCII page text."""
    objects = {1: "<< /Type /Catalog /Pages 2 0 R >>",
               2: f"<< /Type /Pages /Count {len(pages)} /Kids [{' '.join(f'{4+2*i} 0 R' for i in range(len(pages)))}] >>",
               3: "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}
    for i, text in enumerate(pages):
        page = 4+2*i
        stream = f"BT /F1 12 Tf 32 120 Td ({text}) Tj ET"
        objects[page] = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 350 170] /Resources << /Font << /F1 3 0 R >> >> /Contents {page+1} 0 R >>"
        objects[page+1] = f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream"
    doc = bytearray(b"%PDF-1.4\n")
    xref = [b"0000000000 65535 f \n"]
    for number, obj in objects.items():
        xref.append(f"{len(doc):010} 00000 n \n".encode("ascii"))
        doc.extend(f"{number} 0 obj\n{obj}\nendobj\n".encode("ascii"))
    offset = len(doc)
    doc.extend(f"xref\n0 {len(xref)}\n".encode("ascii")+b"".join(xref))
    doc.extend(f"trailer\n<< /Size {len(xref)} /Root 1 0 R >>\nstartxref\n{offset}\n%%EOF\n".encode("ascii"))
    path.write_bytes(doc)


class ApparatusRouteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="apparatus-route-test-")
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.inputs, self.output = self.temp/"input", self.temp/"output"
        self.inputs.mkdir()
        self.output.mkdir()
        self.svg, self.result = self.output/"apparatus_route.svg", self.output/"result.json"
        for name in ("case.json", "task.md", "protocol.md", "route_spec.json", "external_protocol.md", "external_edits.json"):
            shutil.copyfile(EXAMPLES/name, self.inputs/name)
        self.external_svg = self.inputs/"external_route.svg"
        shutil.copyfile(EXAMPLES/"external_route_svg.txt", self.external_svg)

    def cli(self, script, *args, okay=True):
        run = subprocess.run([sys.executable, str(SCRIPTS/script), *map(str, args)],
                             capture_output=True, encoding="utf-8", timeout=120, check=False)
        if okay:
            self.assertEqual(run.returncode, 0, run.stdout+run.stderr)
        return run

    def build(self, spec=None, *, render=False, okay=True, resources=None):
        spec_path = self.inputs/"route_spec.json"
        if spec is not None:
            spec_path = self.temp/"spec.json"
            write_json(spec_path, spec)
        flags = ["--render", "--dpi", "120"] if render else []
        if resources is not None:
            flags.extend(["--resources", resources])
        return self.cli("route_builder.py", "build", "--input-dir", self.inputs, "--spec", spec_path,
                        "--svg", self.svg, "--result", self.result, *flags, okay=okay)

    def edit(self, spec=None, *, source=None, baseline=None, render=False, okay=True):
        edits = self.inputs/"external_edits.json"
        if spec is not None:
            edits = self.temp/"edits.json"
            write_json(edits, spec)
        options = ["--render", "--dpi", "120"] if render else []
        if baseline is not None:
            options += ["--source-result", baseline]
        return self.cli("route_builder.py", "edit", "--input-dir", self.inputs, "--edits", edits,
                        "--source-svg", source or self.external_svg, "--svg", self.svg,
                        "--result", self.result, *options, okay=okay)

    def audit(self, **options):
        return audit_route(self.inputs, self.svg, self.result, **options)

    def spec(self):
        return read_json(self.inputs/"route_spec.json")

    def assert_report(self, code, *, field="issues", **options):
        report = self.audit(**options)
        self.assertIn(code, {item["code"] for item in report[field]}, report)
        return report

    def render_parity(self, report):
        data = read_json(self.result)
        if {"png", "pdf"}.issubset(data["exports"]):
            self.assertEqual(report["status"], "passed", report)
            for check in ("freshness", "pdf_png_parity", "svg_pdf_parity"):
                self.assertEqual(report["export_checks"][check], "passed", report)
            self.assertEqual(data["run_status"]["status"], "success")
            return True
        self.assertFalse(os.getenv("ROUTE_REQUIRE_REAL_EXPORTS"), data["render_report"])
        self.assertEqual(data["run_status"]["status"], "partial", data["render_report"])
        self.assertIn("missing_export_pair", {item["code"] for item in report["warnings"]})
        return False

    def test_probe_and_real_export_parity(self):
        resources = self.inputs/"environment"/"resources.yaml"
        resources.parent.mkdir()
        resources.write_text("# fitz mentioned only as a comment\nresources:\n- scientific-python\n- pdftoppm\n- cairosvg\n", encoding="utf-8")
        self.cli("route_builder.py", "probe", "--input-dir", self.inputs, "--output", self.result)
        probe = read_json(self.result)["environment_probe"]
        self.assertEqual(probe["resources_manifest"]["declared_resources"], ["cairosvg", "pdftoppm", "scientific-python"])
        self.assertEqual(probe["resources_manifest"]["sha256"], sha256_file(resources))
        self.assertTrue({"rsvg-convert", "inkscape", "soffice", "pdftoppm"} <= probe["commands"].keys())
        self.assertTrue({"cairosvg", "PIL", "reportlab", "pypdf"} <= probe["python_modules"].keys())
        self.build(render=True, resources=resources)
        self.render_parity(self.audit(resources=resources))

    def test_unavailable_renderer_leaves_only_the_real_svg(self):
        self.build()
        env = probe_environment(self.inputs)
        for section in ("commands", "python_modules"):
            env[section] = dict.fromkeys(env[section], False)
        png, pdf = self.svg.with_suffix(".png"), self.svg.with_suffix(".pdf")
        report = render_svg(self.svg, png, pdf, 120, env)
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["artifacts"], {})
        self.assertTrue(self.svg.is_file())
        self.assertFalse(png.exists() or pdf.exists())

    def test_unknown_endpoint_is_rejected_by_builder_and_audit(self):
        spec = self.spec()
        spec["flows"][0]["target"] = "missing-unit"
        run = self.build(spec, okay=False)
        self.assertEqual(run.returncode, 2)
        self.assertIn("unresolved_flow_endpoint", run.stderr)
        self.assertFalse(self.svg.exists())
        self.assertFalse(self.result.exists())
        self.build()
        data = read_json(self.result)
        data["flow_manifest"][0]["target"] = "missing-unit"
        write_json(self.result, data)
        self.assert_report("unresolved_flow_endpoint")

    def test_missing_stream_type_is_explicit_in_svg_and_result(self):
        spec = self.spec()
        del spec["flows"][2]["stream_type"]
        self.build(spec)
        result = read_json(self.result)
        flow = next(f for f in result["flow_manifest"] if f["id"] == "f3")
        self.assertEqual(flow["stream_type"], "unspecified")
        self.assertEqual(indexed_ids(parse_svg(self.svg))["flow-f3"].get("data-stream"), "unspecified")
        self.assertIn("stream_type_unspecified", {u["code"] for u in result["uncertainties"]})
        self.assertEqual(result["run_status"]["status"], "partial")
        report = self.assert_report("stream_type_unspecified", field="warnings")
        self.assertEqual(report["issues"], [], report)

    def test_distinct_ports_and_arrow_direction_are_audited(self):
        self.build()
        root = parse_svg(self.svg)
        ids = indexed_ids(root)
        glyphs = {node.get("data-port-kind") for node in root.iter() if node.get("data-port-kind")}
        self.assertEqual(glyphs, {"inlet", "outlet", "recycle", "signal", "purge"})
        self.assertEqual(ids["flow-f1"].get("data-port-from"), "main-out")
        line = ids["line-f1"]
        line.set("points", " ".join(reversed(line.get("points").split())))
        ids["legend-stream-feed"].set("stroke-dasharray", "4,3")
        ET.ElementTree(root).write(self.svg, encoding="utf-8")
        self.assert_report("flow_geometry_port_mismatch")
        self.assert_report("stream_style_mismatch")

    def test_step_order_follows_actual_protocol_and_covers_numbered_steps(self):
        self.build()
        source = self.inputs/"protocol.md"
        lines = source.read_text(encoding="utf-8").splitlines()
        lines[2], lines[3] = lines[3], lines[2]
        lines.insert(8, "Step 6: Record the unrepresented observation.")
        source.write_text("\n".join(lines)+"\n", encoding="utf-8")
        self.assert_report("source_sequence_mismatch")
        self.assert_report("source_step_omitted")
        result = read_json(self.result)
        result["main_sequence"] = result["main_sequence"][1:]
        write_json(self.result, result)
        self.assert_report("main_sequence_mismatch")
        spec = self.spec()
        spec["units"][0]["step_num"], spec["units"][1]["step_num"] = 2, 1
        self.build(spec)
        self.assert_report("source_step_number_mismatch")
        self.assert_report("step_order_inverted")
        lines[2], lines[3] = lines[3], lines[2]
        source.write_text("\n".join(lines)+"\n", encoding="utf-8")
        spec = self.spec()
        for unit in spec["units"]:
            if "step_num" in unit:
                unit["source_locator"] = {"line": unit["step_num"]+2}
        self.build(spec)
        self.assert_report("source_step_omitted")
        spec["protocol_sections"] = [{"source_file": "protocol.md", "source_locator": {"line_start": 3, "line_end": 7}}]
        self.build(spec)
        self.assertEqual(self.audit()["issues"], [])

    def test_main_branch_recycle_and_termination_semantics(self):
        protocol = (
            "Step 1: Supply enters Splitter.\n"
            "Step 2: Splitter sends product to Receiver and an aliquot to Sampling Valve. Sampling Valve feeds Receiver. Excess returns to Supply.\n"
            "Step 3: Receiver closes at cutoff.\n"
        )
        (self.inputs/"sequence.md").write_text(protocol, encoding="utf-8")
        def unit(uid, x, y, quote, **fields):
            return dict(id=uid, label=uid.title(), x=x, y=y, source_file="sequence.md", quote=quote, **fields)
        def flow(fid, src, dst, stream, quote):
            return dict(id=fid, source=src, target=dst, stream_type=stream, source_file="sequence.md", quote=quote)
        spec = {
            "diagram_mode": "route",
            "units": [
                unit("supply", 50, 125, "Supply enters Splitter.", step_num=1),
                unit("splitter", 315, 125, "Splitter sends product to Receiver", step_num=2),
                unit("receiver", 600, 125, "Receiver closes at cutoff.", step_num=3,
                     terminal=True, termination_condition="at cutoff"),
                unit("sampling", 315, 250, "an aliquot to Sampling Valve", step_role="branch"),
            ],
            "flows": [
                flow("main1", "supply", "splitter", "step", "Supply enters Splitter."),
                flow("main2", "splitter", "receiver", "step", "Splitter sends product to Receiver"),
                flow("branch", "splitter", "sampling", "branch", "an aliquot to Sampling Valve"),
                flow("merge", "sampling", "receiver", "step", "Sampling Valve feeds Receiver."),
                flow("return", "splitter", "supply", "recycle", "Excess returns to Supply."),
            ],
        }
        self.build(spec)
        positive = self.audit()
        self.assertEqual(positive["issues"], [], positive)
        bad = copy.deepcopy(spec)
        bad["flows"] = [f for f in bad["flows"] if f["id"] not in {"main2", "merge"}]
        bad["flows"][-1].update(source="sampling", target="receiver")
        bad["units"][1]["terminal"] = True
        self.build(bad)
        report = self.audit()
        codes = {item["code"] for item in report["issues"]}
        self.assertTrue({"main_sequence_disconnected", "branch_without_split", "branch_without_merge_or_termination",
                         "recycle_without_forward_path", "terminal_has_outgoing_flow", "unmarked_termination"} <= codes, report)

    def test_quote_and_parameter_scopes_do_not_search_other_sources(self):
        body = (self.inputs/"protocol.md").read_text(encoding="utf-8")
        (self.inputs/"decoy.md").write_text(body+"\n999 mL/min\n", encoding="utf-8")
        spec = self.spec()
        spec["units"][0]["params"] = "999 mL/min"
        spec["units"][1]["source_file"] = "missing.md"
        spec["flows"][0]["source_locator"] = {"line": 4}
        self.build(spec)
        self.assert_report("untraced_parameter_unit")
        self.assert_report("source_file_unreadable")
        self.assert_report("quote_not_in_source")
        spec = self.spec()
        spec["units"][0]["params"] = "5 mL/min"
        self.build(spec)
        self.assert_report("untraced_parameter_unit")

    def test_pdf_quotes_and_parameters_require_the_correct_page(self):
        make_pdf(self.inputs/"protocol.pdf", ["Pressure is 0.4 MPa.", "Flow is 5 mL/min."])
        environment = probe_environment(self.inputs)
        if not (environment["python_modules"]["pypdf"] or environment["commands"]["pdftotext"]):
            warnings = []
            Evidence(self.inputs, [], warnings).locate({"source_file": "protocol.pdf", "source_page": 1, "quote": "Pressure"}, "pdf")
            self.assertEqual(warnings[0]["code"], "source_text_unavailable")
            return
        modes = [False, True] if environment["python_modules"]["pypdf"] and environment["commands"]["pdftotext"] else [False]
        for fallback in modes:
            with self.subTest(force_pdftotext=fallback), patch.dict(sys.modules, {"pypdf": None} if fallback else {}):
                issues, warnings = [], []
                evidence = Evidence(self.inputs, issues, warnings)
                record = {"source_file": "protocol.pdf", "source_page": 2, "quote": "Flow is 5 mL/min."}
                place = evidence.locate(record, "flow")
                self.assertEqual(place["page"], 2, (issues, warnings))
                evidence.verify_values("5 mL/min", place, "flow")
                self.assertFalse(issues)
                evidence.verify_values("0.4 MPa", place, "flow")
                evidence.locate({**record, "source_page": 1}, "wrong-page")
                evidence.locate({"source_file": "protocol.pdf", "quote": "Pressure"}, "no-page")
                self.assertEqual({i["code"] for i in issues}, {"untraced_parameter_unit", "quote_not_in_source", "pdf_page_required"})

    def test_recursive_contract_checks_case_nested_keys_and_types(self):
        case = read_json(self.inputs/"case.json")
        case["output_contract"]["required_files"].append("result.json")
        case["output_contract"]["schema"] = {
            "type": "object", "required": ["details", "audit_summary"], "properties": {
                "details": {"$ref": "#/$defs/details"},
                "audit_summary": {"type": "object", "required": ["steps_checked"],
                                  "properties": {"steps_checked": {"type": "integer"}}},
            },
            "$defs": {"details": {"type": "object", "required": ["records", "approved"],
                      "properties": {"records": {"type": "array", "items": {"type": "object", "required": ["x", "tag"],
                                     "properties": {"x": {"type": "number"}, "tag": {"type": "string"}}}},
                                     "approved": {"type": "boolean"}}}},
        }
        write_json(self.inputs/"case.json", case)
        spec = self.spec()
        spec["contract_fields"] = {"details": {"records": [{"x": 1.5, "tag": "sample"}], "approved": True}}
        self.build(spec)
        self.assertFalse(self.audit()["issues"])
        result = read_json(self.result)
        result["case_id"] = "wrong"
        result["details"] = {"records": [{"x": True}], "approved": 1}
        write_json(self.result, result)
        report = self.audit()
        codes = {(i["code"], i.get("field")) for i in report["issues"]}
        self.assertTrue({("case_id_mismatch", None), ("missing_contract_field", "details.records[0].tag"),
                         ("contract_type_error", "details.records[0].x"), ("contract_type_error", "details.approved")} <= codes, report)
        outside = self.temp/"output-neighbor"
        outside.mkdir()
        (outside/"artifact.svg").touch()
        escaping = {"case_id": "s", "output_contract": {"required_files": ["../output-neighbor/artifact.svg"]}}
        self.assertEqual(validate_output_contract(escaping, escaping, self.output)[0]["code"], "missing_contract_file")

    def test_external_structural_edits_preserve_untouched_elements(self):
        source = self.external_svg
        untouched = {"vendor-annotations", "scale-note", "banner-fill", "external-title", "vendor-definitions",
                     "bench-collector", "collector-mouth", "paper", "vendor-key-arrow"}
        before = svg_fingerprints(parse_svg(source))
        self.edit(render=True)
        edited = read_json(self.result)
        self.render_parity(self.audit(source_svg=source))
        after = svg_fingerprints(parse_svg(self.svg))
        self.assertTrue(untouched <= edited["edit_diff"]["preserved_elements"].keys(), edited["edit_diff"])
        self.assertEqual({eid: before[eid] for eid in untouched}, {eid: after[eid] for eid in untouched})
        self.assertEqual(edited["edit_diff"]["before_sha256"], sha256_file(source))
        self.assertEqual(edited["edit_diff"]["after_sha256"], sha256_file(self.svg))
        self.assertEqual(edited["edit_diff"]["change_count"], 9)
        ids = indexed_ids(parse_svg(self.svg))
        self.assertEqual(ids["bench-feed-value"].text, "4 mL/min")
        self.assertEqual(ids["bench-feed-nozzle"].get("data-port-label"), "Sample outlet")
        self.assertEqual(ids["bench-feed-nozzle-caption"].text, "Sample outlet")
        self.assertEqual(ids["pipe-east-caption"].text, "Sample transfer")
        self.assertEqual(ids["pipe-east"].get("data-target"), "gauge")
        self.assertNotIn("retired-gauge", ids)
        self.assertIn("unit-display", ids)
        baseline = self.temp/"baseline.json"
        shutil.copyfile(self.result, baseline)
        previous = self.temp/"edited.svg"
        shutil.copyfile(self.svg, previous)
        self.edit({"layers": {"units": "vendor-equipment", "flows": "vendor-pipes", "legend": "vendor-legend"},
                   "operations": [{"op": "remove_flow", "flow_id": "signal"}, {"op": "remove_unit", "unit_id": "display"},
                                  {"op": "update_text", "target_id": "scale-caption", "new_text": "Revised reference"}]},
                  source=previous, baseline=baseline, render=True)
        self.render_parity(self.audit(source_svg=previous))
        result = read_json(self.result)
        self.assertEqual(len(result["unit_manifest"]), 3)
        self.assertEqual(len(result["flow_manifest"]), 2)
        self.assertEqual(indexed_ids(parse_svg(self.svg))["scale-caption"].text, "Revised reference")

    def test_invalid_edits_are_rejected_without_overwriting_output(self):
        self.edit()
        before = sha256_file(self.svg), sha256_file(self.result)
        spec = read_json(self.inputs/"external_edits.json")
        for invalid in ({"op": "invented", "target_id": "external-title"},
                        {"op": "relabel_port", "unit_id": "feed", "port_id": "nonexistent", "label": "Missing"},
                        {"op": "update_text", "target_id": "paper", "new_text": "Not editable text"},
                        {"op": "update_text", "target_id": "external-title", "new_text": "Protected layer change"},
                        {"op": "remove_unit", "unit_id": "collector"}):
            with self.subTest(op=invalid["op"]):
                attempted = {**spec, "operations": [*spec["operations"], invalid]}
                run = self.edit(attempted, okay=False)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertNotEqual(run.stderr, "")
                self.assertEqual((sha256_file(self.svg), sha256_file(self.result)), before)

    def test_edited_exports_detect_stale_and_mismatched_content(self):
        self.build(render=True)
        if not self.render_parity(self.audit()):
            return
        earlier = read_json(self.result)
        previous = {fmt: (self.output/earlier["exports"][fmt]).read_bytes() for fmt in ("png", "pdf")}
        self.edit({"operations": [{"op": "update_text", "target_id": "diagram-subtitle", "new_text": "Edited operating sequence"}]},
                  source=self.svg, baseline=self.result, render=True)
        latest = read_json(self.result)
        self.assertTrue(self.render_parity(self.audit()))
        self.assertNotEqual(latest["render_report"]["svg_sha256"], earlier["render_report"]["svg_sha256"])
        for fmt in ("png", "pdf"):
            path = self.output/latest["exports"][fmt]
            path.write_bytes(previous[fmt])
        self.assert_report("stale_export")
        latest["render_report"]["artifacts"] = {fmt: sha256_file(self.output/latest["exports"][fmt]) for fmt in ("png", "pdf")}
        write_json(self.result, latest)
        self.assert_report("export_parity_mismatch")


if __name__ == "__main__":
    unittest.main(verbosity=2)
