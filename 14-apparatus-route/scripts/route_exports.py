"""Probe declared and actual tools, render the SVG, and verify export freshness and parity."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import zlib

from route_common import confined_path, local_name, norm_space, parse_svg, sha256_file, viewbox

COMMANDS = ("cairosvg", "rsvg-convert", "inkscape", "soffice", "pdftoppm", "pdftotext", "pdfinfo", "pdffonts", "fc-list")
MODULES = ("cairosvg", "fitz", "pypdf", "reportlab", "PIL", "yaml")
RENDERERS = ("rsvg-convert", "inkscape", "cairosvg", "PyMuPDF", "soffice")
RESOURCE_NAMES = (*COMMANDS, *MODULES, "scientific-python", "pdf-text-tool", "pdf-render-tool",
                  "font-discovery", "ocr-tool", "latex-compiler", "office-renderer", "browser-automation")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def command(args, timeout=35):
    reply = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if reply.returncode:
        raise ValueError(reply.stderr.strip()[-500:] or f"{args[0]} exited with {reply.returncode}")
    return reply.stdout


def probe_environment(input_dir=None, resources=None):
    candidates = [Path("environment/resources.yaml"), Path("../environment/resources.yaml"), Path("/environment/resources.yaml")]
    if input_dir is not None:
        candidates[:0] = [input_dir / "environment/resources.yaml", input_dir.parent / "environment/resources.yaml"]
    manifest = resources if resources is not None else next((path for path in candidates if path.is_file()), None)
    declared = {"path": str(manifest) if manifest else None, "status": "missing", "declared_resources": []}
    if manifest is not None:
        try:
            raw = manifest.read_text(encoding="utf-8")
            declarations = "\n".join(line.split("#", 1)[0] for line in raw.splitlines())
            declared.update(status="read", sha256=sha256_file(manifest), declared_resources=sorted({
                name for name in RESOURCE_NAMES if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", declarations, re.I)
            }))
        except (OSError, UnicodeError) as exc:
            declared.update(status="unreadable", reason=str(exc))
    commands = {name: bool(shutil.which(name)) for name in COMMANDS}
    modules, module_errors = {}, {}
    for name in MODULES:
        try:
            importlib.import_module(name)
            modules[name] = True
        except (ImportError, OSError, RuntimeError) as exc:
            modules[name] = False
            if not isinstance(exc, ModuleNotFoundError) or exc.name != name:
                module_errors[name] = str(exc)
    families = []
    font_error = "fc-list unavailable"
    if commands["fc-list"]:
        try:
            families = sorted({name.strip() for name in re.split(r"[,\n]", command(["fc-list", ":", "family"], timeout=8)) if name.strip()})
            font_error = None
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            font_error = str(exc)
    cjk = [name for name in families if re.search(r"noto.*(?:cjk|sc|tc|jp|kr)|source han|wenquanyi|simhei|simsun|yahei|pingfang|heiti", name, re.I)]
    preferred = (cjk or [name for name in families if name in {"DejaVu Sans", "Arial", "Liberation Sans"}] or ["Arial"])[0]
    return {"python": sys.version.split()[0], "resources_manifest": declared, "commands": commands,
            "python_modules": modules, "module_errors": module_errors, "cjk_fonts": cjk,
            "font_probe_error": font_error, "recommended_font_family": f"{preferred}, sans-serif"}


def svg_inches(root):
    width, height = viewbox(root)[2:]
    dims = []
    for key, default in zip(("width", "height"), (width, height)):
        value = root.get(key)
        if value is None or value.endswith("%"):
            value = str(default)
        match = re.fullmatch(r"\s*(\d+(?:\.\d*)?|\.\d+)(px|pt|pc|in|cm|mm)?\s*", value)
        if not match or float(match[1]) <= 0:
            raise ValueError(f"Unsupported SVG {key}: {value!r}")
        dims.append(float(match[1]) / {None: 96, "px": 96, "pt": 72, "pc": 6, "in": 1, "cm": 2.54, "mm": 25.4}[match[2]])
    return tuple(dims)


def png_chunks(path):
    data = path.read_bytes()
    if not data.startswith(PNG_MAGIC):
        raise ValueError("Invalid PNG signature")
    offset, seen_image = len(PNG_MAGIC), False
    while offset+12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, offset)
        end = offset+12+length
        if end > len(data):
            break
        payload = data[offset+8:end-4]
        if zlib.crc32(kind+payload) != struct.unpack_from(">I", data, end-4)[0]:
            raise ValueError("Invalid PNG chunk CRC")
        if offset == len(PNG_MAGIC) and (kind != b"IHDR" or length != 13):
            raise ValueError("Missing PNG header")
        yield kind, payload, data[offset:end]
        seen_image |= kind == b"IDAT" and length > 0
        if kind == b"IEND" and seen_image and length == 0 and end == len(data):
            return
        offset = end
    raise ValueError("Incomplete PNG data")


def png_info(path):
    dimensions, dpi = None, None
    for kind, payload, _ in png_chunks(path):
        if kind == b"IHDR":
            dimensions = struct.unpack_from(">II", payload)
        if kind == b"pHYs" and len(payload) == 9:
            x, y, unit = struct.unpack(">IIB", payload)
            dpi = (x*0.0254, y*0.0254) if unit == 1 else None
    if not dimensions or min(dimensions) < 1:
        raise ValueError("Invalid PNG dimensions")
    return dimensions, dpi


def _set_png_dpi(path, dpi):
    ppm = round(dpi/0.0254)
    phys = b"pHYs"+struct.pack(">IIB", ppm, ppm, 1)
    rewritten = bytearray(PNG_MAGIC)
    for kind, _, raw in png_chunks(path):
        if kind != b"pHYs":
            rewritten.extend(raw)
        if kind == b"IHDR":
            rewritten.extend(struct.pack(">I", 9)+phys+struct.pack(">I", zlib.crc32(phys)))
    path.write_bytes(rewritten)


def _pdf_info(path, env):
    raw = path.read_bytes()
    if not raw.startswith(b"%PDF-") or not raw.rstrip().endswith(b"%%EOF"):
        raise ValueError("Invalid PDF signature or trailer")
    if env["commands"]["pdfinfo"]:
        report = command(["pdfinfo", str(path)])
        count = re.search(r"^Pages:\s+(\d+)", report, re.M)
        size = re.search(r"^Page size:\s+([\d.]+) x ([\d.]+) pts", report, re.M)
        if count and size:
            return int(count[1]), (float(size[1]), float(size[2]))
    if env["python_modules"]["pypdf"]:
        from pypdf import PdfReader
        doc = PdfReader(path)
        return len(doc.pages), (float(doc.pages[0].mediabox.width), float(doc.pages[0].mediabox.height))
    if env["python_modules"]["fitz"]:
        import fitz
        with fitz.open(path) as doc:
            return len(doc), (doc[0].rect.width, doc[0].rect.height)
    return None, None


def _pdf_raster(pdf, png, dpi, env):
    if env["commands"]["pdftoppm"]:
        command(["pdftoppm", "-r", str(dpi), "-f", "1", "-l", "1", "-singlefile", "-png", str(pdf), str(png.with_suffix(""))])
        return "pdftoppm"
    if env["python_modules"]["fitz"]:
        import fitz
        with fitz.open(pdf) as document:
            document[0].get_pixmap(dpi=dpi, alpha=False).save(png)
        return "PyMuPDF"
    return None


def _svg_export(backend, source, target, fmt, dpi, dims, env):
    if backend == "rsvg-convert":
        unit_dpi = str(96 if fmt == "pdf" else dpi)
        command([backend, "-f", fmt, "-d", unit_dpi, "-p", unit_dpi, "-o", str(target), str(source)])
    elif backend == "inkscape":
        command([backend, str(source), f"--export-type={fmt}", f"--export-filename={target}", f"--export-dpi={dpi}"])
    elif backend == "cairosvg":
        size = [str(round(n*dpi)) for n in dims]
        if env["python_modules"]["cairosvg"]:
            import cairosvg
            options = {"output_width": int(size[0]), "output_height": int(size[1])} if fmt == "png" else {}
            getattr(cairosvg, f"svg2{fmt}")(url=str(source), write_to=str(target), **options)
        else:
            options = ["--output-width", size[0], "--output-height", size[1]] if fmt == "png" else []
            command([backend, str(source), "-f", fmt, "-o", str(target), *options])
    elif backend == "PyMuPDF":
        import fitz
        with fitz.open(source) as document:
            if fmt == "pdf":
                target.write_bytes(document.convert_to_pdf())
            else:
                document[0].get_pixmap(dpi=dpi, alpha=False).save(target)
    elif backend == "soffice" and fmt == "pdf":
        profile = target.parent / "soffice-profile"
        command([backend, f"-env:UserInstallation={profile.as_uri()}", "--headless", "--convert-to", "pdf:draw_pdf_Export",
                 "--outdir", str(target.parent), str(source)])
        converted = target.parent / f"{source.stem}.pdf"
        if converted.is_file() and converted != target:
            converted.replace(target)
    else:
        raise ValueError(f"{backend} cannot export SVG to {fmt}")
    if not target.is_file():
        raise ValueError(f"{backend} did not create {fmt.upper()}")


def _available(env):
    commands, mods = env["commands"], env["python_modules"]
    return [name for name in RENDERERS if commands.get(name) or
            (name == "cairosvg" and mods["cairosvg"]) or (name == "PyMuPDF" and mods["fitz"])]


def _compare_png(left, right, env, *, expected_exact=False):
    def image_stream(path):
        return [(kind, payload) for kind, payload, _ in png_chunks(path) if kind in {b"IHDR", b"PLTE", b"tRNS", b"IDAT"}]

    if image_stream(left) == image_stream(right):
        return "passed", "matching PNG image streams"
    if env["python_modules"]["PIL"]:
        from PIL import Image, ImageChops, ImageStat

        def normalized(path):
            with Image.open(path) as im:
                rgba = im.convert("RGBA")
                return Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba).convert("RGB")

        a, b = normalized(left), normalized(right)
        if a.size == b.size and ImageChops.difference(a, b).getbbox() is None:
            return "passed", "identical pixels"
        if expected_exact or any(abs(x-y) > 1 for x, y in zip(a.size, b.size)):
            return "failed", "different pixels"
        a.thumbnail((650, 650))
        delta = max(ImageStat.Stat(ImageChops.difference(a, b.resize(a.size))).mean)
        return ("passed" if delta <= 2.5 else "failed"), f"maximum channel mean absolute difference {delta:.3f}/255"
    return ("failed" if expected_exact else "unverified"), "image streams differ and Pillow is unavailable"


def _check_artifacts(root, pdf, png, dpi, env):
    errors, notes = [], []
    check = {"errors": errors, "unverified": notes}
    try:
        inches = svg_inches(root)
        pixels, density = png_info(png)
        pages, size = _pdf_info(pdf, env)
        check.update(png_pixels=pixels, png_dpi=density, pdf_pages=pages, pdf_size_pt=size)
        if size is not None and (pages != 1 or any(abs(p-d*72) > 1 for p, d in zip(size, inches))):
            errors.append("PDF page count or physical size differs from the SVG")
        if size is None:
            notes.append("PDF page size and count could not be verified")
        expected_inches = tuple(p/72 for p in size) if size else inches
        if any(abs(px-i*dpi) > 1.05 for px, i in zip(pixels, expected_inches)):
            errors.append("PNG pixel dimensions disagree with the page size and requested DPI")
        if density is None or any(abs(value-dpi) > 0.1 for value in density):
            errors.append("PNG DPI metadata disagrees with requested DPI")
        if env["python_modules"]["PIL"]:
            from PIL import Image
            with Image.open(png) as im:
                if all(low == high for low, high in im.convert("RGB").getextrema()):
                    errors.append("PNG is a single solid color")
        if env["commands"]["pdftotext"]:
            pdf_text = norm_space(command(["pdftotext", str(pdf), "-"]))
            check["pdf_text_check"] = "text present" if pdf_text else "no selectable text"
            svg_text = {norm_space("".join(el.itertext())) for el in root.iter() if local_name(el) == "text"}
            check["unmatched_svg_labels"] = sorted(label for label in svg_text if label and label not in pdf_text)
            if check["unmatched_svg_labels"]:
                notes.append("Some SVG text is absent from PDF text extraction; inspect the rendered labels")
        else:
            check["pdf_text_check"] = "unverified"
        if env["commands"]["pdffonts"]:
            fonts = command(["pdffonts", str(pdf)]).splitlines()[2:]
            check["pdf_fonts"] = fonts
            unembedded = [line.split()[0] for line in fonts if len(line.split()) > 5 and line.split()[-5] == "no"]
            check["pdf_font_embedding"] = "failed" if unembedded else "passed" if fonts else "unverified"
            if unembedded:
                notes.append(f"PDF reports unembedded fonts: {', '.join(unembedded)}")
        else:
            check["pdf_font_embedding"] = "unverified"
    except (OSError, ValueError, subprocess.SubprocessError, struct.error) as exc:
        errors.append(str(exc))
    return check


def render_svg(svg, png, pdf, dpi, env):
    root = parse_svg(svg)
    dims = svg_inches(root)
    report = {"status": "unavailable", "svg_sha256": sha256_file(svg), "dpi": dpi,
              "artifacts": {}, "errors": [], "attempts": []}
    if any(round(dim*dpi) < 1 for dim in dims) or dims[0]*dims[1]*dpi**2 > 64_000_000:
        report["errors"].append("Requested preview exceeds the supported raster dimensions")
        return report
    pdf.parent.mkdir(parents=True, exist_ok=True)
    for backend in _available(env):
        try:
            with TemporaryDirectory(prefix=".route-render-", dir=pdf.parent) as directory:
                stage = Path(directory)
                # Preserve relative SVG resources when the renderer opens the original source.
                out_pdf, out_png = stage/"preview.pdf", stage/"preview.png"
                _svg_export(backend, svg, out_pdf, "pdf", dpi, dims, env)
                rasterizer = _pdf_raster(out_pdf, out_png, dpi, env)
                if rasterizer is None:
                    _svg_export(backend, svg, out_png, "png", dpi, dims, env)
                _set_png_dpi(out_png, dpi)
                checks = _check_artifacts(root, out_pdf, out_png, dpi, env)
                if checks["errors"]:
                    raise ValueError("; ".join(checks["errors"]))
                if sha256_file(svg) != report["svg_sha256"]:
                    raise ValueError("SVG changed during rendering")
                hashes = {fmt: sha256_file(path) for fmt, path in (("png", out_png), ("pdf", out_pdf))}
                os.replace(out_pdf, pdf)
                os.replace(out_png, png)
                report.update(status="rendered", renderer=backend, rasterizer=rasterizer,
                              artifacts=hashes, checks=checks)
                return report
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            report["attempts"].append({"renderer": backend, "error": str(exc)})
    report["errors"].append("Available SVG renderers could not produce a verified PNG/PDF pair")
    return report


def verify_exports(svg, root, result, result_dir, env, *, reproduce=True):
    issues, warnings, paths = [], [], {}
    checks = {"pdf_png_parity": "unverified", "svg_pdf_parity": "unverified", "freshness": "unverified"}
    exports, record = result.get("exports", {}), result.get("render_report") or {}
    if not isinstance(exports, dict) or not isinstance(record, dict):
        return [{"code": "invalid_export_manifest"}], [], checks
    if not isinstance(record.get("artifacts", {}), dict):
        return [{"code": "invalid_export_manifest"}], [], checks
    digests = record.get("artifacts", {})
    for fmt in ("svg", "png", "pdf"):
        if not exports.get(fmt):
            if fmt == "svg" or fmt in digests:
                issues.append({"code": f"missing_{fmt}_export"})
            elif svg.with_suffix(f".{fmt}").is_file():
                warnings.append({"code": "untracked_preview", "format": fmt, "message": "Preview is not linked to the current SVG"})
            continue
        try:
            path = confined_path(result_dir, exports[fmt])
            if not path.is_file() or (fmt == "svg" and path != svg.resolve()):
                raise ValueError("Artifact missing or SVG path disagrees")
            paths[fmt] = path
            expected = record.get("svg_sha256") if fmt == "svg" else digests.get(fmt)
            if expected and sha256_file(path) != expected:
                issues.append({"code": "stale_svg_export" if fmt == "svg" else "stale_export", "format": fmt})
            elif not expected:
                warnings.append({"code": "export_freshness_unverified", "format": fmt})
        except (OSError, ValueError) as exc:
            issues.append({"code": f"invalid_{fmt}_export", "message": str(exc)})
    if not {"png", "pdf"}.issubset(paths):
        warnings.append({"code": "missing_export_pair", "message": "PNG and PDF previews require real rendered outputs"})
        return issues, warnings, checks
    dpi = record.get("dpi", 300)
    if type(dpi) is not int or not 1 <= dpi <= 1200:
        issues.append({"code": "invalid_export_dpi"})
        return issues, warnings, checks
    if svg_inches(root)[0] * svg_inches(root)[1] * dpi**2 > 64_000_000:
        issues.append({"code": "export_raster_budget_exceeded"})
        return issues, warnings, checks
    checks["freshness"] = "failed" if issues else "passed" if not warnings else "unverified"
    metadata = _check_artifacts(root, paths["pdf"], paths["png"], dpi, env) if reproduce or "checks" not in record else record["checks"]
    checks.update(metadata)
    issues.extend({"code": "export_geometry_error", "message": error} for error in metadata["errors"])
    warnings.extend({"code": "export_check_unverified", "message": note} for note in metadata["unverified"])
    if issues or not reproduce:
        return issues, warnings, checks
    try:
        with TemporaryDirectory(prefix="route-export-audit-") as directory:
            tmp = Path(directory)
            from_pdf = tmp/"current.png"
            rasterizer = _pdf_raster(paths["pdf"], from_pdf, dpi, env)
            if rasterizer:
                verdict, method = _compare_png(paths["png"], from_pdf, env, expected_exact=record.get("rasterizer") == rasterizer)
                checks.update(pdf_png_parity=verdict, pdf_png_method=f"{rasterizer}: {method}")
                renderer = record.get("renderer")
                if renderer in _available(env):
                    from_svg, new_pdf = tmp/"reproduced.png", tmp/"reproduced.pdf"
                    _svg_export(renderer, svg, new_pdf, "pdf", dpi, svg_inches(root), env)
                    _pdf_raster(new_pdf, from_svg, dpi, env)
                    verdict, method = _compare_png(from_pdf, from_svg, env, expected_exact=True)
                    checks.update(svg_pdf_parity=verdict, svg_pdf_method=f"{renderer} + {rasterizer}: {method}")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        warnings.append({"code": "export_parity_unverified", "message": str(exc)})
    for field in ("pdf_png_parity", "svg_pdf_parity"):
        if checks[field] == "failed":
            issues.append({"code": "export_parity_mismatch", "check": field})
        elif checks[field] == "unverified":
            warnings.append({"code": "export_parity_unverified", "check": field})
    return issues, warnings, checks
