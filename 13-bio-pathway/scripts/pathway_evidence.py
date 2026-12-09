"""Read specific evidence files and check bounded, source-local claims."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

from pathway_common import confined_file, norm_space


@dataclass
class Evidence:
    pages: list[str]
    method: str
    error: str | None = None


def read_evidence(path: Path) -> Evidence:
    if path.suffix.lower() == ".pdf":
        attempts = []
        try:
            from pypdf import PdfReader

            pages = [norm_space(page.extract_text() or "") for page in PdfReader(path).pages]
            if any(pages):
                return Evidence(pages, "pypdf")
            attempts.append("pypdf found no text")
        except Exception as exc:
            attempts.append(f"pypdf: {type(exc).__name__}")
        if exe := shutil.which("pdftotext"):
            try:
                run = subprocess.run([exe, "-layout", str(path), "-"], capture_output=True,
                                     check=True, timeout=25)
                pages = [norm_space(page) for page in run.stdout.decode("utf-8").rstrip("\f").split("\f")]
                if any(pages):
                    return Evidence(pages, "pdftotext")
                attempts.append("pdftotext found no text")
            except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
                attempts.append(f"pdftotext: {type(exc).__name__}")
        else:
            attempts.append("pdftotext unavailable")
        return Evidence([], "pdf", "; ".join(attempts))
    try:
        if path.suffix.lower() in {".svg", ".xml"}:
            root = ET.parse(path).getroot()
            # Use visible text, excluding attributes such as author-supplied data-quote.
            raw = " ".join("".join(el.itertext()) for el in root.iter()
                           if el.tag in {"text", "{http://www.w3.org/2000/svg}text"}) if path.suffix.lower() == ".svg" else " ".join(root.itertext())
        else:
            raw = path.read_text(encoding="utf-8")
        text = norm_space(raw)
        return Evidence([text], "text", None if text else "Source has no text")
    except (OSError, UnicodeError, ET.ParseError) as exc:
        return Evidence([], "text", str(exc))


COMPARTMENT_TERMS = {
    "extracellular": r"extracellular|outside the cell|胞外|细胞外",
    "plasma_membrane": r"plasma[ _-]membrane|cell membrane|transmembrane|cell surface|质膜|细胞膜|跨膜",
    "cytoplasm": r"cytoplasm(?:ic)?|cytosol(?:ic)?|胞质|细胞质",
    "mitochondria": r"mitochondri(?:a|al|on)|线粒体",
    "nucleus": r"nucle(?:us|ar)|cell nucleus|细胞核|核内",
}
KIND_TERMS = {
    "ligand": r"ligand|配体", "receptor": r"receptor|受体",
    "protein": r"protein|kinase|phosphatase|enzyme|transcription factor|蛋白|激酶|转录因子",
    "complex": r"complex|复合物", "gene": r"gene|基因",
    "metabolite": r"metabolite|代谢物", "process": r"process|过程",
}
RELATION_TERMS = {
    "activation": r"activat\w*|stimulat\w*|promot\w*|enhanc\w*|upregulat\w*|激活|促进|上调",
    "inhibition": r"inhibit\w*|suppress\w*|repress\w*|block\w*|antagoni[sz]\w*|抑制|阻断|负调控",
    "binding": r"bind\w*|bound|associate\w*|interact\w*|结合|相互作用",
    "modification": r"phosphorylat\w*|ubiquitinat\w*|acetylat\w*|methylat\w*|modifi\w*|磷酸化|泛素化|修饰",
    "translocation": r"translocat\w*|transport\w*|recruit\w*|import\w*|export\w*|转位|转运|募集|入核",
    "transcription": r"transcri\w*|express\w*|转录|表达",
}
UNCERTAIN = r"unclear|unknown|uncertain|whether|hypothesi\w*|putative|may|might|possibly|not|no evidence|尚不清楚|不确定|可能|未证实|未见|无证据|没有"
NUMBER = r"[-+−]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+−]?\d+)?"
FOLD_CHANGE = r"fold[ _-]change|\bFC\b|倍数变化|倍"


def _term(pattern, text):
    return re.search(r"(?<![A-Za-z0-9_])(?:" + pattern + r")(?![A-Za-z0-9_])", text, re.I)


def _name(name):
    return r"(?<![\w-])" + re.escape(norm_space(name)) + r"(?![\w-])" if name.isascii() else re.escape(norm_space(name))


def _occurrences(text, label):
    return list(re.finditer(_name(label), text, re.I)) if label else []


def _local_entity_clauses(quote, label, labels):
    # Remove endpoint names before looking for lexical types (e.g. a label "Receptor-R").
    for clause in re.split(r"(?<=[.!?;。！？；])\s+|[。！？；]|(?<!\d);", quote):
        own = _occurrences(clause, label)
        if not own:
            continue
        others = [m for other in labels if other.casefold() != label.casefold()
                  for m in _occurrences(clause, other)]
        for match in own:
            left = max((m.end() for m in others if m.end() <= match.start()), default=0)
            right = min((m.start() for m in others if m.start() >= match.end()), default=len(clause))
            # Keep words directly before and after the entity, stopping across a different claim.
            before = re.split(r"[,;，；]|\b(?:and|but|via|whereas)\b", clause[left:match.start()], flags=re.I)[-1]
            after = re.split(r"[,;，；]|\b(?:and|but|via|whereas)\b", clause[match.end():right], flags=re.I)[0]
            yield before + " " + after


def _relation_supported(quote, source, target, relation):
    for clause in re.split(r"(?<=[.!?;])\s+|[。！？；]", quote):
        for a in _occurrences(clause, source):
            for b in _occurrences(clause, target):
                if a.start() == b.start():
                    continue
                first, second = sorted((a, b), key=lambda m: m.start())
                between = clause[first.end():second.start()]
                tail = clause[second.end():]
                lead = clause[:first.start()]
                span = lead + " " + between + " " + tail
                if relation == "unknown":
                    return bool(_term(UNCERTAIN, span))
                if _term(UNCERTAIN, span):
                    continue
                pattern = RELATION_TERMS.get(relation)
                if pattern is None:
                    continue
                cue = _term(pattern, between)
                passive = re.search(r"\bby\b|受到|被|由", between, re.I)
                if cue and (relation == "binding" or bool(a.start() > b.start()) == bool(passive)):
                    # A clause with ambiguous, opposed actions requires a narrower quote.
                    if relation in {"activation", "inhibition"}:
                        opposite = "inhibition" if relation == "activation" else "activation"
                        if _term(RELATION_TERMS[opposite], between):
                            continue
                    return True
                if relation == "modification" and a.start() < b.start() and _term(pattern, tail):
                    if re.search(r"\bvia\b|\bthrough\b|通过", tail, re.I) and _term(RELATION_TERMS["activation"], between):
                        return True
    return False


def _numeric_equal(expected, token):
    try:
        return Decimal(str(expected)) == Decimal(token.replace("−", "-"))
    except InvalidOperation:
        return False


def check_evidence(input_dir: Path, entities: dict, edges: dict, issues: list) -> dict:
    cache: dict[str, Evidence] = {}
    located = {}
    labels = [row.get("label") for row in entities.values() if isinstance(row.get("label"), str)]
    for category, rows in (("entity", entities), ("edge", edges)):
        for key, row in rows.items():
            def report(code, **fields):
                issues.append({"code": code, "id": key, "manifest": category, **fields})

            source = row.get("source_file") or row.get("source_ref")
            quote = row.get("quote")
            if row.get("source_file") and row.get("source_ref") and row["source_file"] != row["source_ref"]:
                report("conflicting_source_file")
                continue
            if not isinstance(source, str) or not isinstance(quote, str) or not norm_space(quote):
                report("unanchored_provenance")
                continue
            path = confined_file(input_dir, source)
            if path is None or path == input_dir.resolve() / "case.json":
                report("source_file_missing", source_file=source)
                continue
            if source not in cache:
                cache[source] = read_evidence(path)
            evidence = cache[source]
            if evidence.error:
                report("source_text_unavailable", source_file=source, message=evidence.error)
                continue
            quote = norm_space(quote)
            page = row.get("page")
            if page is not None and (type(page) is not int or not 1 <= page <= len(evidence.pages)):
                report("invalid_source_page", source_file=source, page=page)
                continue
            matches = [i for i, text in enumerate(evidence.pages, 1) if quote in text and (page is None or page == i)]
            if not matches:
                report("quote_not_in_source", source_file=source, quote=quote)
                continue
            located[f"{category}:{key}"] = {"source_file": source, "pages": matches, "method": evidence.method}
            if category == "entity":
                name = row.get("label")
                if not isinstance(name, str) or not _occurrences(quote, name):
                    report("entity_not_in_quote", label=name)
                    continue
                windows = list(_local_entity_clauses(quote, name, labels))
                for field, terms in (("kind", KIND_TERMS), ("compartment", COMPARTMENT_TERMS)):
                    claim = row.get(field)
                    if claim != "unspecified" and (not isinstance(claim, str) or claim not in terms or not any(
                            _term(terms[claim], window) and not _term(UNCERTAIN, window) for window in windows)):
                        report(f"unsubstantiated_entity_{field}", claimed=claim)
            else:
                names = [entities.get(row[k], {}).get("label") if isinstance(row.get(k), str) else None
                         for k in ("source", "target")]
                if any(not isinstance(n, str) or not _occurrences(quote, n) for n in names):
                    report("edge_endpoints_not_in_quote", endpoints=names)
                    continue
                if not isinstance(row.get("relation"), str) or not _relation_supported(quote, *names, row["relation"]):
                    report("unsubstantiated_edge_relation", relation=row.get("relation"), endpoints=names)
                modification = row.get("modification")
                if modification and not (
                    isinstance(modification, str) and (modification in quote or
                    modification == "+P" and _term(r"phosphorylat\w*|磷酸化", quote) or
                    modification == "+Ub" and _term(r"ubiquitinat\w*|泛素化", quote))
                ):
                    report("unsubstantiated_modification", modification=modification)
                windows = [quote]

            value = row.get("fold_change")
            if value is not None:
                metric = FOLD_CHANGE
                pattern = rf"(?:{metric})\s*[:=]?\s*({NUMBER})(?![\w.%])|(?<![\w.])({NUMBER})\s*-?\s*fold\s+change\b"
                if not any(_numeric_equal(value, hit[0] or hit[1]) for w in windows for hit in re.findall(pattern, w, re.I)):
                    report("untraced_fold_change", fold_change=value)
            label = row.get("quantitative_label")
            if label is not None and (not isinstance(label, str) or not any(
                    re.search(r"(?<![\w.])" + re.escape(norm_space(label)) + r"(?![\w.])", w)
                    for w in windows)):
                report("untraced_quantitative_label", label=label)
    return located
