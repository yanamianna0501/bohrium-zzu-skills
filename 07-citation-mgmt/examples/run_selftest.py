"""Offline regression tests for the synthetic Harbor skill fixtures."""

import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import unittest

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
ROOT = EXAMPLES.parent
sys.path.insert(0, str(ROOT / "scripts"))

from ref_parser_converter import (
    bibliography_lines, deduplicate, make_record, read_and_merge, read_library,
    render_apa, render_bibtex, render_gbt, write_json,
)
from sync_and_verify_citations import sync, validate_contract


def load(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def record(key, title, author="Taylor, Ana", year="2020", **fields):
    return make_record({"key": key, "title": title, "author": author, "year": year,
                        **{"type": "article", "journal": "Synthetic Research", **fields}}, "test", 1)


def library(*records):
    merged, candidates = deduplicate(records)
    return {"status": "success", "merged_records": merged, "ambiguous_candidates": candidates}


class Files(unittest.TestCase):
    def setUp(self):
        self.folder = EXAMPLES / (".selftest-" + secrets.token_hex(6))
        self.folder.mkdir()
        self.addCleanup(self.erase)

    def erase(self):
        for file in self.folder.iterdir():
            file.unlink()
        self.folder.rmdir()

    def fixture(self, name, value, encoding="utf-8"):
        path = self.folder / name
        path.write_bytes(value.encode(encoding) if isinstance(value, str) else value)
        return path

    def cli(self, script, *args, code=0):
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / script), *map(str, args)],
                              cwd=self.folder, capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc


class ParserTests(Files):
    def test_bibtex_ris_doi_and_homonym(self):
        report = read_and_merge([EXAMPLES / "library.bib", EXAMPLES / "library_ris.txt"])
        self.assertEqual(report["input_record_count"], 5)
        self.assertEqual(len(report["merged_records"]), 4)
        combined = report["merged_records"][0]
        self.assertEqual(set(combined["aliases"]), {"tile2019", "tile_ris"})
        self.assertEqual(combined["doi"], "10.55555/synthetic.tile.2019")
        self.assertEqual(combined["pages"], "31-38")
        self.assertEqual(combined["merge_reasons"][0]["basis"], ["normalized_doi"])
        self.assertEqual(combined["alternate_title"], "Calibration of reflectance for microporous tiles")
        self.assertEqual(report["ambiguous_candidates"][0]["keys"], ["tile2019", "zhang2022"])
        ris_copy = self.fixture("library.ris", (EXAMPLES / "library_ris.txt").read_bytes())
        ris_report = read_and_merge([EXAMPLES / "library.bib", ris_path := ris_copy])
        self.assertEqual(len(ris_report["merged_records"]), 4)
        self.assertEqual(set(ris_report["merged_records"][0]["aliases"]), {"tile2019", "tile_ris"})
        self.assertEqual(ris_report["merged_records"][0]["merge_reasons"][0]["added_sources"][0]["file"], ris_path.name)

    def test_nested_bibtex_and_partial_recovery(self):
        fixture = self.fixture("nested.bib", r'''
@string{container = "Synthetic " # "Methods"}
@article{one, title = {Using {LaTeX} and a {brace}},
author = {{Lab and Group} and van der Meer, Eva},
journal = container, year = 2022}
@article{broken, title = {never closed
@article(two, title="Second",author="Sato, Ian",year=2023,journal=container)
''')
        records, report = read_library(fixture)
        self.assertEqual([ref["key"] for ref in records], ["one", "two"])
        self.assertEqual(records[0]["title"], "Using {LaTeX} and a {brace}")
        self.assertEqual(records[0]["authors"], ["{Lab and Group}", "van der Meer, Eva"])
        self.assertEqual(records[1]["journal"], "Synthetic Methods")
        self.assertTrue(report["warnings"])

    def test_cnki_endnote_json(self):
        paths = [
            self.fixture("noteexpress.cnki", "{Reference Type}: 期刊论文\n{Title}: 合成题名\n"
                         "{Author}: 张明;陈清\n{Journal}: 合成期刊\n{Year}: 2020\n{Pages}: 3–8\n",
                         "gb18030"),
            self.fixture("formatted.txt", "[3] 赵平. 纸片校准[J]. 样例期刊, 2018, 8(2): 1-4.\n"),
            self.fixture("tagged.enw", "%0 Thesis\n%A Neri, Sam\n%T Bench methods\n%D 2021\n"
                         "%I Sample University\n%C Sample City\n%F sample_thesis\n"),
            self.fixture("csl.json", json.dumps([{"id": "csl", "title": "Tray measurements", "type": "article-journal",
                         "container-title": "Synthetic Methods", "author": [{"family": "Ito", "given": "Mina"}],
                         "issued": {"date-parts": [[2020, 1, 1]]}}])),
        ]
        report = read_and_merge(paths)
        a, b, c, d = report["merged_records"]
        self.assertEqual(a["authors"], ["张明", "陈清"])
        self.assertEqual(a["pages"], "3-8")
        self.assertEqual(b["original_numbers"], [3])
        self.assertEqual((b["volume"], b["issue"], b["pages"]), ("8", "2", "1-4"))
        self.assertEqual((c["type"], c["institution"]), ("thesis", "Sample University"))
        self.assertEqual((d["authors"], d["year"], d["type"]), (["Ito, Mina"], "2020", "article"))
        self.assertEqual(report["input_files"][0]["encoding"], "GB18030")

    def test_refworks_style(self):
        fixture = self.fixture("refworks.txt", "RT Journal Article\nT1 A sample title\nA1 Lee, Hana\n"
                               "JF Synthetic Journal\nYR 2020\nSP 21\nOP 3\n")
        entries, info = read_library(fixture)
        self.assertEqual(entries[0]["type"], "article")
        self.assertEqual(entries[0]["issue"], "3")
        self.assertEqual(info["warnings"], [])

    def test_cnki_english_bylines_and_csl_group_authors(self):
        fixture = self.fixture("formatted.txt",
                               "[3] Smith J, Jones M, Wong C, et al. Materials durability[J]. Sample, 2020, 8(3):1-10.\n"
                               "[4] Smith, J. P., Jones, Z. Sample equipment[J]. Sample, 2020, 8(3):2-10.\n")
        entries, _ = read_library(fixture)
        self.assertEqual(entries[0]["title"], "Materials durability")
        self.assertEqual(entries[0]["authors"], ["Smith, J.", "Jones, M.", "Wong, C."])
        self.assertEqual(entries[1]["title"], "Sample equipment")
        self.assertIn("Smith, J. P.", render_apa(entries[1]))
        csl = record("csl", "Lab handbook", author=[{"literal": "Synthetic Lab Committee"}],
                     doi="10.55555/sample")
        bib = record("bib", "Lab handbook", author="{Synthetic Lab Committee}",
                     doi="https://doi.org/10.55555/SAMPLE?via=fixture")
        merged, _ = deduplicate([csl, bib])
        self.assertEqual(len(merged), 1)
        self.assertTrue(render_apa(merged[0]).startswith("Synthetic Lab Committee."))

    def test_doi_conflicting_venue_is_not_automatically_merged(self):
        common = {"doi": "10.55555/shared-conflict"}
        a = record("a", "A shared title", **common)
        b = record("b", "A shared title", journal="Different Journal", **common)
        refs, candidates = deduplicate([a, b])
        self.assertEqual(len(refs), 2)
        self.assertIn("journal", candidates[0]["conflicting_fields"])

    def test_fingerprint_and_incompatible_given_names(self):
        base = dict(issn="1234-5679", pages="4-8")
        a = record("a", "A shared title", **base)
        b = record("b", "A shared title", "Taylor, Boris", **base)
        same = record("same", "A Shared Title", "Ana Taylor", **base)
        refs, candidates = deduplicate([a, b, same])
        self.assertEqual(len(refs), 2)
        self.assertEqual(refs[0]["aliases"], ["a", "same"])
        self.assertEqual(refs[0]["merge_reasons"][0]["basis"], ["issn_pages_year_first_author_title"])
        self.assertIn("authors", candidates[0]["conflicting_fields"])

    def test_preprint_same_title_stays_separate(self):
        records, ambiguous = deduplicate([
            record("draft", "A shared manuscript", year="2019", type="preprint",
                   doi="10.55555/fixture.draft"),
            record("published", "A shared manuscript", doi="10.55555/fixture.final"),
        ])
        self.assertEqual(len(records), 2)
        self.assertIn("possible_preprint_publication_pair", ambiguous[0]["reasons"])

    def test_render_styles_and_honest_holes(self):
        journal = record("a", "A tray study", "Hall, Sam and Li, Min", volume="3", issue="2",
                         pages="4--7", doi="https://doi.org/10.55555/EXAMPLE")
        self.assertEqual(render_gbt(journal),
                         "HALL S, LI M. A tray study[J]. Synthetic Research, 2020, 3(2): 4-7. DOI:10.55555/example")
        self.assertEqual(render_apa(journal),
                         "Hall, S., & Li, M. (2020). A tray study. *Synthetic Research*, *3*(2), 4–7. https://doi.org/10.55555/example")
        self.assertIn("pages = {4--7}", render_bibtex(journal))
        for kind, marker in (("conference", "[C]"), ("book", "[M]"), ("thesis", "[D]"), ("web", "[EB/OL]")):
            with self.subTest(kind=kind):
                self.assertIn(marker, render_gbt(record(kind, "Title", type=kind)))
        sparse = record("s", "", "", year="?", doi="invalid")
        self.assertIn("[缺作者]", render_gbt(sparse))
        self.assertIn("[缺年份]", render_gbt(sparse))
        self.assertIn("(n.d.)", render_apa(sparse))
        self.assertIn("[缺题名]", render_bibtex(sparse))
        self.assertEqual(sparse["sources"][0]["notes"]["invalid_doi"], "invalid")
        self.assertNotIn("doi =", render_bibtex(sparse))

    def test_file_errors_yield_honest_partial_or_unable(self):
        binary = self.fixture("scan.cnki", b"%PDF-data\x00binary")
        empty = self.fixture("empty.ris", "")
        broken = self.fixture("broken.json", "{")
        report = read_and_merge([binary, empty, broken])
        self.assertEqual(report["status"], "unable_to_determine")
        self.assertEqual(len(report["errors"]), 2)
        self.assertTrue(report["input_files"][0]["warnings"])
        report = read_and_merge([binary, EXAMPLES / "library.bib"])
        self.assertEqual(report["status"], "partial")
        self.assertEqual(len(report["merged_records"]), 3)
        self.cli("ref_parser_converter.py", empty, "--output", "none.json", code=2)

    def test_conflicting_and_malformed_export_metadata(self):
        ris = self.fixture("conflict.ris", "TY  - JOUR\nTI  - Test title\nAU  - Lee, Min\n"
                           "PY  - 2020\nJO  - First Journal\nJF  - Other Journal\nER  -\n")
        damaged = self.fixture("malformed.json", json.dumps([
            {"id": "fake", "title": {"text": "Not a title"}},
            {"id": "fake_people", "author": [False]},
            {"Title": "First", "title": "Second"},
        ]))
        duplicate = self.fixture("duplicate.json", '[{"title":"First","title":"Second"}]')
        report = read_and_merge([ris, damaged, duplicate])
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["input_record_count"], 1)
        self.assertEqual(report["merged_records"][0]["journal"], "First Journal")
        self.assertIn("Other Journal", report["input_files"][0]["warnings"][0])
        self.assertIn("must be scalar", report["input_files"][1]["warnings"][0])
        self.assertIn("must contain names", report["input_files"][1]["warnings"][1])
        self.assertIn("case-insensitive", report["input_files"][1]["warnings"][2])
        self.assertIn("duplicate JSON field", report["errors"][0]["error"])

    def test_shared_doi_does_not_override_title_or_version_conflict(self):
        shared = {"doi": "10.55555/shared"}
        base = record("a", "Calibration for coated trays", **shared)
        variants = [
            (record("b", "Calibration for uncoated trays", **shared), "title"),
            (record("c", base["title"], type="unknown", version="preprint", **shared),
             "publication_version"),
            (record("d", base["title"], author="Taylor, Ana and Ito, Jun", **shared),
             "author_count"),
        ]
        for other, conflict in variants:
            with self.subTest(conflict=conflict):
                merged, candidates = deduplicate([base, other])
                self.assertEqual(len(merged), 2)
                self.assertIn(conflict, candidates[0]["conflicting_fields"])
        self.assertIn("version = {preprint}", render_bibtex(variants[1][0]))


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.a = record("a", "Tile alignment", author="Park, Jae", original_number=4)
        self.b = record("b", "Sample matching", original_number=5)
        self.c = record("c", "Counterpart readings", author="Neri, Eli", original_number=6)
        self.refs = library(self.a, self.b, self.c)

    def test_ranges_multiformat_appendix_and_links(self):
        draft = ("First \\cite{b}. Next [4–6]. See [90](https://example.invalid).\n"
                 "\nTable 1. Calibration from (Neri, 2020).\n\n"
                 "| Result | Source |\n|---|---|\n| 0 | <sup>[4,6]</sup> |\n\n"
                 "## Appendix\nPark (2020, p. 2) used the same tray.\n\n"
                 "\x60[60]\x60\n\n~~~\n[70]\n~~~\n")
        output, audit = sync(draft, self.refs)
        self.assertTrue(audit["synchronized"])
        self.assertEqual(audit["numbering"], {"b": 1, "a": 2, "c": 3})
        self.assertIn("First [1]. Next [1,2,3].", output)
        self.assertIn("Table 1. Calibration from [3].", output)
        self.assertIn("<sup>[2,3]</sup>", output)
        self.assertIn("Park [2] (p. 2)", output)
        self.assertIn("[90](https://example.invalid)", output)
        self.assertEqual(len(audit["anchors"]), 5)
        _, after = sync(output, self.refs, audit_only=True)
        self.assertEqual(after["unresolved_citations"], [])
        self.assertEqual(after["orphaned_citations"], [])
        self.assertFalse(any(after["number_gaps"].values()))
        for anchor in audit["anchors"]:
            start = anchor["output_offset"]
            self.assertTrue(output[start:].startswith(anchor["output_text"]))

    def test_orphans_invalid_duplicates_and_position(self):
        draft = ("First statement. Second statement. Third statement [4,99].\n\n"
                 "图 2. 沿用方法 [7-3]\n\n## References\n\n"
                 "[4] Park. Tile alignment. 2020.\n[4] Park. Tile alignment. 2020.\n")
        output, audit = sync(draft, self.refs)
        self.assertEqual(output, draft)
        self.assertEqual(audit["duplicate_reference_numbers"], [4])
        self.assertEqual(audit["number_gaps"]["draft_bibliography"], [[1, 3]])
        self.assertEqual(audit["unresolved_citations"][0]["token"], 99)
        self.assertIn("descending", audit["invalid_citations"][0]["reason"])
        self.assertEqual({w["kind"] for w in audit["placement_review"]},
                         {"caption_citation_review", "paragraph_tail_review"})
        self.assertEqual(audit["status"], "partial")
        _, audit = sync(r"Only \cite{a}.", self.refs, audit_only=True)
        self.assertEqual(audit["orphaned_citations"][0]["key"], "a")

    def test_unmapped_and_conflicting_rows_preserve_draft(self):
        for doi in ("10.55555/other", "invalid"):
            with self.subTest(doi=doi):
                draft = f"Known [4].\n\n## References\n[4] Tile alignment. 2020. DOI:{doi}\n"
                output, audit = sync(draft, self.refs)
                self.assertEqual(output, draft)
                self.assertIn("bibliography_mapping_conflicts", audit["blockers"])

    def test_apa_same_author_year_and_source_locators(self):
        a = record("a", "A controlled tray")
        z = record("z", "Zinc tray measurement")
        refs = library(z, a)
        draft = r"Sample \cite[p. 4]{z}; result \cite{a}."
        output, audit = sync(draft, refs, "apa")
        self.assertTrue(audit["synchronized"])
        self.assertIn("(Taylor, 2020b, p. 4); result (Taylor, 2020a)", output)
        self.assertLess(output.index("A controlled tray"), output.index("Zinc tray measurement"))
        _, after = sync(output, refs, "apa", audit_only=True)
        self.assertEqual(after["unresolved_citations"], [])
        self.assertEqual(after["anchors"][0]["resolved"][0]["locator"], "p. 4")
        unchanged, ambiguous = sync("Finding (Taylor, 2020).", refs, "apa")
        self.assertEqual(unchanged, "Finding (Taylor, 2020).")
        self.assertEqual(ambiguous["unresolved_citations"][0]["reason"], "ambiguous")

    def test_grouped_years_compact_chinese_and_explicit_narrative(self):
        refs = library(self.a, record("later", "Tile testing", author="Park, Jae", year="2021"),
                       record("zh", "台架校验记录", author="张明"))
        draft = "Results (Park, 2020, 2021). 见（张明2020）。张静（2020）重测。 Ran tests (in Texas, 2021)."
        output, report = sync(draft, refs, plan={"author_year": {"张静, 2020": "zh"}})
        self.assertTrue(report["synchronized"])
        self.assertIn("Results [1,2]. 见[3]。张静 [3]重测。", output)
        self.assertIn("(in Texas, 2021)", output)
        self.assertEqual(len(report["anchors"]), 3)

    def test_apa_roundtrip_no_author_or_date(self):
        refs = library(record("a", "A title with many different words in this example", author=""),
                       record("b", "Sample supplier notes", year=""))
        output, report = sync(r"Results \cite{a,b}.", refs, style="apa")
        self.assertTrue(report["synchronized"])
        self.assertIn("“A title with many different words”, 2020", output)
        self.assertIn("Taylor, n.d.", output)
        _, recheck = sync(output, refs, "apa", audit_only=True)
        self.assertEqual(recheck["unresolved_citations"], [])
        self.assertEqual(recheck["unmapped_bibliography_rows"], [])

    def test_appendix_and_reference_style_markdown_link(self):
        draft = ("See [5][methods] before use [4].\n\n[methods]: https://example.invalid/methods\n\n"
                 "参考文献\n[4] Tile alignment. 2020.\n[5] Sample matching. 2020.\n"
                 "附录A\nCompare [5].")
        revised, audit = sync(draft, self.refs)
        self.assertTrue(audit["synchronized"])
        self.assertIn("See [5][methods] before use [1].", revised)
        self.assertIn("附录A\nCompare [2].", revised)
        self.assertEqual(audit["numbering"], {"a": 1, "b": 2})

    def test_field_gaps_empty_manuscript_and_rejected_edit(self):
        sparse = library(record("bare", "", "", year=""))
        output, audit = sync(r"Reported \cite{bare}.", sparse)
        self.assertTrue(audit["synchronized"])
        self.assertEqual(audit["status"], "partial")
        self.assertEqual(audit["missing_fields"]["bare"], ["authors", "title", "year"])
        self.assertIn("[缺题名]", output)
        self.assertEqual(sync(" ", self.refs)[1]["status"], "unable_to_determine")
        with self.assertRaisesRegex(ValueError, "exactly one"):
            sync("word word", self.refs, plan={"edits": [{"old": "word", "new": "new"}]})
        draft = "Word."
        out, audit = sync(draft, self.refs, plan={"edits": [{"old": "Word.", "new": r"Word \cite{unknown}."}]})
        self.assertEqual(out, draft)
        self.assertFalse(audit["edits_applied"])

    def test_native_tex_preserves_document_and_cross_references(self):
        draft = ("\\begin{document}\n% \\cite{unknown}\n\\section[5]{Methods}\n"
                 "The values \\citep[see][p. 9]{a}; Figure \\ref{fig:a}."
                 "\n\\bibliography{refs}\n\\end{document}\n")
        result, audit = sync(draft, self.refs, "bibtex", native_tex=True)
        self.assertEqual(result, draft)
        self.assertTrue(audit["synchronized"])
        self.assertEqual(audit["bibliography_keys"], ["a"])
        _, blocked = sync(draft, self.refs, "gbt", native_tex=True)
        self.assertIn("native_tex_requires_external_bibtex", blocked["blockers"])

    def test_malformed_anchors_block_rewrite(self):
        for bad in ("[4,]", "[4--5]", "[4］", "[4 5]", r"\cite{}", r"\cite{a",
                    "(Park, 2020; typos)", "(Park, 2020; see Neri, 2020)"):
            with self.subTest(bad=bad):
                draft = "Valid [5]. Broken " + bad
                output, audit = sync(draft, self.refs)
                self.assertEqual(draft, output)
                self.assertIn("invalid_citations", audit["blockers"])
                self.assertFalse(audit["synchronized"])
        draft = "No citations."
        output, audit = sync(draft, library(), plan={"edits": [{"old": draft, "new": "Changed."}]})
        self.assertEqual(output, draft)
        self.assertEqual(audit["status"], "unable_to_determine")
        self.assertIn("empty_library", audit["blockers"])

    def test_link_labels_and_tex_verbatim_are_isolated(self):
        draft = ("See [link][99], [98], and [(Unknown, 2020)](https://example.invalid). Cite [4].\n\n"
                 "[99]: https://example.invalid 'Text (Unknown, 2020)'\n"
                 "[98]: https://example.invalid\n")
        output, audit = sync(draft, self.refs)
        self.assertTrue(audit["synchronized"])
        self.assertEqual([a["text"] for a in audit["anchors"]], ["[4]"])
        self.assertTrue(output.startswith(draft.replace("Cite [4]", "Cite [1]").rstrip()))
        draft = ("% \\begin{thebibliography}\n\\begin{verbatim}\n\\cite{unknown}\n\\end{verbatim}\n"
                 "\\cite{a}\n\\bibliography{refs}\n")
        output, audit = sync(draft, self.refs, "bibtex", native_tex=True)
        self.assertEqual(output, draft)
        self.assertTrue(audit["synchronized"])
        self.assertEqual([a["text"] for a in audit["anchors"]], [r"\cite{a}"])

    def test_row_identity_and_edit_boundaries(self):
        draft = "Known [4].\n\n## References\n[4] Unknown different work. 2020.\n"
        output, audit = sync(draft, self.refs)
        self.assertEqual(output, draft)
        self.assertIn("unmapped_bibliography_rows", audit["blockers"])
        with self.assertRaisesRegex(ValueError, "malformed numbered bibliography row"):
            sync(draft.replace("[4] Unknown", "[0] Unknown"), self.refs)
        draft = "Known [4].\n\n## References\n[4] Tile alignment. 2020.\n\n## Appendix\nText."
        with self.assertRaisesRegex(ValueError, "changed the bibliography"):
            sync(draft, self.refs, plan={"edits": [{"old": "## Appendix", "new": "Ordinary text."}]})
        with self.assertRaisesRegex(ValueError, "multiple bibliography sections"):
            sync(draft + "\n## Bibliography\nExtra", self.refs)
        with self.assertRaisesRegex(ValueError, "conflicting normalized"):
            sync(draft, self.refs, plan={"author_year": {"Park, 2020": "a", "park, 2020": "b"}})
        tex = r"\begin{thebibliography}{9}\bibitem{a} Text\end{thebibliography}"
        with self.assertRaisesRegex(ValueError, "overlaps the generated bibliography"):
            sync(tex, self.refs, "bibtex", {"edits": [{"old": "Text", "new": "Altered"}]},
                 audit_only=True, native_tex=True)

    def test_grouped_narrative_keeps_its_grammatical_subject(self):
        refs = library(self.a, record("later", "Tile testing", author="Park, Jae", year="2021"))
        output, audit = sync("Park (2020, 2021) compared results.", refs, "apa")
        self.assertTrue(audit["synchronized"])
        self.assertTrue(output.startswith("Park (2020, 2021) compared results."))


class EndToEndTests(Files):
    def test_case_example_and_both_cli_entrypoints(self):
        self.cli("ref_parser_converter.py", EXAMPLES / "library.bib", EXAMPLES / "library_ris.txt",
                 "--output", "library.json", "--export", "refs.bib", "--style", "bibtex")
        self.cli("sync_and_verify_citations.py", "sync", EXAMPLES / "manuscript.md",
                 "--library", "library.json", "--plan", EXAMPLES / "edit_plan.json", "--prune-unused",
                 "--output", "draft.md", "--audit", "audit.json", "--bibliography", "refs.txt")
        sample = load("example_result.json")
        actual = (self.folder / "draft.md").read_text(encoding="utf-8")
        bibliography = (self.folder / "refs.txt").read_text(encoding="utf-8").strip().split("\n\n")
        audit = json.loads((self.folder / "audit.json").read_text(encoding="utf-8"))
        self.assertEqual(sample["manuscript"], actual)
        self.assertEqual(sample["bibliography"], bibliography)
        self.assertEqual(audit["numbering"], {"glaze2021": 1, "tile2019": 2})
        self.assertEqual(audit["unused_bibliography_keys"], ["legacy2018"])
        self.assertTrue(audit["edits_applied"])
        self.assertIn("样架由作者搭建。", actual)
        self.assertIn("## 附录 A\n\n空白校正的具体条件见 [2]。", actual)
        self.assertTrue(sample["example"])
        self.cli("sync_and_verify_citations.py", "contract", EXAMPLES / "case.json",
                 EXAMPLES / "example_result.json", "--output", "contract.json")
        self.assertTrue(json.loads((self.folder / "contract.json").read_text(encoding="utf-8"))["valid"])

    def test_contract_errors_and_unverified_keywords(self):
        case = load("case.json")
        report = validate_contract(case, {"case_id": "wrong", "bibliography": [None]})
        self.assertFalse(report["valid"])
        self.assertIn("result.case_id: missing or different from case.case_id", report["errors"])
        self.assertIn("result.bibliography[0]: expected type 'string'", report["errors"])
        self.assertIn("result.evidence: required field missing", report["errors"])
        report = validate_contract({"case_id": 7, "output_contract": {"oneOf": []}}, {"case_id": 7})
        self.assertEqual(report["unverified_keywords"], ["result: oneOf"])
        self.assertFalse(report["valid"])
        write_json(self.folder / "bad.json", {"case_id": "wrong"})
        self.cli("sync_and_verify_citations.py", "contract", EXAMPLES / "case.json", "bad.json", code=2)

    def test_contract_checks_evidence_anchors_and_dormant_schema(self):
        case, result = load("case.json"), load("example_result.json")
        result["evidence"]["claims"][0].pop("manuscript_locator")
        result["evidence"]["claims"][0]["source_locator"] = ""
        result["evidence"]["claims"][0]["status"] = "assumed"
        result["status_reason"] = ""
        report = validate_contract(case, result)
        self.assertFalse(report["valid"])
        self.assertIn("result.evidence.claims[0].manuscript_locator: required field missing", report["errors"])
        self.assertIn("result.evidence.claims[0].source_locator: below minLength", report["errors"])
        self.assertIn("result.evidence.claims[0].status: expected one of enum", report["errors"])
        self.assertIn("result.status_reason: below minLength", report["errors"])
        for schema in ({}, [], {"extra": "unknown_type"}, {"type": None}, {"additionalProperties": "false"},
                       {"type": "object", "properties": {"optional": {"minLength": True}}}):
            with self.subTest(schema=schema):
                self.assertFalse(validate_contract({"case_id": 1, "output_contract": schema},
                                                   {"case_id": 1})["valid"])
        report = validate_contract({"case_id": 1, "output_contract": {
            "properties": {"optional": {"items": {"pattern": "x"}}},
        }}, {"case_id": 1})
        self.assertFalse(report["valid"])
        self.assertEqual(report["unverified_keywords"], ["result.optional[]: pattern"])

    def test_cli_hardlinks_cannot_overwrite_inputs(self):
        source = self.fixture("input.bib", "@article{a, title={Test}, author={Lee, Min}, year={2020}}")
        alias = self.folder / "alias.json"
        os.link(source, alias)
        original = source.read_bytes()
        self.cli("ref_parser_converter.py", source, "--output", alias, code=2)
        self.assertEqual(source.read_bytes(), original)
        draft = self.fixture("draft.md", "Known [4].")
        audit = self.folder / "audit.json"
        os.link(draft, audit)
        self.cli("sync_and_verify_citations.py", "sync", draft, "--library", source,
                 "--audit-only", "--audit", audit, code=2)
        self.assertEqual(draft.read_bytes(), b"Known [4].")

    def test_native_tex_cli_requires_matching_bibliography(self):
        draft = self.fixture("draft.tex", "\\cite{a}\n\\bibliography{refs}\n")
        write_json(self.folder / "library.json", library(record("a", "A synthetic trial")))
        args = ("sync", draft, "--library", "library.json", "--style", "bibtex", "--output", "out.tex",
                "--audit", "audit.json", "--bibliography")
        self.cli("sync_and_verify_citations.py", *args, "different.bib", code=2)
        self.assertEqual((self.folder / "out.tex").read_bytes(), draft.read_bytes())
        self.assertFalse((self.folder / "different.bib").exists())
        audit = json.loads((self.folder / "audit.json").read_text(encoding="utf-8"))
        self.assertIn("native_tex_bibliography_resource_mismatch", audit["blockers"])
        self.assertNotIn("output_offset", audit["anchors"][0])
        self.cli("sync_and_verify_citations.py", *args, "refs.bib")
        self.assertIn("@article{a,", (self.folder / "refs.bib").read_text(encoding="utf-8"))

    def test_clean_package_limits(self):
        resources = [path for path in ROOT.rglob("*") if path != self.folder and self.folder not in path.parents]
        files = [path for path in resources if path.is_file()]
        self.assertFalse(any(path.is_symlink() for path in resources))
        self.assertLessEqual(len(files), 50)
        self.assertLessEqual(sum(path.stat().st_size for path in files), 2_000_000)
        for path in files:
            self.assertLessEqual(path.stat().st_size, 500_000)
            path.read_bytes().decode("utf-8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
