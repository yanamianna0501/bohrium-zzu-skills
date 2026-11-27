"""Run a fresh, bounded LaTeX build and record the evidence in JSON."""

import argparse
from collections import Counter
from contextlib import contextmanager
import difflib
import hashlib
import json
from math import isfinite
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
from time import monotonic
from uuid import uuid4

sys.dont_write_bytecode = True
from tex_static_audit import SOURCE_SUFFIXES, audit_project, entry_path, keys, write_json


ENGINES = ("xelatex", "pdflatex", "lualatex")
TOOLS = ("latexmk", *ENGINES, "bibtex", "biber", "kpsewhich", "bibtex8")
EXTENSIONS = r"tex|bib|cls|sty|cfg|def|clo|ltx|aux|bbl|bcf|blg|bbx|cbx|lbx|log|out|toc|lof|lot|bst|fd|dtx|tikz|lua"
FILE_LINE = re.compile(r"^\s*(.+?\.(?:" + EXTENSIONS + r")):(\d+):\s*(.*)$", re.I)
TRACE_FILE = re.compile(r'\("([^"\n]+)"|\(([^()\n]+?\.(?:' + EXTENSIONS + r'))(?=[\s)]|$)|([()])', re.I)
LOCATION = re.compile(r"^\s*l\.(\d+)\b")
INPUT_LINE = re.compile(r"\b(?:on input line|at lines?)\s+(\d+)(?:--(\d+))?", re.I)
BIB_ERROR = re.compile(
    r"\b(?:ERROR|FATAL)\s+-\s+(.*)|"
    r"^((?:I couldn't|I found no|Illegal,|Repeated entry|I'm skipping|You're missing|"
    r"White space in argument|I was expecting|Something's wrong|Database file #\d+.*not found).*)", re.I
)
BIB_LOCATION = re.compile(r"-{2,}\s*line\s+(\d+)\s+of file\s+(.+?)\s*$", re.I)
WARNING = re.compile(r"Warning:\s|WARN\s+-\s|^Warning--", re.I)
BOX_WARNING = re.compile(r"(?:Overfull|Underfull) \\[hv]box")
BIB_SOURCE = re.compile(r"(.+?\.bib)(?:,\s*line\s+|:(?:\s*line\s+)?)(\d+)\b", re.I)
RERUN = re.compile(
    r"Rerun to get (?:cross-references|outlines|citations|labels)|Label\(s\) may have changed|"
    r"Please (?:\(re\)run|rerun|run) (?:LaTeX|Biber|BibTeX)|rerunfilecheck Warning: File .* has changed", re.I
)
FLAGS = ["-interaction=nonstopmode", "-file-line-error", "-no-shell-escape"]
CASCADE = re.compile(r"emergency stop|fatal error occurred|no output pdf file|too many errors|job aborted|"
                     r"==>\s*fatal", re.I)


def log_file(name):
    if name is None:
        return None
    name = name.strip().strip('"').replace("\\", "/")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return PurePosixPath(name).name
    return name.removeprefix("./")


def error_category(message):
    lower = message.lower()
    absent = re.search(r"not found|cannot (?:be found|find|load)|could not (?:be found|find|load)|"
                       r"couldn't (?:open|find)|not loadable|does not exist|font-not-found|no such file", lower)
    if ("font" in lower or "luaotfload" in lower) and absent:
        return "missing_font"
    if absent:
        for suffix, category in (("cls", "missing_class"), ("sty", "missing_package"),
                                 ("bib", "missing_bibliography"), ("bst", "missing_bibliography_style")):
            if re.search(r"\." + suffix + r"\b", lower):
                return category
        if ".tfm" in lower or "metric (tfm)" in lower:
            return "missing_font"
        return "missing_file"
    if re.search(r"permission denied|access is denied|not writable|can.t write on file", lower):
        return "permission"
    if re.search(r"undefined control sequence|missing .* inserted|extra \}|runaway argument|"
                 r"paragraph ended before|file ended while scanning|environment .* undefined|"
                 r"illegal parameter|misplaced|extra alignment tab|ended by \\end|"
                 r"there's no line here|bad math environment|missing number|illegal unit", lower):
        return "syntax"
    if re.search(r"option clash|(?:unknown|invalid) option|incompatible", lower):
        return "package_conflict"
    return "tex_error"


def parse_log(content, entry=None):
    """Parse reported errors with original messages and uncertain locations."""
    errors, warnings, stack = [], [], []
    pending, context, probable_root = None, None, None

    def complete():
        nonlocal pending, probable_root
        if pending is None:
            return
        message = " ".join(pending.pop("parts"))
        pending["message"] = message
        if pending["line"] is None and (location := INPUT_LINE.search(message)):
            pending["line"] = int(location[1])
        category = error_category(message)
        pending["category"] = category
        if CASCADE.search(pending.pop("heading")):
            pending["category"] = "cascade" if probable_root is not None else "build_abort"
            pending["root_error_index"] = probable_root
        else:
            probable_root = len(errors)
        errors.append(pending)
        pending = None

    lines = content.splitlines()
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        current = next((name for name in reversed(stack) if name), entry)
        framed = FILE_LINE.match(line)
        bib_error = BIB_ERROR.search(line)
        message = None
        if framed and not WARNING.search(framed[3]) and not BOX_WARNING.match(framed[3]):
            file, source_line, message = framed[1], int(framed[2]), framed[3]
        elif line.startswith("!") or line.startswith("==> Fatal"):
            message = line.lstrip("! ")
            file, source_line = current, None
        elif bib_error:
            message = next(part for part in bib_error.groups() if part is not None)
            file, source_line = None, None
            if bib_source := BIB_SOURCE.search(re.sub(r"^BibTeX subsystem:\s*", "", message)):
                file, source_line = bib_source[1], int(bib_source[2])
        elif re.match(r"^(?:LaTeX|Package [\w.-]+|Class [\w.-]+) Error:", line):
            message, file, source_line = line, current, None
        if message is not None:
            complete()
            pending = {"parts": [message], "heading": message, "file": log_file(file), "line": source_line,
                       "log_line": number, "kind": "bibliography" if bib_error else "tex"}
            if context:
                pending["parts"].insert(0, context[0])
                context = None
            continue
        if line.startswith("Runaway argument?"):
            complete()
            context = (line, number, current)
            continue
        if pending and (location := LOCATION.match(line)):
            pending["line"] = pending["line"] if pending["line"] is not None else int(location[1])
            pending["source_context"] = line
            complete()
            continue
        if pending and (location := BIB_LOCATION.search(line)):
            pending["file"], pending["line"] = log_file(location[2]), int(location[1])
            complete()
            continue
        continuation = re.match(r"^\(([A-Za-z][\w.-]*)\)\s+(\S.*)", line)
        if pending and (line.startswith(("Type ", "See the ", "For immediate", "Here is how", "<*>"))
                        or continuation):
            if line.startswith("<*>"):
                pending["source_context"] = line
            elif continuation:
                pending["parts"].append(continuation[2])
            continue
        body = framed[3] if framed else line
        anchor = log_file(framed[1] if framed else current)
        if WARNING.search(body) or BOX_WARNING.match(body) or body.startswith("Missing character:"):
            complete()
            following = number
            while following < len(lines) and (extra := re.match(r"^\([A-Za-z][\w.-]*\)\s+(.+)", lines[following])):
                body += " " + extra[1].strip()
                following += 1
            location = INPUT_LINE.search(body)
            category = "warning"
            if re.search(r"\b(?:undefined|multiply defined)\b|didn.t find a database entry|"
                         r"(?:missing|not found).*?(?:citations?|references?)", body, re.I):
                category = "unresolved_reference"
            elif body.startswith(r"Overfull \hbox"):
                category = "overfull_hbox"
            elif body.startswith("Missing character:"):
                category = "missing_glyph"
            elif RERUN.search(body):
                category = "rerun"
            excess = re.search(r"\(([\d.]+)pt too wide\)", body)
            key = re.search(r"(?:Citation|Reference|entry for)\s+[\x60'‘\"]+([^'’\"\x60]+)", body, re.I)
            warnings.append({
                "category": category, "message": body, "file": anchor,
                "line": int(framed[2]) if framed else int(location[1]) if location else None,
                "end_line": int(location[2]) if location and location[2] else None,
                "log_line": number, "key": key[1] if key else None,
                "excess_pt": float(excess[1]) if excess else None,
            })
            continue
        if pending and line and not line.startswith(("(", ")", "[")):
            pending["parts"].append(line)
            continue
        if pending and line.startswith(("(", ")")):
            complete()
        for trace in TRACE_FILE.finditer(raw):
            if trace[1] or trace[2]:
                stack.append(log_file(trace[1] or trace[2]))
            elif trace[3] == "(":
                stack.append(None)
            elif stack:
                stack.pop()
    complete()
    if context:
        message, number, file = context
        errors.append({"category": "syntax", "message": message, "file": log_file(file),
                       "line": None, "log_line": number, "kind": "tex"})
    return {"errors": errors, "warnings": warnings}


def project_files(root, exclude=()):
    """List regular project files without following symbolic links."""
    excluded = {Path(path).resolve() for path in exclude}

    def propagate(error):
        raise error

    for folder, directories, names in os.walk(root, onerror=propagate):
        folder = Path(folder)
        directories[:] = sorted(name for name in directories if not name.startswith(".") and
                                not is_link(folder / name) and (folder / name) not in excluded)
        for name in sorted(names):
            path = folder / name
            if not name.startswith(".") and not is_link(path) and path.is_file() and path not in excluded:
                yield path.relative_to(root)


def is_link(path):
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISLNK(metadata.st_mode)
            or bool(getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def source_snapshot(path, exclude=()):
    if path.is_file():
        return {Path(path.name): path.read_text(encoding="utf-8-sig").splitlines(keepends=True)}
    if not path.is_dir():
        raise FileNotFoundError("Source snapshot is missing.")
    return {name: (path / name).read_text(encoding="utf-8-sig").splitlines(keepends=True)
            for name in project_files(path, exclude) if name.suffix.lower() in SOURCE_SUFFIXES}


def source_diff(before, root, entry, exclude=()):
    old = source_snapshot(before) if before else {}
    new = source_snapshot(entry if before and before.is_file() else root, exclude)
    if before and before.is_file():
        old = {entry.relative_to(root): next(iter(old.values()))}
        new = {entry.relative_to(root): next(iter(new.values()))}
    patch = []
    for name in sorted(old.keys() | new.keys()):
        changes = difflib.unified_diff(
            old.get(name, []), new.get(name, []),
            "a/" + name.as_posix() if name in old else "/dev/null",
            "b/" + name.as_posix() if name in new else "/dev/null",
        )
        for line in changes:
            patch.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(patch)


def select_engine(preferred, available, project):
    if preferred != "auto":
        return preferred, "requested"
    if project["fonts"] or set(project["packages"]) & {"fontspec", "xeCJK", "unicode-math", "luatexja", "polyglossia"}:
        order = ("lualatex", "xelatex") if "luatexja" in project["packages"] else ("xelatex", "lualatex")
        if "xeCJK" in project["packages"]:
            order = ("xelatex",)
    else:
        order = ("pdflatex", "xelatex", "lualatex")
    return next((engine for engine in order if available[engine]), order[0]), "source_and_availability"


def read_log(path):
    return path.read_text(encoding="utf-8", errors="replace") if not is_link(path) and path.is_file() else ""


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fresh_output(output, source_root, before=None):
    if output == source_root or source_root.is_relative_to(output):
        raise ValueError("Use a separate build report directory.")
    if before and (before.is_relative_to(output) or (before.is_dir() and output.is_relative_to(before))):
        raise ValueError("The report directory overlaps the original source snapshot.")
    output.mkdir(parents=True, exist_ok=True)
    for name in ("compile_manifest.json", "source.diff", "compiled.pdf", "logs"):
        path = output / name
        if is_link(path) or (path.is_file() and path.stat().st_nlink != 1):
            raise ValueError("Report paths must not alias other files or directories.")
    manifest = output / "compile_manifest.json"
    try:
        previous = read_json(manifest) if manifest.is_file() else {}
    except (OSError, ValueError, RecursionError):
        previous = {}
    pdf = output / "compiled.pdf"
    if pdf.exists():
        if (pdf.is_symlink() or not isinstance(previous, dict)
                or previous.get("pdf_sha256") != file_hash(pdf)):
            raise FileExistsError("Choose a report directory without an unrelated compiled.pdf.")
        pdf.unlink()


def read_pdf_header(path):
    with path.open("rb") as file:
        return file.read(5) == b"%PDF-"


@contextmanager
def scratch(parent):
    parent = Path(parent).resolve()
    folder = parent / (".tex-scratch-" + uuid4().hex)
    folder.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        yield folder
    finally:
        if folder.resolve() == folder and folder.parent == parent:
            shutil.rmtree(folder)


def compile_project(root, entry, output, tools, manifest, timeout, min_passes, max_passes, requested_bib):
    texfile = entry.relative_to(root)
    job = texfile.stem
    deadline = monotonic() + timeout
    ignored = {".aux", ".log", ".blg", ".bcf", ".fls", ".toc", ".lof", ".lot",
               ".out", ".nav", ".snm", ".vrb", ".fdb_latexmk", ".xdv"}
    with scratch(output) as stage:
        for path in project_files(root, (output,)):
            if path.suffix.lower() in ignored or path.name.endswith(".run.xml"):
                continue
            if path == Path(job + ".pdf") or (path == Path(job + ".bbl") and requested_bib != "none"):
                continue
            (stage / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / path, stage / path)
        if not (stage / texfile).is_file():
            manifest["reasons"].append("The entry was excluded from the staged source tree.")
            return
        manifest["entry_sha256"] = file_hash(stage / texfile)
        env = {**os.environ, "openin_any": "p", "openout_any": "p", "max_print_line": "1000"}
        env.setdefault("SOURCE_DATE_EPOCH", "0")
        env.setdefault("FORCE_SOURCE_DATE", "1")
        manifest["environment"] = {name: env[name] for name in
                                   ("SOURCE_DATE_EPOCH", "FORCE_SOURCE_DATE", "openin_any", "openout_any")}
        log = stage / (job + ".log")
        blg = stage / (job + ".blg")
        bcf = stage / (job + ".bcf")
        pdf = stage / (job + ".pdf")
        manifest["requested_bibliography_backend"] = requested_bib
        engine = manifest["engine"]
        log_dir = output / "logs" / uuid4().hex
        log_dir.mkdir(parents=True)
        log_prefix = log_dir.relative_to(output).as_posix()
        reasons = manifest["reasons"]

        def execute(tool, arguments, log_path, phase):
            def normalize_paths(content):
                prefixes = (str(stage) + os.sep, stage.as_posix() + "/")
                for prefix in prefixes:
                    content = content.replace(prefix, "./")
                return content

            allowed = deadline - monotonic()
            command = [tool, *arguments]
            attempt = {"pass": len(manifest["steps"]) + 1, "phase": phase, "command": command,
                       "returncode": None, "timed_out": allowed <= 0, "started": False}
            manifest["steps"].append(attempt)
            if attempt["timed_out"]:
                return False, ""
            if log_path.is_file():
                log_path.unlink()
            if phase in {"engine", "latexmk"}:
                pdf.unlink(missing_ok=True)
            try:
                run = subprocess.run([tools[tool], *arguments], cwd=stage, env=env, timeout=allowed,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
                attempt["started"] = True
                capture, attempt["returncode"] = run.stdout or b"", run.returncode
            except subprocess.TimeoutExpired as error:
                capture, attempt["timed_out"] = error.stdout or b"", True
                attempt["started"] = True
            except OSError as error:
                attempt["execution_error"] = type(error).__name__
                capture = b""
            transcript = normalize_paths(read_log(log_path))
            stdout = normalize_paths(capture.decode("utf-8", errors="replace"))
            report = parse_log(transcript or stdout, texfile.as_posix())
            if transcript and phase in {"bibliography", "latexmk"}:
                extra = parse_log(stdout, texfile.as_posix())
                known = {(item["category"], item["file"], item["line"], item["message"]) for item in report["errors"]}
                for item in extra["errors"]:
                    signature = (item["category"], item["file"], item["line"], item["message"])
                    if signature not in known and (phase == "latexmk" or item["kind"] == "bibliography"):
                        item["diagnostic_source"] = "console"
                        if item.get("root_error_index") is not None:
                            item["console_root_error_index"] = item.pop("root_error_index")
                        report["errors"].append(item)
                        known.add(signature)
            base = f"pass-{attempt['pass']:02d}-{phase}"
            (log_dir / f"{base}.log").write_text(transcript or stdout, encoding="utf-8")
            if transcript and stdout:
                attempt["console"] = f"{log_prefix}/{base}.console.txt"
                (log_dir / f"{base}.console.txt").write_text(stdout, encoding="utf-8")
            attempt.update(report, log=f"{log_prefix}/{base}.log")
            if phase in {"engine", "latexmk"} and transcript:
                manifest["engine_banner"] = next((line for line in transcript.splitlines() if line.startswith("This is ")), None)
                manifest["resolved_document_class"] = re.findall(r"(?m)^Document Class:\s*(.+)", transcript)
                manifest["resolved_packages"] = re.findall(r"(?m)^Package:\s*(.+)", transcript)
            return (attempt["returncode"] == 0 and not report["errors"] and bool(transcript or stdout)), stdout

        if manifest["driver"] == "latexmk":
            modes = {"pdflatex": "-pdf", "xelatex": "-pdfxe", "lualatex": "-pdflua"}
            engine_command = f'{engine} {" ".join(FLAGS)} %O %S'
            args = ["-norc", modes[engine], "-e", f"$max_repeat = {max_passes};",
                    "-e", "$" + f"{engine} = '{engine_command}';", "./" + texfile.as_posix()]
            observed = Counter()
            for index in range(min_passes):
                previous_runs = observed[engine]
                effective, stdout = execute("latexmk", args if index == 0 else ["-g", *args], log, "latexmk")
                observed.update(re.findall(r"Run number \d+ of rule ['\"]([^'\"]+)", stdout))
                if not effective or observed[engine] >= min_passes or observed[engine] == previous_runs:
                    break
            manifest["latexmk_observed_rule_runs"] = dict(observed)
            manifest["engine_passes"] = observed.get(engine)
            if not min_passes <= observed.get(engine, 0) <= max_passes:
                reasons.append("Observed latexmk engine runs did not verify the requested pass bounds.")
                effective = False
            if blg.is_file():
                transcript = read_log(blg)
                report = parse_log(transcript, texfile.as_posix())
                (log_dir / "latexmk-bibliography.log").write_text(transcript, encoding="utf-8")
                manifest["latexmk_bibliography"] = {**report, "log": f"{log_prefix}/latexmk-bibliography.log"}
                effective = effective and not report["errors"]
        else:
            arguments = [*FLAGS, "./" + texfile.as_posix()]
            effective, _ = execute(engine, arguments, log, "engine")
            if effective:
                bib = requested_bib
                if bib == "auto":
                    # A \include may put \bibdata in a child .aux file.
                    bib = ("biber" if bcf.is_file() else "bibtex" if any(
                        r"\bibdata" in read_log(path) for path in stage.rglob("*.aux")
                    ) else "none")
                    declared = manifest["static_audit"]["project"]["bibliography_backend"]
                    if bib != "none" and declared:
                        bib = declared
                manifest["bibliography_backend"] = bib
                if bib != "none":
                    if not tools[bib]:
                        reasons.append(f"Bibliography tool {bib} is unavailable.")
                        effective = False
                    else:
                        control_file = job + (".bcf" if bib == "biber" else ".aux")
                        effective, _ = execute(bib, ["./" + control_file], blg, "bibliography")
                        if effective and not (stage / (job + ".bbl")).is_file():
                            reasons.append("Bibliography tool did not generate a .bbl file.")
                            effective = False
                minimum = max(min_passes, 2 if bib == "none" else 3)
                for count in range(2, max_passes + 1):
                    if not effective:
                        break
                    effective, _ = execute(engine, arguments, log, "engine")
                    warnings = manifest["steps"][-1].get("warnings", [])
                    if count >= minimum and not any(w["category"] == "rerun" for w in warnings):
                        break
            manifest["engine_passes"] = sum(step["phase"] == "engine" and step["started"] for step in manifest["steps"])
        engine_steps = [step for step in manifest["steps"] if step["phase"] in {"engine", "latexmk"}]
        manifest["final_engine_warnings"] = engine_steps[-1].get("warnings", []) if engine_steps else []
        if not effective and not reasons:
            reasons.append("Build stopped after a tool failure, logged error or timeout. See steps and logs.")
        if effective and any(item["category"] in {"unresolved_reference", "rerun"}
                             for item in manifest["final_engine_warnings"]):
            reasons.append("Final log still reports unresolved references or pending reruns.")
            effective = False
        if effective and (is_link(pdf) or not pdf.is_file() or not read_pdf_header(pdf)):
            reasons.append("Successful tool exit did not produce a fresh PDF with a valid header.")
            effective = False
        if effective:
            published = output / "compiled.pdf"
            digest = file_hash(pdf)
            pdf.replace(published)
            manifest.update(compiled=True, pdf=published.name, pdf_sha256=digest)


def read_json(path):
    def pairs(items):
        data = dict(items)
        if len(data) != len(items):
            raise ValueError("Duplicate JSON key.")
        return data

    def finite(value):
        number = float(value)
        if not isfinite(number):
            raise ValueError("Non-finite JSON number.")
        return number

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=pairs,
                      parse_float=finite, parse_constant=finite)


def validate_result(case_path, result_path, pending_manifest=None):
    errors, unsupported = [], []

    def load(path, name):
        try:
            data = read_json(path)
        except (OSError, ValueError, RecursionError) as error:
            errors.append(f"Cannot read {name} ({type(error).__name__}).")
            return None
        if not isinstance(data, dict):
            errors.append(f"{name} must be a JSON object.")
            return None
        return data

    case, result = load(case_path, "case.json"), load(result_path, "result.json")
    if case is not None and result is not None:
        if "case_id" not in case or case["case_id"] is None or case["case_id"] == "":
            errors.append("case.json lacks case_id.")
        elif ("case_id" not in result or type(result["case_id"]) is not type(case["case_id"])
              or result["case_id"] != case["case_id"]):
            errors.append("result.json case_id does not match case.json.")
        if "output_contract" not in case:
            errors.append("case.json lacks output_contract.")
        else:
            try:
                check_contract(result, case["output_contract"], errors, unsupported)
                check_delivery(result, result_path.parent.resolve(), errors, unsupported, pending_manifest)
            except RecursionError:
                errors.append("Result or contract is nested too deeply to verify.")
    return {"valid": not errors and not unsupported,
            "status": "invalid" if errors else "unsupported" if unsupported else "valid",
            "errors": errors, "unsupported": unsupported}


JSON_TYPES = {
    "object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: type(v) is int or type(v) is float and v.is_integer(),
    "number": lambda v: type(v) in (int, float), "boolean": lambda v: type(v) is bool,
    "null": lambda v: v is None,
}
SCHEMA_ASSERTIONS = {"type", "properties", "required", "items", "additionalProperties", "enum", "const",
                     "minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum", "pattern"}
SCHEMA_NOTES = {"description", "title", "$schema", "$id", "$comment", "examples", "default"}


def check_contract(result, contract, errors, unsupported):
    def names_valid(names):
        return isinstance(names, list) and all(isinstance(name, str) for name in names)

    def need(value, names, path):
        if not names_valid(names):
            errors.append(f"{path}: required fields must be a list of names.")
        else:
            errors.extend(f"{path}.{name}: missing required field." for name in names if name not in value)

    def equal(left, right):
        if isinstance(left, dict) and isinstance(right, dict):
            return left.keys() == right.keys() and all(equal(left[key], right[key]) for key in left)
        if isinstance(left, list) and isinstance(right, list):
            return len(left) == len(right) and all(equal(a, b) for a, b in zip(left, right))
        if type(left) is bool or type(right) is bool:
            return type(left) is type(right) and left == right
        return left == right

    def inspect(rules, path):
        if isinstance(rules, bool):
            return
        if not isinstance(rules, dict):
            errors.append(f"{path}: expected a JSON Schema object.")
            return
        unsupported.extend(f"{path}: unsupported schema keyword {key!r}."
                           for key in sorted(rules.keys() - SCHEMA_ASSERTIONS - SCHEMA_NOTES))
        expected = rules.get("type", list(JSON_TYPES))
        expected = expected if isinstance(expected, list) else [expected]
        if not expected or any(not isinstance(item, str) or item not in JSON_TYPES for item in expected):
            errors.append(f"{path}: invalid schema type.")
        if not names_valid(rules.get("required", [])):
            errors.append(f"{path}: required fields must be a list of names.")
        properties = rules.get("properties", {})
        if not isinstance(properties, dict):
            errors.append(f"{path}: properties must be an object.")
        else:
            for key, child in properties.items():
                inspect(child, f"{path}.{key}")
        for key in ("items", "additionalProperties"):
            if key in rules:
                if key == "items" and isinstance(rules[key], list):
                    unsupported.append(f"{path}: tuple-form items needs manual review.")
                else:
                    inspect(rules[key], f"{path}.{key}")
        if "enum" in rules and (not isinstance(rules["enum"], list) or not rules["enum"]):
            errors.append(f"{path}: enum must be a nonempty array.")
        for key in ("minItems", "maxItems", "minLength", "maxLength"):
            if key in rules and (not JSON_TYPES["integer"](rules[key]) or rules[key] < 0):
                errors.append(f"{path}: {key} must be a nonnegative integer.")
        for key in ("minimum", "maximum"):
            if key in rules and not JSON_TYPES["number"](rules[key]):
                errors.append(f"{path}: {key} must be numeric.")
        if "pattern" in rules:
            try:
                re.compile(rules["pattern"])
            except (re.error, TypeError, OverflowError):
                unsupported.append(f"{path}: pattern could not be evaluated with Python regex.")

    def schema(value, rules, path):
        if isinstance(rules, bool):
            if not rules:
                errors.append(f"{path}: disallowed by schema.")
            return
        expected = rules.get("type", list(JSON_TYPES))
        expected = expected if isinstance(expected, list) else [expected]
        if not any(JSON_TYPES[item](value) for item in expected):
            errors.append(f"{path}: expected {' or '.join(expected)}.")
        if "enum" in rules and (not isinstance(rules["enum"], list)
                                or not any(equal(value, item) for item in rules["enum"])):
            errors.append(f"{path}: value is outside the declared enum.")
        if "const" in rules and not equal(value, rules["const"]):
            errors.append(f"{path}: value differs from const.")
        if isinstance(value, dict):
            need(value, rules.get("required", []), path)
            properties = rules.get("properties", {})
            if not isinstance(properties, dict):
                errors.append(f"{path}: properties must be an object.")
                return
            additional = rules.get("additionalProperties", True)
            for key, item in value.items():
                schema(item, properties.get(key, additional), f"{path}.{key}")
        elif isinstance(value, list) and isinstance(rules.get("items"), (bool, dict)):
            for index, item in enumerate(value):
                schema(item, rules["items"], f"{path}[{index}]")
        for prefix, kind, measure in (("Items", list, len), ("Length", str, len)):
            if isinstance(value, kind):
                for name, operator in (("min" + prefix, lambda a, b: a < b),
                                       ("max" + prefix, lambda a, b: a > b)):
                    if name in rules and operator(measure(value), rules[name]):
                        errors.append(f"{path}: violates {name}.")
        if JSON_TYPES["number"](value):
            for name, operator in (("minimum", lambda a, b: a < b), ("maximum", lambda a, b: a > b)):
                if name in rules and (not JSON_TYPES["number"](rules[name]) or operator(value, rules[name])):
                    errors.append(f"{path}: violates {name}.")
        if isinstance(value, str) and "pattern" in rules:
            try:
                if not re.search(rules["pattern"], value):
                    errors.append(f"{path}: violates pattern.")
            except (re.error, TypeError, OverflowError):
                pass  # Rule inspection has already reported the unsupported pattern.

    def apply(value, rules, path, present=True):
        previous = len(errors)
        inspect(rules, path)
        if present and len(errors) == previous:
            schema(value, rules, path)

    if isinstance(contract, list):
        need(result, contract, "$")
    elif isinstance(contract, bool):
        apply(result, contract, "$")
    elif not isinstance(contract, dict):
        unsupported.append("$: output_contract must be a field list, mapping, or JSON Schema object.")
    elif not contract:
        need(result, [], "$")
    elif ("properties" in contract or "required" in contract or contract.get("type") == "object"
          or any(key.startswith("$") for key in contract)
          or contract.keys() <= SCHEMA_ASSERTIONS | SCHEMA_NOTES):
        apply(result, contract, "$")
    elif len(contract) == 1 and isinstance(contract.get("fields"), (list, dict)):
        check_contract(result, contract["fields"], errors, unsupported)
    else:
        need(result, list(contract), "$")
        for field, rules in contract.items():
            if isinstance(rules, str) and rules in JSON_TYPES:
                apply(result.get(field), {"type": rules}, "$." + field, field in result)
            elif isinstance(rules, (bool, dict)):
                apply(result.get(field), rules, "$." + field, field in result)
            elif rules is not None and not isinstance(rules, str):
                unsupported.append(f"$.{field}: field rule needs manual review.")


def relative_delivery_path(value):
    path = PurePosixPath(value.replace("\\", "/"))
    if (not path.parts or path.is_absolute() or PureWindowsPath(value).anchor
            or ".." in path.parts or ":" in value or "\x00" in value):
        return None
    return path


def check_delivery(result, root, errors, unsupported, pending_manifest):
    files = {}
    status = result.get("status")
    compiled = result.get("compiled")
    available = result.get("compiler_available")
    successful = status == "success"

    def artifact(value, location):
        if value is None:
            return
        if isinstance(value, dict):
            if "path" in value:
                if not isinstance(value["path"], str):
                    errors.append(f"{location}.path: expected an artifact path string.")
                else:
                    artifact(value["path"], f"{location}.path")
            else:
                for key, item in value.items():
                    artifact(item, f"{location}.{key}")
            return
        if isinstance(value, list):
            for index, item in enumerate(value):
                artifact(item, f"{location}[{index}]")
            return
        if not isinstance(value, str):
            unsupported.append(f"{location}: artifact descriptor needs manual review.")
            return
        relative = relative_delivery_path(value)
        if relative is None:
            errors.append(f"{location}: expected a relative path inside the output directory.")
            return
        path = root.joinpath(*relative.parts)
        try:
            if any(is_link(part) for part in (path, *path.parents) if part != root and part.is_relative_to(root)):
                errors.append(f"{location}: artifact path contains a link.")
                return
            if not path.is_file() and (not pending_manifest or path != pending_manifest[0]):
                errors.append(f"{location}: artifact file does not exist.")
                return
        except (OSError, ValueError):
            errors.append(f"{location}: cannot inspect artifact path.")
            return
        files[path] = location

    def anchored(value, location):
        if isinstance(value, list):
            return sum(anchored(item, f"{location}[{index}]") for index, item in enumerate(value))
        if not isinstance(value, dict):
            return 0
        file = value.get("file")
        valid_file = isinstance(file, str) and relative_delivery_path(file) is not None
        if file is not None and not valid_file:
            errors.append(f"{location}.file: expected a relative source or evidence path.")
        count = 0
        line_count = None
        delivered_anchor = False
        if valid_file:
            relative = relative_delivery_path(file)
            anchor_file = root.joinpath(*relative.parts)
            try:
                delivered_anchor = (not any(
                    is_link(part) for part in (anchor_file, *anchor_file.parents)
                    if part != root and part.is_relative_to(root)
                ) and anchor_file.is_file())
                if delivered_anchor and anchor_file.suffix.lower() in SOURCE_SUFFIXES | {".log", ".txt"}:
                    with anchor_file.open(encoding="utf-8-sig") as stream:
                        line_count = sum(1 for _ in stream)
            except (OSError, UnicodeError):
                errors.append(f"{location}.file: could not read the anchored artifact as text.")
        for key in ("line", "column", "page", "log_line", "end_line", "paragraph"):
            coordinate = value.get(key)
            if coordinate is None:
                continue
            if type(coordinate) is not int or coordinate <= 0:
                errors.append(f"{location}.{key}: expected a positive integer.")
            elif key in {"line", "end_line", "log_line"} and line_count is not None and coordinate > line_count:
                errors.append(f"{location}.{key}: exceeds the anchored file's line count.")
            elif key == "page" or (delivered_anchor and key in {"line", "paragraph", "log_line"}):
                count += 1
        if type(value.get("line")) is int and type(value.get("end_line")) is int and value["end_line"] < value["line"]:
            errors.append(f"{location}.end_line: precedes the start line.")
        return count + sum(anchored(item, f"{location}.{key}") for key, item in value.items()
                           if isinstance(item, (dict, list)))

    artifact(result.get("artifacts"), "$.artifacts")
    for key in ("pdf", "source_diff", "compile_manifest"):
        if key in result:
            artifact(result[key], "$." + key)
    anchors = anchored(result.get("evidence"), "$.evidence")
    for key in ("compiled", "compiler_available"):
        if key in result and type(result[key]) is not bool:
            errors.append(f"$.{key}: expected a boolean compilation field.")
    if successful and not anchors:
        unsupported.append("$.evidence: verify a delivered file or PDF page anchor for a successful result.")
    if status in ("partial", "unable_to_determine") and not any(result.get(key) for key in (
            "limitations", "reasons", "reason", "notes",
    )):
        unsupported.append("Result should state why the task is incomplete or cannot be determined.")
    if (successful and compiled is False) or ((successful or compiled is True) and available is False):
        errors.append("Compilation fields contradict the claimed result status.")
    if not successful and compiled is not True:
        return
    sources = [path for path in files if path.suffix.lower() == ".tex"]
    if successful and not sources:
        unsupported.append("$.artifacts: verify the delivered editable TeX source.")
    if successful and not any(path.suffix.lower() == ".diff" for path in files):
        artifact("source.diff", "$.source_diff")
    manifest_fields = {"$.compile_manifest", "$.compile_manifest.path", "$.artifacts.compile_manifest",
                       "$.artifacts.compile_manifest.path"}
    candidates = [path for path in files if path.name == "compile_manifest.json" or files[path] in manifest_fields]
    default = root / "compile_manifest.json"
    if not candidates and (default.is_file() or pending_manifest and default == pending_manifest[0]):
        candidates.append(default)
    if len(candidates) != 1:
        errors.append("Verified compilation requires one compile manifest.")
        return
    manifest_path = candidates[0]
    try:
        if is_link(manifest_path):
            raise ValueError("Linked manifest.")
        is_pending = pending_manifest and manifest_path == pending_manifest[0]
        manifest = pending_manifest[1] if is_pending else read_json(manifest_path)
        if not isinstance(manifest, dict) or manifest.get("compiled") is not True:
            raise ValueError("Uncompiled manifest.")
        if (manifest.get("target_compiler_available") is not True or
                (successful and (manifest.get("reasons") or (not is_pending and manifest.get("status") != "success")))):
            raise ValueError("Compiler or checks incomplete.")
        if successful and sources and not any(file_hash(path) == manifest.get("entry_sha256") for path in sources):
            errors.append("The delivered TeX sources do not match the compiled entry.")
        passes = manifest.get("engine_passes")
        minimum, maximum = manifest.get("min_passes"), manifest.get("max_passes")
        if (type(passes) is not int or type(minimum) is not int or type(maximum) is not int
                or not 2 <= minimum <= passes <= maximum):
            raise ValueError("Unverified passes.")
        steps = manifest.get("steps")
        if not isinstance(steps, list) or not steps:
            raise ValueError("Missing compile steps.")
        engine_steps = 0
        for step in steps:
            if (not isinstance(step, dict) or type(step.get("returncode")) is not int or step["returncode"] != 0
                    or step.get("timed_out") is not False or step.get("errors") != []):
                raise ValueError("Unsuccessful compile step.")
            engine_steps += step.get("phase") == "engine"
            log = step.get("log")
            if not isinstance(log, str) or relative_delivery_path(log) is None:
                raise ValueError("Missing compile log path.")
            log_path = manifest_path.parent / log.replace("\\", "/")
            artifact(log_path.relative_to(root).as_posix(), "compile_manifest.log")
            if log_path not in files or not log_path.stat().st_size:
                raise ValueError("Missing compile log.")
        if manifest.get("driver") == "direct" and (engine_steps != passes or (
                manifest.get("bibliography_backend") != "none" and passes < 3)):
            raise ValueError("Pass counts do not match observed steps.")
        if manifest.get("driver") == "latexmk":
            observed = manifest.get("latexmk_observed_rule_runs")
            if (not isinstance(observed, dict) or not isinstance(manifest.get("engine"), str)
                    or observed.get(manifest["engine"]) != passes
                    or not any(step.get("phase") == "latexmk" for step in steps)):
                raise ValueError("Missing latexmk pass evidence.")
        pdf = manifest.get("pdf")
        if not isinstance(pdf, str) or relative_delivery_path(pdf) is None:
            raise ValueError("Missing PDF path.")
        pdf_path = manifest_path.parent / pdf.replace("\\", "/")
        declared_artifacts = result.get("artifacts")
        for declared in (result.get("pdf"), declared_artifacts.get("pdf") if isinstance(declared_artifacts, dict) else None):
            if isinstance(declared, dict):
                declared = declared.get("path")
            if isinstance(declared, str):
                relative = relative_delivery_path(declared)
                if relative is None or root.joinpath(*relative.parts) != pdf_path:
                    errors.append("The declared PDF differs from the PDF in the compile manifest.")
        artifact(pdf_path.relative_to(root).as_posix(), "compile_manifest.pdf")
        if pdf_path not in files or not read_pdf_header(pdf_path) or file_hash(pdf_path) != manifest.get("pdf_sha256"):
            raise ValueError("Missing or mismatched PDF.")
    except (OSError, ValueError, RecursionError):
        errors.append("Compile manifest does not verify the claimed build and its PDF.")


def build(entry, output, root=None, before=None, engine="auto", driver="direct",
          bib="auto", required=("title", "author", "abstract"), timeout=180,
          min_passes=2, max_passes=5, case=None, result=None, static_only=False):
    entry, root = entry_path(entry, root)
    output = Path(output).absolute()
    if any(is_link(path) for path in (output, *output.parents)):
        raise ValueError("Use a report path without linked directories.")
    output = output.resolve()
    before_path = Path(before).resolve() if before else None
    output_ready = False
    tools = {tool: shutil.which(tool) for tool in TOOLS}
    manifest = {
        "status": "unable_to_determine", "entry": entry.relative_to(root).as_posix(),
        "tools": {tool: bool(path) for tool, path in tools.items()},
        "compiler_available": any(tools[tool] for tool in ENGINES),
        "mode": "static_audit", "compiled": False, "pdf": None, "engine_passes": 0, "steps": [],
        "reasons": [], "source_diff": None, "driver": driver,
        "min_passes": min_passes, "max_passes": max_passes, "timeout_seconds": timeout,
    }
    try:
        fresh_output(output, root, before_path)
        output_ready = True
        audit = audit_project(entry, root, required=required)
        manifest["static_audit"] = audit
        selected, selection = select_engine(engine, tools, audit["project"])
        manifest.update(engine=selected, engine_selection=selection,
                        target_compiler_available=bool(tools[selected]))
        if any(item["code"] in {"unreadable_source", "empty_source"} and
               item["file"] == manifest["entry"] for item in audit["issues"]):
            manifest["reasons"].append("Entry is empty or unreadable. Restore input at the reported location.")
            return manifest
        try:
            diff = source_diff(before_path, root, entry, (output,))
            (output / "source.diff").write_bytes(diff.encode("utf-8"))
            manifest.update(source_diff="source.diff", diff_basis=(
                "original_entry" if before_path and before_path.is_file()
                else "original_project" if before_path else "new_project"
            ))
        except (OSError, UnicodeError) as error:
            manifest["reasons"].append(f"Source diff unavailable ({type(error).__name__}).")
        manifest["status"] = "partial"
        if static_only:
            manifest["reasons"].append("Static-only mode was requested.")
        elif not tools[selected]:
            manifest["reasons"].append(f"Target engine {selected} is unavailable. Static audit only.")
        elif driver == "latexmk" and not tools["latexmk"]:
            manifest["reasons"].append("Requested latexmk is unavailable. Static audit only.")
        elif any(item["code"] == "external_resource" for item in audit["issues"]):
            manifest["reasons"].append("Resolve absolute or external resource references before compilation.")
        else:
            manifest["mode"] = "compile"
            compile_project(root, entry, output, tools, manifest, timeout, min_passes, max_passes, bib)
            if manifest["compiled"]:
                if audit["error_count"]:
                    manifest["reasons"].append("Static errors remain for review against the compiler evidence.")
                if not all(audit["project"]["template_fields"].values()):
                    manifest["reasons"].append("Required template fields still need review.")
                if any(w["category"] == "overfull_hbox" for w in manifest["final_engine_warnings"]):
                    manifest["reasons"].append("Final PDF has horizontal overflow warnings. Review their source ranges.")
                if any(w["category"] == "missing_glyph" for w in manifest["final_engine_warnings"]):
                    manifest["reasons"].append("Final log reports missing glyphs. Verify source text and font coverage.")
        if case is not None:
            manifest["result_validation"] = validate_result(
                Path(case), Path(result), (output / "compile_manifest.json", manifest)
            )
        if manifest.get("result_validation", {}).get("valid") is False:
            manifest["reasons"].append("Result contract still needs review. See result_validation.")
        if manifest["compiled"] and not manifest["reasons"]:
            manifest["status"] = "success"
    except (OSError, UnicodeError) as error:
        manifest["reasons"].append(f"Unable to complete build work ({type(error).__name__}).")
        if not output_ready:
            raise
    finally:
        if output_ready:
            write_json(output / "compile_manifest.json", manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", nargs="?", type=Path)
    parser.add_argument("--project-root", type=Path)
    parser.add_argument("--before", type=Path, help="Original entry or full project snapshot.")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--engine", choices=("auto", *ENGINES), default="auto")
    parser.add_argument("--driver", choices=("direct", "latexmk"), default="direct")
    parser.add_argument("--bib", choices=("auto", "none", "bibtex", "biber", "bibtex8"), default="auto")
    parser.add_argument("--require", default="title,author,abstract")
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--min-passes", type=int, default=2, help="Lower bound for the direct engine runs.")
    parser.add_argument("--max-passes", type=int, default=5)
    parser.add_argument("--static-only", action="store_true")
    parser.add_argument("--case", type=Path)
    parser.add_argument("--result", type=Path)
    parser.add_argument("--check-result-only", action="store_true")
    args = parser.parse_args()
    if bool(args.case) != bool(args.result):
        parser.error("--case and --result must be supplied together.")
    if args.check_result_only:
        if not args.case:
            parser.error("--check-result-only needs --case and --result.")
        validation = validate_result(args.case, args.result)
        print(json.dumps(validation, ensure_ascii=True, indent=2))
        return 0 if validation["valid"] else 2
    if not args.entry or not args.output_dir:
        parser.error("A .tex entry and --output-dir are required for a build.")
    if not 0 < args.timeout <= 900 or not (2 <= args.min_passes <= args.max_passes and 3 <= args.max_passes <= 12):
        parser.error("Use a timeout in (0, 900], max passes between 3 and 12, and min passes between 2 and max passes.")
    if args.driver == "latexmk" and args.min_passes != 2:
        parser.error("Choose the direct driver to override the minimum engine passes.")
    if args.driver == "latexmk" and args.bib != "auto":
        parser.error("Choose the direct driver to override the bibliography backend.")
    try:
        manifest = build(args.entry, args.output_dir, root=args.project_root, before=args.before,
                         engine=args.engine, driver=args.driver, bib=args.bib, required=keys(args.require),
                         timeout=args.timeout, min_passes=args.min_passes, max_passes=args.max_passes,
                         case=args.case, result=args.result, static_only=args.static_only)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Build report unavailable ({type(error).__name__}). Check entry and report directory.\n")
    print(json.dumps({"status": manifest["status"], "compiled": manifest["compiled"],
                      "compiler_available": manifest["compiler_available"], "reasons": manifest["reasons"]},
                     ensure_ascii=True))
    return {"success": 0, "partial": 1, "unable_to_determine": 2}[manifest["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
