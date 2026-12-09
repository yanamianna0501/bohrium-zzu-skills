"""Geometry, editable text capacity and image checks on actual slide XML."""

import math
from pathlib import Path
import re
import struct
import unicodedata
import zlib

from pptx_structure import (EMU_PT, FOOTER_TYPES, NS, REL_EMBED, TITLE_TYPES, blocks, bounds,
                            local, master_shape, placeholder, shape_id, shapes, shell_shape, xfind)
from template_common import InputError, optional, sha

def image_size(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        return struct.unpack_from(">II", data, 16)
    if data.startswith((b"GIF87a", b"GIF89a")) and len(data) >= 10:
        return struct.unpack_from("<HH", data, 6)
    image = optional("PIL.Image")
    if image:
        from io import BytesIO
        with image.open(BytesIO(data)) as asset:
            return asset.size
    raise InputError("raster dimensions require Pillow for this format")


def png_has_content(path):
    """Pillow handles all PNGs, with a standard-library fallback for Poppler's RGB PNGs."""
    image = optional("PIL.Image")
    if image:
        with image.open(path) as source:
            if source.format != "PNG":
                raise InputError("preview is not a PNG")
            rgba = source.convert("RGBA")
            white = image.new("RGBA", rgba.size, "white")
            white.alpha_composite(rgba)
            white.thumbnail((480, 480))
            return any(high - low > 5 for low, high in white.convert("RGB").getextrema())
    raw = Path(path).read_bytes()
    if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) < 33:
        raise InputError("invalid PNG header")
    w, h, depth, color, _, _, interlace = struct.unpack_from(">IIBBBBB", raw, 16)
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color)
    if depth != 8 or interlace or not channels or not w or not h or w * h > 25_000_000:
        raise InputError("install Pillow for indexed/interlaced or oversized PNGs")
    compressed = []
    offset = 8
    while offset + 12 <= len(raw):
        size, kind = struct.unpack_from(">I4s", raw, offset)
        if offset + 12 + size > len(raw):
            raise InputError("truncated PNG data")
        data = raw[offset + 8:offset + 8 + size]
        if zlib.crc32(kind + data) != struct.unpack_from(">I", raw, offset + 8 + size)[0]:
            raise InputError("PNG CRC mismatch")
        offset += 12 + size
        if kind == b"IDAT":
            compressed.append(data)
        if kind == b"IEND":
            break
    stride = w * channels
    decoder = zlib.decompressobj()
    scan = decoder.decompress(b"".join(compressed), h * (stride + 1) + 1)
    if not decoder.eof or len(scan) != h * (stride + 1):
        raise InputError("invalid PNG scanline length")
    previous = bytearray(stride)
    first = None
    for y in range(h):
        start = y * (stride + 1)
        method = scan[start]
        row = bytearray(scan[start + 1:start + 1 + stride])
        if method:
            if method > 4:
                raise InputError("unknown PNG filter")
            for i in range(stride):
                left = row[i - channels] if i >= channels else 0
                up = previous[i]
                diagonal = previous[i - channels] if i >= channels else 0
                if method == 4:
                    prediction = left + up - diagonal
                    neighbors = (left, up, diagonal)
                    factor = min(neighbors, key=lambda n: abs(prediction - n))
                else:
                    factor = (left, up, (left + up) // 2)[method - 1]
                row[i] = (row[i] + factor) & 255
        previous = row
        for x in range(0, stride, channels):
            pixel = row[x:x + channels]
            if color in {4, 6}:
                alpha = pixel.pop()
                pixel = bytearray((item * alpha + 255 * (255 - alpha)) // 255 for item in pixel)
            if first is None:
                first = pixel
            elif any(abs(a - b) > 5 for a, b in zip(first, pixel)):
                return True
    return False


def glyph_width(char):
    if unicodedata.combining(char) or char == "\u200d":
        return 0.0
    if unicodedata.east_asian_width(char) in {"W", "F"}:
        return 1.0
    if char.isspace():
        return .30
    if char in "ilI|.,:;!'":
        return .29
    if char in "MW@%":
        return .83
    return .63 if char.isupper() else .53


def is_cjk(value):
    return any(unicodedata.east_asian_width(char) in {"W", "F"} and not char.isspace()
               for char in value)


def table_cells(element, outer):
    table = xfind(element, "a:graphic/a:graphicData/a:tbl")
    if table is None or outer is None:
        return
    columns = [int(column.get("w")) for column in table.findall("a:tblGrid/a:gridCol", NS)]
    y = outer[1]
    for i, row in enumerate(table.findall("a:tr", NS), 1):
        x = outer[0]
        height = int(row.get("h"))
        for j, (width, cell) in enumerate(zip(columns, row.findall("a:tc", NS)), 1):
            yield i, j, cell, [x, y, width, height]
            x += width
        y += height


def attr(records, name, default):
    return next((r.get(name) for r in records if r is not None and r.get(name) is not None), default)


def defaults_for(paragraph, ancestors, master, kind):
    level = int(attr([xfind(paragraph, "a:pPr")], "lvl", 0)) + 1
    style_name = ("titleStyle" if kind in TITLE_TYPES else
                  "bodyStyle" if kind in {"body", "obj", "subTitle"} else "otherStyle")
    candidates = [xfind(paragraph, "a:pPr")]
    for ancestor in ancestors:
        text = xfind(ancestor, f"p:txBody/a:lstStyle/a:lvl{level}pPr")
        candidates.append(text)
        candidates.append(xfind(ancestor, "p:txBody/a:p/a:pPr"))
        if (sample := xfind(ancestor, "p:txBody/a:p/a:r/a:rPr")) is not None:
            candidates.append(sample)
    candidates.append(xfind(master, f"p:txStyles/p:{style_name}/a:lvl{level}pPr"))
    return candidates


def script_name(lang):
    lang = lang.casefold()
    if lang.startswith("ja"):
        return "Jpan"
    if lang.startswith("ko"):
        return "Hang"
    if lang.startswith("zh") and any(variant in lang for variant in ("tw", "hk", "hant", "mo")):
        return "Hant"
    return "Hans"


def actual_font(tag, records, themes, lang, default_tier):
    font = next((node.get("typeface") for record in records
                 if (node := xfind(record, f"a:{tag}")) is not None and node.get("typeface")), "")
    if font and not font.startswith("+"):
        return font
    tier = ("major" if font.startswith("+mj") else "minor") if font else default_tier
    family = themes.get(tier, {})
    if tag == "ea":
        return family.get("east_asian") or family.get("cjk_by_script", {}).get(script_name(lang))
    return family.get("latin")


def estimate_text(element, box, ancestors, master, themes, fonts, active, cell=False):
    body = xfind(element, "a:txBody" if cell else "p:txBody")
    if body is None:
        return None
    token = placeholder(element)
    kind = token[1] if token else ""
    bodies = [xfind(body, "a:bodyPr"), *(xfind(ancestor, "p:txBody/a:bodyPr") for ancestor in ancestors)]
    props = [xfind(element, "a:tcPr")] if cell else bodies
    margins = (("marL", "marR", "marT", "marB") if cell else ("lIns", "rIns", "tIns", "bIns"))
    lp, rp, tp, bp = [int(attr(props, key, default)) / EMU_PT for key, default in
                      zip(margins, (91440, 91440, 45720, 45720))]
    tiers = "major" if kind in TITLE_TYPES else "minor"
    if not any(block.strip() for block in blocks(element)):
        return None
    if box:
        width, height = box[2] / EMU_PT - lp - rp, box[3] / EMU_PT - tp - bp
    else:
        width = height = math.inf
    if min(width, height) <= 0:
        return "nonpositive text content area"
    total_height, worst_ratio = 0.0, 0.0
    wrap = attr(bodies, "wrap", "square") != "none"
    nonstandard = attr(bodies, "vert", "horz") != "horz" or int(attr(bodies, "numCol", 1)) != 1
    for paragraph in body.findall("a:p", NS):
        hierarchy = defaults_for(paragraph, ancestors, master, kind)
        defaults = [xfind(node, "a:defRPr") if node is None or local(node.tag) != "rPr" else node
                    for node in hierarchy]
        default_size = int(attr(defaults, "sz", 1800)) / 100
        available = width - max(0, int(attr(hierarchy, "marL", 0)) / EMU_PT)
        if available <= 0:
            return "paragraph indentation exceeds content width"
        tokens = []
        for run in paragraph:
            if local(run.tag) == "br":
                tokens.append(("\n", default_size))
                continue
            value = xfind(run, "a:t")
            if value is None or not value.text:
                continue
            properties = [xfind(run, "a:rPr"), *defaults]
            run_size = int(attr(properties, "sz", default_size * 100)) / 100
            language = attr(properties, "lang", "zh-CN" if is_cjk(value.text) else "en-US")
            for tag, used in (("latin", any(char.isascii() and char.isalnum() for char in value.text)),
                              ("ea", is_cjk(value.text))):
                if used:
                    family = actual_font(tag, properties, themes, language, tiers)
                    if family:
                        fonts.add((tag, family))
                    else:
                        active.add(tag)
            fragments = re.findall(r"[^\S\n]+|\n|[^\s]+", value.text)
            for fragment in fragments:
                if not is_cjk(fragment):
                    tokens.append((fragment, run_size))
                    continue
                tokens.extend((content, run_size) for content in re.findall(
                    r"[A-Za-z0-9_./%+-]+|[^A-Za-z0-9_./%+-]", fragment))
        if nonstandard:
            active.add("nonstandard text orientation or columns requires visual inspection")
            continue
        position, line_size, line_count_height = 0, 0, 0
        explicit_spacing = next((xfind(item, "a:lnSpc/a:spcPts") for item in hierarchy
                                 if xfind(item, "a:lnSpc/a:spcPts") is not None), None)
        percent_spacing = next((xfind(item, "a:lnSpc/a:spcPct") for item in hierarchy
                                if xfind(item, "a:lnSpc/a:spcPct") is not None), None)
        line_factor = int(percent_spacing.get("val")) / 100000 if percent_spacing is not None else 1

        def line_height(pt):
            return int(explicit_spacing.get("val")) / 100 if explicit_spacing is not None else pt * 1.14 * line_factor

        for token_text, pt in tokens:
            if token_text == "\n":
                line_count_height += line_height(line_size or pt)
                position, line_size = 0, 0
                continue
            token_width = sum(glyph_width(char) for char in token_text) * pt
            if wrap and position and position + token_width > available and not token_text.isspace():
                line_count_height += line_height(line_size or pt)
                position, line_size = 0, 0
            if token_text.isspace() and not position:
                continue
            line_size = max(line_size, pt)
            position += token_width
            if not token_text.isspace():
                worst_ratio = max(worst_ratio, position / available)
        total_height += line_count_height + line_height(line_size or default_size)
        for spacer in ("a:spcBef", "a:spcAft"):
            amount = next((xfind(item, f"{spacer}/a:spcPts") for item in hierarchy
                           if xfind(item, f"{spacer}/a:spcPts") is not None), None)
            if amount is not None:
                total_height += int(amount.get("val")) / 100
    if total_height > height * 1.10 + 2 or worst_ratio > 1.08:
        return f"estimated {total_height:.1f} pt of {height:.1f} pt high, widest line {worst_ratio:.0%} of available width"
    return None


def contained(inner, outer, tolerance=EMU_PT):
    return (inner[0] >= outer[0] - tolerance and inner[1] >= outer[1] - tolerance
            and inner[0] + inner[2] <= outer[0] + outer[2] + tolerance
            and inner[1] + inner[3] <= outer[1] + outer[3] + tolerance)


def intersection_ratio(first, second):
    overlap_w = min(first[0] + first[2], second[0] + second[2]) - max(first[0], second[0])
    overlap_h = min(first[1] + first[3], second[1] + second[3]) - max(first[1], second[1])
    area = min(first[2] * first[3], second[2] * second[3])
    return overlap_w * overlap_h / area if min(overlap_w, overlap_h, area) > 0 else 0


def check_slide(package, slide_part, layout_part, record, layout_meta, deck_size, themes, issue, warn, fonts):
    slide, layout = package.xml(slide_part), package.xml(layout_part)
    master = package.xml(package.related(layout_part, "slideMaster")[0])
    children = shapes(slide)
    numbered = {shape_id(shape): shape for shape in children}
    if len(numbered) != len(children):
        issue("shape_id_conflict", "duplicate shape identifiers")
    boxes = []
    font_unknown = set()
    active_footers = {}
    for element in children:
        number = shape_id(element)
        kind = local(element.tag)
        ph = placeholder(element)
        inherited = shell_shape(element, layout)
        ancestor = master_shape(inherited if inherited is not None else element, master) if ph else None
        ancestors = [shape for shape in (inherited, ancestor) if shape is not None]
        box = next((value for shape in (element, *ancestors) if (value := bounds(shape))), None)
        if ph is not None:
            if ph[1] in FOOTER_TYPES:
                if ph[1] in active_footers:
                    issue("footer_consistency", f"duplicate {ph[1]} placeholder")
                active_footers[ph[1]] = element
            if inherited is None and not (ph[1] in layout_meta["footer_policy"] and
                                         layout_meta["footer_policy"][ph[1]]["source"] == "master"):
                issue("placeholder_inheritance", f"shape {number} placeholder {ph[0]} missing in its target layout")
            elif inherited is not None and ph[1] != placeholder(inherited)[1]:
                issue("placeholder_inheritance", f"shape {number} placeholder type changed")
        populated = any(item.strip() for item in blocks(element)) or kind in {"pic", "graphicFrame", "grpSp"}
        if box and populated:
            if min(box[2:]) <= 0 or not contained(box, [0, 0, *deck_size]):
                issue("shape_bounds", f"shape {number} lies outside the slide or has zero area")
            boxes.append((number, box, kind, ph))
        if kind == "grpSp":
            warn("group_review", f"shape {number} contains grouped geometry; inspect the preview")
        text = estimate_text(element, box, ancestors, master, themes, fonts, font_unknown)
        if text:
            issue("text_overflow", f"shape {number}: {text}")
        for i, j, cell, cell_box in table_cells(element, box):
            text = estimate_text(cell, cell_box, [], master, themes, fonts, font_unknown, cell=True)
            if text:
                issue("text_overflow", f"table {number}, row {i}, column {j}: {text}")
    for missing in sorted(font_unknown):
        warn("font_or_text_review", missing if " " in missing else f"theme has no explicit mapping for {missing}")
    for i, (first, a, _, _) in enumerate(boxes):
        for second, b, _, _ in boxes[i + 1:]:
            if intersection_ratio(a, b) > .04:
                issue("placeholder_collision", f"populated shapes {first} and {second} overlap")
    for kind, element in active_footers.items():
        policy = layout_meta["footer_policy"].get(kind)
        if policy is None:
            issue("footer_consistency", f"{kind} is disabled or absent in the target layout")
            continue
        ph = placeholder(element)
        actual = "\n".join(blocks(element)).strip()
        declaration = record.get("footers", {}).get(kind, {})
        if ph[0] != policy["idx"] or actual != declaration.get("text"):
            issue("footer_consistency", f"{kind} changes the target placeholder or recorded text")
        if kind == "sldNum":
            field = xfind(element, "p:txBody/a:p/a:fld")
            if field is None or field.get("type") != "slidenum" or actual != str(record["display_number"]):
                issue("footer_consistency", "slide number is incorrect or is not a native field")
        if policy["bounds_emu"] and bounds(element) and bounds(element) != policy["bounds_emu"]:
            issue("footer_consistency", f"{kind} overrides its target placement")
    for kind in set(record.get("footers", {})) - set(active_footers):
        issue("footer_consistency", f"recorded {kind} is missing")
    if "sldNum" in layout_meta["footer_policy"] and "sldNum" not in active_footers:
        issue("footer_consistency", "target layout slide number was omitted")
    for table in record.get("tables", []):
        element = numbered.get(table.get("shape_id"))
        data = xfind(element, "a:graphic/a:graphicData/a:tbl")
        if data is None or len(data.findall("a:tr", NS)) != table.get("rows") or len(
                data.findall("a:tblGrid/a:gridCol", NS)) != table.get("columns"):
            issue("native_table", f"table {table.get('shape_id')} is absent or no longer editable as recorded")
    figure_shapes = set()
    for figure in record.get("figures", []):
        number = figure.get("shape_id")
        figure_shapes.add(number)
        element = numbered.get(number)
        blip = xfind(element, "p:blipFill/a:blip")
        if blip is None:
            issue("figure_image", f"figure {number} has no native image")
            continue
        rel = package.rels(slide_part).get(blip.get(REL_EMBED))
        if not rel or rel[0] != "image" or rel[2] != "Internal":
            issue("figure_image", f"figure {number} is linked externally or image relationship missing")
            continue
        payload = package.zip.read(rel[1])
        if sha(payload) != figure.get("image_sha256"):
            issue("figure_image", f"figure {number} differs from the recorded image")
        dimensions = bounds(element)
        try:
            w, h = image_size(payload)
            if [w, h] != figure.get("source_pixels"):
                issue("figure_aspect", f"figure {number} has incorrect recorded source dimensions")
            if not dimensions or min(*dimensions[2:], w, h) <= 0 or abs(
                    dimensions[2] * h / (dimensions[3] * w) - 1) > .008:
                issue("figure_aspect", f"figure {number} aspect ratio differs from the embedded original")
            container = figure.get("container_emu")
            if dimensions and (not isinstance(container, list) or len(container) != 4 or
                               not contained(dimensions, container)):
                issue("figure_bounds", f"figure {number} does not fit the recorded target container")
            crop = xfind(element, "p:blipFill/a:srcRect")
            if crop is not None and any(abs(int(val)) > 10 for val in crop.attrib.values()):
                issue("figure_crop", f"figure {number} is cropped despite the full-image policy")
        except (OSError, ValueError, ZeroDivisionError) as exc:
            issue("figure_aspect", f"figure {number}: {exc}")
        caption = numbered.get(figure.get("caption_shape_id"))
        figure_id = figure.get("id")
        if not figure_id or caption is None or not any(
                re.match(r"^" + re.escape(figure_id) + r"(?:\s|[:：.,。]|$)", text, re.IGNORECASE)
                for text in blocks(caption)):
            issue("figure_caption", f"figure {number} has no visible caption with its recorded ID")
    for number, element in numbered.items():
        if local(element.tag) == "pic" and number not in figure_shapes:
            issue("figure_unmapped", f"picture {number} has no figure manifest record")
    actual_texts = ["\n".join(blocks(el)).strip() for el in children]
    if record.get("title", "").strip() not in actual_texts:
        issue("title_mismatch", "recorded title does not match an editable slide shape")
