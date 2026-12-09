#!/usr/bin/env python3
"""Exercise the Harbor figure contract using synthetic attachments and real previews."""

from __future__ import annotations

import copy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from ga_audit import audit_ga
from ga_common import element_index, parse_svg, read_json, sha256, write_json
from ga_contract import validate_output_contract
from ga_sources import evidence_issues


class GraphicalAbstractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="sci-ga-test-")
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.input = self.tmp / "input"
        self.output = self.tmp / "output"
        self.input.mkdir()
        self.output.mkdir()
        for name in ("case.json", "task.md", "paper_summary.md", "ga_spec.json"):
            shutil.copy2(EXAMPLES / name, self.input / name)
        self.spec = self.input / "ga_spec.json"
        self.svg = self.output / "graphical_abstract.svg"
        self.result = self.output / "result.json"

    def cli(self, mode, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / "ga_builder.py"), mode, "--input-dir",
                               str(self.input), *map(str, args)], capture_output=True, text=True, encoding="utf-8")

    def build(self, model=None, *, render=False, spec=True, check=True):
        if model is not None:
            write_json(self.spec, model)
        args = ["--spec", self.spec] if spec else []
        run = self.cli("build", *args, "--svg", self.svg, "--result", self.result, "--dpi", 144,
                       *(["--render"] if render else []))
        if check:
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run, read_json(self.result)

    def edit(self, operations, *, source=None, render=False, check=True, **extra):
        edits = self.tmp / "edits.json"
        write_json(edits, {"operations": operations, **extra})
        run = self.cli("edit", "--source-svg", source or self.svg, "--edits", edits, "--svg", self.svg,
                       "--result", self.result, "--dpi", 144, *(["--render"] if render else []))
        if check:
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run, read_json(self.result)

    def audit(self):
        return audit_ga(self.input, self.svg, self.result)

    def assert_audit_pass(self):
        report = self.audit()
        self.assertEqual(report["status"], "passed", report)

    def test_probe_and_real_export_parity(self):
        manifest = self.tmp / "environment" / "resources.yaml"
        manifest.parent.mkdir()
        manifest.write_text("tools:\n  - soffice\n  - pdftoppm\n  - PIL\n", encoding="utf-8")
        run = self.cli("probe", "--output", self.result, "--probe-out", self.tmp / "probe.json")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(read_json(self.result)["environment_probe"]["resources"]["mentions"], ["PIL", "pdftoppm", "soffice"])
        _, result = self.build(render=True)
        self.assertEqual(result["run_status"]["status"], "success", result["render_report"])
        self.assertEqual(set(result["exports"]), {"svg", "png", "pdf"})
        report = result["render_report"]
        self.assertEqual(report["artifacts"]["pdf"]["pages"], 1)
        self.assertEqual(report["artifacts"]["png"]["size_px"][0], 1800)
        self.assertTrue(all(abs(value - 144) < 2 for value in report["artifacts"]["png"]["density_dpi"]))
        self.assertEqual(report["svg_pdf_text"]["status"], "verified")
        self.assertEqual(report["svg_pdf_colors"]["status"], "verified")
        self.assert_audit_pass()

    def test_missing_empty_and_incomplete_spec(self):
        _, result = self.build(spec=False, check=False)
        self.assertEqual(result["run_status"]["status"], "indeterminate")
        self.assertEqual(result["layout_issues"][0]["code"], "missing_spec")
        _, result = self.build({}, check=False)
        self.assertEqual(result["run_status"]["status"], "indeterminate")
        self.assertFalse(self.svg.exists())
        model = read_json(EXAMPLES / "ga_spec.json")
        model["panels"][-1]["points"] = []
        run, result = self.build(model, check=False)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(result["run_status"]["status"], "partial")
        self.assertIn("conclusion", result["layout_issues"][0]["message"])
        self.assertFalse(result["exports"])
        self.assertFalse(self.svg.exists())

    def test_dynamic_reflow_and_explicit_overflow(self):
        model = read_json(self.spec)
        points = model["panels"][0]["points"]
        for i in range(6):
            points.append({**points[0], "text": f"Observation {i} about light penetration, under controlled illumination "
                           "with optical characterization retained in the source appendix"})
        self.build(model)
        index = element_index(parse_svg(self.svg.read_bytes()))
        self.assertIn("pt-problem-7", index)
        self.assertIn("appendix", ET.tostring(index["pt-problem-7"], encoding="unicode"))
        self.assertGreater(int(index["rect-panel-problem"].get("height")), 320)
        self.assert_audit_pass()
        before = self.svg.read_bytes()
        model["height"] = 460
        run, result = self.build(model, check=False)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(result["layout_issues"][0]["code"], "canvas_overflow")
        self.assertEqual(self.svg.read_bytes(), before)
        self.assertFalse(result["exports"])

    def test_signed_zero_mixed_unit_and_multiple_metric_groups(self):
        model = read_json(self.spec)
        numbers = self.input / "data.txt"
        numbers.write_text("Net values at 25 °C: minus -8 mV; zero 0 mV; plus +4 mV; mass 26 mg.\n", encoding="utf-8")
        metrics = model["panels"][2]["metrics"]
        for ident, name, value, unit, quote in (
            ("negative", "Negative", -8, "mV", "-8 mV"),
            ("zero", "Zero", 0, "mV", "0 mV"),
            ("positive", "Positive", 4, "mV", "+4 mV"),
            ("mass", "Mass", 26, "mg", "26 mg"),
        ):
            metrics.append({"id": ident, "label": name, "value": value, "unit": unit, "condition": "25 °C",
                            "condition_quote": "at 25 °C", "source_file": "data.txt", "quote": quote})
        _, result = self.build(model)
        self.assertEqual(len(result["panel_mapping"][2]["metric_ids"]), 6)
        ids = element_index(parse_svg(self.svg.read_bytes()))
        bar = lambda key: float(ids[key].get("width"))
        zero = lambda key: float(ids[key].get("x1"))
        self.assertEqual(bar("metric-zero-bar"), 0)
        self.assertAlmostEqual(bar("metric-negative-bar"), 2 * bar("metric-positive-bar"))
        self.assertAlmostEqual(zero("metric-negative-zero"), zero("metric-positive-zero"))
        self.assertAlmostEqual(float(ids["metric-negative-bar"].get("x")) + bar("metric-negative-bar"),
                               zero("metric-negative-zero"))
        self.assertLess(zero("metric-mass-zero"), zero("metric-zero-zero"))
        self.assert_audit_pass()

    def test_stage_science_legend_and_visual_marks_are_audited(self):
        model = read_json(self.spec)
        source = self.input / "paper_summary.md"
        with source.open("a", encoding="utf-8") as stream:
            stream.write("\nThe coated microchannel encloses a catalyst film inside its walls.\n")
        model["panels"][1]["entities"].append({"id": "film", "text": "Catalyst film", "source_file": source.name,
                                               "quote": "encloses a catalyst film"})
        model["relations"].append({"id": "containment", "kind": "contains", "from": "microchannel", "to": "film",
                                   "source_file": source.name, "quote": "encloses a catalyst film"})
        self.build(model)
        self.assert_audit_pass()
        root = parse_svg(self.svg.read_bytes())
        ids = element_index(root)
        for child in list(ids["panel-conclusion"]):
            if child.get("id", "").startswith("pt-"):
                ids["panel-conclusion"].remove(child)
        ids["ga-subtitle"].text = "A" * 140
        ids["relation-utilization-link"].set("marker-end", "")
        ids["relation-containment-to-shape"].set("x", "0")
        ids["hdr-panel-method"].set("fill", "#ffffff")
        ids["metric-results-0-badge"].set("style", "visibility: hidden")
        ids["metric-results-1-value-line-0"].text = "999 umol/g/h"
        self.svg.write_bytes(ET.tostring(root))
        result = read_json(self.result)
        result["provenance_records"][0]["value"] = 9999
        result["provenance_records"][0]["unit"] = "atm"
        write_json(self.result, result)
        codes = {issue["code"] for issue in self.audit()["issues"]}
        self.assertTrue({"missing_stage_content", "prose_wall_on_canvas", "invalid_directional_link",
                         "spatial_relation_mismatch", "legend_parity_mismatch", "missing_condition_badge",
                         "figure_text_mismatch", "untraced_metric_value", "stale_svg"} <= codes, codes)

    def test_source_file_numbers_and_tabular_units_stay_scoped(self):
        (self.input / "a.txt").write_text("At 25 °C the reading was 142 mg, then finished.\n", encoding="utf-8")
        (self.input / "b.txt").write_text("At 25 °C the reading was 42 mV.\n", encoding="utf-8")
        (self.input / "data.csv").write_text("id,Yield (mg),temp\nsample,7,25\ncontrol,5,25\n", encoding="utf-8")
        base = {"source_file": "a.txt", "quote": "the reading was 142 mg", "value": 142, "unit": "mg"}
        table = {"source_file": "data.csv", "quote": "sample,7,25", "value": 7, "unit": "mg",
                 "table_column": "Yield (mg)"}
        self.assertFalse(evidence_issues([base, table], self.input))
        invalid = [
            {**base, "source_file": "b.txt"}, {**base, "source_file": "missing.txt"}, {**base, "value": 42},
            {**base, "quote": "At 25 °C", "value": 142}, {**base, "unit": "mV"}, {**table, "value": 5},
        ]
        self.assertEqual([item["code"] for item in evidence_issues(invalid, self.input)],
                         ["quote_not_in_source", "source_unavailable", *(["untraced_metric_value"] * 4)])
        for value, unit, quote in ((42, "mg", "42 mg"), (142, "m", "142 m")):
            tampered = {**base, "value": value, "unit": unit, "quote": quote}
            self.assertEqual(evidence_issues([tampered], self.input)[0]["code"], "quote_not_in_source")
        self.assertEqual(evidence_issues([{**base, "source_file": "../output/result.json"}], self.input)[0]["code"],
                         "source_unavailable")

    def test_pdf_extraction_checks_requested_page(self):
        # A two-page PDF is generated in the temporary workspace using standard PDF primitives.
        contents = (b"BT /F1 14 Tf 20 120 Td (Reading 42 mV at 25 C) Tj ET",
                    b"BT /F1 14 Tf 20 120 Td (Reading -8 mV at 20 C) Tj ET")
        objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>"]
        for i in (5, 6):
            objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 250 160] /Resources "
                           f"<< /Font << /F1 7 0 R >> >> /Contents {i} 0 R >>".encode())
        for content in contents:
            objects.append(f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        raw = bytearray(b"%PDF-1.4\n")
        offsets = []
        for index, body in enumerate(objects, 1):
            offsets.append(len(raw))
            raw.extend(f"{index} 0 obj\n".encode() + body + b"\nendobj\n")
        xref = len(raw)
        raw.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
        for offset in offsets:
            raw.extend(f"{offset:010d} 00000 n \n".encode())
        raw.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
        (self.input / "paper.pdf").write_bytes(raw)
        metric = {"source_file": "paper.pdf", "source_ref": "page=2", "quote": "Reading -8 mV at 20 C",
                  "value": -8, "unit": "mV"}
        self.assertFalse(evidence_issues([metric], self.input))
        self.assertEqual(evidence_issues([{**metric, "page": 1}], self.input)[0]["code"], "quote_not_in_source")

    def test_nested_contract_checks_paths_keys_types_and_case_identity(self):
        row = {"type": "object", "required": ["value", "unit"],
               "properties": {"value": {"type": "number"}, "unit": {"type": "string"}}}
        science = {"type": "object", "required": ["rows"], "properties": {"rows": {"type": "array", "items": row}}}
        contract = {"required_files": ["graphical_abstract.svg"],
                    "schema": {"type": "object", "required": ["science"], "properties": {"science": science}}}
        case = {"case_id": "case-1", "output_contract": contract}
        write_json(self.input / "case.json", case)
        model = read_json(self.spec)
        model["contract_fields"] = {"science": {"rows": [{"value": 4, "unit": "mV"}]}}
        self.build(model)
        self.assert_audit_pass()
        bad = read_json(self.result)
        bad["case_id"] = "case-2"
        bad["science"]["rows"][0] = {"value": True}
        write_json(self.result, bad)
        issues = self.audit()["issues"]
        self.assertIn({"code": "missing_contract_field", "field": "$.science.rows[0].unit"}, issues)
        self.assertIn({"code": "contract_type_error", "field": "$.science.rows[0].value",
                       "expected": "number", "actual": "bool"}, issues)
        self.assertIn("case_id_mismatch", {item["code"] for item in issues})
        bad_case = copy.deepcopy(case)
        bad_case["output_contract"]["required_files"] = ["../input/case.json"]
        self.assertIn("missing_contract_file", {item["code"] for item in validate_output_contract(bad, bad_case, self.output)})

    def test_managed_edit_reflows_and_preserves_untouched_layers(self):
        self.build()
        root = parse_svg(self.svg.read_bytes())
        custom = ET.fromstring('<g xmlns="http://www.w3.org/2000/svg" id="custom"><!--author--><path d="M1 2 L3 4"/></g>')
        root.append(custom)
        self.svg.write_bytes(ET.tostring(root))
        point = {"id": "revised", "text": "Reactor has limited light penetration", "source_file": "paper_summary.md",
                 "quote": "severe light attenuation"}
        point2 = {**point, "id": "resistance", "text": "Mass transfer limits performance", "quote": "mass-transfer resistance"}
        source_digest = sha256(self.svg.read_bytes())
        _, result = self.edit([
            {"op": "update_text", "target_id": "ga-subtitle", "new_text": "Edited visual flow"},
            {"op": "update_metric", "target_id": "metric-results-1",
             "changes": {"value": 142, "label": "Replicated numerical label", "quote": "CO evolution rate reaches 142 umol/g/h"}},
            {"op": "update_condition", "target_id": "metric-results-1", "condition": "25 °C and 1 atm",
             "condition_quote": "at 25 °C and 1 atm"},
            {"op": "update_stage_points", "stage": "problem", "points": [point, point2]},
            {"op": "reorder_points", "stage": "problem", "order": ["resistance", "revised"]},
            {"op": "restyle_stage", "stage": "method", "attrs": {"header_fill": "#5a306b"}},
        ])
        self.assertEqual(result["edit_diff"]["before_sha256"], source_digest)
        self.assertEqual(result["edit_diff"]["after_sha256"], sha256(self.svg.read_bytes()))
        self.assertEqual(result["edit_diff"]["change_count"], 6)
        index = element_index(parse_svg(self.svg.read_bytes()))
        self.assertEqual(ET.tostring(index["custom"]), ET.tostring(custom))
        self.assertEqual(index["hdr-panel-method"].get("fill"), index["legend-stage-method"].get("fill"))
        self.assertLess(float(index["pt-resistance-text-line-0"].get("y")), float(index["pt-revised-text-line-0"].get("y")))
        self.assert_audit_pass()

    def test_external_svg_edits_are_targeted_and_unknown_ops_fail(self):
        source = self.tmp / "external.svg"
        source.write_text("""<svg xmlns="http://www.w3.org/2000/svg" xmlns:editor="urn:editor" width="500" height="350">
          <defs id="source-defs"><linearGradient id="gradient"><stop offset="0" stop-color="blue"/></linearGradient></defs>
          <g id="untouched" editor:label="Original"><rect x="3" y="3" width="50" height="50" fill="url(#gradient)"/></g>
          <g id="chart"><rect id="bar" x="150" y="70" width="70" height="10"/><text id="metric-text" x="12" y="65">Old</text>
          <text id="badge-text" x="12" y="110">Old condition</text><text id="point" x="10" y="140"><tspan id="point-run">Old point</tspan></text>
          </g></svg>""", encoding="utf-8")
        old = element_index(parse_svg(source.read_bytes()))
        _, result = self.edit([
            {"op": "update_metric", "target_id": "metric-text", "bar_id": "bar", "condition_id": "badge-text",
             "zero_x": 150, "pixels_per_unit": 9, "changes": {"value": -3, "unit": "mV", "label": "Net",
                                                             "condition": "25 °C"}},
            {"op": "update_stage_points", "points": ["New point"], "text_ids": ["point-run"]},
            {"op": "restyle_block", "target_id": "chart", "attrs": {"fill": "#263546"}},
            {"op": "reorder_blocks", "order": ["chart", "untouched"]},
        ], source=source, render=True)
        self.assertEqual(result["run_status"]["status"], "partial")
        self.assertEqual(set(result["exports"]), {"svg", "pdf", "png"}, result["render_report"])
        new = element_index(parse_svg(self.svg.read_bytes()))
        for key in ("untouched", "source-defs"):
            self.assertEqual(ET.tostring(old[key]), ET.tostring(new[key]))
        self.assertEqual((new["bar"].get("x"), new["bar"].get("width")), ("123", "27"))
        self.assertEqual(new["point-run"].text, "New point")
        self.assertEqual(new["badge-text"].text, "25 °C")
        self.assertEqual([child.get("id") for child in parse_svg(self.svg.read_bytes())], ["source-defs", "chart", "untouched"])
        before = self.svg.read_bytes()
        run, partial = self.edit([{"op": "unknown", "target_id": "bar"}], check=False)
        self.assertEqual(run.returncode, 1)
        self.assertFalse(partial["exports"])
        self.assertEqual(self.svg.read_bytes(), before)

    def test_stale_previews_rejected_after_edit_or_substitution(self):
        _, old = self.build(render=True)
        old_pdf, old_png = self.output / old["exports"]["pdf"], self.output / old["exports"]["png"]
        pdf, png = old_pdf.read_bytes(), old_png.read_bytes()
        _, result = self.edit([{"op": "update_text", "target_id": "ga-subtitle", "new_text": "New published revision"}],
                              render=True)
        self.assert_audit_pass()
        old_pdf.write_bytes(pdf)
        old_png.write_bytes(png)
        issues = self.audit()["issues"]
        self.assertEqual({item["format"] for item in issues if item["code"] == "stale_export"}, {"pdf", "png"})
        # Even if replaced checksums are updated, content from an older revision fails PDF text parity.
        result["render_report"]["artifacts"]["pdf"]["sha256"] = sha256(pdf)
        result["render_report"]["artifacts"]["png"].update(sha256=sha256(png), pdf_sha256=sha256(pdf))
        write_json(self.result, result)
        self.assertIn("svg_pdf_text_mismatch", {item["code"] for item in self.audit()["issues"]})

    def test_bound_external_scientific_layout_can_be_audited(self):
        self.build()
        source = self.tmp / "source.svg"
        root = parse_svg(self.svg.read_bytes())
        index = element_index(root)
        root.remove(index["ga-spec"])
        index["panel-method"].set("id", "original-method")
        index["ga-subtitle"].set("id", "workorder-caption")
        source.write_bytes(ET.tostring(root))
        model = read_json(self.spec)
        model["subtitle"] = "Original artwork revised"
        self.edit([{"op": "update_text", "target_id": "workorder-caption", "new_text": model["subtitle"]}],
                  source=source, figure_spec=model, bindings={"panel-method": "original-method"})
        self.assert_audit_pass()
        model["panels"][2]["metrics"][0]["unit"] = "g/L"
        result = read_json(self.result)
        result["figure_spec"] = model
        write_json(self.result, result)
        self.assertIn("figure_text_mismatch", {item["code"] for item in self.audit()["issues"]})

    def test_submission_resources_are_utf8_within_harbor_limits(self):
        items = list(EXAMPLES.parent.rglob("*"))
        for path in items:
            self.assertFalse(path.is_symlink(), path)
        slots = [path for path in items if path.is_file()]
        self.assertLessEqual(len(slots), 50)
        size = 0
        for path in slots:
            raw = path.read_bytes()
            self.assertLessEqual(len(raw), 500_000, path)
            self.assertNotIn(b"\x00", raw, path)
            raw.decode("utf-8")
            size += len(raw)
        self.assertLessEqual(size, 2_000_000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
