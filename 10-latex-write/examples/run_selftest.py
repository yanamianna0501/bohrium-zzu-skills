"""Run local regression tests. Synthetic compiler data is confined to temporary folders."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import tex_build_runner as runner
from tex_static_audit import audit_project


class AuditTests(unittest.TestCase):
    def test_broken_project_reports_each_defect(self):
        report = audit_project(EXAMPLES / "broken.tex")
        found = {item["code"] for item in report["issues"]}
        self.assertTrue({
            "unclosed_environment", "undefined_label", "undefined_citation",
            "table_column_mismatch", "hyperref_order", "missing_package_declaration",
        }.issubset(found), report["issues"])
        self.assertGreaterEqual(sum(item["code"] == "hyperref_order" for item in report["issues"]), 2)

    def test_fixed_project_is_clean(self):
        report = audit_project(EXAMPLES / "fixed.tex")
        self.assertEqual(report["status"], "static_pass", report["issues"])
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["project"]["bibliography_files"], ["refs.bib"])

    def test_includes_nested_tables_and_template_dependencies(self):
        with runner.scratch(EXAMPLES) as temp:
            root = Path(temp)
            (root / "chapters").mkdir()
            (root / "main.tex").write_text(r"""
\documentclass{fixture}
\begin{document}
\include{chapters/body}
\end{document}
""", encoding="utf-8")
            (root / "fixture.cls").write_text(r"""
\ProvidesClass{fixture}[2026/11/26 v1 local fixture]
\LoadClass{article}
\RequirePackage{booktabs}
""", encoding="utf-8")
            body = root / "chapters" / "body.tex"
            body.write_text(r"""% \ref{comment}
\ref{ok}
\input{label}
\begin{tabular}{@{}l*{2}{r}@{}}
\toprule
\multicolumn{2}{c}{Group} & Total \\[2pt]
\cmidrule(lr){1-2}
{\verb|#&{}|} & \{1\} & \begin{tabular}{c}one\\two\end{tabular} \\
\bottomrule
\end{tabular}
\begin{verbatim}
\ref{omitted} {
\end{verbatim}
""", encoding="utf-8")
            (body.parent / "label.tex").write_text(r"\label{ok}", encoding="utf-8")
            report = audit_project(root / "main.tex", required=())
            self.assertEqual(report["issues"], [])
            self.assertIn("chapters/label.tex", report["project"]["inputs"])
            self.assertEqual(report["project"]["template_versions"][0]["version"], "2026/11/26 v1 local fixture")
            with body.open("a", encoding="utf-8") as out:
                out.write("\n" + r"\input{body} \label{ok} \cref{ok,missing}" + "\n")
            issues = audit_project(root / "main.tex", required=())["issues"]
            self.assertEqual({item["code"] for item in issues},
                             {"include_cycle", "duplicate_label", "undefined_label"}, issues)
            self.assertTrue(all(item["file"] == "chapters/body.tex" for item in issues))

    def test_empty_input_and_absent_bibliography(self):
        with runner.scratch(EXAMPLES) as temp:
            entry = Path(temp) / "empty.tex"
            entry.write_text("% comment\n", encoding="utf-8")
            self.assertEqual(audit_project(entry)["issues"][0]["code"], "empty_source")
            entry.write_text(r"\bibliography{absent}\cite{unknown}", encoding="utf-8")
            issues = audit_project(entry, required=())["issues"]
            self.assertEqual({item["code"] for item in issues}, {"missing_resource", "undefined_citation"})

    def test_braces_template_fields_and_width_checks(self):
        with runner.scratch(EXAMPLES) as root:
            entry = root / "width.tex"
            entry.write_text(r"""
\documentclass[twocolumn]{article}
\title{Layout check}
\author{}
\begin{document}
\begin{abstract}
% An empty abstract
\end{abstract}
\begin{table}[H]
\resizebox{\textwidth}{!}{
\begin{tabularx}{\textwidth}{lX}
UnwrappedExtremelyLongIdentifierThatCannotBreak & A cell \\
\end{tabularx}}
\end{table}
\end{document}
{ extra opening
""", encoding="utf-8")
            issues = audit_project(entry)["issues"]
            self.assertTrue({"unclosed_brace", "resizebox_width", "table_column_width",
                             "missing_package_declaration", "wide_unwrapped_cell"}.issubset(
                {item["code"] for item in issues}), issues)
            self.assertEqual(sum(item["code"] == "missing_template_field" for item in issues), 2)

    def test_external_resources_and_static_anchors(self):
        with runner.scratch(EXAMPLES) as temp:
            root = temp / "project"
            root.mkdir()
            (temp / "external.sty").write_text("% outside source\n", encoding="utf-8")
            entry = root / "main.tex"
            entry.write_text(r"""\usepackage{../external}
\includegraphics{C:\private\image.pdf}
\input{\macro}
\ref{} \cite{,} \ref
\begin{table}
\label{tab:early}
\caption{Test}
\end{table}
\[
""", encoding="utf-8")
            report = audit_project(entry, required=())
            self.assertEqual([(issue["line"], issue["column"]) for issue in report["issues"]
                              if issue["code"] == "external_resource"], [(1, 1), (2, 1)])
            self.assertEqual(report["project"]["inputs"], ["main.tex"])
            anchors = {(issue["code"], issue["line"]) for issue in report["issues"]}
            self.assertTrue({("dynamic_resource", 3), ("empty_key", 4), ("unverified_key_argument", 4),
                             ("float_label_before_caption", 6), ("unclosed_math_delimiter", 9)} <= anchors)


class BuildTests(unittest.TestCase):
    def test_complete_log_and_anchors(self):
        report = runner.parse_log((EXAMPLES / "synthetic_log.txt").read_text(encoding="utf-8"), "main.tex")
        errors = report["errors"]
        self.assertEqual([err["category"] for err in errors],
                         ["missing_package", "missing_font", "cascade", "syntax", "missing_class", "cascade"], errors)
        self.assertEqual([(err["file"], err["line"]) for err in errors], [
            ("sections/preamble with space.tex", 8), ("sections/body.tex", 17), ("sections/body.tex", 18),
            ("sections/math.tex", 23), ("main.tex", 31), ("main.tex", None),
        ])
        self.assertEqual(errors[2]["root_error_index"], 1)
        self.assertEqual(errors[-1]["root_error_index"], 4)
        overflow, ref, cite = report["warnings"]
        self.assertEqual((overflow["category"], overflow["line"], overflow["end_line"], overflow["excess_pt"]),
                         ("overfull_hbox", 24, 26, 14.25))
        self.assertEqual([ref["key"], cite["key"]], ["eq:unknown", "unknown2026"])

    def test_bibliography_and_file_line_diagnostics(self):
        report = runner.parse_log(r"""
ERROR - BibTeX subsystem: sections/refs.bib, line 9, syntax error
I couldn't open style file absent.bst
---line 4 of file main.aux
./sections/body.tex:80: Overfull \hbox (2.5pt too wide) in paragraph at lines 80--82
Missing character: There is no P in font fixture!
""")
        self.assertEqual([(error["file"], error["line"]) for error in report["errors"]],
                         [("sections/refs.bib", 9), ("main.aux", 4)])
        self.assertEqual(report["errors"][1]["category"], "missing_bibliography_style")
        self.assertEqual([warning["category"] for warning in report["warnings"]], ["overfull_hbox", "missing_glyph"])

    def test_missing_engine_cli_is_honest(self):
        with runner.scratch(EXAMPLES) as temp:
            output = Path(temp) / "reports"
            environ = dict(os.environ, PATH="")
            process = subprocess.run([
                sys.executable, str(SCRIPTS / "tex_build_runner.py"), "fixed.tex",
                "--before", "broken.tex", "--output-dir", str(output),
                "--case", "case.json", "--result", "example_result.json",
            ], cwd=EXAMPLES, env=environ, capture_output=True, text=True, check=False)
            self.assertEqual(process.returncode, 1, process.stderr)
            report = json.loads((output / "compile_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "partial")
            self.assertFalse(report["compiler_available"])
            self.assertFalse(report["compiled"])
            self.assertEqual(report["steps"], [])
            self.assertIsNone(report["pdf"])
            self.assertFalse(list(output.rglob("*.pdf")))
            self.assertEqual(report["static_audit"]["status"], "static_pass")
            self.assertTrue(report["result_validation"]["valid"])
            diff = (output / "source.diff").read_text(encoding="utf-8")
            self.assertIn("--- a/fixed.tex\n+++ b/fixed.tex", diff)
            self.assertIn(r"\citep{demo2026}", diff)

    def test_multipass_backend_and_failed_rebuild(self):
        calls = []
        remaining_warnings = False

        def fake_process(command, *, cwd, env, **kwargs):
            calls.append(command[0])
            if command[0] == "bibtex":
                (cwd / "fixed.blg").write_text("This is a test double for BibTeX.\n", encoding="utf-8")
                (cwd / "fixed.bbl").write_text("% Test bibliography\n", encoding="utf-8")
            else:
                (cwd / "fixed.aux").write_text(r"\bibdata{refs}", encoding="utf-8")
                (cwd / "fixed.pdf").write_bytes(b"%PDF-1.4 test double; never a deliverable")
                warning = "LaTeX Warning: Reference 'eq:mean' undefined on input line 14.\n"
                (cwd / "fixed.log").write_text("This is a test engine.\n" + (
                    warning if remaining_warnings or len(calls) == 1 else ""), encoding="utf-8")
            return SimpleNamespace(stdout=b"", returncode=0)

        def resolve(tool):
            return tool if tool in {"pdflatex", "bibtex"} else None

        with runner.scratch(EXAMPLES) as temp, patch.object(runner.shutil, "which", side_effect=resolve), \
                patch.object(runner.subprocess, "run", side_effect=fake_process):
            output = Path(temp) / "reports"
            report = runner.build(EXAMPLES / "fixed.tex", output, before=EXAMPLES / "broken.tex")
            self.assertEqual(calls, ["pdflatex", "bibtex", "pdflatex", "pdflatex"], report)
            self.assertTrue(report["compiled"])
            self.assertEqual(report["status"], "success")
            self.assertEqual(report["engine_passes"], 3)
            self.assertEqual(report["bibliography_backend"], "bibtex")
            self.assertEqual(report["final_engine_warnings"], [])
            self.assertTrue((output / report["pdf"]).is_file())
            remaining_warnings = True
            report = runner.build(EXAMPLES / "fixed.tex", output, before=EXAMPLES / "broken.tex")
            self.assertFalse(report["compiled"])
            self.assertIsNone(report["pdf"])
            self.assertFalse((output / "compiled.pdf").exists())

    def test_dotted_entry_requires_pdf_from_final_pass(self):
        with runner.scratch(EXAMPLES) as temp:
            root = temp / "source"
            root.mkdir()
            entry = root / "paper.v2.tex"
            entry.write_text(r"\documentclass{article}", encoding="utf-8")
            (root / "paper.pdf").write_bytes(b"%PDF-1.4 unrelated figure")
            (root / "paper.v2.pdf").write_bytes(b"%PDF-1.4 old output")
            calls = []
            final_pdf = False

            def fake_process(command, *, cwd, **kwargs):
                self.assertTrue((cwd / "paper.pdf").is_file())
                self.assertFalse((cwd / "paper.v2.pdf").exists())
                calls.append(command)
                (cwd / "paper.v2.log").write_text("This is a test engine.\n", encoding="utf-8")
                if len(calls) == 1 or final_pdf:
                    (cwd / "paper.v2.pdf").write_bytes(b"%PDF-1.4 test double")
                return SimpleNamespace(stdout=b"", returncode=0)

            output = temp / "reports"
            with patch.object(runner.shutil, "which", side_effect=lambda tool: tool if tool == "pdflatex" else None), \
                    patch.object(runner.subprocess, "run", side_effect=fake_process):
                report = runner.build(entry, output, required=())
                self.assertFalse(report["compiled"], report)
                self.assertEqual(report["engine_passes"], 2)
                self.assertFalse((output / "compiled.pdf").exists())
                final_pdf = True
                report = runner.build(entry, output, required=())
            self.assertTrue(report["compiled"], report)
            self.assertEqual((root / "paper.v2.pdf").read_bytes(), b"%PDF-1.4 old output")
            shutil.copyfile(entry, output / entry.name)
            case = EXAMPLES / "case.json"
            result_file = output / "result.json"
            result = json.loads((EXAMPLES / "example_result.json").read_text(encoding="utf-8"))
            result.update(status="success", compiled=True, compiler_available=True,
                          artifacts={"source": entry.name, "pdf": report["pdf"]},
                          evidence=[{"file": entry.name, "line": 1}])
            result_file.write_text(json.dumps(result), encoding="utf-8")
            validation = runner.validate_result(case, result_file)
            self.assertTrue(validation["valid"], validation)
            (output / entry.name).write_text("% modified after the build\n", encoding="utf-8")
            result["evidence"][0]["line"] = 2
            result_file.write_text(json.dumps(result), encoding="utf-8")
            errors = " ".join(runner.validate_result(case, result_file)["errors"])
            self.assertIn("line count", errors)
            self.assertIn("do not match the compiled entry", errors)
            shutil.copyfile(entry, output / entry.name)
            result["evidence"][0]["line"] = 1
            result_file.write_text(json.dumps(result), encoding="utf-8")
            (output / report["steps"][-1]["log"]).unlink()
            self.assertFalse(runner.validate_result(case, result_file)["valid"])

    def test_latexmk_checks_observed_engine_runs(self):
        with runner.scratch(EXAMPLES) as temp:
            entry = temp / "main.tex"
            entry.write_text(r"\documentclass{article}", encoding="utf-8")
            commands = []
            report_runs = True

            def fake_process(command, *, cwd, **kwargs):
                commands.append(command)
                (cwd / "main.log").write_text("This is a test engine.\n", encoding="utf-8")
                (cwd / "main.pdf").write_bytes(b"%PDF-1.4 test double")
                stdout = b"Run number 1 of rule 'pdflatex'\n" if report_runs else b"No run counts\n"
                return SimpleNamespace(stdout=stdout, returncode=0)

            with patch.object(runner.shutil, "which", side_effect=lambda tool: tool if tool in {
                "pdflatex", "latexmk",
            } else None), patch.object(runner.subprocess, "run", side_effect=fake_process):
                report = runner.build(entry, temp / "reports", required=(), driver="latexmk")
                self.assertEqual(report["engine_passes"], 2)
                self.assertTrue(report["compiled"], report)
                self.assertIn("-g", commands[1])
                report_runs = False
                report = runner.build(entry, temp / "reports", required=(), driver="latexmk")
                self.assertIsNone(report["engine_passes"])
                self.assertFalse(report["compiled"], report)

    def test_report_cannot_write_back_to_original_through_hardlink(self):
        with runner.scratch(EXAMPLES) as temp:
            source = temp / "original"
            source.mkdir()
            baseline = source / "main.tex"
            baseline.write_text(r"\documentclass{article}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "overlaps"):
                runner.build(EXAMPLES / "fixed.tex", source / "reports", before=source, static_only=True)
            self.assertFalse((source / "reports").exists())
            output = temp / "reports"
            output.mkdir()
            os.link(baseline, output / "source.diff")
            with self.assertRaisesRegex(ValueError, "alias"):
                runner.build(EXAMPLES / "fixed.tex", output, before=source, static_only=True)
            self.assertEqual(baseline.read_text(encoding="utf-8"), r"\documentclass{article}")

    def test_missing_fields_and_schema_constraints(self):
        case = EXAMPLES / "case.json"
        with runner.scratch(EXAMPLES) as temp:
            result = Path(temp) / "result.json"
            result.write_text('{"case_id":"wrong", "compiler_available":0, "status":"invented"}', encoding="utf-8")
            validation = runner.validate_result(case, result)
            self.assertFalse(validation["valid"])
            joined = "\n".join(validation["errors"])
            for field in ("case_id", "evidence", "limitations", "status", "compiler_available"):
                self.assertIn(field, joined)
            result.write_text("{", encoding="utf-8")
            self.assertEqual(runner.validate_result(case, result)["status"], "invalid")

    def test_contract_checks_unused_schema_rules_and_strict_json(self):
        with runner.scratch(EXAMPLES) as temp:
            case, result = temp / "case.json", temp / "result.json"
            case.write_text(json.dumps({"case_id": "test", "output_contract": {"properties": {
                "optional": {"allOf": [{"type": "string"}]},
                "details": {"const": {"verified": [True]}},
                "counts": {"items": {"exclusiveMinimum": 2}},
            }}}), encoding="utf-8")
            result.write_text('{"case_id":"test", "details":{"verified":[1]}, "counts":[]}', encoding="utf-8")
            validation = runner.validate_result(case, result)
            self.assertIn("const", " ".join(validation["errors"]))
            self.assertIn("allOf", " ".join(validation["unsupported"]))
            self.assertIn("exclusiveMinimum", " ".join(validation["unsupported"]))
            for invalid in ('{"case_id":"test", "case_id":"test"}', '{"case_id":"test", "value":NaN}',
                            '{"case_id":"test", "value":1e999}'):
                result.write_text(invalid, encoding="utf-8")
                self.assertIn("Cannot read result.json", " ".join(runner.validate_result(case, result)["errors"]))

    def test_result_rejects_unsubstantiated_success_and_artifacts_outside_delivery(self):
        case = EXAMPLES / "case.json"
        data = json.loads((EXAMPLES / "example_result.json").read_text(encoding="utf-8"))
        with runner.scratch(EXAMPLES) as temp:
            result = temp / "result.json"
            data.update(status="success", artifacts={"source": "../fixed.tex", "other": "absent.bib"},
                        evidence=[{"file": "fixed.tex", "line": 0, "page": False}])
            result.write_text(json.dumps(data), encoding="utf-8")
            validation = runner.validate_result(case, result)
            self.assertFalse(validation["valid"])
            errors = " ".join(validation["errors"])
            for reason in ("relative path", "does not exist", ".line", ".page", "contradict", "compile manifest"):
                self.assertIn(reason, errors)

    @unittest.skipUnless(shutil.which("pdflatex") and shutil.which("bibtex") and shutil.which("kpsewhich"),
                         "Real integration requires pdflatex, BibTeX and kpsewhich.")
    def test_real_engine_when_fixture_dependencies_exist(self):
        for dependency in ("article.cls", "amsmath.sty", "booktabs.sty", "natbib.sty", "hyperref.sty", "cleveref.sty"):
            query = subprocess.run(["kpsewhich", dependency], capture_output=True, check=False)
            if query.returncode or not query.stdout.strip():
                self.skipTest(f"Real integration is missing {dependency}.")
        with runner.scratch(EXAMPLES) as temp:
            report = runner.build(EXAMPLES / "fixed.tex", Path(temp) / "reports",
                                  before=EXAMPLES / "broken.tex", engine="pdflatex")
            self.assertTrue(report["compiled"], report)
            self.assertGreaterEqual(report["engine_passes"], 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
