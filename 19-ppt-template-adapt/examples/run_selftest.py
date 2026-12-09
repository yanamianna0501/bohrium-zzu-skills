"""Run synthetic contract, package, migration, rendering and mutation checks."""

from copy import deepcopy
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile
import zlib
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from layout_checks import png_has_content
from pptx_structure import NS, Package, stage_template, template_inventory
from template_common import contract_errors, executable, file_hash, optional, read_json, run_tool, write_json


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def invoke(script, *args, expected=0, cwd=None):
    completed = subprocess.run([sys.executable, "-B", str(SCRIPTS / script), *(str(arg) for arg in args)],
                               capture_output=True, text=True, cwd=cwd, timeout=240)
    require(completed.returncode == expected, f"{script} exit {completed.returncode}:\n"
            f"{completed.stdout}{completed.stderr}")
    return completed.stdout


def write_zip(path, entries):
    with ZipFile(path, "w", ZIP_DEFLATED) as package:
        for name, data in entries.items():
            package.writestr(name, data)


def zip_entries(path):
    with ZipFile(path) as package:
        return {name: package.read(name) for name in package.namelist()}


def make_png(path, varied=False):
    width, height = 12, 8

    def chunk(key, payload):
        return struct.pack(">I", len(payload)) + key + payload + struct.pack(">I", zlib.crc32(key + payload))

    pixel = b"\xff\xff\xff"
    row = b"\0" + (b"\x00\x10\xe0" if varied else pixel) + pixel * (width - 1)
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
                     chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


def minimal_template(path):
    p = NS["p"]
    r = NS["r"]
    write_zip(path, {
        "_rels/.rels": '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                       f'<Relationship Id="rId1" Type="{r}/officeDocument" Target="ppt/presentation.xml"/></Relationships>',
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                               '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-'
                               'officedocument.presentationml.template.main+xml"/></Types>',
        "ppt/presentation.xml": f'<p:presentation xmlns:p="{p}"><p:sldSz cx="9144000" cy="6858000"/></p:presentation>',
    })


def pure_checks(root):
    case = read_json(HERE / "case.json")
    result = read_json(HERE / "example_result.json")
    result["run_status"] = "success"
    result["output_contract"] = case["output_contract"]
    for name in case["output_contract"]["required_files"]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("placeholder fixture for contract-only validation", encoding="utf-8")
    require(not contract_errors(case, result, root), "valid nested contract rejected")
    result_path = root / "result.json"
    write_json(result_path, result)
    contract_cli = ["--case", HERE / "case.json", "--result", result_path, "--contract-only"]
    invoke("adapt_audit.py", *contract_cli)
    result["case_id"] = "wrong"
    del result["delivery"]["editable"]["format"]
    write_json(result_path, result)
    output = invoke("adapt_audit.py", *contract_cli, expected=1)
    require("output_contract=2" in output, output)
    schema_case = {"case_id": "array-case", "output_contract": {"properties": {
        "slides": {"type": "array", "items": {"type": "object", "required": ["page"]}}}}}
    require(any("$.slides[0].page" in message for message in contract_errors(
        schema_case, {"case_id": "array-case", "slides": [{}]}, root)), "nested array schema was ignored")
    make_png(root / "blank.png")
    make_png(root / "nonblank.png", varied=True)
    require(not png_has_content(root / "blank.png") and png_has_content(root / "nonblank.png"),
            "PNG content check failed")
    minimal_template(root / "minimal.potx")
    before = file_hash(root / "minimal.potx")
    converted = stage_template(root / "minimal.potx", root)
    require(converted.suffix == ".pptx" and file_hash(root / "minimal.potx") == before, "POTX mutated")
    with Package(converted) as package:
        require(template_inventory(package)["dimensions_emu"] == [9144000, 6858000], "converted package changed")
    resources = root / "environment" / "resources.yaml"
    resources.parent.mkdir()
    resources.write_text("tools:\n  - soffice\n  - pdftoppm\n", encoding="utf-8")
    inspection = root / "inspection.json"
    invoke("template_inspect.py", "--template", root / "minimal.potx", "--source", HERE / "paper_materials.md",
           "--output", inspection, cwd=root)
    inspected = read_json(inspection)
    require(inspected["environment"]["resources"]["status"] == "read", "resources.yaml not read")
    require(inspected["sources"][0]["pages"][0]["text_available"], "UTF-8 source missing")
    print("PASS pure Python: recursive contract, case_id, PNG detection, resource probe and POTX conversion")
    return resources


def test_fonts():
    available = {}
    if fontconfig := executable("fc-list"):
        catalog = run_tool([fontconfig, "-f", "%{family}\t%{file}\n"])
        for line in catalog.splitlines():
            families, separator, file = line.partition("\t")
            if separator and file:
                for name in families.split(","):
                    available[name.strip()] = Path(file).parent
    latin = next((name for name in ("Arial", "Liberation Sans", "DejaVu Sans") if name in available), "Arial")
    cjk = next((name for name in ("Arial Unicode MS", "Noto Sans CJK SC", "Source Han Sans SC",
                                 "Hiragino Sans GB") if name in available), "Noto Sans CJK SC")
    dirs = sorted({available[name] for name in (latin, cjk) if name in available})
    return latin, cjk, dirs, cjk in available


def fixture(root, pptx, latin="Arial", cjk="Arial Unicode MS"):
    from pptx.util import Inches, Pt
    from PIL import Image, ImageDraw, ImageFont

    target = pptx.Presentation()
    for layout in target.slide_layouts:
        for placeholder in layout.placeholders:
            kind = placeholder.placeholder_format.type.name
            if kind in {"TITLE", "CENTER_TITLE"} and placeholder.has_text_frame:
                for paragraph in placeholder.text_frame.paragraphs:
                    paragraph.font.size = Pt(30)
    sample = target.slides.add_slide(target.slide_layouts[0])
    sample.shapes.title.text = "Target sample; remove me"
    target.save(root / "template-base.pptx")
    entries = zip_entries(root / "template-base.pptx")
    pres = "ppt/presentation.xml"
    pres_rels = "ppt/_rels/presentation.xml.rels"
    master = "ppt/slideMasters/slideMaster1.xml"
    theme = "ppt/theme/theme1.xml"
    layout = "ppt/slideLayouts/slideLayout2.xml"
    rel_ns = NS["r"]
    entries[pres] = entries[pres].replace(b"</p:sldMasterIdLst>",
                                         b'<p:sldMasterId id="2147483700" r:id="rId90"/></p:sldMasterIdLst>')
    entries[pres_rels] = entries[pres_rels].replace(b"</Relationships>", (
        f'<Relationship Id="rId90" Type="{rel_ns}/slideMaster" Target="slideMasters/slideMaster9.xml"/>'
        '</Relationships>').encode())
    old_master = entries[master]
    entries["ppt/slideMasters/slideMaster9.xml"] = re.sub(
        rb"<p:sldLayoutIdLst>.*?</p:sldLayoutIdLst>",
        b'<p:sldLayoutIdLst><p:sldLayoutId id="2147483701" r:id="rId1"/></p:sldLayoutIdLst>', old_master,
        flags=re.DOTALL)
    package_rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    def rels(*rows):
        return (f'<Relationships xmlns="{package_rel}">' + "".join(
            f'<Relationship Id="rId{i}" Type="{rel_ns}/{kind}" Target="{path}"/>'
            for i, (kind, path) in enumerate(rows, 1)) + "</Relationships>").encode()
    entries["ppt/slideMasters/_rels/slideMaster9.xml.rels"] = rels(
        ("slideLayout", "../slideLayouts/slideLayout90.xml"), ("theme", "../theme/theme90.xml"))
    entries["ppt/slideLayouts/slideLayout90.xml"] = entries[layout].replace(b"Title and Content", b"Backup")
    entries["ppt/slideLayouts/_rels/slideLayout90.xml.rels"] = rels(
        ("slideMaster", "../slideMasters/slideMaster9.xml"))
    for name in (theme, "ppt/theme/theme90.xml"):
        latin_font, cjk_font = latin.encode(), cjk.encode()
        entries[name] = entries[theme].replace(b'typeface="Calibri"', b'typeface="' + latin_font + b'"').replace(
            b'typeface="Calibri Light"', b'typeface="' + latin_font + b'"').replace(
            b'<a:ea typeface=""/>', b'<a:ea typeface="' + cjk_font + b'"/>').replace(
            b'val="4F81BD"', b'val="176B87"' if name == theme else b'val="804A75"')
    entries["ppt/theme/theme90.xml"] = entries["ppt/theme/theme90.xml"].replace(
        b'name="Office Theme"', b'name="Synthetic Backup Theme"')
    types = entries["[Content_Types].xml"]
    prefix = "application/vnd.openxmlformats-officedocument."
    additions = "".join(f'<Override PartName="/{name}" ContentType="{prefix}{kind}+xml"/>'
                        for name, kind in (("ppt/slideMasters/slideMaster9.xml", "presentationml.slideMaster"),
                                           ("ppt/slideLayouts/slideLayout90.xml", "presentationml.slideLayout"),
                                           ("ppt/theme/theme90.xml", "theme")))
    entries["[Content_Types].xml"] = types.replace(b"</Types>", (additions + "</Types>").encode())
    write_zip(root / "template.pptx", entries)
    entries["[Content_Types].xml"] = entries["[Content_Types].xml"].replace(
        b"presentationml.presentation.main+xml", b"presentationml.template.main+xml")
    write_zip(root / "template.potx", entries)

    image = Image.new("RGB", (720, 400), "#f1f5f6")
    drawing = ImageDraw.Draw(image)
    label_font = ImageFont.load_default(size=24)
    drawing.line((65, 335, 659, 335), fill="#233940", width=4)
    drawing.line((65, 335, 65, 42), fill="#233940", width=4)
    for x, h, color, label, value in ((164, 238, "#176b87", "Sealed", "34 C"),
                                     (448, 210, "#73a8a1", "Vented", "30 C")):
        drawing.rectangle((x, 335 - h, x + 118, 334), fill=color)
        drawing.text((x + 19, 350), label, fill="#233940", font=label_font)
        drawing.text((x + 26, 296 - h), value, fill="#233940", font=label_font)
    image.save(root / "figure.png")

    start = pptx.Presentation()
    start.slide_width, start.slide_height = Inches(12), Inches(6.75)
    s = start.slides.add_slide(start.slide_layouts[1])
    s.shapes.title.text = "Old methods title"
    s.placeholders[1].text = "Same lamp for 20 minutes\nTemperature logged once per minute"
    s.notes_slide.notes_text_frame.text = "Explain the enclosure comparison and timing before giving any readings."
    s = start.slides.add_slide(start.slide_layouts[5])
    s.shapes.title.text = "Old figure title"
    s.shapes.add_picture(str(root / "figure.png"), Inches(.6), Inches(1.6), Inches(10), Inches(3))
    s.notes_slide.notes_text_frame.text = "Point to the two bars and identify each enclosure before reading its temperature."
    start.save(root / "starting.pptx")
    require(len(pptx.Presentation(root / "template.pptx").slide_masters) == 2, "second fixture master missing")


def full_checks(root, resources, pptx):
    for tool in ("soffice", "pdftoppm"):
        require(executable(tool), f"full self-test requires {tool}")
    latin, cjk, font_dirs, cjk_installed = test_fonts()
    fixture(root, pptx, latin, cjk)
    for name in ("case.json", "task.md", "paper_materials.md", "adaptation_plan.json"):
        shutil.copyfile(HERE / name, root / name)
    case, plan = root / "case.json", root / "adaptation_plan.json"
    inspected = root / "inspection.json"
    print(invoke("template_inspect.py", "--template", root / "template.potx",
                 "--starting-deck", root / "starting.pptx", "--source", root / "paper_materials.md",
                 "--resources", resources, "--output", inspected).strip())
    inspection = read_json(inspected)
    masters = inspection["target"]["masters"]
    require(len(masters) == 2 and len(masters[0]["layouts"]) == 11, "wrong master/layout inventory")
    require(masters[0]["themes"][0]["fonts"]["major"]["east_asian"] == cjk, "CJK theme lost")
    require(masters[0]["themes"][0]["colors"]["accent1"], "theme color missing")
    require(len(inspection["starting_deck"]["slides"]) == 2, "wrong starting-deck inventory")
    output = root / "output"
    fonts = [arg for directory in font_dirs for arg in ("--font-dir", directory)]
    print(invoke("adapt_deck.py", "--case", case, "--plan", plan, "--template", "template.potx",
                 "--starting-deck", "starting.pptx", "--resources", resources, "--output", output, *fonts).strip())
    result_path = output / "result.json"
    report_path = root / "audit.json"
    args = ["--case", case, "--result", result_path, "--target", "template.potx", "--plan", plan,
            "--starting-deck", "starting.pptx", "--report", report_path]
    print(invoke("adapt_audit.py", *args, "--finalize").strip())
    verified = read_json(report_path)
    pages = verified["details"]["pages"]
    require([pages[k] for k in ("pptx", "pdf", "png")] == [8, 8, 8], "real preview parity failed")
    require({item["script"] for item in verified["details"]["fonts"]["expected"]} >= {"latin", "ea"},
            "did not exercise Latin and CJK font checks")
    if cjk_installed:
        require(any(item["script"] == "ea" and item["seen_in_pdf"]
                    for item in verified["details"]["fonts"]["expected"]), "installed CJK template font missing from PDF")
    result = read_json(result_path)
    report = result["adaptation"]
    require(result["run_status"] == "success" and report["audit"]["status"] == "passed",
            "independent audit did not finalize the result")
    require(report["sample_slides_removed"] == 1 and report["slides"][-1]["layout"] == [1, 0],
            "did not exercise target sample removal and the second master")
    require(report["slides"][3]["tables"] and report["slides"][4]["figures"][0]["source_shape_id"] == 3,
            "native table or starting-deck figure not exercised")
    require(report["slides"][4]["notes"].startswith("Point to"), "source notes not migrated")
    require(any(slide["deviations"] for slide in report["slides"]), "no fallbacks were recorded")
    deck_path = output / "deck.pptx"
    original = deck_path.read_bytes()
    deck_time = deck_path.stat()
    original_entries = zip_entries(deck_path)
    with Package(deck_path) as package:
        deck = template_inventory(package)
        parts = [slide["part"] for slide in deck["slides"]]
        layout_one = deck["masters"][0]["layouts"][1]["part"]
        width = deck["dimensions_emu"][0]

    def mutate_slide(data, number, transform):
        part = parts[number - 1]
        slide = ET.fromstring(data[part])
        transform(slide)
        data[part] = ET.tostring(slide, encoding="utf-8", xml_declaration=True)

    def redirect(data, number, target):
        part = Path(parts[number - 1])
        key = (part.parent / "_rels" / (part.name + ".rels")).as_posix()
        relations = ET.fromstring(data[key])
        rule = next(row for row in relations if row.get("Type").endswith("/slideLayout"))
        rule.set("Target", "../slideLayouts/" + Path(target).name)
        data[key] = ET.tostring(relations, encoding="utf-8", xml_declaration=True)

    def negative(label, expected, edit_deck=None, edit_result=None, edit_preview=None):
        candidate = deepcopy(result)
        data = dict(original_entries)
        png = output / result["adaptation"]["render"]["pngs"][0]["file"]
        original_png = png.read_bytes()
        original_time = png.stat()
        try:
            if edit_deck:
                edit_deck(data)
                write_zip(deck_path, data)
                os.utime(deck_path, ns=(deck_time.st_atime_ns, deck_time.st_mtime_ns))
                digest = file_hash(deck_path)
                candidate["adaptation"]["deck_sha256"] = digest
                candidate["adaptation"]["render"]["from_deck_sha256"] = digest
            if edit_result:
                edit_result(candidate)
            if edit_preview:
                edit_preview(candidate, png)
            write_json(result_path, candidate)
            invoke("adapt_audit.py", *args, expected=1)
            detected = {finding["code"] for finding in read_json(report_path)["findings"]
                        if finding["level"] == "error"}
            require(expected in detected, f"{label}: expected {expected}, got {detected}")
            print(f"PASS negative: {label} -> {expected}")
        finally:
            if edit_deck:
                deck_path.write_bytes(original)
                os.utime(deck_path, ns=(deck_time.st_atime_ns, deck_time.st_mtime_ns))
            if edit_preview:
                png.write_bytes(original_png)
                os.utime(png, ns=(original_time.st_atime_ns, original_time.st_mtime_ns))
            write_json(result_path, result)

    negative("wrong master", "master_inheritance", lambda data: redirect(data, 8, layout_one))
    negative("wrong layout on correct master", "layout_mismatch", lambda data: redirect(data, 1, layout_one))
    negative("distorted image", "figure_aspect", lambda data: mutate_slide(
        data, 5, lambda slide: slide.find(".//p:pic/p:spPr/a:xfrm/a:ext", NS).set("cx", str(width // 3))))
    negative("text overflow", "text_overflow", lambda data: mutate_slide(
        data, 2, lambda slide: setattr(slide.find(".//p:sp/p:txBody/a:p/a:r/a:t", NS),
                                      "text", "Overflow beyond the template capacity " * 140)))

    def collide(slide):
        body = slide.findall(".//p:sp", NS)[1].find("p:spPr", NS)
        transform = ET.SubElement(body, "{" + NS["a"] + "}xfrm")
        ET.SubElement(transform, "{" + NS["a"] + "}off", {"x": "457200", "y": "277495"})
        ET.SubElement(transform, "{" + NS["a"] + "}ext", {"cx": "8229600", "cy": "1122363"})

    negative("placeholder collision", "placeholder_collision", lambda data: mutate_slide(data, 2, collide))

    def break_slide_number(slide):
        slide.find(".//a:fld/a:t", NS).text = "99"

    negative("wrong slide number", "footer_consistency", lambda data: mutate_slide(data, 2, break_slide_number))
    negative("missing nested output key", "output_contract", edit_result=lambda current:
             current["delivery"]["editable"].pop("format"))

    def ungrounded_quote(current):
        current["adaptation"]["slides"][2]["evidence"][0]["quote"] = (
            "Only one run was conducted per enclosure.")

    negative("quote outside declared section", "quote_ungrounded", edit_result=ungrounded_quote)

    def fabricated_claim(current):
        current["adaptation"]["slides"][2]["evidence"][0]["quote"] = "The device proved a universal cooling law."

    negative("fabricated quote", "quote_ungrounded", edit_result=fabricated_claim)

    def false_figure(current):
        current["adaptation"]["slides"][4]["figures"][0]["id"] = "Figure 99"

    negative("fabricated figure ID", "figure_ungrounded", edit_result=false_figure)

    def source_scope(current):
        other = root / "other.txt"
        other.write_text("Figure 99. Found only in another declared source.", encoding="utf-8")
        current["adaptation"]["sources"].append({"file": "other.txt", "sha256": file_hash(other)})
        false_figure(current)

    negative("figure ID from another file", "figure_ungrounded", edit_result=source_scope)
    negative("preview page parity", "page_parity", edit_result=lambda current:
             current["adaptation"]["render"]["pngs"].pop())
    negative("stale preview", "preview_freshness", edit_preview=lambda current, path: os.utime(path, (1, 1)))

    def blank_preview(current, path):
        make_png(path)
        current["adaptation"]["render"]["pngs"][0]["sha256"] = file_hash(path)

    negative("blank preview", "blank_png", edit_preview=blank_preview)
    print("PASS full pipeline: 8 editable slides / 8 PDF pages / 8 PNGs; 14 negative cases")


def main():
    with tempfile.TemporaryDirectory(prefix="ppt-template-selftest-") as temporary:
        base = Path(temporary)
        pure = base / "stdlib"
        pure.mkdir()
        resources = pure_checks(pure)
        pptx = optional("pptx")
        if pptx is None:
            fallback = base / "fallback"
            invoke("adapt_deck.py", "--case", HERE / "case.json", "--plan", HERE / "adaptation_plan.json",
                   "--template", "minimal.potx", "--input-root", pure, "--output", fallback,
                   "--resources", resources, expected=1)
            diagnostic = read_json(fallback / "result.json")["adaptation"]
            require(diagnostic["status"] == "failed" and not diagnostic["deck"] and
                    any("python-pptx unavailable" in item for item in diagnostic["uncertainties"]),
                    "missing python-pptx was not reported honestly")
            print("PASS missing python-pptx: diagnostic result retained without claiming an editable deck")
        else:
            # A bundled Python can have matching headless tool shims alongside it.
            bundled = Path(sys.prefix).parent / "bin" / "override"
            if (bundled / "soffice").is_file():
                os.environ["PATH"] = os.pathsep.join((str(bundled), os.environ.get("PATH", os.defpath)))
            end_to_end = base / "full"
            end_to_end.mkdir()
            full_checks(end_to_end, resources, pptx)
    print("SELFTEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
