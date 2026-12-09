#!/usr/bin/env python3
"""Harbor regressions using local synthetic evidence and an independent SVG."""

from __future__ import annotations

import copy
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zlib

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
ROOT = EXAMPLES.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from pathway_audit import audit_pathway  # noqa: E402
from pathway_builder import build_pathway_svg  # noqa: E402
from pathway_common import read_json, write_json  # noqa: E402
from pathway_contract import validate_output_contract  # noqa: E402
from pathway_evidence import read_evidence  # noqa: E402
from pathway_exports import digest, probe_environment, render_svg, verify_exports  # noqa: E402
from pathway_geometry import index, parse_svg  # noqa: E402


def make_pdf(path, streams, width=612, height=792):
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Kids [{' '.join(f'{4+2*i} 0 R' for i in range(len(streams)))}] /Count {len(streams)} >>".encode(),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for stream in streams:
        content = len(objects) + 2
        objects.extend([
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content} 0 R >>".encode(),
            f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
        ])
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index_, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{index_} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    data.extend("".join(f"{offset:010} 00000 n \n" for offset in offsets[1:]).encode())
    data.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    path.write_bytes(data)


def make_png(path, size, rgb):
    width, height = size
    raw = (b"\x00" + bytes(rgb)*width)*height
    data = bytearray(b"\x89PNG\r\n\x1a\n")
    for tag, chunk in [(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)),
                       (b"IDAT", zlib.compress(raw)), (b"IEND", b"")]:
        data.extend(struct.pack(">I", len(chunk)) + tag + chunk + struct.pack(">I", zlib.crc32(tag+chunk)))
    path.write_bytes(data)


def test_renderer(_backend, source, dest, fmt, size, dpi):
    """A test-only adapter maps a single known SVG rectangle to real image files."""
    root = parse_svg(source)
    color = root[0].get("fill")
    rgb = [int(color[i:i+2], 16) for i in (1, 3, 5)]
    if fmt == "png":
        make_png(dest, tuple(round(v*dpi/96) for v in size), rgb)
    else:
        w, h = [v*72/96 for v in size]
        stream = " ".join(str(c/255) for c in rgb) + f" rg 0 0 {w} {h} re f"
        make_pdf(dest, [stream.encode()], w, h)


class BioPathwayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sci-pathway-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.in_dir = self.tmp / "input"
        self.out_dir = self.tmp / "output"
        self.in_dir.mkdir()
        self.out_dir.mkdir()
        self.svg = self.out_dir / "pathway.svg"
        self.external_svg = self.tmp / "external_pathway.svg"
        shutil.copyfile(EXAMPLES / "external_pathway_svg.txt", self.external_svg)
        self.result = self.out_dir / "result.json"
        self.spec = self.tmp / "pathway_spec.json"
        for name in ("case.json", "task.md", "pathway_notes.md", "external_notes.txt"):
            shutil.copy2(EXAMPLES / name, self.in_dir / name)
        shutil.copy2(EXAMPLES / "pathway_spec.json", self.spec)

    def cli(self, script, *args, success=True):
        result = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)],
                                capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, 0 if success else 1, result.stdout + result.stderr)
        return result

    def build(self, *extra):
        self.cli("pathway_builder.py", "build", "--input-dir", self.in_dir, "--spec", self.spec,
                 "--svg", self.svg, "--result", self.result, *extra)
        return read_json(self.result)

    def edit(self, source, operations, success=True):
        edits = self.tmp / "edits.json"
        write_json(edits, {"operations": operations, "entity_manifest": [{"id": "must-not-be-trusted"}]})
        self.cli("pathway_builder.py", "edit", "--input-dir", self.in_dir, "--source-svg", source,
                 "--edits", edits, "--svg", self.svg, "--result", self.result, success=success)
        return read_json(self.result) if success else None

    def svg_edit(self, mutate):
        root = parse_svg(self.svg)
        mutate(index(root))
        ET.ElementTree(root).write(self.svg, encoding="utf-8")
        result = read_json(self.result)
        result["render_report"]["source_sha256"] = digest(self.svg)
        write_json(self.result, result)

    def audit(self):
        return audit_pathway(self.in_dir, self.svg, self.result)

    def assert_issues(self, *required):
        report = self.audit()
        self.assertEqual(report["status"], "failed", report)
        self.assertTrue(set(required) <= {issue["code"] for issue in report["issues"]}, report)
        return report

    def test_probe_reads_resource_manifest_without_assuming_tools(self):
        resources = self.in_dir / "environment/resources.yaml"
        resources.parent.mkdir()
        resources.write_text("available:\n  - cairosvg\n  - reportlab\n  - pdftoppm\n", encoding="utf-8")
        probe = self.tmp / "probe.json"
        self.cli("pathway_builder.py", "probe", "--input-dir", self.in_dir, "--output", self.result,
                 "--probe-out", probe)
        env = read_json(probe)["environment"]
        self.assertIn(env["resources"]["status"], {"parsed", "read_text"})
        self.assertEqual(env["resources"]["sha256"], digest(resources))
        self.assertIn("pdftoppm", env["resources"]["mentioned_tools"])
        for tool in ("rsvg-convert", "inkscape", "pdftoppm"):
            self.assertIn("available", env["command_checks"][tool])
        for module in ("cairosvg", "reportlab", "PIL", "pypdf"):
            self.assertIn("available", env["module_checks"][module])

    def test_build_audit_and_text_edit(self):
        result = self.build("--render")
        self.assertEqual(result["run_status"]["status"], "partial")
        self.assertEqual(result["source_evidence_issues"], [])
        report = self.audit()
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["compartments"], ["extracellular", "plasma_membrane", "cytoplasm", "nucleus"])
        for fmt in ("png", "pdf"):
            if fmt in result["exports"]:
                self.assertIn(report["exports"][fmt]["status"], {"verified", "unverified"}, report)
            else:
                self.assertEqual(report["exports"][fmt]["status"], "unverified")

        edited = self.edit(self.svg, [{"op": "update_text", "target_id": "pathway-subtitle",
                                      "new_text": "Edited subtitle"}])
        self.assertIn("Edited subtitle", self.svg.read_text(encoding="utf-8"))
        self.assertEqual(edited["entity_manifest"], result["entity_manifest"])
        self.assertEqual(edited["edit_diff"]["after_sha256"], digest(self.svg))

    def test_unknown_absent_and_explicit_kinds_and_compartments(self):
        spec = read_json(self.spec)
        del spec["entities"][0]["kind"]
        del spec["entities"][0]["compartment"]
        spec["entities"][1].update(kind="unrecognized type", compartment="unrecognized location")
        write_json(self.spec, spec)
        result = self.build()
        for identifier in ("cytokine_x", "receptor_r"):
            row = next(row for row in result["entity_manifest"] if row["id"] == identifier)
            self.assertEqual((row["kind"], row["compartment"]), ("unspecified", "unspecified"))
            self.assertEqual(index(parse_svg(self.svg))[f"entity-{identifier}"].get("data-kind"), "unspecified")
        flags = {(row["id"], row["code"]): row for row in result["uncertainties"]}
        self.assertEqual(flags["receptor_r", "unspecified_kind"]["input_value"], "unrecognized type")
        self.assertIn(("cytokine_x", "unspecified_compartment"), flags)
        self.assertEqual(self.audit()["status"], "passed", self.audit())
        result["uncertainties"] = []
        write_json(self.result, result)
        self.assert_issues("missing_uncertainty_flag")

        root, summary = build_pathway_svg({}, "sans-serif")
        self.assertEqual(summary["compartments"], ["unspecified"])
        self.assertNotIn("compartment-cytoplasm", index(root))

        edited = self.edit(self.external_svg, [
            {"op": "add_node", "node": {"id": "new", "label": "New-E", "source_file": "external_notes.txt",
                                      "quote": "Cytoplasmic protein New-E."}},
        ])
        self.assertIn("compartment-unspecified", index(parse_svg(self.svg)))
        self.assertEqual(edited["entity_manifest"][-1]["kind"], "unspecified")
        self.assertEqual(self.audit()["status"], "passed", self.audit())

    def test_contract_nested_keys_types_case_and_file_scope(self):
        case = {"case_id": "contract-1", "output_contract": {
            "required_fields": ["exports"], "required_files": ["pathway.svg", "../outside.txt"],
            "schema": {"type": "object", "properties": {"data": {"type": "array", "items": {
                "type": "object", "required": ["score", "trace"],
                "properties": {"score": {"type": "number"}, "trace": {"type": "object",
                    "required": ["label"], "properties": {"label": {"type": ["string", "null"]}},
                    "additionalProperties": False}}}}, "status": {"enum": ["ready"]}}}}}
        self.svg.touch()
        (self.tmp / "outside.txt").touch()
        result = {"case_id": "other-id", "output_contract": case["output_contract"],
                  "data": [{"score": True, "trace": {"extra": 1}}, {"score": 2, "trace": {"label": 9}}],
                  "status": "bad"}
        checks = validate_output_contract(result, case, self.out_dir)
        paths = {(i["code"], i.get("field", i.get("file"))) for i in checks}
        self.assertEqual(paths, {
            ("case_id_mismatch", None), ("missing_contract_file", "../outside.txt"),
            ("missing_contract_field", "$.exports"), ("contract_type_error", "$.data[0].score"),
            ("missing_contract_field", "$.data[0].trace.label"), ("extra_contract_field", "$.data[0].trace.extra"),
            ("contract_type_error", "$.data[1].trace.label"), ("contract_enum_error", "$.status"),
        })
        mutated = copy.deepcopy(case["output_contract"])
        mutated["schema"]["type"] = "array"
        result["output_contract"] = mutated
        self.assertIn("output_contract_mutated", {i["code"] for i in validate_output_contract(result, case)})

        compact = {"case_id": "sample", "output_contract": {"measurements": [{"value": "integer"}]}}
        good = {**compact, "measurements": [{"value": 3}]}
        self.assertEqual(validate_output_contract(good, compact), [])
        good["measurements"][0]["value"] = False
        self.assertEqual(validate_output_contract(good, compact)[0]["field"], "$.measurements[0].value")

    def test_wrong_file_and_manifest_cannot_override_visible_claims(self):
        result = self.build()
        (self.in_dir / "another.txt").write_text("Only unrelated material.", encoding="utf-8")
        result["entity_manifest"][0]["source_file"] = "another.txt"
        result["entity_manifest"][1]["source_file"] = "absent.txt"
        result["entity_manifest"][2]["fold_change"] = 99.9
        result["edge_manifest"][0]["source_file"] = "../pathway_spec.json"
        result["edge_manifest"].pop()
        write_json(self.result, result)
        self.assert_issues("manifest_svg_mismatch", "quote_not_in_source", "source_file_missing",
                           "untraced_fold_change", "svg_element_missing_from_manifest")

    def test_real_quote_without_entity_relation_or_number_is_insufficient(self):
        spec = read_json(self.spec)
        spec["entities"][0]["quote"] = spec["entities"][1]["quote"]
        spec["entities"][2]["fold_change"] = 2.4  # Valid elsewhere in the same file.
        spec["entities"][3]["kind"] = "gene"
        spec["entities"][5]["compartment"] = "cytoplasm"
        spec["edges"][2]["relation"] = "activation"
        spec["edges"][3]["source"], spec["edges"][3]["target"] = spec["edges"][3]["target"], spec["edges"][3]["source"]
        write_json(self.spec, spec)
        result = self.build()
        self.assertEqual(result["run_status"]["status"], "partial")
        self.assert_issues("entity_not_in_quote", "unsubstantiated_entity_kind",
                           "unsubstantiated_entity_compartment", "untraced_fold_change",
                           "unsubstantiated_edge_relation")

    def test_pdf_evidence_resolves_real_pages_and_empty_pdf_is_reported(self):
        source = self.in_dir / "primary.pdf"
        make_pdf(source, [b"BT /F1 12 Tf 30 750 Td (Unrelated title) Tj ET",
                          b"BT /F1 12 Tf 30 750 Td (Nuclear gene PDF-Only.) Tj ET"])
        self.assertIn(read_evidence(source).method, {"pypdf", "pdftotext"})
        spec = {"entities": [{"id": "pdf-node", "label": "PDF-Only", "kind": "gene", "compartment": "nucleus",
                              "source_file": "primary.pdf", "page": 2, "quote": "Nuclear gene PDF-Only."}]}
        write_json(self.spec, spec)
        self.build()
        report = self.audit()
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["evidence"]["entity:pdf-node"]["pages"], [2])
        spec["entities"][0]["page"] = 1
        write_json(self.spec, spec)
        self.build()
        self.assert_issues("quote_not_in_source")
        make_pdf(source, [b"0 0 0 rg 100 100 40 40 re f"])
        self.build()
        self.assert_issues("source_text_unavailable")

    def test_geometry_rejects_horizontal_escape_reversed_and_missing_endpoints(self):
        self.build()

        def mutate(ids):
            ids["entity-cytokine_x"].set("transform", "translate(450 0)")
            ids["line-p2"].set("transform", "translate(20 0)")
            edge = ids["line-p3"]
            x1, y1, x2, y2 = (edge.get(k) for k in ("x1", "y1", "x2", "y2"))
            edge.attrib.update(x1=x2, y1=y2, x2=x1, y2=y1)
            ids["edge-p6"].set("data-target", "missing")
            ids["rect-comp-extracellular"].set("y", "900")

        self.svg_edit(mutate)
        self.assert_issues("entity_outside_compartment", "edge_direction_reversed",
                           "edge_endpoint_disconnected", "edge_missing_endpoint", "compartment_order_inverted")

    def test_geometry_rejects_false_markers_and_quantitative_labels(self):
        self.build()

        def mutate(ids):
            ids["bio-inhibit"].set("orient", "90")
            ids["bio-activate"][0].set("d", "M9,0 L0,3.5 L9,7 Z")
            ids["line-p2"].set("style", "marker-start: url(#bio-mod)")
            ids["line-p3"].set("marker-end", "url(#bio-activate)")
            ids["legend-rel-inhibition"].set("stroke", "#15803d")
            ids["fc-kinase_k1"].text = "FC=11"
            ids["rect-inhibitor_z"].set("fill", "#fecaca")

        self.svg_edit(mutate)
        self.assert_issues("marker_geometry_or_orientation", "polarity_marker_mismatch",
                           "legend_relation_missing", "quantitative_label_mismatch", "quantitative_fill_mismatch")

    def test_external_structure_edits_preserve_original_layers_and_ids(self):
        source = self.external_svg
        original = parse_svg(source)
        self.edit(source, [])
        self.assertEqual(self.audit()["status"], "passed", self.audit())
        operations = [
            {"op": "remove_node", "id": "spare"},
            {"op": "move_compartment", "id": "relay", "compartment": "nucleus",
             "evidence": {"quote": "Nuclear protein Relay-B (fold change = 2.4)."}},
            {"op": "flip_edge_polarity", "id": "drive", "evidence": {"quote": "Sensor-A inhibits Relay-B."}},
            {"op": "edit_quantitative_label", "id": "relay", "field": "fold_change", "value": 2.4},
            {"op": "add_node", "node": {"id": "new", "label": "New-E", "kind": "protein",
                                      "compartment": "cytoplasm", "width": 120, "height": 50,
                                      "source_file": "external_notes.txt", "quote": "Cytoplasmic protein New-E."}},
            {"op": "update_node", "id": "new", "fields": {"label": "New-F"},
             "evidence": {"quote": "Cytoplasmic protein New-F."}},
        ]
        with (self.in_dir / "external_notes.txt").open("a", encoding="utf-8") as stream:
            stream.write("Cytoplasmic protein New-F.\n")
        edited = self.edit(source, operations)
        self.assertEqual(edited["edit_diff"]["before_sha256"], digest(source))
        self.assertEqual(edited["edit_diff"]["after_sha256"], digest(self.svg))
        report = self.audit()
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual([edge["id"] for edge in edited["edge_manifest"]], ["drive"])
        before, after = index(original), index(parse_svg(self.svg))
        deleted = {"spare-svg", "spare-box", "spare-name", "offset-svg", "offset-stroke"}
        self.assertEqual(before.keys() - after.keys(), deleted)
        for key in ("sheet", "regions", "lab-meta", "sensor-svg", "anchor-svg"):
            self.assertEqual(ET.tostring(before[key]), ET.tostring(after[key]), key)
        self.assertTrue({"sheet", "regions", "lab-meta"} <= set(edited["edit_diff"]["untouched_layers"]))
        self.assertEqual(after["drive-stroke"].get("marker-end"), "url(#bio-inhibit)")
        self.assertEqual(after["relay-quantity"].text, "FC=2.4")
        self.assertEqual(after["label-new"].text, "New-F")
        self.assertNotEqual(before["drive-stroke"].get("d"), after["drive-stroke"].get("d"))

        saved = self.svg.read_bytes(), self.result.read_bytes()
        self.edit(self.svg, [{"op": "move_compartment", "id": "relay", "compartment": "mitochondria"}], success=False)
        self.assertEqual(saved, (self.svg.read_bytes(), self.result.read_bytes()))

    def test_export_checks_detect_stale_hashes_and_valid_but_wrong_pixels(self):
        self.svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96">'
                            '<rect width="96" height="96" fill="#226644"/></svg>', encoding="utf-8")
        png = self.out_dir / "pathway.png"
        pdf = self.out_dir / "pathway.pdf"
        env = {"commands": {}, "python_modules": {"cairosvg": True}}
        with patch("pathway_exports._render", side_effect=test_renderer):
            rendered = render_svg(self.svg, png, pdf, 96, env)
            result = {"exports": {"svg": self.svg.name, "png": png.name, "pdf": pdf.name},
                      "render_report": rendered}
            errors, warnings = [], []
            checks = verify_exports(self.svg, result, self.out_dir, errors, warnings, env)
            self.assertEqual(errors, [], errors)
            self.assertEqual([checks[k]["status"] for k in ("png", "pdf")], ["verified", "verified"])
            local = probe_environment()
            self.assertEqual(checks["png_pdf"]["status"], "verified" if local["python_modules"]["PIL"] else "unverified")

            wrong = self.tmp / "wrong.svg"
            wrong.write_text(self.svg.read_text(encoding="utf-8").replace("#226644", "#cceedd"), encoding="utf-8")
            test_renderer(None, wrong, png, "png", (96, 96), 96)
            test_renderer(None, wrong, pdf, "pdf", (96, 96), 96)
            errors.clear()
            checks = verify_exports(self.svg, result, self.out_dir, errors, warnings, env)
            self.assertEqual({(i["code"], i["format"]) for i in errors}, {
                (code, fmt) for code in ("export_hash_mismatch", "export_content_mismatch") for fmt in ("png", "pdf")
            })
            self.assertEqual([checks[k]["status"] for k in ("png", "pdf")], ["mismatch", "mismatch"])
            # Even matching claimed export hashes cannot make stale pixels match the SVG.
            for fmt, path in (("png", png), ("pdf", pdf)):
                result["render_report"]["artifacts"][fmt]["sha256"] = digest(path)
            errors.clear()
            verify_exports(self.svg, result, self.out_dir, errors, warnings, env)
            self.assertEqual({issue["code"] for issue in errors}, {"export_content_mismatch"})
            self.svg.write_bytes(wrong.read_bytes())
            errors.clear()
            verify_exports(self.svg, result, self.out_dir, errors, warnings, env)
            self.assertIn("stale_export_source", {i["code"] for i in errors})

            make_png(png, (80, 80), [0, 0, 0])
            errors.clear()
            verify_exports(self.svg, result, self.out_dir, errors, warnings, env)
            self.assertIn("invalid_png_export", {i["code"] for i in errors})

    def test_export_tool_failure_drops_stale_files_and_missing_tools_are_unverified(self):
        self.build()
        png, pdf = self.svg.with_suffix(".png"), self.svg.with_suffix(".pdf")
        for path in (png, pdf):
            path.write_bytes(b"stale output")
        env = {"commands": {}, "python_modules": {"cairosvg": True}}
        with patch("pathway_exports._render", side_effect=RuntimeError("test renderer failure")):
            rendered = render_svg(self.svg, png, pdf, 96, env)
        self.assertIsNone(rendered["png"])
        self.assertIsNone(rendered["pdf"])
        self.assertFalse(png.exists() or pdf.exists())
        rep = self.audit()
        self.assertEqual(rep["verification"], "partial")
        self.assertEqual({w.get("format") for w in rep["warnings"] if w["code"] == "missing_preview"}, {"png", "pdf"})

    def test_packaging_limits(self):
        files = [p for p in ROOT.rglob("*") if p.is_file() or p.is_symlink()]
        self.assertLessEqual(len(files), 50)
        total = 0
        for path in files:
            self.assertFalse(path.is_symlink(), path)
            content = path.read_bytes()
            content.decode("utf-8")
            self.assertNotIn(b"\x00", content, path)
            self.assertLessEqual(len(content), 500_000, path)
            total += len(content)
        self.assertLessEqual(total, 2_000_000)


if __name__ == "__main__":
    unittest.main()
