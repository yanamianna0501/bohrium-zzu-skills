#!/usr/bin/env python3
"""Harbor regression tests using temporary UTF-8 and rendered fixtures."""

from __future__ import annotations

import copy
import importlib.util
import json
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
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from drawio_schematic import _encode, load_drawio
from schematic_audit import audit_svg_and_result
from schematic_exports import PNG_SIGNATURE, _chunk, probe_environment, render_svg
from schematic_sources import read_source
from schematic_svg_edit import index_svg
from svg_schematic_common import load_svg, read_json, validate_output_contract, visible_text, write_json


def sample_pdf(path: Path, page_size: tuple[float, float], texts: tuple[str, ...]) -> None:
    """Build an actual PDF with source text and a vector stroke for audit fixtures."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in texts:
        w, h = page_size
        kids.append(f"{len(objects) + 1} 0 R")
        resource = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}]"
        content = f"BT /F1 9 Tf 6 10 Td ({text}) Tj ET\n6 20 m 45 20 l S\n".encode("ascii")
        objects.append(f"{resource} /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects) + 2} 0 R >>".encode())
        objects.append(f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"endstream")
    objects[1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{' '.join(kids)}] >>".encode()

    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(data)


def sample_png(path: Path, width: int, height: int, dpi: float) -> None:
    """Build a nonempty PNG for renderer-adapter and artifact-verification tests."""
    ppm = round(dpi / 0.0254)
    row = b"\x00" + b"\x00" + b"\xff" * (width - 1)
    path.write_bytes(PNG_SIGNATURE + b"".join((
        _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)),
        _chunk(b"pHYs", struct.pack(">IIB", ppm, ppm, 1)),
        _chunk(b"IDAT", zlib.compress(row * height)),
        _chunk(b"IEND", b""),
    )))


class SchematicSkillTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="sci-schematic-test-")
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.input = self.tmp / "input"
        self.output = self.tmp / "output"
        self.svg = self.output / "diagram.svg"
        self.result = self.output / "result.json"
        self.spec = self.tmp / "schematic_spec.json"
        self.input.mkdir()
        self.output.mkdir()
        for name in ("case.json", "task.md", "source_material.md"):
            shutil.copyfile(EXAMPLES / name, self.input / name)
        shutil.copyfile(EXAMPLES / "schematic_spec.json", self.spec)
        self.source_svg = self.input / "existing.svg"
        shutil.copyfile(EXAMPLES / "existing_svg_fixture.txt", self.source_svg)

    def cli(self, script: str, *args: str | Path, returncode: int = 0) -> dict:
        cmd = [sys.executable, str(SCRIPTS / f"{script}.py"), *map(str, args)]
        response = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(response.returncode, returncode, response.stdout + response.stderr)
        return json.loads(response.stdout) if response.stdout else {}

    def build(self, *args) -> dict:
        self.cli("schematic_builder", "build", "--input-dir", self.input, "--spec", self.spec, "--svg", self.svg, *args)
        return read_json(self.result)

    def write_svg(self, root: ET.Element) -> None:
        self.svg.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))

    def audit(self, expected_codes: set[str] | None = None, svg: bool = True) -> dict:
        report = audit_svg_and_result(self.input, self.svg if svg else None, self.result)
        if expected_codes is not None:
            self.assertTrue(expected_codes <= {item["code"] for item in report["issues"]}, report)
        else:
            self.assertEqual(report["issues"], [], report)
        return report

    def test_recursive_contract_and_model_fields(self):
        case = read_json(self.input / "case.json")
        original = case["output_contract"]
        original["schema"] = {
            "type": "object", "required": ["findings", "run_status"],
            "properties": {
                "findings": {"type": "array", "items": {"required": ["evidence", "rank"], "properties": {
                    "rank": {"type": "number"}, "evidence": {"source": "string", "pages": ["integer"]}}}},
                "run_status": {"properties": {"external_note": "string"}, "required": ["external_note"]},
            },
        }
        write_json(self.input / "case.json", case)
        spec = read_json(self.spec)
        spec["contract_fields"] = {
            "case_id": "wrong", "output_contract": {},
            "findings": [{"rank": 1.5, "evidence": {"source": "source_material.md", "pages": [1]}}],
            "run_status": {"status": "bogus", "external_note": "Preserve this value"},
        }
        write_json(self.spec, spec)
        payload = self.build()
        self.assertEqual(payload["case_id"], case["case_id"])
        self.assertEqual(payload["output_contract"], original)
        self.assertEqual(payload["run_status"]["external_note"], "Preserve this value")
        self.assertEqual(payload["run_status"]["status"], "partial")
        self.assertEqual(payload["findings"], spec["contract_fields"]["findings"])
        self.audit()

        payload["case_id"] = "changed"
        payload["findings"] = [{"rank": True, "evidence": {"pages": ["1"]}}, {"rank": 1, "evidence": []}]
        payload["output_contract"] = {}
        write_json(self.result, payload)
        report = self.audit({"case_id_mismatch", "output_contract_mutated"})
        fields = {(item["code"], item.get("field")) for item in report["issues"]}
        self.assertTrue({
            ("contract_type_error", "findings[0].rank"), ("contract_type_error", "findings[0].evidence.pages[0]"),
            ("missing_contract_field", "findings[0].evidence.source"), ("contract_type_error", "findings[1].evidence"),
        } <= fields, report)
        self.assertEqual(validate_output_contract({"case_id": True}, {"case_id": 1})[0]["code"], "case_id_mismatch")

    def test_probe_build_render_and_honest_degradation(self):
        resource = self.input / "environment" / "resources.yaml"
        resource.parent.mkdir()
        resource.write_text("resources:\n  - name: pdf-render-tool\n# font-discovery\n", encoding="utf-8")
        extra = self.tmp / "fields.json"
        write_json(extra, {"custom_checkpoint": {"stage": 0}})
        self.cli("schematic_builder", "probe", "--input-dir", self.input, "--output", self.result, "--contract-fields", extra)
        checkpoint = read_json(self.result)
        self.assertEqual(checkpoint["case_id"], "synthetic-schematic-001")
        self.assertEqual(checkpoint["custom_checkpoint"], {"stage": 0})
        env = checkpoint["environment_probe"]
        self.assertEqual(env["resources_manifest"]["declared_resources"], ["pdf-render-tool"])
        self.assertTrue({"rsvg-convert", "inkscape", "pdftoppm", "fc-list"} <= env["commands"].keys())
        self.assertTrue({"reportlab", "cairosvg", "PIL"} <= env["python_modules"].keys())

        payload = self.build("--render")
        audit = self.audit()
        self.assertGreater(audit["text_elements"], 5)
        self.assertEqual(payload["run_status"]["status"], "partial" if audit["degradations"] else "success")
        for fmt in ("png", "pdf"):
            if fmt in payload["exports"]:
                self.assertIsNotNone(audit["artifact_checks"][fmt])
                self.assertIn(fmt, payload["render_report"]["receipts"])
            else:
                self.assertIn(f"missing_preview_{fmt}", {item["code"] for item in audit["degradations"]})
        self.cli("schematic_audit", "--input-dir", self.input, "--result", self.result,
                 returncode=2 if audit["degradations"] else 0)

    def test_external_svg_structural_edits_preserve_untouched_layers(self):
        edits = read_json(EXAMPLES / "edit_ops.json")
        edits["operations"] += [
            {"op": "add_node", "id": "new", "label": "Temporary", "x": 350, "y": 230},
            {"op": "add_edge", "id": "trial", "source": "node-afe", "target": "new", "relation": "causal"},
            {"op": "relink_edge", "target_id": "trial", "source": "new", "target": "node-hydrogel"},
            {"op": "remove_edge", "target_id": "trial"},
            {"op": "remove_node", "target_id": "new"},
            {"op": "add_node", "id": "receiver", "label": "Temporary", "x": 362, "y": 226},
            {"op": "relink_node", "target_id": "receiver", "parent_id": "receiver-layer"},
            {"op": "update_label", "target_id": "node-receiver", "label": "Signal Receiver"},
            {"op": "update_style", "target_id": "rect-receiver", "style": {"stroke-width": 3}},
            {"op": "relink_edge", "target_id": "line-e1", "source": "node-hydrogel", "target": "receiver", "relation": "causal"},
        ]
        edit_path = self.tmp / "edits.json"
        write_json(edit_path, edits)
        self.cli("schematic_builder", "edit", "--input-dir", self.input, "--source-svg", self.source_svg,
                 "--edits", edit_path, "--svg", self.svg)
        payload = read_json(self.result)
        self.assertEqual(payload["edit_diff"]["change_count"], 12)
        source_root, edited_root = load_svg(self.source_svg), load_svg(self.svg)
        before, _ = index_svg(source_root)
        after, parents = index_svg(edited_root)
        defs = "{http://www.w3.org/2000/svg}defs"
        self.assertEqual(ET.tostring(source_root.find(defs)), ET.tostring(edited_root.find(defs)))
        for untouched in ("calibration-overlay", "layer-legend", "layer-background", "authoring-metadata", "panel-clip"):
            self.assertEqual(ET.tostring(before[untouched]), ET.tostring(after[untouched]), untouched)
        self.assertEqual(visible_text(after["label-hydrogel-l0"]), "PVA-PAAm Hydrogel")
        self.assertEqual(visible_text(after["label-receiver-l0"]), "Signal Receiver")
        self.assertEqual(after["rect-receiver"].get("stroke-width"), "3")
        self.assertEqual(after["line-e1"].get("data-target"), "receiver")
        self.assertEqual(after["line-e1"].get("{http://www.inkscape.org/namespaces/inkscape}connection-end"), "#rect-receiver")
        self.assertIs(parents[after["node-receiver"]], after["receiver-layer"])
        self.assertEqual(after["node-receiver"].get("transform"), "matrix(1 0 0 1 -3 -5)")
        self.assertNotEqual(after["line-e1"].get("y2"), before["line-e1"].get("y2"))
        self.assertNotIn("node-new", after)
        self.assertNotIn("edge-trial", after)
        self.audit()

    def test_drawio_edit_compressed_and_plain_preserves_other_pages(self):
        model = ET.fromstring('''<mxGraphModel grid="1"><root>
          <mxCell id="0"/><mxCell id="1" parent="0"/>
          <mxCell id="art" value="Artwork" parent="0"/>
          <object id="a" label="Original" custom="retain"><mxCell vertex="1" parent="1"><mxGeometry x="5" y="8" as="geometry"/></mxCell></object>
          <mxCell id="b" value="Analog Front-End" vertex="1" parent="1"/>
          <mxCell id="wire" value="" edge="1" source="a" target="b" parent="1">
            <mxGeometry relative="1" as="geometry"><Array as="points"><mxPoint x="50" y="40"/></Array></mxGeometry></mxCell>
          <mxCell id="decoration" value="Preserve" style="ellipse;" vertex="1" parent="art"/>
        </root></mxGraphModel>''')
        edits = {
            "page": "main", "operations": [
                {"op": "update_label", "target_id": "a", "label": "PVA-PAAm Hydrogel Patch"},
                {"op": "update_style", "target_id": "a", "style": {"fillColor": "#abc123"}},
                {"op": "add_node", "id": "c", "label": "Replacement", "x": 45, "y": 75},
                {"op": "relink_node", "target_id": "c", "parent_id": "art"},
                {"op": "relink_edge", "target_id": "wire", "target": "c"},
                {"op": "add_edge", "id": "trial", "source": "c", "target": "b"},
                {"op": "remove_edge", "target_id": "trial"},
                {"op": "remove_node", "target_id": "b"},
            ], "provenance_records": [{"kind": "node", "id": "a", "label": "PVA-PAAm Hydrogel Patch",
                                        "source_file": "source_material.md", "quote": "PVA-PAAm Hydrogel Patch"}],
        }
        edit_path = self.tmp / "edit.json"
        write_json(edit_path, edits)
        write_json(self.input / "case.json", {"case_id": "drawio-case", "output_contract": {"required_files": ["edited.drawio"]}})
        source, out = self.input / "editor.drawio", self.output / "edited.drawio"
        for compressed in (False, True):
            with self.subTest(compressed=compressed):
                doc = ET.fromstring('<mxfile host="app.diagrams.net"><diagram name="Primary" id="main"/><diagram id="other">keep this page verbatim</diagram></mxfile>')
                first, second = doc.findall("diagram")
                if compressed:
                    first.text = _encode(model)
                else:
                    first.append(copy.deepcopy(model))
                source.write_bytes(ET.tostring(doc))
                self.cli("schematic_builder", "edit", "--input-dir", self.input, "--source", source,
                         "--edits", edit_path, "--drawio", out)
                edited, _, graph, zipped = load_drawio(out, "main")
                self.assertEqual(zipped, compressed)
                self.assertEqual(ET.tostring(edited.findall("diagram")[1]), ET.tostring(second))
                self.assertEqual(ET.tostring(graph.find(".//mxCell[@id='decoration']")), ET.tostring(model.find(".//mxCell[@id='decoration']")))
                self.assertEqual(graph.find(".//object").attrib, {"id": "a", "label": "PVA-PAAm Hydrogel Patch", "custom": "retain"})
                self.assertEqual(graph.find(".//mxCell[@id='wire']").get("target"), "c")
                self.assertEqual(graph.find(".//mxCell[@id='c']").get("parent"), "art")
                self.assertIsNone(graph.find(".//Array"))
                self.assertIsNone(graph.find(".//mxCell[@id='b']"))
                self.assertEqual(read_json(self.result)["edit_diff"]["change_count"], 8)
                self.assertEqual(self.audit(svg=False)["status"], "partial")

    def test_semantic_swaps_direction_polarity_and_missing_labels(self):
        spec = read_json(self.spec)
        spec["edges"][0].update(value=240, unit="ms")
        write_json(self.spec, spec)
        self.build()
        self.audit()
        baseline = self.svg.read_bytes()
        for change, code in (
            ("swap_node_labels", "semantic_label_mismatch"),
            ("reverse_geometry", "edge_direction_mismatch"),
            ("swap_edge_styles", "edge_polarity_mismatch"),
            ("remove_unit", "missing_measurement"),
            ("remove_label", "semantic_label_mismatch"),
            ("swap_legend_labels", "semantic_label_mismatch"),
            ("alter_marker_shape", "edge_polarity_mismatch"),
        ):
            with self.subTest(change=change):
                root = ET.fromstring(baseline)
                ids, parents = index_svg(root)
                if change in {"swap_node_labels", "swap_legend_labels"}:
                    a, b = (("label-afe-l0", "label-limiter-l0") if change == "swap_node_labels"
                            else ("legend-rel-label-causal", "legend-rel-label-inhibition"))
                    ids[a].text, ids[b].text = ids[b].text, ids[a].text
                elif change == "reverse_geometry":
                    line = ids["line-e1"]
                    for axis in ("x", "y"):
                        a, b = line.get(f"{axis}1"), line.get(f"{axis}2")
                        line.set(f"{axis}1", b)
                        line.set(f"{axis}2", a)
                elif change == "swap_edge_styles":
                    for name in ("stroke", "marker-end"):
                        a, b = ids["line-e1"], ids["line-e3"]
                        first, second = a.get(name), b.get(name)
                        a.set(name, second)
                        b.set(name, first)
                elif change == "remove_unit":
                    ids["label-edge-e1"].text = "240 response"
                elif change == "remove_label":
                    label = ids["label-edge-e2"]
                    parents[label].remove(label)
                else:
                    ids["arrow-inhibit"][0].set("y2", "1")
                self.write_svg(root)
                report = self.audit({code})
                self.assertFalse({"legend_fill_mismatch", "legend_edge_mismatch"} & {item["code"] for item in report["issues"]})

    def test_specific_source_pdf_pages_and_missing_attachment(self):
        payload = self.build()
        record = payload["provenance_records"][1]
        record["source_file"] = "wrong.txt"
        (self.input / "wrong.txt").write_text("Different material", encoding="utf-8")
        write_json(self.result, payload)
        self.audit({"quote_not_in_source"})
        record["source_file"] = "absent.md"
        write_json(self.result, payload)
        self.audit({"source_file_missing"})

        pdf = self.input / "paper.pdf"
        quote = "sensing unit consists of a PVA-PAAm Hydrogel Patch"
        sample_pdf(pdf, (240, 60), ("Unrelated first page", quote))
        record.update(source_file=pdf.name, page=2)
        write_json(self.result, payload)
        if importlib.util.find_spec("pypdf") or shutil.which("pdftotext"):
            self.assertIn(quote, read_source(self.input, pdf.name)[1])
            self.audit()
            record["page"] = 1
            write_json(self.result, payload)
            self.audit({"quote_not_in_source"})
        else:
            self.assertIn("source_unreadable", {item["code"] for item in self.audit()["degradations"]})
        with patch.dict(sys.modules, {"pypdf": None}), patch("schematic_sources.shutil.which", return_value=None):
            self.assertIn("source_unreadable", {item["code"] for item in self.audit()["degradations"]})

    def test_export_dimensions_dpi_fonts_and_freshness(self):
        spec = read_json(self.spec)
        spec["journal"] = {"width_mm": 180, "height_mm": 65, "dpi": 300, "font_family": "Fixture Serif"}
        write_json(self.spec, spec)
        payload = self.build()
        png, pdf = self.output / "diagram.png", self.output / "diagram.pdf"
        env = probe_environment(self.input)
        env.update(fonts=["Fixture Serif"], font_probe_error=None, render_backends=["rsvg-convert"])

        def fixture_renderer(backend, src, out, fmt, dpi, pixels):
            self.assertEqual(load_svg(src).get("width"), "180.000000mm")
            if fmt == "png":
                sample_png(out, *pixels, 72)
            else:
                sample_pdf(out, (180 / 25.4 * 72, 65 / 25.4 * 72), ("Fixture drawing",))

        with patch("schematic_exports._draw_svg", side_effect=fixture_renderer):
            exported = render_svg(self.svg, png, pdf, environment=env)
        self.assertEqual(set(exported["receipts"]), {"png", "pdf"}, exported)
        payload.update(render_report=exported)
        payload["exports"].update(png=png.name, pdf=pdf.name)
        write_json(self.result, payload)
        with patch("schematic_audit.probe_environment", return_value=env):
            report = self.audit()
            self.assertAlmostEqual(report["artifact_checks"]["png"]["dpi"][0], 300, delta=0.5)
            self.assertEqual(report["artifact_checks"]["png"]["width_px"], 2126)
            if env["commands"]["pdfinfo"] or env["python_modules"]["pypdf"]:
                self.assertEqual(report["artifact_checks"]["pdf"]["pages"], 1)
            sample_pdf(pdf, (180 / 25.4 * 72, 65 / 25.4 * 72), ("Different version",))
            self.audit({"stale_export_pdf"})
            sample_png(png, 140, 50, 72)
            pdf.write_bytes(b"%PDF-fake\n")
            self.audit({"png_dpi", "png_dimensions_dpi", "stale_export_png", "invalid_export_pdf"})
            root = load_svg(self.svg)
            root.set("width", "170mm")
            self.write_svg(root)
            self.audit({"svg_journal_dimensions", "stale_export_png"})
        bad_env = env | {"fonts": ["Another Font"], "render_backends": []}
        with patch("schematic_audit.probe_environment", return_value=bad_env):
            self.audit({"journal_font_unavailable"})
        retry = render_svg(self.svg, png, pdf, environment=bad_env)
        self.assertEqual(retry["receipts"], {})
        self.assertIsNone(retry["png"])
        self.assertIsNone(retry["pdf"])

    def test_bad_xml_editability_legend_overlap_and_missing_case(self):
        self.build()
        root = load_svg(self.svg)
        ids, _ = index_svg(root)
        ids["legend-cat-Protection"].set("fill", "#000000")
        ids["label-afe-l0"].set("x", "160")
        ids["label-afe-l0"].set("y", "36")
        self.write_svg(root)
        self.audit({"legend_fill_mismatch", "text_overlap"})
        self.svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><path d="M1 1 L2 2"/></svg>', encoding="utf-8")
        self.audit({"no_editable_text"})
        self.svg.write_text("<root/>", encoding="utf-8")
        self.audit({"invalid_svg_xml"})
        (self.input / "case.json").unlink()
        self.cli("schematic_builder", "probe", "--input-dir", self.input, "--output", self.result)
        self.assertEqual(read_json(self.result)["run_status"]["status"], "indeterminate")


if __name__ == "__main__":
    unittest.main(verbosity=2)
