"""Probe capabilities, render fresh SVG exports, and compare actual export content."""

import hashlib
from io import BytesIO
import importlib
import importlib.metadata
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

from pathway_common import confined_file, finite_number
from pathway_geometry import numbers, parse_svg

COMMANDS = ("rsvg-convert", "inkscape", "pdftoppm", "pdftotext", "pdfinfo", "pdffonts", "fc-list")
MODULES = {"cairosvg": "CairoSVG", "fitz": "PyMuPDF", "PIL": "Pillow", "reportlab": "reportlab",
           "pypdf": "pypdf", "yaml": "PyYAML"}
SVG_RENDERERS = ("rsvg-convert", "inkscape", "cairosvg", "fitz")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def digest(path):
    with path.open("rb") as stream:
        checksum = hashlib.sha256()
        for block in iter(lambda: stream.read(65536), b""):
            checksum.update(block)
    return checksum.hexdigest()


def _run(args, timeout=30):
    return subprocess.run(args, capture_output=True, timeout=timeout, check=True).stdout


def probe_environment(input_dir: Path | None = None, resources: Path | None = None) -> dict:
    commands = {}
    for name in COMMANDS:
        exe = shutil.which(name)
        row = {"available": False}
        if exe:
            version_flag = "-v" if name.startswith("pdf") else "--version"
            try:
                run = subprocess.run([exe, version_flag], capture_output=True, text=True, timeout=5)
                lines = (run.stdout + run.stderr).strip().splitlines()
                row.update(available=run.returncode == 0, version=lines[0] if lines else None)
            except (OSError, subprocess.SubprocessError) as exc:
                row["error"] = str(exc)
        commands[name] = row
    modules = {}
    for module, distribution in MODULES.items():
        try:
            loaded = importlib.import_module(module)
            try:
                version = importlib.metadata.version(distribution)
            except importlib.metadata.PackageNotFoundError:
                version = getattr(loaded, "__version__", None)
            modules[module] = {"available": True, "version": version}
        except ModuleNotFoundError as exc:
            modules[module] = {"available": False, "error": str(exc)}
        except Exception as exc:
            modules[module] = {"available": False, "error": str(exc)}

    candidates = [Path("environment/resources.yaml"), Path("/app/environment/resources.yaml"),
                  Path("/environment/resources.yaml")]
    if input_dir:
        candidates[:0] = [input_dir / "environment/resources.yaml", input_dir.parent / "environment/resources.yaml"]
    source = resources if resources is not None else next((p for p in candidates if p.is_file()), None)
    manifest = {"status": "missing"}
    if source:
        manifest["path"] = str(source)
        try:
            raw = source.read_text(encoding="utf-8")
            manifest["sha256"] = digest(source)
            manifest["mentioned_tools"] = [name for name in (*COMMANDS, *MODULES)
                                          if re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", raw, re.I)]
            if modules["yaml"]["available"]:
                import yaml
                yaml.safe_load(raw)
                manifest["status"] = "parsed"
            else:
                manifest["status"] = "read_text"
        except Exception as exc:
            manifest.update(status="unreadable", error=str(exc))
    fonts = []
    if commands["fc-list"]["available"]:
        try:
            families = _run(["fc-list", ":", "family"], 5).decode("utf-8", errors="replace")
            fonts = list(dict.fromkeys(f.strip() for f in re.split(r"[,\n]", families)
                                       if re.search(r"noto|source han|wenquanyi|yahei|simhei|cjk", f, re.I)))[:12]
        except (OSError, subprocess.SubprocessError):
            pass
    return {
        "python": sys.version.split()[0],
        "commands": {name: row["available"] for name, row in commands.items()},
        "python_modules": {name: row["available"] for name, row in modules.items()},
        "command_checks": commands, "module_checks": modules, "resources": manifest,
        "cjk_fonts": fonts, "recommended_font_family": f"{fonts[0] if fonts else 'DejaVu Sans'}, Arial, Helvetica, sans-serif",
    }


def svg_size(path):
    return svg_size_from_root(parse_svg(path))


def svg_size_from_root(root):
    vb = numbers(root.get("viewBox", ""))
    values = []
    for key, index in (("width", 2), ("height", 3)):
        raw = root.get(key)
        if raw is None and len(vb) == 4:
            values.append(vb[index])
            continue
        match = re.fullmatch(r"\s*([+0-9.eE-]+)\s*(px|in|cm|mm|pt|pc|Q)?\s*", raw or "")
        if not match:
            raise ValueError(f"SVG {key} must use an absolute length")
        factor = {None: 1, "px": 1, "in": 96, "cm": 96/2.54, "mm": 96/25.4,
                  "pt": 96/72, "pc": 16, "Q": 96/101.6}
        values.append(finite_number(match[1])*factor[match[2]])
    if min(values) <= 0:
        raise ValueError("SVG dimensions must be positive")
    return tuple(values)


def pixel_size(size, dpi):
    pix = tuple(max(1, round(v*dpi/96)) for v in size)
    if max(pix) > 16000 or pix[0]*pix[1] > 60_000_000:
        raise ValueError("PNG exceeds 60 megapixels or 16000 pixels on one axis")
    return pix


def png_signature(path, *, decode=False):
    """Check PNG chunk integrity and fingerprint the compressed pixel stream."""
    with path.open("rb") as stream:
        if stream.read(8) != PNG_MAGIC:
            raise ValueError("Not a PNG")
        header = None
        pixels = hashlib.sha256()
        palette = {}
        compressed = bytearray()
        seen_data = False
        while length_bytes := stream.read(4):
            if len(length_bytes) != 4:
                raise ValueError("Truncated PNG")
            length = int.from_bytes(length_bytes, "big")
            kind = stream.read(4)
            if length > 160_000_000:
                raise ValueError("Oversized PNG chunk")
            data = stream.read(length)
            crc = stream.read(4)
            if len(data) != length or len(crc) != 4 or int.from_bytes(crc, "big") != zlib.crc32(data, zlib.crc32(kind)):
                raise ValueError("Truncated or corrupt PNG chunk")
            if header is None:
                if kind != b"IHDR" or len(data) != 13:
                    raise ValueError("Missing PNG header")
                header = data
            if kind in {b"PLTE", b"tRNS"}:
                palette[kind] = data
            if kind == b"IDAT":
                seen_data = True
                pixels.update(data)
                if decode:
                    compressed.extend(data)
            if kind == b"IEND" and not length and seen_data and not stream.read(1):
                size = struct.unpack(">II", header[:8])
                if min(size) <= 0 or size[0]*size[1] > 60_000_000:
                    raise ValueError("Invalid PNG dimensions")
                if decode:
                    return header, palette, _unfilter_png(header, size, compressed)
                return size, (header, palette, pixels.hexdigest())
        raise ValueError("Incomplete PNG")


def _unfilter_png(header, size, compressed):
    width, height = size
    depth, color, compression, filtering, interlace = header[8:]
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if depth != 8 or compression or filtering or interlace or bpp is None:
        return None
    stride = width*bpp
    expected = (stride+1)*height
    inflater = zlib.decompressobj()
    filtered = inflater.decompress(compressed, expected+1)
    if len(filtered) != expected or not inflater.eof or inflater.unused_data:
        raise ValueError("Invalid PNG pixel data")
    previous = bytearray(stride)
    checksum = hashlib.sha256()
    for start in range(0, expected, stride+1):
        method = filtered[start]
        row = bytearray(filtered[start+1:start+1+stride])
        if method > 4:
            raise ValueError("Invalid PNG filter")
        if method:
            for i, value in enumerate(row):
                left = row[i-bpp] if i >= bpp else 0
                above = previous[i]
                if method == 1:
                    prediction = left
                elif method == 2:
                    prediction = above
                elif method == 3:
                    prediction = (left+above)//2
                else:
                    upper_left = previous[i-bpp] if i >= bpp else 0
                    base = left+above-upper_left
                    prediction = min((left, above, upper_left), key=lambda n: abs(base-n))
                row[i] = (value+prediction) & 255
        checksum.update(row)
        previous = row
    return checksum.hexdigest()


def pdf_size(path):
    with path.open("rb") as stream:
        if not stream.read(8).startswith(b"%PDF-"):
            raise ValueError("Not a PDF")
    if exe := shutil.which("pdfinfo"):
        try:
            output = _run([exe, "-box", str(path)]).decode("utf-8", errors="replace")
            pages = re.search(r"^Pages:\s+(\d+)", output, re.M)
            size = re.search(r"^Page size:\s+([\d.]+)\s+x\s+([\d.]+) pts", output, re.M)
            if not pages or not size or pages[1] != "1":
                raise ValueError("Expected one readable PDF page")
            return float(size[1]), float(size[2])
        except subprocess.CalledProcessError as exc:
            raise ValueError("Unreadable PDF") from exc
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    reader = PdfReader(path)
    if len(reader.pages) != 1:
        raise ValueError("Expected one PDF page")
    page = reader.pages[0]
    size = float(page.mediabox.width), float(page.mediabox.height)
    return size[::-1] if page.rotation % 180 else size


def _render(backend, source, dest, fmt, size, dpi):
    width, height = pixel_size(size, dpi) if fmt == "png" else (None, None)
    if backend == "rsvg-convert":
        scale = ["-w", str(width), "-h", str(height)] if fmt == "png" else []
        _run(["rsvg-convert", "-f", fmt, *scale, "-o", str(dest), str(source)])
    elif backend == "inkscape":
        scale = [f"--export-width={width}", f"--export-height={height}"] if fmt == "png" else []
        _run(["inkscape", str(source), "--export-area-page", f"--export-type={fmt}",
              f"--export-filename={dest}", *scale])
    elif backend == "cairosvg":
        import cairosvg
        if fmt == "png":
            cairosvg.svg2png(url=str(source), write_to=str(dest), dpi=96, output_width=width, output_height=height)
        else:
            cairosvg.svg2pdf(url=str(source), write_to=str(dest), dpi=96)
    elif backend == "fitz":
        import fitz
        with fitz.open(str(source)) as doc:
            if fmt == "png":
                page = doc[0]
                page.get_pixmap(matrix=fitz.Matrix(width/page.rect.width, height/page.rect.height)).save(str(dest))
            else:
                dest.write_bytes(doc.convert_to_pdf())
    else:
        raise ValueError(f"Unrecognized renderer {backend}")


def _backend_list(env):
    return [name for name in SVG_RENDERERS if env["commands"].get(name) or env["python_modules"].get(name)]


def _dimensions(path, fmt, size, dpi):
    if fmt == "png":
        actual, _ = png_signature(path)
        expected = pixel_size(size, dpi)
        if any(abs(a-b) > 1 for a, b in zip(actual, expected)):
            raise ValueError(f"PNG dimensions {actual} differ from {expected} at {dpi} DPI")
        return actual
    actual = pdf_size(path)
    expected = tuple(v*72/96 for v in size)
    if actual and any(abs(a-b) > 1 for a, b in zip(actual, expected)):
        raise ValueError(f"PDF page dimensions {actual} differ from {expected} points")
    return actual


def render_svg(svg_path: Path, png_path: Path | None = None, pdf_path: Path | None = None,
               dpi: int = 300, env: dict | None = None) -> dict:
    rep = {"svg": str(svg_path), "png": None, "pdf": None, "backends_used": [], "errors": [],
           "dpi": dpi, "source_sha256": digest(svg_path), "artifacts": {}}
    env = env if env is not None else probe_environment()
    destinations = [(fmt, dest) for fmt, dest in (("png", png_path), ("pdf", pdf_path)) if dest is not None]
    if any(dest.resolve() == svg_path.resolve() for _, dest in destinations):
        raise ValueError("Export path points at editable SVG")
    for _, dest in destinations:
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Remove stale outputs under the selected stem even if no renderer succeeds.
        dest.unlink(missing_ok=True)
    try:
        size = svg_size(svg_path)
    except (OSError, ValueError) as exc:
        rep["errors"].append(f"SVG preview sizing failed: {exc}")
        return rep
    for fmt, dest in destinations:
        for name in _backend_list(env):
            try:
                with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
                    fresh = Path(scratch) / dest.name
                    _render(name, svg_path, fresh, fmt, size, dpi)
                    measured = _dimensions(fresh, fmt, size, dpi)
                    rep["artifacts"][fmt] = {"sha256": digest(fresh), "renderer": name, "dimensions": measured}
                    os.replace(fresh, dest)
                rep[fmt] = str(dest)
                rep["backends_used"].append(f"{name}:{fmt}")
                break
            except Exception as exc:
                rep["errors"].append(f"{name}:{fmt}: {exc}")
        if not rep[fmt]:
            rep["errors"].append(f"{fmt.upper()} rendering unavailable")
    return rep


def _raster_pdf(path, base):
    if exe := shutil.which("pdftoppm"):
        _run([exe, "-r", "96", "-singlefile", str(path), str(base)])
        return base.with_suffix(".ppm").read_bytes()
    try:
        import fitz
    except ImportError:
        return None
    with fitz.open(str(path)) as document:
        return document[0].get_pixmap(dpi=96).tobytes("ppm")


def _same_png(a, b):
    if png_signature(a)[1] == png_signature(b)[1]:
        return True
    try:
        from PIL import Image
    except ImportError:
        first_header, first_palette, first_pixels = png_signature(a, decode=True)
        second_header, second_palette, second_pixels = png_signature(b, decode=True)
        if first_header == second_header and first_palette == second_palette and first_pixels and second_pixels:
            return first_pixels == second_pixels
        return None
    with Image.open(a) as first, Image.open(b) as second:
        return first.size == second.size and first.convert("RGBA").tobytes() == second.convert("RGBA").tobytes()


def verify_exports(svg_path, result, result_dir, issues, warnings, env=None):
    exports = result.get("exports")
    if not isinstance(exports, dict):
        issues.append({"code": "invalid_exports"})
        return {}
    resolved_svg = confined_file(result_dir, exports.get("svg"))
    if resolved_svg != svg_path.resolve():
        issues.append({"code": "svg_export_mismatch"})
    render = result.get("render_report")
    render = render if isinstance(render, dict) else {}
    if render.get("source_sha256") and render["source_sha256"] != digest(svg_path):
        issues.append({"code": "stale_export_source"})
    records = render.get("artifacts", {})
    records = records if isinstance(records, dict) else {}
    dpi = render.get("dpi", 300)
    if type(dpi) is not int or dpi <= 0:
        issues.append({"code": "invalid_export_dpi"})
        return {}
    env = env if env is not None else probe_environment()
    size = svg_size(svg_path)
    checks = {}
    verified_paths = {}
    with tempfile.TemporaryDirectory() as scratch:
        tmp = Path(scratch)
        for fmt in ("png", "pdf"):
            checks[fmt] = {"status": "unverified"}
            if fmt not in exports:
                warnings.append({"code": "missing_preview", "format": fmt})
                continue
            try:
                path = confined_file(result_dir, exports[fmt])
                if path is None:
                    raise ValueError("Export path does not resolve to a file under the output directory")
                dims = _dimensions(path, fmt, size, dpi)
                record = records.get(fmt, {})
                record = record if isinstance(record, dict) else {}
                if record.get("sha256") and record["sha256"] != digest(path):
                    issues.append({"code": "export_hash_mismatch", "format": fmt})
                checks[fmt]["dimensions"] = dims
                backend = record.get("renderer")
                candidates = _backend_list(env)
                if backend:
                    candidates = [backend] if backend in candidates else []
                if not candidates or dims is None:
                    warnings.append({"code": "export_parity_unverified", "format": fmt,
                                     "reason": "Renderer or dimension reader unavailable"})
                    continue
                comparison = None
                mismatches = False
                failures = []
                for backend in candidates:
                    fresh = tmp / f"fresh.{fmt}"
                    fresh.unlink(missing_ok=True)
                    try:
                        _render(backend, svg_path, fresh, fmt, size, dpi)
                        if fmt == "png":
                            comparison = _same_png(path, fresh)
                        else:
                            first = _raster_pdf(path, tmp / "supplied")
                            second = _raster_pdf(fresh, tmp / "reference")
                            comparison = first == second if first is not None and second is not None else None
                        if comparison is not None:
                            mismatches |= comparison is False
                            checks[fmt]["renderer"] = backend
                        if comparison is True or record.get("renderer") and comparison is not None:
                            break
                    except Exception as exc:
                        failures.append(f"{backend}: {exc}")
                if comparison is True:
                    checks[fmt]["status"] = "verified"
                    verified_paths[fmt] = path
                elif mismatches:
                    checks[fmt]["status"] = "mismatch"
                    issues.append({"code": "export_content_mismatch", "format": fmt})
                else:
                    warnings.append({"code": "export_parity_unverified", "format": fmt,
                                     "reason": "; ".join(failures) or "Pixel comparison unavailable"})
            except Exception as exc:
                checks[fmt]["status"] = "invalid"
                issues.append({"code": f"invalid_{fmt}_export", "message": str(exc)})
        if verified_paths.keys() == {"png", "pdf"}:
            try:
                distance = _preview_distance(verified_paths["png"], verified_paths["pdf"], tmp)
                if distance is None:
                    checks["png_pdf"] = {"status": "unverified"}
                    warnings.append({"code": "cross_format_pixels_unverified", "reason": "Pillow or PDF rasterizer unavailable"})
                else:
                    mean, fraction = distance
                    matched = mean <= 5 and fraction <= 0.08
                    checks["png_pdf"] = {"status": "verified" if matched else "mismatch",
                                         "mean_channel_difference": round(mean, 3),
                                         "fraction_pixels_difference_above_48": round(fraction, 4)}
                    if not matched:
                        issues.append({"code": "cross_format_content_mismatch"})
            except Exception as exc:
                checks["png_pdf"] = {"status": "unverified"}
                warnings.append({"code": "cross_format_pixels_unverified", "reason": str(exc)})
    return checks


def _preview_distance(png, pdf, directory):
    try:
        from PIL import Image, ImageChops, ImageStat
    except ImportError:
        return None
    raster = _raster_pdf(pdf, directory / "cross-format")
    if raster is None:
        return None
    with Image.open(png) as image, Image.open(BytesIO(raster)) as page:
        alpha = image.convert("RGBA")
        white = Image.new("RGBA", alpha.size, "white")
        white.alpha_composite(alpha)
        scaled = white.convert("RGB").resize(page.size, Image.Resampling.LANCZOS)
        delta = ImageChops.difference(scaled, page.convert("RGB"))
        channels = delta.split()
        maximum = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
        fraction = sum(maximum.histogram()[49:])/(page.width*page.height)
        return sum(ImageStat.Stat(delta).mean)/3, fraction
