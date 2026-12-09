"""SVG coordinate and topology helpers for the editable pathway subset."""

from math import cos, hypot, radians, sin, tan
import re
import xml.etree.ElementTree as ET

from pathway_common import SVG_NS, finite_number

NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
IDENTITY = (1., 0., 0., 1., 0., 0.)
SHAPES = {"rect", "circle", "ellipse"}
CONNECTORS = {"line", "polyline", "path"}


def local(el):
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def parse_svg(path):
    for _, (prefix, uri) in ET.iterparse(path, events=("start-ns",)):
        if not re.fullmatch(r"ns\d+", prefix):
            ET.register_namespace(prefix, uri)
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    root = ET.parse(path, parser=parser).getroot()
    if root.tag != f"{{{SVG_NS}}}svg":
        raise ValueError("Expected an SVG root in the SVG namespace")
    # Serialization must retain the usual SVG default even when the input used a prefix.
    ET.register_namespace("", SVG_NS)
    return root


def index(root):
    ids = {}
    for el in root.iter():
        key = el.get("id")
        if key:
            if key in ids:
                raise ValueError(f"Duplicate SVG id {key!r}")
            ids[key] = el
    return ids


def parent_map(root):
    return {c: p for p in root.iter() for c in p}


def attr(el, key, default=None):
    inline = {}
    for declaration in el.get("style", "").split(";"):
        name, _, value = declaration.partition(":")
        inline[name.strip()] = value.removesuffix("!important").strip()
    return inline.get(key, el.get(key, default))


def number(el, key, default=None):
    value = attr(el, key, default)
    if isinstance(value, str):
        value = value.removesuffix("px")
    if value is None:
        raise ValueError(f"{el.get('id', local(el))} lacks {key}")
    return finite_number(value)


def numbers(raw):
    if re.sub(NUMBER, "", raw).strip(" ,\t\r\n"):
        raise ValueError(f"Invalid SVG numbers: {raw}")
    return [finite_number(v) for v in re.findall(NUMBER, raw)]


def matrix_mul(m, n):
    a, b, c, d, e, f = m
    g, h, i, j, k, l = n
    return (a*g+c*h, b*g+d*h, a*i+c*j, b*i+d*j, a*k+c*l+e, b*k+d*l+f)


def translation(dx, dy):
    return (1., 0., 0., 1., dx, dy)


def transform(raw):
    total = IDENTITY
    while raw.strip(" ,\t\r\n"):
        match = re.match(r"[\s,]*([A-Za-z]+)\s*\(([^()]*)\)", raw)
        if not match:
            raise ValueError(f"Unsupported SVG transform: {raw}")
        name, values = match.groups()
        args = numbers(values)
        if name == "matrix" and len(args) == 6:
            current = tuple(args)
        elif name == "translate" and len(args) in (1, 2):
            current = translation(args[0], args[1] if len(args) == 2 else 0.)
        elif name == "scale" and len(args) in (1, 2):
            current = (args[0], 0., 0., args[-1], 0., 0.)
        elif name == "rotate" and len(args) in (1, 3):
            angle = radians(args[0])
            current = (cos(angle), sin(angle), -sin(angle), cos(angle), 0., 0.)
            if len(args) == 3:
                x, y = args[1:]
                current = matrix_mul(matrix_mul(translation(x, y), current), translation(-x, -y))
        elif name in {"skewX", "skewY"} and len(args) == 1:
            skew = tan(radians(args[0]))
            current = (1., skew if name == "skewY" else 0., skew if name == "skewX" else 0., 1., 0., 0.)
        else:
            raise ValueError(f"Unsupported SVG transform: {match[0]}")
        total = matrix_mul(total, current)
        raw = raw[match.end():]
    return total


def world(el, parents):
    if el is None:
        return IDENTITY
    lineage = []
    while el is not None:
        lineage.append(el)
        el = parents.get(el)
    total = IDENTITY
    for ancestor in reversed(lineage):
        if local(ancestor) == "svg" and ancestor is not lineage[-1]:
            raise ValueError("Nested SVG viewports are unsupported")
        total = matrix_mul(total, transform(attr(ancestor, "transform", "")))
    return total


def point(m, p):
    a, b, c, d, e, f = m
    x, y = p
    return (a*x+c*y+e, b*x+d*y+f)


def inverse(m):
    a, b, c, d, e, f = m
    determinant = a*d-b*c
    if abs(determinant) < 1e-10:
        raise ValueError("Singular SVG transform")
    return (d/determinant, -b/determinant, -c/determinant, a/determinant,
            (c*f-d*e)/determinant, (b*e-a*f)/determinant)


def child_geometry(group, allowed):
    selected = group.get("data-geometry-id")
    candidates = [el for el in group.iter() if el.get("id") == selected] if selected else [
        el for el in group if local(el) in allowed]
    if len(candidates) != 1 or local(candidates[0]) not in allowed:
        raise ValueError(f"{group.get('id')}: expected one {', '.join(sorted(allowed))} geometry element")
    return candidates[0]


def shape(el):
    tag = local(el)
    if tag == "rect":
        x, y = number(el, "x", 0), number(el, "y", 0)
        w, h = number(el, "width"), number(el, "height")
        if min(w, h) <= 0:
            raise ValueError("SVG rect dimensions must be positive")
        return x, y, x+w, y+h
    cx, cy = number(el, "cx", 0), number(el, "cy", 0)
    rx = number(el, "r" if tag == "circle" else "rx")
    ry = rx if tag == "circle" else number(el, "ry")
    if min(rx, ry) <= 0:
        raise ValueError("SVG ellipse dimensions must be positive")
    return cx-rx, cy-ry, cx+rx, cy+ry


def bounds(el, parents):
    x, y, right, bottom = shape(el)
    m = world(el, parents)
    if local(el) != "rect":
        center = point(m, ((x+right)/2, (y+bottom)/2))
        dx, dy = (right-x)/2, (bottom-y)/2
        a, b, c, d, _, _ = m
        arms = hypot(a*dx, c*dy), hypot(b*dx, d*dy)
        return center[0]-arms[0], center[1]-arms[1], center[0]+arms[0], center[1]+arms[1]
    corners = [point(m, (u, v)) for u in (x, right) for v in (y, bottom)]
    xs, ys = zip(*corners)
    return min(xs), min(ys), max(xs), max(ys)


def center(box):
    return (box[0]+box[2])/2, (box[1]+box[3])/2


def contains(outer, inner, pad=0.5):
    return all(outer[i]-pad <= inner[i] and inner[i+2] <= outer[i+2]+pad for i in (0, 1))


def distance_from_shape(shape_el, parents, xy):
    m = world(shape_el, parents)
    px, py = point(inverse(m), xy)
    x, y, right, bottom = shape(shape_el)
    cx, cy = center((x, y, right, bottom))
    dx, dy = (right-x)/2, (bottom-y)/2
    if local(shape_el) == "rect":
        radius_x = number(shape_el, "rx", attr(shape_el, "ry", 0))
        radius_y = number(shape_el, "ry", radius_x)
        radius_x, radius_y = min(radius_x, dx), min(radius_y, dy)
        u, v = abs(px-cx) - dx, abs(py-cy) - dy
        if radius_x > 0 and radius_y > 0 and u > -radius_x and v > -radius_y:
            return (hypot((u+radius_x)/radius_x, (v+radius_y)/radius_y)-1)*min(radius_x, radius_y)
        return hypot(max(u, 0), max(v, 0)) if max(u, v) > 0 else max(u, v)
    return (hypot((px-cx)/dx, (py-cy)/dy)-1)*min(dx, dy)


def anchor(el, parents, toward):
    m = world(el, parents)
    box = shape(el)
    cx, cy = center(box)
    tx, ty = point(inverse(m), toward)
    vx, vy = tx-cx, ty-cy
    dx, dy = (box[2]-box[0])/2, (box[3]-box[1])/2
    scale = max(abs(vx)/dx, abs(vy)/dy) if local(el) == "rect" else hypot(vx/dx, vy/dy)
    if scale < 1e-8:
        raise ValueError("Edge endpoints have identical centers")
    return point(m, (cx+vx/scale, cy+vy/scale))


def route_points(source, target, parents):
    sb, tb = bounds(source, parents), bounds(target, parents)
    if source is target:
        x, y, right, bottom = sb
        cx, cy = center(sb)
        via = [(cx, y-32), (right+28, y-32), (right+28, cy)]
    else:
        cx, cy = center(sb)
        tx, ty = center(tb)
        # Leave from the middle of a face to keep arrows clear of rounded corners.
        x_gap = max(tb[0]-sb[2], sb[0]-tb[2])
        y_gap = max(tb[1]-sb[3], sb[1]-tb[3])
        if y_gap >= x_gap:
            return [anchor(source, parents, (cx, ty)), anchor(target, parents, (tx, cy))]
        return [anchor(source, parents, (tx, cy)), anchor(target, parents, (cx, ty))]
    return [anchor(source, parents, via[0]), *via, anchor(target, parents, via[-1])]


def _poly(raw):
    values = numbers(raw)
    if len(values) < 4 or len(values) % 2:
        raise ValueError("Invalid SVG polyline")
    return list(zip(values[::2], values[1::2]))


def path_segments(raw):
    pattern = r"[A-Za-z]|" + NUMBER
    if re.sub(pattern, "", raw).strip(" \r\n\t,"):
        raise ValueError("Invalid path syntax")
    tokens = re.findall(rf"{NUMBER}|[A-Za-z]", raw)
    start = current = (0., 0.)
    segments = []
    command = None
    i = 0
    while i < len(tokens):
        if tokens[i].isalpha():
            command = tokens[i]
            i += 1
        if command is None:
            raise ValueError("Missing SVG path command")
        op = command.upper()
        size = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "Q": 4, "Z": 0}.get(op)
        if size is None or i + size > len(tokens):
            raise ValueError(f"Unsupported SVG path command: {command}")
        if op == "Z":
            segments.append((current, start))
            current, command = start, None
            continue
        vals = [finite_number(v) for v in tokens[i:i+size]]
        i += size
        x, y = current if command.islower() else (0., 0.)
        if op == "M":
            if segments or i != size + 1:
                raise ValueError("Multiple subpaths are unsupported")
            current = start = (x+vals[0], y+vals[1])
            command = "l" if command.islower() else "L"
            continue
        if op == "H":
            pts = [(x+vals[0], current[1])]
        elif op == "V":
            pts = [(current[0], y+vals[0])]
        else:
            pts = [(x+dx, y+dy) for dx, dy in zip(vals[::2], vals[1::2])]
        segments.append((current, *pts))
        current = pts[-1]
    if not segments:
        raise ValueError("SVG path has no segments")
    return segments


def connector(el, parents):
    tag = local(el)
    if tag == "line":
        pts = [(number(el, f"x{i}", 0), number(el, f"y{i}", 0)) for i in (1, 2)]
        segments = [tuple(pts)]
    elif tag == "polyline":
        pts = _poly(attr(el, "points", ""))
        segments = list(zip(pts, pts[1:]))
    else:
        segments = path_segments(attr(el, "d", ""))
    m = world(el, parents)
    return [tuple(point(m, p) for p in segment) for segment in segments]


def visible(el, parents):
    if el is None:
        return False
    while el is not None:
        if (attr(el, "display") == "none" or attr(el, "visibility") in {"hidden", "collapse"}
                or number(el, "opacity", 1) <= 0):
            return False
        el = parents.get(el)
    return True


def endpoint_probe(points, step=4.0):
    start = points[0]
    for end in points[1:]:
        dx, dy = end[0]-start[0], end[1]-start[1]
        length = hypot(dx, dy)
        if length > 1e-4:
            return start[0]+dx*step/length, start[1]+dy*step/length
    raise ValueError("Zero length connector tangent")


def move_group(group, parents, dx, dy):
    m = world(parents.get(group), parents)
    x, y = point(inverse(m), (dx+m[4], dy+m[5]))
    if "transform" in group.get("style", ""):
        raise ValueError("Cannot edit CSS transform")
    group.set("transform", f"translate({x:.8g} {y:.8g}) " + group.get("transform", ""))


def write_route(line, parents, points):
    local_points = [point(inverse(world(line, parents)), p) for p in points]
    tag = local(line)
    if tag == "line" and len(local_points) == 2:
        for i, (x, y) in enumerate(local_points, 1):
            line.set(f"x{i}", f"{x:.6g}")
            line.set(f"y{i}", f"{y:.6g}")
    elif tag in {"path", "polyline"}:
        if tag == "path":
            line.set("d", "M" + " L".join(f"{x:.6g},{y:.6g}" for x, y in local_points))
        else:
            line.set("points", " ".join(f"{x:.6g},{y:.6g}" for x, y in local_points))
    else:
        raise ValueError("A loop requires an editable path or polyline")
