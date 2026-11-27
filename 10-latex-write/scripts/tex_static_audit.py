"""Conservative token-level audit for UTF-8 LaTeX projects."""

import argparse
from bisect import bisect_right
from dataclasses import dataclass
import json
from pathlib import Path
import re


TOKENS = re.compile(
    r"%[^\n]*|\\(?:[A-Za-z@]+|[^\n])|[{}\[\]&*()]|\s+|[^\\%{}\[\]&*()\s]+|."
)
LITERALS = r"verbatim\*?|Verbatim|BVerbatim|LVerbatim|lstlisting|minted|comment"
LITERAL_BEGIN = re.compile(r"\s*\{(" + LITERALS + r")\}")
CITES = set("cite citep citet Citep Citet parencite textcite autocite smartcite footcite nocite".split())
REFS = set("ref pageref eqref autoref cref Cref cpageref nameref".split())
AMS_ENVS = set("align alignat flalign gather multline split aligned gathered".split())
AMS_COMMANDS = set("text eqref dfrac tfrac substack tag numberwithin".split())
BOOKTABS = set("toprule midrule bottomrule cmidrule addlinespace specialrule".split())
TABLES = {"tabular", "tabular*", "tabularx", "longtable", "array"}
BEFORE_HYPERREF = set(
    "amsmath amsthm amssymb geometry xcolor graphicx booktabs array tabularx longtable "
    "natbib biblatex caption subcaption subfig float setspace babel fontspec inputenc microtype enumitem xurl".split()
)
SOURCE_SUFFIXES = set(".tex .bib .cls .sty .bst .bbx .cbx .def .cfg .clo .ltx .lbx .ist".split())


@dataclass(frozen=True)
class Token:
    value: str
    file: str
    line: int
    column: int


def lex(source, file):
    """Retain source coordinates while excluding comments and literal content."""
    lines = [0] + [m.end() for m in re.finditer("\n", source)]
    cursor = 0
    while match := TOKENS.match(source, cursor):
        cursor = match.end()
        value = match.group()
        if value.startswith("%"):
            continue
        if value in {r"\verb", r"\Verb", r"\lstinline"}:
            inline = re.match(r"\*?(?:\[[^\]\n]*\])?([^\s])", source[cursor:])
            if inline:
                start = cursor + inline.end()
                newline = source.find("\n", start)
                stop = source.find(inline[1], start, len(source) if newline == -1 else newline)
                if stop >= 0:
                    cursor = stop + 1
            continue
        if value == r"\begin" and (literal := LITERAL_BEGIN.match(source, cursor)):
            ending = re.compile(r"(?m)^[ \t]*\\end\s*\{" + re.escape(literal[1]) + r"\}")
            if end := ending.search(source, literal.end()):
                cursor = end.end()
                continue
        line = bisect_right(lines, match.start())
        yield Token(value, file, line, match.start() - lines[line - 1] + 1)


def skip_space(tokens, index):
    while index < len(tokens) and tokens[index].value.isspace():
        index += 1
    return index


def group(tokens, index, opener="{"):
    index = skip_space(tokens, index)
    if index >= len(tokens) or tokens[index].value != opener:
        return None, index
    stack = [{"{": "}", "[": "]", "(": ")"}[opener]]
    for end in range(index + 1, len(tokens)):
        value = tokens[end].value
        if value == stack[-1]:
            stack.pop()
            if not stack:
                return tokens[index + 1:end], end + 1
        elif value == "{":
            stack.append("}")
    return None, index


def argument(tokens, index):
    index = skip_space(tokens, index)
    if index < len(tokens) and tokens[index].value == "*":
        index += 1
    while True:
        optional, following = group(tokens, index, "[")
        if optional is None:
            return group(tokens, index)
        index = following


def plain(tokens):
    return "".join(token.value for token in tokens).strip()


def keys(value):
    return [part.strip() for part in value.split(",") if part.strip()]


def entry_path(entry, root):
    path = Path(entry).resolve()
    root = Path(root).resolve() if root else path.parent
    if not path.is_relative_to(root) or path.suffix.lower() != ".tex":
        raise ValueError("Entry must be a .tex file inside the project root.")
    return path, root


def bib_entries(source):
    header = re.compile(r"%[^\n]*|@([A-Za-z]+)\s*([({])")
    cursor = 0
    while match := header.search(source, cursor):
        cursor = match.end()
        if not match[1]:
            continue
        line = source.count("\n", 0, match.start()) + 1
        start, comma = cursor, None
        base = depth = int(match[2] == "{")
        quoted = escaped = False
        for cursor in range(start, len(source)):
            char = source[cursor]
            if escaped:
                escaped = False
                continue
            if char == "\\":
                escaped = True
            elif char == '"' and depth == base:
                quoted = not quoted
            elif char == "{":
                depth += 1
            elif char == "}" and (depth > base or (base and not quoted)):
                depth -= 1
                if base and depth == 0:
                    break
            elif char == ")" and not base and depth == 0 and not quoted:
                break
            elif char == "," and depth == base and not quoted and comma is None:
                comma = cursor
        else:
            yield None, line
            return
        if match[1].lower() not in {"comment", "preamble", "string"}:
            key = source[start:comma].strip() if comma is not None else ""
            yield (key if re.fullmatch(r"[^\s,{}()=]+", key) else None), line
        cursor += 1


class ProjectAudit:
    def __init__(self, entry, root):
        self.entry, self.root = entry_path(entry, root)
        self.issues = []
        self.project = {
            "inputs": [], "document_class": None, "class_options": [],
            "template_versions": [], "packages": {}, "fonts": [],
            "bibliography_files": [], "bibliography_backend": None,
        }
        self.bib_keys = {}
        self.template_seen = set()
        self.template_depth = 0
        self.include_count = 0
        self.expansion_stopped = False

    def add(self, code, severity, token, message):
        self.issues.append({
            "code": code, "severity": severity, "file": token.file, "line": token.line,
            "column": token.column, "message": message,
        })

    def read(self, path, anchor):
        name = path.relative_to(self.root).as_posix()
        try:
            source = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as error:
            self.add("unreadable_source", "error", anchor, f"Cannot read {name} as UTF-8 ({type(error).__name__}).")
            return ""
        if name not in self.project["inputs"]:
            self.project["inputs"].append(name)
        return source

    def resolve(self, name, suffix, token, required=True):
        part = Path(name.replace("\\", "/"))
        if name.startswith(("/", "\\\\")) or re.match(r"^[A-Za-z]:", name):
            self.add("external_resource", "error", token, "Absolute resource path is outside project scope.")
            return None
        if not name or re.search(r"[{}#]|\\[A-Za-z]", name):
            self.add("dynamic_resource", "warning", token, f"Resolve dynamic {suffix} resource manually.")
            return None
        if ":" in name:
            self.add("external_resource", "error", token, "Absolute resource path is outside project scope.")
            return None
        if suffix and not name.lower().endswith(suffix):
            if suffix != ".tex" or not part.suffix:
                part = Path(str(part) + suffix)
        for candidate in dict.fromkeys((self.root / part, self.root / Path(token.file).parent / part)):
            try:
                resolved = candidate.resolve()
            except (OSError, RuntimeError, ValueError):
                self.add("unreadable_source", "error", token, f"Cannot resolve resource {name!r}.")
                return None
            if not resolved.is_relative_to(self.root):
                self.add("external_resource", "error", token, f"Resource {name!r} escapes the project root.")
                return None
            if resolved.is_file():
                return resolved
        if required:
            self.add("missing_resource", "error", token, f"Missing or out-of-project {suffix} resource {name!r}.")
        return None

    def expand(self, path, anchor, active=()):
        if self.expansion_stopped:
            return
        name = path.relative_to(self.root).as_posix()
        if path in active or len(active) >= 64:
            self.add("include_cycle" if path in active else "include_depth", "error", anchor,
                     f"Include expansion stopped at {name}.")
            return
        self.include_count += 1
        if self.include_count > 1024:
            self.expansion_stopped = True
            self.add("include_budget", "error", anchor, "Static expansion exceeded 1024 source reads.")
            return
        tokens = list(lex(self.read(path, anchor), name))
        cursor = 0
        while cursor < len(tokens):
            token = tokens[cursor]
            cursor += 1
            if token.value not in {r"\input", r"\include"}:
                yield token
                continue
            args, following = group(tokens, cursor)
            if args is None and token.value == r"\input":
                index = skip_space(tokens, cursor)
                following = index
                while following < len(tokens) and re.fullmatch(r"[\w./-]+", tokens[following].value):
                    following += 1
                if following > index:
                    args = tokens[index:following]
            if args is None:
                self.add("dynamic_resource", "warning", token, "Cannot expand this include.")
                yield token
                continue
            cursor = following
            child = self.resolve(plain(args), ".tex", token)
            if child:
                yield from self.expand(child, token, (*active, path))

    def read_bib(self, value, token):
        path = self.resolve(value, ".bib", token)
        if path is None:
            return
        name = path.relative_to(self.root).as_posix()
        if name in self.project["bibliography_files"]:
            return
        self.project["bibliography_files"].append(name)
        for key, line in bib_entries(self.read(path, token)):
            anchor = Token("", name, line, 1)
            if not key:
                self.add("malformed_bib_entry", "error", anchor, "BibTeX entry lacks a valid key or closing delimiter.")
            else:
                self.register(self.bib_keys, key, anchor, "duplicate_bib_key")

    def register(self, store, key, token, code):
        old = store.get(key)
        if not key:
            self.add("empty_key", "error", token, "Key is empty.")
        elif old:
            self.add(code, "error", token, f"Duplicate key {key!r}, first defined at {old.file}:{old.line}.")
        else:
            store[key] = token

    def dependency(self, name, suffix, token):
        path = self.resolve(name, suffix, token, required=False)
        if path is None or path in self.template_seen:
            return
        if self.template_depth >= 64:
            self.add("template_depth", "error", token, "Template dependency expansion exceeded 64 levels.")
            return
        self.template_seen.add(path)
        self.template_depth += 1
        try:
            self.dependencies(list(self.expand(path, token)), direct=False)
        finally:
            self.template_depth -= 1

    def dependencies(self, tokens, direct=True):
        class_commands = {"documentclass", "LoadClass", "LoadClassWithOptions"}
        package_commands = {"usepackage", "RequirePackage", "RequirePackageWithOptions"}
        font_commands = set("setmainfont setsansfont setmonofont setmathfont newfontfamily "
                            "setCJKmainfont setCJKsansfont setCJKmonofont".split())
        bib_commands = {"bibliography", "addbibresource"}
        resource_commands = {"includegraphics": "", "lstinputlisting": "", "verbatiminput": "",
                             "externaldocument": ".aux", "bibliographystyle": ".bst"}
        provides = {"ProvidesClass", "ProvidesPackage"}
        for index, token in enumerate(tokens):
            command = token.value[1:]
            if not token.value.startswith("\\") or command not in (
                class_commands | package_commands | font_commands | bib_commands | provides | resource_commands.keys()
            ):
                continue
            options, _ = group(tokens, index + 1, "[")
            args, end = argument(tokens, index + 1)
            if command == "newfontfamily":
                field = skip_space(tokens, index + 1)
                if field < len(tokens) and tokens[field].value.startswith("\\"):
                    args, end = argument(tokens, field + 1)
                else:
                    args, end = argument(tokens, end)
            if args is None:
                continue
            value = plain(args)
            if command in class_commands:
                if command == "documentclass" and direct:
                    self.project["document_class"] = value
                    self.project["class_options"] = keys(plain(options or []))
                self.dependency(value, ".cls", token)
            elif command in package_commands:
                for name in keys(value):
                    self.project["packages"].setdefault(name, []).append(
                        {"file": token.file, "line": token.line, "direct": direct}
                    )
                    if name == "biblatex":
                        backend = re.search(r"\bbackend\s*=\s*\{?(bibtex8?|biber)\b", plain(options or []))
                        self.project["bibliography_backend"] = backend[1] if backend else "biber"
                    self.dependency(name, ".sty", token)
            elif command in provides:
                version, _ = group(tokens, end, "[")
                self.project["template_versions"].append(
                    {"name": value, "version": plain(version or []) or None, "file": token.file}
                )
            elif command in bib_commands:
                for name in keys(value):
                    self.read_bib(name, token)
            elif command in resource_commands:
                self.resolve(value, resource_commands[command], token, required=False)
            elif value and value not in self.project["fonts"]:
                self.project["fonts"].append(value)

    def structure(self, tokens):
        braces, environments = [], []
        pairs, env_ends = {}, {}
        math = []
        math_pairs = {r"\(": r"\)", r"\[": r"\]"}
        for index, token in enumerate(tokens):
            if token.value in math_pairs:
                math.append((token, math_pairs[token.value]))
            elif token.value in math_pairs.values():
                if not math or token.value != math[-1][1]:
                    self.add("mismatched_math_delimiter", "warning", token, "Closing math delimiter has no matching opener.")
                if math:
                    math.pop()
            if token.value == "{":
                braces.append(index)
            elif token.value == "}":
                if braces:
                    pairs[braces.pop()] = index
                else:
                    self.add("unexpected_brace", "error", token, "Closing brace has no opener.")
            elif token.value in {r"\begin", r"\end"}:
                args, following = group(tokens, index + 1)
                if args is None or not plain(args):
                    self.add("invalid_environment", "error", token, "Expected an environment name.")
                    continue
                name = plain(args)
                if token.value == r"\begin":
                    environments.append((name, index, following, tuple(braces)))
                    continue
                matches = [i for i, item in enumerate(environments) if item[0] == name]
                if not matches:
                    self.add("unexpected_environment_end", "error", token, f"No open {name!r} environment.")
                    continue
                matching = matches[-1]
                for nested, start, _, _ in environments[matching + 1:]:
                    self.add("unclosed_environment", "error", tokens[start],
                             f"Environment {nested!r} remains open at end of {name!r} ({token.file}:{token.line}).")
                _, start, body, opening_braces = environments[matching]
                if tuple(braces) != opening_braces:
                    self.add("environment_group_mismatch", "error", token, f"Brace scope changes across {name!r}.")
                env_ends[start] = (name, body, index, following)
                del environments[matching:]
        for start in braces:
            self.add("unclosed_brace", "error", tokens[start], "Opening brace has no closer.")
        for name, start, _, _ in environments:
            self.add("unclosed_environment", "error", tokens[start], f"Environment {name!r} has no end.")
        for token, closer in math:
            self.add("unclosed_math_delimiter", "warning", token, f"No closing {closer} math delimiter found.")
        return pairs, env_ends

    def audit_commands(self, tokens, environments, required):
        labels, references, citations = {}, [], []
        fields = {name for name, body, end, _ in environments.values()
                  if name in required and plain(tokens[body:end])}
        packages = self.project["packages"]
        has_ams = bool({"amsmath", "mathtools"} & packages.keys()) or (
            self.project["document_class"] in {"amsart", "amsbook", "amsproc"}
        )
        hyperref = None
        for index, token in enumerate(tokens):
            if not token.value.startswith("\\"):
                continue
            command = token.value[1:]
            if command in BOOKTABS and "booktabs" not in packages:
                self.missing_package(token, "booktabs")
            if command in AMS_COMMANDS | {"align"} and not has_ams:
                self.missing_package(token, "amsmath")
            if command not in REFS | CITES | set(required) | {
                "label", "bibitem", "begin", "usepackage", "RequirePackage", "resizebox",
            }:
                continue
            args, end = argument(tokens, index + 1)
            if args is None:
                if command in REFS | CITES | {"label", "bibitem"}:
                    self.add("unverified_key_argument", "warning", token, "Cannot verify the missing or unbraced key argument.")
                continue
            value = plain(args)
            if command in required and value:
                fields.add(command)
            if command in {"usepackage", "RequirePackage"}:
                for name in keys(value):
                    if name == "hyperref":
                        hyperref = token
                    elif hyperref and name in BEFORE_HYPERREF:
                        self.add("hyperref_order", "warning", token, f"Load {name} before hyperref unless the template specifies otherwise.")
                    elif name == "cleveref" and not hyperref and any(
                        item["direct"] for item in packages.get("hyperref", [])
                    ):
                        self.add("hyperref_order", "warning", token, "Load cleveref after hyperref.")
            elif command == "begin" and value.rstrip("*") in AMS_ENVS and not has_ams:
                self.missing_package(token, "amsmath")
            elif command == "label":
                if re.search(r"[\\#{}]", value):
                    self.add("dynamic_key", "warning", token, "Label needs TeX expansion to verify.")
                else:
                    self.register(labels, value, token, "duplicate_label")
            elif command == "bibitem":
                self.register(self.bib_keys, value, token, "duplicate_bib_key")
            elif command in REFS:
                if not keys(value):
                    self.add("empty_key", "error", token, "Reference key is empty.")
                references.extend((key, token) for key in keys(value))
            elif command in CITES:
                if not keys(value):
                    self.add("empty_key", "error", token, "Citation key is empty.")
                citations.extend((key, token) for key in keys(value) if command != "nocite" or key != "*")
            elif command == "resizebox":
                height, _ = group(tokens, end)
                if value in {r"\textwidth", r"\linewidth", r"\columnwidth"} and plain(height or []) == "!":
                    self.add("resizebox_width", "warning", token,
                             "Check whether scaling masks overflow. Prefer fitted columns and line breaks.")
        for commands, defined, code in (
            (references, labels, "undefined_label"), (citations, self.bib_keys, "undefined_citation"),
        ):
            for key, token in commands:
                if re.search(r"[\\#{}]", key):
                    self.add("dynamic_key", "warning", token, "Key needs TeX expansion to verify.")
                elif key not in defined:
                    self.add(code, "error", token, f"Key {key!r} is undefined in the audited project.")
        for first, second in (("natbib", "biblatex"), ("subfigure", "subcaption"),
                              ("subfig", "subcaption"), ("algorithmic", "algpseudocode")):
            if first in packages and second in packages:
                location = packages[second][0]
                anchor = Token("", location["file"], location["line"], 1)
                self.add("package_conflict", "warning", anchor, f"Check incompatible package combination: {first} / {second}.")
        self.project["template_fields"] = {field: field in fields for field in required}
        for field in required:
            if tokens and field not in fields:
                self.add("missing_template_field", "warning", tokens[0], f"Check required template field {field!r}.")

    def missing_package(self, token, package):
        self.add("missing_package_declaration", "warning", token,
                 f"{token.value} normally requires {package}. Check packages preloaded by the class.")

    def audit_tables(self, tokens, pairs, environments):
        for start, (name, body, end, _) in environments.items():
            if name in {"table", "table*", "figure", "figure*"}:
                options, _ = group(tokens, body, "[")
                if plain(options or []) == "H" and "float" not in self.project["packages"]:
                    self.missing_package(tokens[start], "float")
                labels = []
                caption = False
                cursor = body
                while cursor < end:
                    token = tokens[cursor]
                    if cursor in environments:
                        cursor = environments[cursor][3]
                        continue
                    if cursor in pairs:
                        cursor = pairs[cursor] + 1
                        continue
                    if token.value == r"\caption":
                        caption = True
                    elif token.value == r"\label" and not caption:
                        labels.append(token)
                    cursor += 1
                for label in labels:
                    self.add("float_label_before_caption", "warning", label,
                             "Place the float label after its caption to capture the float counter.")
            if name not in TABLES:
                continue
            if name in {"tabularx", "tabular*"}:
                width, body = group(tokens, body)
                if plain(width or []) == r"\textwidth" and (
                    "twocolumn" in self.project["class_options"] or any(t.value == r"\twocolumn" for t in tokens)
                ) and not any(parent < start < stop and env == "table*"
                              for parent, (env, _, stop, _) in environments.items()):
                    self.add("table_column_width", "warning", tokens[start],
                             "Check textwidth against the actual column. Consider linewidth or a spanning float.")
            options, following = group(tokens, body, "[")
            spec, body = group(tokens, following if options is not None else body)
            columns = column_spec(plain(spec)) if spec is not None else None
            if not columns:
                self.add("column_spec_unverified", "warning", tokens[start],
                         "Cannot count columns in an empty, dynamic or custom column specification.")
                continue
            for cells in table_rows(tokens, body, end, pairs, environments):
                span = 0
                for cell in cells:
                    if not cell:
                        span += 1
                        continue
                    content = plain(cell)
                    if cell[0].value == r"\multicolumn":
                        width, _ = group(cell, 1)
                        value = plain(width or [])
                        if not re.fullmatch(r"[1-9]\d{0,3}", value):
                            self.add("column_span_unverified", "warning", cell[0], "Cannot verify this multicolumn span.")
                            break
                        span += int(value)
                        continue
                    if (span < len(columns) and columns[span] in "lcrS"
                            and (len(content) > 65 or re.search(r"\S{35}", content))
                            and not re.search(r"[\\{}$]", content)):
                        self.add("wide_unwrapped_cell", "warning", cell[0],
                                 f"Column {span + 1} has long unwrapped text. Check layout and wrapping.")
                    span += 1
                else:
                    if span != len(columns):
                        anchor = next((cell[0] for cell in cells if cell), tokens[start])
                        self.add("table_column_mismatch", "error" if span > len(columns) else "warning", anchor,
                                 f"Row occupies {span} column(s); declaration has {len(columns)}. Check intentional blanks.")

    def run(self, bibliography, required):
        name = self.entry.relative_to(self.root).as_posix()
        anchor = Token("", name, 1, 1)
        tokens = list(self.expand(self.entry, anchor))
        if not any(not token.value.isspace() for token in tokens) and not self.issues:
            self.add("empty_source", "error", anchor, "Entry contains no auditable LaTeX.")
        self.dependencies(tokens)
        for resource in bibliography:
            self.read_bib(resource, anchor)
        pairs, envs = self.structure(tokens)
        self.audit_commands(tokens, envs, required)
        self.audit_tables(tokens, pairs, envs)
        self.issues.sort(key=lambda item: (item["file"], item["line"], item["column"], item["code"]))
        errors = sum(item["severity"] == "error" for item in self.issues)
        return {
            "status": "issues_found" if self.issues else "static_pass", "entry": name,
            "error_count": errors, "warning_count": len(self.issues) - errors,
            "issues": self.issues, "project": self.project,
        }


def column_spec(spec, depth=0):
    if depth > 16:
        return None
    tokens = list(lex(spec, ""))
    cursor, columns = 0, []
    while (cursor := skip_space(tokens, cursor)) < len(tokens):
        token = tokens[cursor]
        cursor += 1
        if token.value == "*":
            count, following = group(tokens, cursor)
            nested, cursor = group(tokens, following)
            times = plain(count or [])
            if nested is None or not re.fullmatch(r"[1-9]\d{0,2}", times):
                return None
            repeat = column_spec(plain(nested), depth + 1)
            if repeat is None or len(columns) + len(repeat) * int(times) > 512:
                return None
            columns.extend(repeat * int(times))
            continue
        for character in token.value:
            if character in "|:":
                continue
            if character in "lcrXS":
                columns.append(character)
                if character == "S":
                    options, following = group(tokens, cursor, "[")
                    if options is not None:
                        cursor = following
                continue
            if character not in "pmb@!><":
                return None
            arg, cursor = group(tokens, cursor)
            if arg is None:
                return None
            if character in "pmb":
                columns.append(character)
    return columns


def table_rows(tokens, start, end, groups, environments):
    rules = {"toprule", "midrule", "bottomrule", "hline", "cline", "cmidrule", "addlinespace",
             "specialrule", "noalign", "endhead", "endfirsthead", "endfoot", "endlastfoot"}
    cells, cell = [], []
    cursor = start
    while cursor < end:
        token = tokens[cursor]
        if cursor in groups or cursor in environments:
            following = groups[cursor] + 1 if cursor in groups else environments[cursor][3]
            cell.extend(tokens[cursor:following])
            cursor = following
            continue
        cursor += 1
        if token.value == "&":
            cells.append(cell)
            cell = []
        elif token.value in {r"\\", r"\tabularnewline", r"\cr"}:
            if cells or cell:
                yield [*cells, cell]
            cells, cell = [], []
            following = skip_space(tokens, cursor)
            if following < end and tokens[following].value == "*":
                cursor = following + 1
            _, cursor = group(tokens, cursor, "[")
        elif token.value[1:] in rules and token.value.startswith("\\") and not cells and not cell:
            _, cursor = group(tokens, cursor, "[")
            if token.value == r"\cmidrule":
                _, cursor = group(tokens, cursor, "(")
            if token.value in {r"\cline", r"\cmidrule", r"\noalign", r"\specialrule"}:
                _, cursor = group(tokens, cursor)
                if token.value == r"\specialrule":
                    _, cursor = group(tokens, cursor)
                    _, cursor = group(tokens, cursor)
        elif cell or not token.value.isspace():
            cell.append(token)
    if cells or cell:
        yield [*cells, cell]


def audit_project(entry, root=None, bibliography=(), required=("title", "author", "abstract")):
    return ProjectAudit(entry, root).run(bibliography, required)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path)
    parser.add_argument("--project-root", type=Path)
    parser.add_argument("--bib", action="append", default=[], help="Additional project-relative bibliography.")
    parser.add_argument("--require", default="title,author,abstract", help="Comma-separated fields. Use an empty value for fragments.")
    parser.add_argument("--json", type=Path, help="Optional JSON report path.")
    args = parser.parse_args()
    try:
        report = audit_project(args.entry, args.project_root, args.bib, keys(args.require))
        if args.json:
            write_json(args.json, report)
        else:
            print(json.dumps(report, ensure_ascii=True, indent=2))
    except (ValueError, OSError) as error:
        parser.exit(2, f"Audit could not finish: {type(error).__name__}\n")
    return int(report["error_count"] != 0)


if __name__ == "__main__":
    raise SystemExit(main())
