#!/usr/bin/env python3
"""Exercise Harbor outputs and negative audit paths using temporary synthetic fixtures."""

from __future__ import annotations

import os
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

from chart_audit import audit_chart
from chart_common import read_json, sha256_file, validate_output_contract, write_json
from chart_svg import MISSING_COLOR, SVG_NS, managed_layer, read_svg


class DataChartTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="sci-chart-test-")
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.input = self.tmp / "input"
        self.work = self.tmp / "work"
        self.output = self.tmp / "output"
        for folder in (self.input, self.work, self.output):
            folder.mkdir()
        for name in ("case.json", "task.md", "experiment_data.csv", "chart_spec.json", "restyle_spec.json"):
            shutil.copy2(EXAMPLES / name, self.input / name)
        self.spec = self.input / "chart_spec.json"
        self.result = self.output / "result.json"
        self.prov = self.output / "provenance_map.json"
        self.svg = self.output / "figure.svg"

    def cli(self, script, *args, expected=0):
        process = subprocess.run(
            [sys.executable, str(SCRIPTS / script), *map(str, args)], cwd=self.work,
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(process.returncode, expected, process.stdout + process.stderr)
        return process

    def build(self, *args, mode="build", svg_only=True, expected=0):
        options = ("--svg-only",) if svg_only else ()
        return self.cli(
            "chart_builder.py", mode, "--input-dir", self.input, "--spec", self.spec,
            "--out-dir", self.output, "--work-dir", self.work, *options, *args, expected=expected,
        )

    def fixture(self, chart_type, csv, **settings):
        (self.input / "data.csv").write_text(csv, encoding="utf-8")
        write_json(self.spec, {
            "chart_type": chart_type, "data_file": "data.csv", "x_col": "x",
            "y_cols": ["a"], "x_label": "Dose", "x_unit": "mM", "y_label": "Response",
            "y_unit": "mV", **settings,
        })

    def roles(self, role, root=None):
        layer = managed_layer(root if root is not None else read_svg(self.svg))
        return [node for node in layer if node.get("data-chart-role") == role]

    def audit(self, *, passed=True):
        report = audit_chart(self.input, self.result, self.prov)
        self.assertEqual(report["status"], "passed" if passed else "failed", report)
        return report

    def issue_codes(self):
        return {issue["code"] for issue in self.audit(passed=False)["issues"]}

    def test_inspect_grouped_bar_and_audit_cli(self):
        manifest = self.input / "environment" / "resources.yaml"
        manifest.parent.mkdir()
        manifest.write_text("tools:\n  - name: scientific-python\n", encoding="utf-8")
        self.cli("chart_builder.py", "inspect", "--input-dir", self.input, "--output", self.result,
                 "--profile-out", self.output / "data_profile.json")
        inspection = read_json(self.result)
        self.assertEqual(inspection["run_status"]["status"], "partial")
        env = inspection["environment_probe"]
        self.assertEqual(env["resources_manifest"]["sha256"], sha256_file(manifest))
        self.assertIn("scientific-python", env["resources_manifest"]["text"])
        self.assertTrue({"matplotlib", "pillow", "cairosvg"} <= env["modules"].keys())
        self.assertTrue({"inkscape", "pdftoppm"} <= env["renderers"].keys())
        self.build()
        provenance = read_json(self.prov)
        bars = {node.get("id"): node for node in self.roles("bar")}
        self.assertEqual(len(bars), 7)
        self.assertNotEqual(bars["s0_r0"].get("x"), bars["s1_r0"].get("x"))
        self.assertEqual(len(provenance["missing_rows"]), 1)
        self.assertEqual({point["source_file"] for point in provenance["elements"]}, {"experiment_data.csv"})
        self.assertEqual([node.text for node in self.roles("legend-label")], ["20 mA/cm2", "50 mA/cm2"])
        self.cli("chart_audit.py", "--input-dir", self.input, "--result", self.result, "--report", self.output / "audit.json")
        self.assertEqual(read_json(self.output / "audit.json")["status"], "passed")
        self.assertEqual(list(self.work.iterdir()), [])

    def test_line_uses_numeric_spacing_and_real_lines(self):
        self.fixture("line", "x,a\n1,2\n2,6\n10,4\n")
        self.build()
        positions = [float(point.get("cx")) for point in self.roles("point")]
        self.assertAlmostEqual((positions[2] - positions[1]) / (positions[1] - positions[0]), 8, places=6)
        trajectory, = self.roles("trajectory")
        self.assertTrue(trajectory.tag.endswith("polyline"))
        self.assertEqual(len(trajectory.get("points").split()), 3)
        self.assertEqual(self.roles("bar"), [])
        self.assertEqual(self.roles("x-label")[0].text, "Dose (mM)")
        self.assertEqual([record["plot_x"] for record in read_json(self.prov)["elements"]], [1, 2, 10])
        self.audit()

    def test_scatter_excludes_invalid_missing_and_infinite_x(self):
        self.fixture("scatter", "x,a\n2,4\nbad,5\n,6\nInf,8\n7,0\n")
        self.build()
        provenance = read_json(self.prov)
        self.assertEqual([p["row_index"] for p in provenance["elements"]], [0, 4])
        self.assertEqual([p["row_index"] for p in provenance["missing_rows"]], [1, 2, 3])
        self.assertTrue(all(p["reason"] == "invalid_x" and p["disposition"] == "excluded" for p in provenance["missing_rows"]))
        self.assertEqual([node.get("id") for node in self.roles("point")], ["s0_r0", "s0_r4"])
        self.assertEqual(self.roles("trajectory") + self.roles("bar"), [])
        self.audit()

    def test_heatmap_distinguishes_masked_cells_from_real_zero(self):
        self.fixture("heatmap", "x,a,b\nfirst,0,NaN\nsecond,bad,4\nthird,,2\n", y_cols=["a", "b"])
        self.build()
        prov = read_json(self.prov)
        cells = {node.get("id"): node for node in self.roles("cell")}
        self.assertEqual(len(cells), 6)
        self.assertEqual(cells["s0_r0"].get("data-masked"), "false")
        self.assertNotEqual(cells["s0_r0"].get("fill"), MISSING_COLOR)
        self.assertEqual({key for key, node in cells.items() if node.get("fill") == MISSING_COLOR}, {"s1_r0", "s0_r1", "s0_r2"})
        self.assertTrue(all(point["y_value"] is None for point in prov["elements"] if point["masked"]))
        self.assertEqual(len(prov["missing_rows"]), 3)
        self.assertEqual(self.roles("missing-key-label")[0].text, "N/A")
        self.assertEqual(len(self.roles("heat-key")), 5)
        self.audit()

    def test_partial_error_bars_draw_only_available_points(self):
        self.fixture("line", "x,a,err\n1,2,0.5\n2,4,\n3,8,0\n4,4,-1\n", err_cols=["err"], error_semantics="SD")
        self.build()
        prov = read_json(self.prov)
        self.assertEqual([p["err_value"] for p in prov["elements"]], [0.5, None, 0.0, None])
        strokes = self.roles("error-bar")
        self.assertEqual([node.get("data-element") for node in strokes], ["s0_r0"] * 3 + ["s0_r2"] * 3)
        self.assertGreater(float(strokes[0].get("y2")), float(strokes[0].get("y1")))
        self.assertEqual([p["reason"] for p in read_json(self.result)["uncertainty"]["missing_errors"]],
                         ["missing_or_non_numeric_error", "negative_error"])
        self.audit()

    def test_stacked_bars_use_signed_cumulative_baselines(self):
        self.fixture("stacked_bar", "x,a,b\none,2,3\ntwo,-2,-4\n", y_cols=["a", "b"])
        self.build()
        bars = {node.get("id"): node for node in self.roles("bar")}

        def feature(element, key):
            return float(bars[element].get(key))

        self.assertEqual(feature("s0_r0", "x"), feature("s1_r0", "x"))
        self.assertAlmostEqual(feature("s1_r0", "y") + feature("s1_r0", "height"), feature("s0_r0", "y"), places=6)
        self.assertAlmostEqual(feature("s0_r1", "y") + feature("s0_r1", "height"), feature("s1_r1", "y"), places=6)
        self.assertAlmostEqual(feature("s1_r1", "height") / feature("s0_r1", "height"), 2)
        self.audit()

    def test_restyle_and_rebind_preserve_svg_annotations(self):
        self.build()
        root = read_svg(self.svg)
        layer = managed_layer(root)
        overlay = ET.SubElement(root, f"{{{SVG_NS}}}g", {"id": "annotation-group", "transform": "translate(4 6)"})
        custom = ET.SubElement(overlay, f"{{{SVG_NS}}}text", {"id": "note", "x": "12", "y": "15"})
        custom.text = "研究者标注"
        ET.SubElement(layer, f"{{{SVG_NS}}}text", {"id": "internal", "x": "2", "y": "20"}).text = "Custom layer note"
        layer.append(ET.Comment("artist note"))
        mark = self.roles("bar", root)[0]
        ET.SubElement(mark, f"{{{SVG_NS}}}title").text = "Manually annotated mark"
        annotation = ET.tostring(overlay)
        initial_geometry = tuple(mark.get(key) for key in ("x", "y", "width", "height"))
        ET.ElementTree(root).write(self.svg, encoding="utf-8")
        original = read_json(self.prov)
        style = self.input / "restyle_spec.json"
        changes = {**read_json(style), "font_family": "Arial", "x_label": "Catalyst", "series_colors": {"FE_20mA": "#125678"}}
        write_json(style, changes)
        before_svg_hash = sha256_file(self.svg)
        self.build("--restyle", style, mode="restyle")
        rich = read_svg(self.svg)
        updated = self.roles("bar", rich)[0]
        self.assertEqual(tuple(updated.get(key) for key in ("x", "y", "width", "height")), initial_geometry)
        self.assertEqual(updated.get("fill"), "#125678")
        self.assertEqual(managed_layer(rich).get("font-family"), "Arial")
        self.assertEqual(self.roles("x-label")[0].text, "Catalyst")
        self.assertEqual(ET.tostring(rich.find(".//*[@id='annotation-group']")), annotation)
        self.assertIsNotNone(rich.find(".//*[@id='internal']"))
        self.assertIn("artist note", self.svg.read_text(encoding="utf-8"))
        styled = read_json(self.prov)
        self.assertEqual(styled["data_sha256"], original["data_sha256"])
        self.assertEqual(styled["change_record"]["source_svg_sha256"], before_svg_hash)
        self.assertEqual(read_json(self.result)["style_diff"]["after_preset"], "nature_double")
        self.audit()

        new_name = "revised.csv"
        old_data = (self.input / original["data_file"]).read_text(encoding="utf-8")
        header, body = old_data.split("\n", 1)
        (self.input / new_name).write_text(header + "\nNew,62,67,1,2\n" + body, encoding="utf-8")
        self.build("--data-file", new_name, mode="rebind")
        rebound = read_json(self.prov)
        self.assertNotEqual(rebound["data_sha256"], original["data_sha256"])
        self.assertEqual(rebound["change_record"]["previous_data_sha256"], original["data_sha256"])
        self.assertEqual({point["source_file"] for point in rebound["elements"]}, {new_name})
        self.assertEqual(len(self.roles("bar")), 9)
        revised = read_svg(self.svg)
        self.assertEqual(ET.tostring(revised.find(".//*[@id='annotation-group']")), annotation)
        self.assertIsNotNone(revised.find(".//*[@id='internal']"))
        bound_mark = revised.find(".//*[@id='s0_r1']")
        self.assertEqual(bound_mark.find(f"{{{SVG_NS}}}title").text, "Manually annotated mark")
        self.assertEqual(self.roles("bar")[0].get("fill"), "#125678")
        self.assertEqual(list(self.work.iterdir()), [])
        self.audit()
        replay_out = self.tmp / "replayed"
        process = subprocess.run(
            [sys.executable, str(self.output / "plot_figure.py"), "--builder", str(SCRIPTS / "chart_builder.py"),
             "--input-dir", str(self.input), "--out-dir", str(replay_out)],
            cwd=self.work, capture_output=True, text=True,
        )
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual((replay_out / "figure.svg").read_bytes(), self.svg.read_bytes())

    def test_restyle_refuses_changed_source_and_external_id_edit_preserves_annotations(self):
        self.build()
        before = self.svg.read_bytes()
        source = self.input / "experiment_data.csv"
        source.write_text(source.read_text(encoding="utf-8") + "extra,20,30,1,2\n", encoding="utf-8")
        result = self.build(mode="restyle", expected=1)
        self.assertIn("Use rebind", result.stderr)
        self.assertEqual(self.svg.read_bytes(), before)
        foreign = self.input / "external.svg"
        foreign.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="80">'
            '<text id="label" x="10" y="20" style="fill:#000000">Original</text>'
            '<g id="notes" transform="translate(4 6)"><text>Preserve me</text></g></svg>', encoding="utf-8",
        )
        edits = self.input / "restyle_spec.json"
        write_json(edits, {"svg_edits": {"label": {"text": "Updated", "font-family": "Arial", "fill": "#225588"}}})
        self.build("--source-svg", foreign, "--restyle", edits, mode="restyle")
        root = read_svg(self.svg)
        self.assertEqual(root.find(".//*[@id='label']").text, "Updated")
        self.assertEqual(root.find(".//*[@id='label']").get("style"), "fill:#225588")
        self.assertEqual(root.find(".//*[@id='notes']").get("transform"), "translate(4 6)")
        self.assertEqual(read_json(self.result)["run_status"]["status"], "partial")
        self.assertIn("unverified_external_svg_mapping", {warning["code"] for warning in self.audit()["warnings"]})

    def test_recursive_contract_types_case_id_and_file_scope(self):
        self.build()
        case = read_json(self.input / "case.json")
        case["output_contract"]["schema"] = {
            "type": "object", "required": ["evidence", "exports"],
            "properties": {
                "exports": {"type": "object", "required": ["svg"], "properties": {"svg": {"type": "string"}}},
                "evidence": {"type": "array", "items": {
                    "type": "object", "required": ["source_file", "loc"],
                    "properties": {"loc": {"type": "object", "required": ["row"], "properties": {"row": {"type": "integer"}}}},
                }},
            },
        }
        sibling = self.tmp / "output-other"
        sibling.mkdir()
        (sibling / "fake.txt").touch()
        case["output_contract"]["required_files"].append("../output-other/fake.txt")
        result = read_json(self.result)
        result.update(case_id="wrong", output_contract=case["output_contract"], evidence=[{"loc": {"row": True}}])
        failures = {(entry["code"], entry.get("field", entry.get("file")))
                    for entry in validate_output_contract(result, case, self.output)}
        self.assertTrue({
            ("case_id_mismatch", "case_id"), ("missing_contract_field", "evidence[0].source_file"),
            ("contract_type_error", "evidence[0].loc.row"), ("missing_contract_file", "../output-other/fake.txt"),
        } <= failures)
        del result["exports"]["svg"]
        self.assertIn("exports.svg", {e.get("field") for e in validate_output_contract(result, case)})

    def test_audit_rejects_value_error_x_color_and_source_tampering(self):
        self.build()
        (self.input / "alternate.csv").write_text("Catalyst,FE_20mA,SD_20mA\nBad,500,99\n", encoding="utf-8")
        provenance = read_json(self.prov)
        alternate = self.input / "alternate.csv"
        provenance["sources"][alternate.name] = {"sha256": sha256_file(alternate), "row_count": 1}
        provenance["elements"][0].update(source_file=alternate.name, y_value=999.0)
        provenance["elements"][1].update(x_value="unexpected", err_value=123.0)
        provenance["series"][0]["color"] = "#123456"
        provenance["y_unit"] = "missing-unit"
        write_json(self.prov, provenance)
        self.assertTrue({
            "source_column_mismatch", "source_coverage_mismatch", "x_value_mismatch", "error_value_mismatch",
            "series_color_mismatch", "missing_y_unit", "stale_export_binding",
        } <= self.issue_codes())
        provenance["elements"][0]["source_file"] = "experiment_data.csv"
        write_json(self.prov, provenance)
        self.assertIn("value_mismatch", self.issue_codes())

    def test_audit_rejects_path_only_svg_and_forged_preview_headers(self):
        self.build()
        self.svg.write_text(f'<svg xmlns="{SVG_NS}" viewBox="0 0 350 265"><path d="M0 0 L10 10"/></svg>', encoding="utf-8")
        self.assertTrue({"no_editable_text", "stale_svg_export"} <= self.issue_codes())
        self.build()
        result = read_json(self.result)
        for kind, header in (("pdf", b"%PDF-1.7\n"), ("png", b"\x89PNG\r\n\x1a\n")):
            file = self.output / f"figure.{kind}"
            file.write_bytes(header)
            result["exports"][kind] = file.name
            result["export_manifest"]["files"][kind] = {"path": file.name, "sha256": sha256_file(file)}
        write_json(self.result, result)
        self.assertIn("preview_parity_failed", self.issue_codes())

    def test_real_preview_pair_parity_and_staleness(self):
        self.build(svg_only=False)
        saved = read_json(self.result)
        render = saved["export_manifest"]["render"]
        if render["status"] != "rendered":
            if os.environ.get("SCI_CHART_REQUIRE_PREVIEWS"):
                self.fail(str(render))
            self.assertEqual(saved["run_status"]["status"], "partial")
            self.assertEqual(self.audit()["export_checks"]["visual_parity"], "unverified")
            return
        source_pdf = self.output / "figure.pdf"
        source_png = self.output / "figure.png"
        self.assertEqual(sha256_file(source_png), saved["export_manifest"]["files"]["png"]["sha256"])
        report = self.audit()["export_checks"]
        self.assertEqual(report["pdf_pages"], 1 if saved["environment_probe"]["renderers"]["pdfinfo"]["available"] or
                         saved["environment_probe"]["pymupdf"] else None)
        self.assertAlmostEqual(report["png_dpi"][0], 300, places=1)
        if render.get("png_from_pdf"):
            self.assertEqual(report["visual_parity"], "passed")
        old_png, old_pdf = source_png.read_bytes(), source_pdf.read_bytes()

        write_json(self.input / "restyle_spec.json", {"title": "Revised plot", "series_colors": {"FE_20mA": "#882211"}})
        self.build("--restyle", self.input / "restyle_spec.json", mode="restyle", svg_only=False)
        self.assertNotEqual(source_png.read_bytes(), old_png)
        updated = read_json(self.result)
        self.audit()
        source_png.write_bytes(old_png)
        self.assertIn("stale_export", self.issue_codes())
        updated["export_manifest"]["files"]["png"]["sha256"] = sha256_file(source_png)
        write_json(self.result, updated)
        if render.get("png_from_pdf"):
            self.assertIn("preview_parity_failed", self.issue_codes())

        # Restore the verified image, then request a partial run. Only prior owned previews are retired.
        source_pdf.write_bytes(old_pdf)
        self.build(svg_only=False)
        self.build()
        self.assertFalse(source_png.exists())
        self.assertFalse(source_pdf.exists())
        self.audit()

    def test_empty_input_and_utf8_submission_budget(self):
        self.fixture("line", "x,a\n")
        self.build(expected=1)
        self.assertEqual(read_json(self.result)["run_status"]["status"], "indeterminate")
        files = []
        for path in EXAMPLES.parent.rglob("*"):
            self.assertFalse(path.is_symlink(), path)
            if path.is_file():
                data = path.read_bytes()
                data.decode("utf-8")
                self.assertNotIn(b"\x00", data, path)
                self.assertLessEqual(len(data), 500_000, path)
                files.append(len(data))
        self.assertLessEqual(len(files), 50)
        self.assertLessEqual(sum(files), 2_000_000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
