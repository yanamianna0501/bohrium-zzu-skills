"""Extract line-anchored experiment evidence without executing input code."""

import argparse
import ast
from bisect import bisect_right
from collections import defaultdict
import csv
import io
import json
import os
from pathlib import Path
import re
import shlex
import sys

sys.dont_write_bytecode = True

from experiment_fields import (
    ALIASES, LOOKUP, NUMBER, SENSITIVE, UNITS, parameter_key, present,
    representation, same_value, slug,
)

try:
    import tomllib
except ImportError:  # Python 3.9–3.10
    tomllib = None


CONFIG = {".yaml", ".yml", ".json", ".toml", ".ini", ".cfg"}
SUPPORTED = CONFIG | {".py", ".sh", ".log", ".csv", ".md", ".txt"}
EXCLUDED = {"case.json", "task.md", "result.json"}
MAX_BYTES = 4_000_000
PAIR = re.compile(r"""^["']?([\w .-]+?)["']?\s*[:=]\s*(.*?)\s*$""")
INLINE = re.compile(
    r"""(?<![\w.-])([\w][\w.-]*)\s*[:=]\s*("""
    r'''"[^"\n]*"|'[^'\n]*'|\[[^\]\n]*\]|\([^)\n]*\)|[^\s,;}\]]+)'''
)
LABELS = sorted({alias for name, aliases in ALIASES.items() for alias in (name, *aliases)
                 if " " in alias or not alias.isascii()}, key=lambda alias: (-len(alias), alias))
LABELED = re.compile(r"(?<![\w.-])(" + "|".join(map(re.escape, LABELS))
                     + r")\s*[:=]\s*(.*?)(?=\s*[,;，；]|\s+[\w.-]+\s*[=:]|$)", re.I)
COMMENT = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?P<comment>\s*[#;].*)''')
COMMAND = re.compile(r"^(?:\$\s+)?(?:(?:[\w_]+=\S+)\s+)*(?:python[\d.]*|torchrun|accelerate|bash|sh|Rscript|uv|srun|mpirun)(?:\s+|$)", re.I)
NON_COMMAND = re.compile(r"^(?:python[\d.]*|bash|sh)\s+v?\d+(?:\.\d+)*\s*$", re.I)
SAFE_TEXT = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\[^\\]|(?:^|[\s='\"])/(?:home|Users|root|mnt|tmp|data)/)")
VERSION = re.compile(r"\b(python|pytorch|torch|cuda)\s+(?:version\s+)?(v?\d+(?:\.\d+)+(?:[-+][\w.]+)?)\b", re.I)


def scalar(text):
    string = text.strip()
    if string.casefold() in {"true", "false", "null", "none", "~"}:
        return {"true": True, "false": False}.get(string.casefold())
    try:
        return json.loads(string, parse_constant=lambda value: value)
    except ValueError:
        pass
    # Python's literal parser also handles single quotes and scientific notation.
    if string.startswith(("'", '"', "[", "(", "{")) or re.fullmatch(NUMBER, string):
        try:
            return ast.literal_eval(string)
        except (ValueError, SyntaxError):
            pass
    if string.startswith("[") and string.endswith("]") and not any(c in string[1:-1] for c in "[]{}"):
        return [scalar(part) for part in string[1:-1].split(",")]
    return string


def safe_value(value, depth=0):
    if isinstance(value, (tuple, list)):
        if depth >= 8 or len(value) > 100:
            return None
        items = [safe_value(item, depth + 1) for item in value]
        return items if all(item is not None for item in items) else None
    if isinstance(value, str):
        if len(value) <= 1200 and not (SENSITIVE.search(value) or SAFE_TEXT.search(value)):
            return value
        return None
    if isinstance(value, float) and not (-float("inf") < value < float("inf")):
        return None
    return value if isinstance(value, (bool, int, float)) else None


def flatten(path, value, line, kind):
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield from flatten((*path, key), item, line, kind)
    else:
        yield path, value, line, kind


def json_entries(text):
    cleaned = json.loads(text)
    if not isinstance(cleaned, (dict, list)):
        raise ValueError("expected JSON object or array")
    offsets = [-1] + [match.start() for match in re.finditer("\n", text)]
    decoder = json.JSONDecoder()

    def skip(index):
        return re.compile(r"\s*").match(text, index).end()

    def node(index, path):
        index = skip(index)
        if text[index] == "{":
            index = skip(index + 1)
            while text[index] != "}":
                key, end = decoder.raw_decode(text, index)
                index = yield from node(skip(end) + 1, (*path, key))
                index = skip(index)
                if text[index] == ",":
                    index = skip(index + 1)
            return index + 1
        value, end = decoder.raw_decode(text, index)
        if isinstance(value, list) and any(isinstance(item, dict) for item in value):
            position = skip(index + 1)
            for item_index in range(len(value)):
                position = yield from node(position, (*path, f"item_{item_index}"))
                position = skip(position)
                if text[position] == ",":
                    position = skip(position + 1)
        elif path:
            yield path, value, bisect_right(offsets, index - 1), "config"
        return end

    yield from node(0, ())


def strip_comment(line):
    for match in COMMENT.finditer(line):
        if match.group("comment") is not None:
            return line[:match.start()].rstrip()
    return line.rstrip()


def config_entries(text, suffix, issues):
    """Read simple indentation, sections, dotted keys and scalar/list assignments."""
    if suffix == ".json":
        yield from json_entries(text)
        return
    section = ()
    levels = []
    list_indexes = defaultdict(int)
    unsupported = []
    block_indent = None
    yaml = suffix in {".yaml", ".yml"}
    for line_no, raw in enumerate(text.splitlines(), 1):
        stripped = strip_comment(raw).strip()
        if not stripped or stripped in {"---", "..."}:
            continue
        indent = len(raw) - len(raw.lstrip())
        if block_indent is not None and indent > block_indent:
            continue
        block_indent = None
        if not yaml and stripped.startswith("[") and stripped.endswith("]"):
            label = stripped.strip("[]")
            section = tuple(part.strip().strip("'\"") for part in label.split("."))
            if stripped.startswith("[["):
                list_indexes[section] += 1
                section += (f"item_{list_indexes[section]}",)
            continue
        if yaml:
            sequence_item = stripped.startswith("- ")
            while levels and (levels[-1][0] > indent or
                              (levels[-1][0] == indent and not sequence_item)):
                levels.pop()
            section = tuple(part for _, part, _ in levels if part)
            if sequence_item:
                stripped = stripped[2:].lstrip()
                if not PAIR.match(stripped) and section and levels:
                    yield section, scalar(stripped), line_no, "config_list"
                    continue
                if levels and levels[-1][0] == indent and levels[-1][2]:
                    levels.pop()
                    section = tuple(part for _, part, _ in levels if part)
                list_indexes[section] += 1
                item = f"item_{list_indexes[section]}"
                section += (item,)
                levels.append((indent, item, True))
                indent += 2
        match = PAIR.match(stripped)
        if not match:
            unsupported.append(line_no)
            continue
        key, value = match.groups()
        path = section + tuple(key.strip().split("."))
        if yaml and not value:
            levels.append((indent, key.strip(), False))
            continue
        if yaml and value.startswith(("|", ">", "*", "&", "!")):
            unsupported.append(line_no)
            if value.startswith(("|", ">")):
                block_indent = indent
            continue
        if (value.startswith("[") and not value.endswith("]")) or (value.startswith("{") and not value.endswith("}")):
            unsupported.append(line_no)
            block_indent = indent
            continue
        if suffix == ".toml" and tomllib is not None:
            try:
                parsed = tomllib.loads("value = " + value)["value"]
            except (ValueError, KeyError):
                unsupported.append(line_no)
                continue
        else:
            parsed = scalar(value)
            if isinstance(parsed, str) and parsed.startswith(("{", "[", '"', "'")):
                unsupported.append(line_no)
                continue
        yield from flatten(path, parsed, line_no, "config")
    if unsupported:
        issues.append({"reason": "部分配置语法需人工核对", "lines": unsupported[:30]})


def literal(node):
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return None


def call_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return call_name(node.value) + "." + node.attr
    return ""


def py_dict(path, node):
    if isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            name = literal(key)
            if isinstance(name, str):
                yield from py_dict((*path, name), value)
    else:
        yield path, literal(node), node.lineno, "code"


def python_entries(text):
    tree = ast.parse(text)
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    yield from py_dict((target.id,), node.value)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = call_name(node.func)
        method = name.rsplit(".", 1)[-1]
        if method == "add_argument":
            options = [literal(arg) for arg in node.args]
            options = [option for option in options if isinstance(option, str) and option.startswith("-")]
            dest = next((literal(kw.value) for kw in node.keywords if kw.arg == "dest"), None)
            if not isinstance(dest, str) and options:
                dest = max(options, key=len).lstrip("-")
            for keyword in node.keywords:
                if keyword.arg == "default" and isinstance(dest, str) and dest:
                    yield (dest,), literal(keyword.value), keyword.value.lineno, "code_default"
        seed_methods = {"seed", "manual_seed", "manual_seed_all", "set_seed", "default_rng", "set_random_seed"}
        if (method in seed_methods or name == "random.Random") and node.args:
            value = node.args[0]
            yield ("seed",), literal(value), value.lineno, "code"
        for keyword in node.keywords:
            if keyword.arg and slug(keyword.arg) in LOOKUP and method != "add_argument":
                yield (keyword.arg,), literal(keyword.value), keyword.value.lineno, "code"


def commands(command, line, kind):
    if SENSITIVE.search(command) or SAFE_TEXT.search(command):
        return
    try:
        tokens = shlex.split(command)
    except ValueError:
        return
    yield ("command",), command, line, kind
    for index, token in enumerate(tokens):
        if not token.startswith("--"):
            continue
        key, equals, value = token[2:].partition("=")
        if not equals and index + 1 < len(tokens) and not tokens[index + 1].startswith("--"):
            value = tokens[index + 1]
        if value:
            yield tuple(key.split(".")), scalar(value), line, kind


def prose_entries(text, suffix):
    kind = {".log": "observed", ".sh": "command"}.get(suffix, "documentation")
    lines = iter(enumerate(text.splitlines(), 1))
    for line_no, raw in lines:
        line = raw.strip()
        row_kind = kind
        if suffix == ".sh":
            line = strip_comment(line)
        line = re.sub(r"^(?:[-*]\s+|\$\s+)", "", line).strip(" \x60")
        label = PAIR.match(line)
        if label and slug(label[1]) in {"cmd", "command", "run_command", "运行命令"}:
            line = label[2].strip(" \x60")
        if COMMAND.match(line) and not NON_COMMAND.match(line):
            while line.endswith("\\"):
                _, continuation = next(lines, (0, ""))
                line = line[:-1].rstrip() + " " + continuation.strip()
            yield from commands(line, line_no, "logged_command" if suffix == ".log" else kind)
            continue
        if not line or line.startswith(("#", "//")):
            continue
        if suffix in {".md", ".txt"} and line.startswith("|"):
            cells = [cell.strip(" \x60") for cell in line.strip("|").split("|")]
            if len(cells) >= 2 and slug(cells[0]) in LOOKUP:
                yield (cells[0],), scalar(cells[1]), line_no, kind
                continue
        if suffix == ".sh":
            match = PAIR.match(line.removeprefix("export "))
            if match and re.fullmatch(r"[\w-]+", match[1]):
                yield (match[1],), scalar(match[2]), line_no, kind
            continue
        if suffix == ".log":
            # Epoch/step progress and transient metrics describe checkpoints.
            # Only explicit final/test/validation summaries contribute metric facts.
            line = re.sub(r"(?i)\b(?:epoch|step)\s*[:= ]\s*\d+\s*/\s*\d+", "", line)
            if re.search(r"(?i)\bNamespace\(|\b(?:config(?:uration)?|defaults?|planned)\b\s*[:= ]", line):
                row_kind = "config"
            line = re.sub(r"(?i)(?:\b[\w.-]+\s*[:=]\s*)?\bNamespace\((.*)\)", r" \1 ", line)
        scope = []
        if suffix == ".log":
            context = {"run_id": "run", "run": "run", "experiment_id": "run",
                       "variant": "variant", "phase": "phase", "stage": "phase",
                       "dataset_snapshot": "snapshot"}
            for key, value in INLINE.findall(line):
                if slug(key) in context:
                    identifier = value.strip("'\x22")
                    scope.append(f"{context[slug(key)]}_{identifier}")
        for label, version in VERSION.findall(line):
            yield (*scope, label), version, line_no, row_kind
        matches = list(INLINE.finditer(line))
        for match in LABELED.finditer(line):
            if not any(match.start() <= other.start() and other.end() <= match.end() for other in matches):
                matches.append(match)
        if label and len(matches) <= 1 and slug(label[1]) in LOOKUP:
            matches = [label]
        for match in sorted(matches, key=lambda item: item.start()):
            key, value = match.groups()
            name, _ = parameter_key(tuple(key.strip().split(".")))
            if not name or not any(char.isalpha() for char in name):
                continue
            if suffix == ".log" and name in {"accuracy", "precision", "recall", "f1", "auc"}:
                if not re.search(r"(?i)\b(?:final|test|eval|validation|summary)\b|最终|测试集", line):
                    continue
            yield (*scope, *key.strip().split(".")), scalar(value.strip().strip("\x60")), line_no, row_kind


def csv_entries(text):
    reader = csv.reader(io.StringIO(text), strict=True)
    headers = next(reader, [])
    columns = {slug(header): index for index, header in enumerate(headers)}
    key = next((columns[field] for field in ("parameter", "name", "key", "参数名") if field in columns), None)
    value = next((columns[field] for field in ("value", "参数值") if field in columns), None)
    unit = next((columns[field] for field in ("unit", "单位") if field in columns), None)
    run = next((columns[field] for field in ("run_id", "run", "variant", "experiment_id") if field in columns), None)
    progress = {"epoch", "step", "timestamp"} & columns.keys()
    line = reader.line_num + 1
    for row in reader:
        scope = (f"run_{row[run]}",) if run is not None and len(row) > run and row[run] else ()
        if key is not None and value is not None:
            if len(row) > max(key, value):
                cell = row[value].strip()
                if unit is not None and len(row) > unit and row[unit].strip().casefold() in {"%", "percent", "百分比"}:
                    if re.fullmatch(NUMBER, cell):
                        cell += "%"
                yield (*scope, *row[key].split(".")), scalar(cell), line, "observed"
        else:
            for index, (header, cell) in enumerate(zip(headers, row)):
                name, _ = parameter_key((header,))
                if index != run and name in ALIASES and not (progress and name == "epochs"):
                    if not progress or name not in {"accuracy", "precision", "recall", "f1", "auc"}:
                        yield (*scope, header), scalar(cell), line, "observed"
        line = reader.line_num + 1


def is_link(path):
    # Windows junctions also expose a reparse tag on Python 3.9–3.11.
    return path.is_symlink() or getattr(path.lstat(), "st_reparse_tag", 0) == 0xA0000003


def read_sources(root, issues, excluded=()):
    try:
        if is_link(root) or not root.is_dir():
            raise OSError("invalid materials root")
        resolved_root = root.resolve(strict=True)
        excluded = {Path(path).resolve() for path in excluded if path is not None}
        excluded_ids = set()
        for path in excluded:
            if path.is_file():
                stat = path.stat()
                if stat.st_ino:
                    excluded_ids.add((stat.st_dev, stat.st_ino))
    except (OSError, RuntimeError, ValueError):
        issues.append({"source_file": ".", "reason": "材料目录不存在、无法访问或为链接"})
        return

    def walk_error(exc):
        filename = Path(exc.filename).name if exc.filename else "."
        issues.append({"source_file": filename, "reason": f"目录不可读 ({type(exc).__name__})"})

    def allowed(path):
        source = path.relative_to(root).as_posix()
        if SENSITIVE.search(source):
            return False
        try:
            resolved = path.resolve(strict=True)
            if resolved in excluded:
                return False
            if is_link(path) or not resolved.is_relative_to(resolved_root):
                issues.append({"source_file": source, "reason": "材料链接或路径越界，已跳过"})
                return False
            stat = path.stat()
            return (stat.st_dev, stat.st_ino) not in excluded_ids
        except (OSError, RuntimeError, ValueError) as exc:
            walk_error(exc)
            return False

    for directory, dirs, files in os.walk(root, onerror=walk_error):
        base = Path(directory)
        dirs[:] = sorted(name for name in dirs if not name.startswith(".") and allowed(base / name))
        for name in sorted(files):
            file = base / name
            suffix = file.suffix.casefold()
            if name.startswith(".") or name.casefold() in EXCLUDED or suffix not in SUPPORTED:
                continue
            source = file.relative_to(root).as_posix()
            if not allowed(file):
                continue
            try:
                if not file.is_file():
                    continue
                with file.open("rb") as handle:
                    data = handle.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    issues.append({"source_file": source, "reason": "单文件超过读取上限，需人工定位相关片段"})
                    continue
                yield source, suffix, data.decode("utf-8-sig")
            except (OSError, UnicodeError) as exc:
                issues.append({"source_file": source, "reason": f"文件不可读 ({type(exc).__name__})"})


def fact_inventory(root, excluded=()):
    facts, issues, sources = [], [], []
    line_counts = {}
    for source, suffix, content in read_sources(Path(root), issues, excluded):
        sources.append(source)
        line_counts[source] = len(content.splitlines())
        parser_issues = []
        try:
            if suffix in CONFIG:
                entries = config_entries(content, suffix, parser_issues)
            elif suffix == ".py":
                entries = python_entries(content)
            elif suffix == ".csv":
                entries = csv_entries(content)
            else:
                entries = prose_entries(content, suffix)
            for path, raw_value, line, kind in entries:
                name, scope = parameter_key(path)
                value = safe_value(raw_value)
                if not name or not present(value):
                    continue
                if isinstance(value, str) and value.endswith(("%", "％")):
                    unit = "%"
                else:
                    unit = UNITS.get(name, "—")
                fact = {"name": name, "value": value, "unit": unit, "scope": scope,
                        "source_file": source, "line_no": line, "source_kind": kind}
                if not facts or fact != facts[-1]:
                    facts.append(fact)
        except (ValueError, SyntaxError, RecursionError, csv.Error) as exc:
            issue = {"reason": f"部分或全部内容解析失败 ({type(exc).__name__})"}
            if getattr(exc, "lineno", None):
                issue["lines"] = [exc.lineno]
            parser_issues.append(issue)
        issues.extend({"source_file": source, **issue} for issue in parser_issues)

    grouped = defaultdict(list)
    for fact in facts:
        if fact["name"] != "command" and fact["source_kind"] != "config_list":
            grouped[fact["name"], fact["scope"]].append(fact)
    conflicts = []
    for (name, scope), group in sorted(grouped.items()):
        first = representation(group[0]["value"], name, group[0]["unit"])
        differing = any(not same_value(first, representation(fact["value"], name, fact["unit"])) for fact in group[1:])
        if differing:
            conflicts.append({"name": name, "scope": scope, "evidence": group})

    gaps = []
    available = {fact["name"] for fact in facts}
    checks = [
        ("dataset", {"dataset"}, "补充数据集名称与可访问位置。"),
        ("dataset_version", {"dataset_version"}, "提供数据集版本、快照日期或可核对标识。"),
        ("split", {"split", "split_strategy", "train_ratio", "val_ratio", "test_ratio", "train_size", "val_size", "test_size"},
         "提供实际训练、验证、测试划分及划分依据。"),
        ("seed", {"seed"}, "提供各次运行的种子和设置位置。"),
        ("repeats", {"repeats"}, "确认独立重复次数及与种子或运行记录的对应关系。"),
        ("baseline", {"baseline", "ablation"}, "说明实际执行的对照与保持一致的条件。"),
        ("hardware", {"gpu", "cpu", "device"}, "提供实际运行设备型号。"),
        ("software", {name for name in available if name != "dataset_version" and name.endswith("_version")},
         "提供运行时软件及依赖版本。"),
        ("command", {"command"}, "提供命令、执行目录及所需输入。"),
    ]
    for name, keys, question in checks:
        if not available.intersection(keys):
            gaps.append({"item": name, "question": question})
    if "split" not in available:
        for split, label in (("train", "训练"), ("val", "验证"), ("test", "测试")):
            if not available.intersection({f"{split}_ratio", f"{split}_size"}):
                gaps.append({"item": f"{split}_split", "question": f"确认是否设有{label}集，并补充样本数或比例。"})
    if not sources:
        gaps.insert(0, {"item": "materials", "question": "补充原始配置、脚本、日志或数据说明。"})
    for conflict in conflicts:
        gaps.append({"item": conflict["name"], "scope": conflict["scope"],
                     "question": "确认目标运行采用的值、覆盖顺序及对应运行标识。",
                     "evidence": [{"source_file": fact["source_file"], "line_no": fact["line_no"], "value": fact["value"]}
                                  for fact in conflict["evidence"]]})
    for issue in issues:
        gaps.append({"item": "source_unverified", "question": "补充可读材料或人工核对标出的位置。", **issue})
    status = "undetermined" if not facts else "partial" if gaps else "success"
    return {"status": status, "sources": sources, "source_line_counts": line_counts,
            "facts": facts, "conflicts": conflicts, "gaps": gaps, "issues": issues}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="UTF-8 evidence JSON (default: stdout)")
    args = parser.parse_args()
    data = json.dumps(fact_inventory(args.input_dir, (args.output,)), ensure_ascii=False,
                      indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(data, encoding="utf-8")
    else:
        print(data, end="")


if __name__ == "__main__":
    main()
