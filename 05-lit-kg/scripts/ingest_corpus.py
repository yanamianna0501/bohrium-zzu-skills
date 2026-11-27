"""Index article metadata, source paragraphs and JATS formula renditions."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
from uuid import uuid4
import xml.etree.ElementTree as ET


ROLE_FILES = {
    "primary-material.json": "primary",
    "secondary-material.json": "secondary",
    "secondary-publisher.xml": "secondary",
}
PACKAGE_FILES = {"corpus-manifest.json", "material.json", *ROLE_FILES}
SUPPORTED_SUFFIXES = {".json", ".xml", ".txt", ".md", ".pdf"}
FIELDS = {
    "doi": ("doi", "DOI", "article_doi"),
    "title": ("title", "article_title"),
    "authors": ("authors", "author", "contributors"),
    "license": ("license", "licence", "license_url", "licence_url", "licenses"),
    "source_hash": ("source_hash", "sha256", "source_sha256", "hash", "hashes", "checksum"),
}
COLLECTIONS = ("sources", "documents", "papers", "articles", "corpus", "publications", "materials",
               "source_documents", "source_metadata")


def read_json(path):
    def unique_object(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("Duplicate JSON object key")
        return value

    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant {value}")

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object,
                      parse_constant=reject_constant)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    stream = temporary.open("x", encoding="utf-8")
    try:
        with stream:
            stream.write(content + "\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def space(text):
    return " ".join(text.split())


def pick(row, keys):
    return next((row[key] for key in keys if row.get(key) not in (None, "", [], {})), None)


def string(value):
    return str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def doi_key(doi):
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", string(doi), flags=re.I).casefold()


def layers(row):
    for field in ("metadata", "article_meta", "provenance", "bibliography"):
        if isinstance(row.get(field), dict):
            yield row[field]
    yield row


def metadata(row):
    result = {}
    for layer in layers(row):
        for field, aliases in FIELDS.items():
            value = pick(layer, aliases)
            if value is not None:
                result[field] = value
    if "doi" in result:
        doi = doi_key(result["doi"])
        result["doi"] = doi if re.fullmatch(r"10\.\d{4,}/\S+", doi) else None
    for field in ("title", "authors", "license", "source_hash"):
        value = result.get(field)
        if isinstance(value, str):
            result[field] = value.strip() or None
        elif field == "title" or not isinstance(value, (list, dict)):
            result[field] = None
    return {field: value for field, value in result.items() if value is not None}


def identity(row, keys=("source_id", "document_id", "doc_id", "article_id", "paper_id", "source_ref")):
    for layer in reversed(list(layers(row))):
        value = string(pick(layer, keys))
        if value:
            return value
    source = row.get("source")
    if isinstance(source, dict):
        return string(pick(source, (*keys, "id", "doi", "DOI")))
    return ""


def attachment_paths(row, fields):
    for layer in layers(row):
        for field in fields:
            value = layer.get(field)
            if isinstance(value, dict) and not any(k in value for k in ("path", "file", "filename")):
                value = list(value.values())
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, dict):
                    item = pick(item, ("path", "file", "filename"))
                if isinstance(item, str):
                    yield item.replace("\\", "/").removeprefix("./")


def article_rows(data, allow_root=True):
    if isinstance(data, list):
        return [(row, "") for row in data if isinstance(row, dict)]
    if not isinstance(data, dict):
        return []
    for key in COLLECTIONS:
        value = data.get(key)
        if isinstance(value, list) and value:
            return article_rows(value)
        if isinstance(value, dict) and value:
            return [
                (row if identity(row) else {**row, "source_id": name}, name)
                for name, row in value.items() if isinstance(row, dict)
            ]
    named = [
        (data[key], role)
        for role in ("primary", "secondary")
        for key in (role, f"{role}_material", f"{role}_source", f"{role}_article", f"{role}_paper")
        if isinstance(data.get(key), dict)
    ]
    if named:
        return named
    for key in ("article", "paper", "document", "publication"):
        if isinstance(data.get(key), dict):
            return [(data[key], "")]
    return [(data, "")] if allow_root else []


def text_rows(value, parent_section="", inherited_source="", inherited_paragraph="", paragraph_context=False):
    """Walk known content structures without treating bibliographic data as body text."""
    if isinstance(value, str) and value.strip():
        for part in re.split(r"\n\s*\n", value.strip()):
            yield inherited_source, inherited_paragraph, parent_section, part
        return
    if isinstance(value, list):
        for child in value:
            yield from text_rows(child, parent_section, inherited_source, inherited_paragraph, paragraph_context)
        return
    if not isinstance(value, dict):
        return
    source = identity(value) or string(value.get("source")) or inherited_source
    section = string(pick(value, ("section", "section_title", "section_path", "heading"))) or parent_section
    if isinstance(value.get("paragraphs"), (dict, list)):
        section = section or string(value.get("title"))
    location = value.get("location")
    location = location if isinstance(location, dict) else {}
    anchor_keys = ("paragraph_id", "jats_paragraph_id", "p_id", "xml_id", "xml:id", "pid")
    anchor = string(pick(value, anchor_keys) or pick(location, anchor_keys))
    text = pick(value, ("text", "paragraph_text", "linearized_text", "plain_text", "value", "text_content"))
    if text is None and isinstance(value.get("content"), str):
        text = value["content"]
    if isinstance(text, str) and text.strip():
        local_id = string(value.get("id")) if paragraph_context else ""
        yield source, anchor or local_id or inherited_paragraph, section, text.strip()
    for key in ("abstract", "sections", "subsections", "paragraphs", "paragraph_index", "jats_paragraphs",
                "body", "content", "full_text", "fulltext", "pages", "children", "blocks", "entries",
                "records", "items", "data"):
        child = value.get(key)
        if key == "content" and isinstance(child, str):
            continue
        if key in {"paragraphs", "paragraph_index", "jats_paragraphs"} and isinstance(child, dict):
            for para_id, paragraph in child.items():
                yield from text_rows(paragraph, section, source, para_id, True)
        elif isinstance(child, (list, dict, str)):
            yield from text_rows(child, section, source, paragraph_context=key in {
                "paragraphs", "paragraph_index", "jats_paragraphs",
            })


def xml_tag(element):
    return element.tag.rsplit("}", 1)[-1]


def xml_text(element):
    """Keep subscripts and superscripts visible while linearizing JATS/MathML."""
    tag = xml_tag(element)
    if tag == "alternatives":
        for preferred in ("math", "tex-math"):
            for child in element:
                if xml_tag(child) == preferred:
                    return xml_text(child)
    if tag in {"msub", "msup", "msubsup"} and len(element) == (3 if tag == "msubsup" else 2):
        markers = {"msub": "_", "msup": "^", "msubsup": "_^"}[tag]
        return xml_text(element[0]) + "".join(
            marker + "{" + xml_text(child).strip() + "}"
            for marker, child in zip(markers, list(element)[1:])
        )
    content = (element.text or "") + "".join(
        (xml_text(child) if xml_tag(child) not in {"fig", "table-wrap"} else "") + (child.tail or "")
        for child in element
    )
    if tag in {"sub", "sup"}:
        return ("_" if tag == "sub" else "^") + "{" + content.strip() + "}"
    return content


def parse_jats(path):
    root = ET.parse(path).getroot()
    if xml_tag(root) != "article":
        raise ValueError("Expected a JATS article root")
    parents = {child: parent for parent in root.iter() for child in parent}
    front = next((e for e in root if xml_tag(e) == "front"), None)
    meta = next((e for e in front if xml_tag(e) == "article-meta"), None) if front is not None else None
    fields = {}
    if meta is not None:
        authors = []
        for element in meta.iter():
            tag = xml_tag(element)
            content = space(xml_text(element))
            if tag == "article-id" and element.get("pub-id-type", "").casefold() == "doi" and content:
                fields.setdefault("doi", content)
            if tag == "article-title" and content:
                fields.setdefault("title", content)
            if tag == "license":
                href = element.get("{http://www.w3.org/1999/xlink}href") or element.get("href")
                if href or content:
                    fields.setdefault("license", href or content)
            if tag == "contrib" and element.get("contrib-type", "author") == "author":
                name = next((e for e in element if xml_tag(e) in {"name", "string-name", "collab"}), None)
                if name is not None:
                    parts = {xml_tag(e): space(xml_text(e)) for e in name}
                    author = " ".join(parts[k] for k in ("prefix", "given-names", "surname", "suffix") if parts.get(k))
                    authors.append(author or space(xml_text(name)))
        if any(authors):
            fields["authors"] = [a for a in authors if a]
    paragraphs, markups, unanchored = [], [], []
    for element in root.iter():
        if xml_tag(element) != "p":
            continue
        parent = parents.get(element)
        section = ""
        caption = False
        in_article_text = False
        while parent is not None:
            tag = xml_tag(parent)
            if tag in {"body", "abstract", "back"}:
                in_article_text = True
            if tag == "caption":
                caption = True
            if caption and tag in {"fig", "table-wrap"}:
                section = "figure_caption" if tag == "fig" else "table_caption"
            if tag in {"sec", "abstract", "fig", "table-wrap"} and not section:
                title = next((space(xml_text(e)) for e in parent if xml_tag(e) == "title"), "")
                section = title or tag
            if tag in {"sub-article", "response", "ref-list"} or (tag == "p" and not caption):
                in_article_text = False
                break
            parent = parents.get(parent)
        if not in_article_text:
            continue
        anchor = element.get("id") or element.get("{http://www.w3.org/XML/1998/namespace}id")
        content = space(xml_text(element))
        if not content:
            continue
        paragraph_markups = []
        for node in element.iter():
            tag = xml_tag(node)
            if tag in {"sub", "sup", "inline-formula"}:
                owner = parents[node]
                while owner is not element and xml_tag(owner) not in {"p", "fig", "table-wrap"}:
                    owner = parents[owner]
                if owner is not element:
                    continue
                rendered = space(xml_text(node))
                parent_formula = node
                while parent_formula is not element and xml_tag(parent_formula) != "inline-formula":
                    parent_formula = parents[parent_formula]
                if parent_formula is not element and parent_formula is not node and tag in {"sub", "sup"}:
                    # Inspect the inline formula once, including its nested markup.
                    continue
                if rendered:
                    parent = parents[node]
                    siblings = list(parent)
                    preceding = parent.text if siblings[0] is node else siblings[siblings.index(node) - 1].tail
                    base = re.search(r"[\w)]+$", preceding or "") if tag in {"sub", "sup"} else None
                    paragraph_markups.append({"kind": tag, "jats_rendered": rendered,
                                              "comparison_fragment": (base.group() if base else "") + rendered})
        if anchor:
            paragraphs.append(("", anchor, section, content))
            markups.extend({"paragraph_id": anchor, **markup} for markup in paragraph_markups)
        else:
            unanchored.append((section, content, paragraph_markups))
    return metadata(fields), paragraphs, markups, unanchored


SCRIPT_TRANSLATION = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾", "0123456789+-=()0123456789+-=()")


def canonical_formula(value):
    for characters, marker in (("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎", "_"), ("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾", "^")):
        value = re.sub("[" + characters + "]+",
                       lambda match: marker + "{" + match.group().translate(SCRIPT_TRANSLATION) + "}", value)
    value = re.sub(r"\s+|\\(?:\(|\)|\[|\])|\$", "", value)
    return re.sub(r"([_^])([A-Za-z0-9])", r"\1{\2}", value)


def formula_checks(markups, paragraphs, filename):
    checks = []
    for item in markups:
        anchor = (item["source_id"], item["paragraph_id"])
        row = paragraphs[anchor]
        rendered = canonical_formula(item["comparison_fragment"])
        xml_paragraphs = {canonical_formula(rendition["text"]) for rendition in row["renditions"]
                          if rendition["file"] == filename}
        comparisons = []
        for rendition in row["renditions"]:
            if rendition["file"] == filename:
                continue
            candidate = canonical_formula(rendition["text"])
            if rendered in candidate and xml_paragraphs == {candidate}:
                status = "matched"
            elif rendered in candidate:
                status = "surrounding_text_differs"
            elif rendered and re.sub(r"[_^{}]", "", rendered) in re.sub(r"[_^{}]", "", candidate):
                status = "scripts_flattened_or_changed"
            else:
                status = "different_or_missing"
            comparisons.append({"file": rendition["file"], "status": status, "text": rendition["text"]})
        checks.append({
            **item, "xml_file": filename, "comparisons": comparisons,
            "status": "check_required" if any(c["status"] != "matched" for c in comparisons)
            else "matched" if comparisons else "linearized_paragraph_unavailable",
        })
    return checks


def load_corpus(input_dir):
    root = Path(input_dir)
    issues = []
    documents = {}
    paragraphs = {}
    aliases = defaultdict(set)
    paths = defaultdict(set)
    source_counters = defaultdict(int)
    pending_formulas = []
    unanchored_xml = []

    def issue(code, detail, **context):
        entry = {"code": code, "detail": detail, **context}
        if entry not in issues:
            issues.append(entry)

    def register(row, filename, role="", fallback="", create=True, allow_role=False):
        values = metadata(row)
        source_id = identity(row, ("source_id", "document_id", "doc_id", "article_id", "paper_id", "id"))
        doi = doi_key(values.get("doi"))
        role = role if role in {"primary", "secondary"} else ""
        linked = set(paths.get(filename, ())) if allow_role else set()
        if role:
            linked.update(aliases[role])
        explicit_matches = {source_id} if source_id in documents else set(aliases.get(source_id, ()))
        doi_matches = set(aliases.get(doi, ())) if doi else set()
        role_doi_matches = {key for key in doi_matches if not role or documents[key]["role"] in {None, role}}
        candidates = explicit_matches or linked or role_doi_matches
        if len(candidates) > 1:
            issue("ambiguous_source", "Multiple article records match", file=filename, source_id=source_id or None)
            return None
        if candidates:
            key = next(iter(candidates))
            registered_role = documents[key]["role"]
            if role and registered_role and role != registered_role:
                issue("source_identity_conflict", "Article identity conflicts with the file's role",
                      file=filename, source_id=key)
                return None
            if linked and key not in linked:
                issue("source_identity_conflict", "Article identity conflicts with the manifest file mapping",
                      file=filename, source_id=key)
                return None
            registered_doi = doi_key(documents[key]["doi"])
            if doi and registered_doi and doi != registered_doi:
                issue("source_identity_conflict", "Rendition DOI disagrees with the identified article",
                      file=filename, source_id=key)
                return None
            if linked and source_id and not explicit_matches and not (doi and doi == registered_doi):
                issue("source_identity_conflict", "An unrecognized article ID conflicts with an existing file binding",
                      file=filename, source_id=key, declared_source_id=source_id)
                return None
        elif create:
            key = source_id or role or fallback or doi
            if not key:
                return None
            documents[key] = {"source_id": key, "role": role or None, **dict.fromkeys(FIELDS),
                              "files": [], "metadata_sources": {}}
        else:
            return None
        doc = documents[key]
        if role and not doc["role"]:
            doc["role"] = role
        if filename not in doc["files"]:
            doc["files"].append(filename)
        conflicting_doi = bool(doi_matches - {key})
        if conflicting_doi:
            issue("shared_doi", "An independent article rendition claims another article's DOI; metadata withheld",
                  source_id=key, file=filename, rejected_metadata=values)
            values = {}
        for field, value in values.items():
            if doc[field] is None:
                doc[field] = value
                doc["metadata_sources"][field] = filename
            elif doc[field] != value:
                issue("metadata_conflict", f"Article renditions disagree on {field}", source_id=key, file=filename,
                      field=field, kept=doc[field], alternate=value)
        for alias in (key, source_id, role, doc["doi"]):
            if alias:
                aliases[alias].add(key)
        return key

    def add_rows(rows, filename, default_source=None, native=False, allow_new_sources=False):
        for raw_source, anchor, section, content in rows:
            matches = {raw_source} if raw_source in documents else aliases.get(raw_source) or aliases.get(
                doi_key(raw_source), set())
            key = next(iter(matches)) if len(matches) == 1 else default_source if not raw_source else None
            if key is None and not raw_source and native and anchor:
                existing = {source for (source, para_id), row in paragraphs.items() if para_id == anchor
                            and row["location_type"] == "jats_paragraph_id"
                            and any(item["text"] == space(content) for item in row["renditions"])}
                if len(existing) == 1:
                    key = next(iter(existing))
            if key is None and raw_source and not matches and native and anchor and allow_new_sources:
                key = register({"source_id": raw_source}, filename, role=raw_source)
            if key is None or (default_source is not None and key != default_source):
                issue("unassigned_paragraph", "Paragraph has no unambiguous article binding",
                      file=filename, paragraph_id=anchor or None, source_id=raw_source or None)
                continue
            native_location = native or bool(package and documents[key]["role"])
            if native_location and not anchor:
                issue("missing_jats_id", "A revised-package paragraph has no native JATS ID", file=filename,
                      source_id=key)
                continue
            source_counters[key] += 1
            kind = "jats_paragraph_id" if native_location else "text_paragraph"
            if not anchor:
                anchor = f"{filename}#p{source_counters[key]:05d}"
            paragraph = paragraphs.setdefault((key, anchor), {
                "source_id": key, "paragraph_id": anchor, "section": section or None,
                "text": space(content), "page_number": None, "location_type": kind, "renditions": [],
            })
            if not paragraph["section"] and section:
                paragraph["section"] = section
            rendition = {"file": filename, "text": space(content)}
            if section in {"figure_caption", "table_caption"}:
                rendition["evidence_scope"] = section
            if rendition not in paragraph["renditions"]:
                if any(item["file"] == filename for item in paragraph["renditions"]):
                    issue("paragraph_conflict", "One file assigns different texts to the same paragraph ID",
                          file=filename, source_id=key, paragraph_id=anchor)
                paragraph["renditions"].append(rendition)
            if filename.casefold().endswith(".xml"):
                paragraph["text"] = rendition["text"]
            if filename not in documents[key]["files"]:
                documents[key]["files"].append(filename)

    def read(path):
        try:
            return read_json(path)
        except (OSError, UnicodeError, ValueError) as exc:
            issue("file_unreadable", f"Cannot read JSON: {type(exc).__name__}", file=relative(path))
            return None

    def relative(path):
        return path.relative_to(root).as_posix()

    def declared_file(link, source=None, allow_basename=False):
        matches = [path for path in files if relative(path) == link]
        if not matches and allow_basename:
            matches = [path for path in files if path.name == link]
        context = {"file": link, "source_id": source}
        if len(matches) != 1:
            issue("attachment_unavailable", "Declared attachment is missing or ambiguous", **context)
            return None
        path = matches[0]
        if path.suffix.casefold() not in SUPPORTED_SUFFIXES:
            issue("attachment_unsupported", "Declared attachment has no supported text indexer", **context)
        return relative(path)

    if not root.is_dir():
        raise ValueError("Input directory does not exist")
    files = sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink()
                   and p.resolve().is_relative_to(root.resolve()))
    case_path = root / "case.json"
    task_path = root / "task.md"
    case = read(case_path) if case_path in files else None
    if not isinstance(case, dict):
        issue("case_unavailable", "case.json is missing or is not an object", file="case.json")
        case = {}
    task = None
    if task_path in files:
        try:
            task = task_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            pass
    if not task or not task.strip():
        issue("task_unavailable", "task.md is missing, empty or unreadable", file="task.md")
    case_links = set(attachment_paths(case, ("input_files", "files", "attachments")))
    if isinstance(case.get("input"), dict):
        case_links.update(attachment_paths(case["input"], ("input_files", "files", "attachments")))
    package_markers = {"corpus-manifest.json", *ROLE_FILES}
    package = any(path.name in package_markers for path in files) or any(
        Path(link).name in package_markers for link in case_links
    )
    package_files = defaultdict(list)
    for path in files:
        if path.name in PACKAGE_FILES:
            package_files[path.name].append(path)
    aggregates = [(relative(path), read(path)) for path in package_files["material.json"]]
    if not package:
        package = any(isinstance(data, dict) and
                      len({source for source, anchor, _, _ in text_rows(data) if source and anchor}) >= 2
                      for _, data in aggregates)

    for path in package_files["corpus-manifest.json"]:
        filename = relative(path)
        manifest = read(path)
        rows = article_rows(manifest, allow_root=False)
        if not rows:
            issue("manifest_unavailable", "Manifest has no independently identifiable article records", file=filename)
        for row, hint in rows:
            role = string(pick(row, ("role", "article_role", "kind"))).casefold() or hint
            if role not in {"primary", "secondary"}:
                candidate_id = identity(row).casefold()
                if candidate_id in {"primary", "secondary"}:
                    role = candidate_id
            links = list(attachment_paths(row, ("file", "filename", "path", "material_file", "publisher_file",
                                                "xml_file", "material", "publisher_xml", "files", "paths",
                                                "artifacts", "attachments")))
            if role not in {"primary", "secondary"}:
                role = next((ROLE_FILES[Path(link).name] for link in links if Path(link).name in ROLE_FILES), "")
            key = register(row, filename, role, hint or f"{filename}#{len(documents) + 1}", allow_role=False)
            if key:
                for link in links:
                    attachment = declared_file(link, key, allow_basename=True)
                    if attachment is not None:
                        paths[attachment].add(key)

    for basename, role in ROLE_FILES.items():
        for path in package_files[basename]:
            filename = relative(path)
            if path.suffix.casefold() == ".json":
                data = read(path)
                rows = article_rows(data)
                if len(rows) != 1:
                    issue("invalid_article_file", "An article's dedicated JSON must identify one article",
                          file=filename)
                    continue
                row = rows[0][0]
                key = register(row, filename, role, allow_role=True)
                if key:
                    # Keep article-scoped root identity for its own file only.
                    for raw_source, anchor, section, content in text_rows(row):
                        boundary = identity(row)
                        add_rows([(raw_source if raw_source != boundary else "", anchor, section, content)],
                                 filename, key, native=True)
            else:
                try:
                    values, rows, markups, unanchored = parse_jats(path)
                except (ET.ParseError, OSError, ValueError) as exc:
                    issue("file_unreadable", f"Cannot parse JATS: {type(exc).__name__}", file=filename)
                    continue
                key = register(values, filename, role, allow_role=True)
                if key:
                    add_rows(rows, filename, key, native=True)
                    unanchored_xml.append((key, filename, unanchored))
                    pending_formulas.append(([{"source_id": key, **item} for item in markups], filename))

    def add_generic(data, filename, native=False, fallback=""):
        aggregate_only = native and not documents
        scoped = article_rows(data, allow_root=False)
        mapped = bool(paths[filename])
        if mapped and len(scoped) > 1:
            issue("invalid_article_file", "A manifest-mapped attachment must identify one article", file=filename)
            return
        if scoped:
            for number, (row, hint) in enumerate(scoped, 1):
                key = register(row, filename, hint, f"{fallback}-{number}" if fallback and not native else "",
                               create=not native or bool(identity(row) or hint), allow_role=mapped)
                if key:
                    add_rows(text_rows(row), filename, key, native=native)
                else:
                    issue("ambiguous_source", "An aggregate record cannot be assigned to one article", file=filename)
            if isinstance(data, dict):
                root_fields = {k: v for k, v in data.items() if k not in COLLECTIONS}
                if native:
                    root_fields = {k: v for k, v in root_fields.items()
                                   if k in {"paragraphs", "paragraph_index", "jats_paragraphs", "sections",
                                            "pages", "body", "blocks", "records", "entries", "items", "data"}}
                    add_rows(text_rows(root_fields), filename, native=True, allow_new_sources=aggregate_only)
        elif native:
            # Root identifiers/metadata may describe the primary article in a mixed corpus.
            payload = {k: v for k, v in data.items() if k in {
                "paragraphs", "paragraph_index", "jats_paragraphs", "abstract", "sections", "body", "content",
                "full_text", "fulltext", "pages", "blocks", "records", "entries", "items", "data",
            }} if isinstance(data, dict) else data
            add_rows(text_rows(payload), filename, native=True, allow_new_sources=aggregate_only)
        elif isinstance(data, dict):
            key = register(data, filename, fallback=fallback, allow_role=bool(paths[filename]))
            if key:
                add_rows(text_rows(data), filename, key)
        elif isinstance(data, str):
            key = register({}, filename, fallback=fallback, allow_role=bool(paths[filename]))
            if key:
                rows = list(text_rows(data))
                if not rows:
                    issue("attachment_empty", "Attachment has no text", file=filename, source_id=key)
                add_rows(rows, filename, key)
        elif data is not None:
            issue("invalid_article_file", "JSON attachment does not contain an article object or collection",
                  file=filename)

    for filename, data in aggregates:
        add_generic(data, filename, native=package, fallback=filename)
    case_links = {declared_file(link) for link in sorted(case_links)}
    for path in files:
        filename = relative(path)
        if filename in {"case.json", "task.md"} or path.name in PACKAGE_FILES:
            continue
        if package and not paths.get(filename) and filename not in case_links:
            continue
        suffix = path.suffix.casefold()
        try:
            if suffix == ".json":
                add_generic(read(path), filename, fallback=filename)
            elif suffix == ".xml":
                values, rows, markups, unanchored = parse_jats(path)
                key = register(values, filename, fallback=filename, allow_role=bool(paths[filename]))
                if key:
                    add_rows(rows, filename, key, native=True)
                    unanchored_xml.append((key, filename, unanchored))
                    pending_formulas.append(([{"source_id": key, **item} for item in markups], filename))
            elif suffix in {".txt", ".md"}:
                add_generic(path.read_text(encoding="utf-8-sig"), filename, fallback=filename)
            elif suffix == ".pdf":
                issue("pdf_unindexed", "PDF requires a separately supplied, verified text extraction", file=filename)
        except (ET.ParseError, OSError, UnicodeError, ValueError) as exc:
            issue("file_unreadable", f"Cannot index attachment: {type(exc).__name__}", file=filename)
    if not package:
        inline = case.get("input", case.get("corpus", case))
        if article_rows(inline, allow_root=False) or any(text_rows(inline)):
            add_generic(inline, "case.json", fallback="case")
    else:
        for role in ("primary", "secondary"):
            role_sources = [doc for doc in documents.values() if doc["role"] == role]
            if len(role_sources) != 1:
                issue("article_role_unresolved", f"Expected exactly one {role} article",
                      role=role, source_ids=[doc["source_id"] for doc in role_sources])

    def comparable_text(value):
        return re.sub(r"[_^{}]", "", canonical_formula(value))

    for key, filename, unanchored in unanchored_xml:
        if not unanchored:
            continue
        anchors = defaultdict(set)
        for (source, para_id), row in paragraphs.items():
            if source == key and row["location_type"] == "jats_paragraph_id":
                for rendition in row["renditions"]:
                    if not rendition["file"].casefold().endswith(".xml"):
                        anchors[comparable_text(rendition["text"])].add(para_id)
        unresolved = 0
        for section, content, markups in unanchored:
            matches = anchors[comparable_text(content)]
            if len(matches) != 1:
                unresolved += 1
                continue
            anchor = next(iter(matches))
            add_rows([("", anchor, section, content)], filename, key, native=True)
            pending_formulas.append(([
                {"source_id": key, "paragraph_id": anchor, "xml_anchor_via": "unique_same_source_text", **markup}
                for markup in markups
            ], filename))
        if unresolved:
            issue("missing_jats_id", f"{unresolved} XML paragraphs lack a verifiable JATS ID",
                  file=filename, source_id=key)

    for doc in documents.values():
        key = doc["source_id"]
        if not any(source == key for source, _ in paragraphs):
            issue("article_text_unavailable", "No verifiable text survived ingestion", source_id=key)
        if package and (doc["role"] or any(row["location_type"] == "jats_paragraph_id"
                                          for (source, _), row in paragraphs.items() if source == key)):
            for field in FIELDS:
                if doc[field] is None:
                    issue("metadata_unreported", f"Article metadata field unavailable: {field}",
                          source_id=key, field=field)
    if not paragraphs:
        issue("corpus_empty", "No verifiable paragraphs were indexed")
    checks = [check for markups, filename in pending_formulas
              for check in formula_checks(markups, paragraphs, filename)]
    return {
        "case": case, "task": task, "revised_package": package,
        "documents": documents, "paragraphs": list(paragraphs.values()),
        "formula_checks": checks,
        "issues": issues,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        corpus = load_corpus(args.input_dir)
        write_json(args.output, corpus)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Ingestion failed: {exc}\n")
    print(f"{len(corpus['documents'])} source(s), {len(corpus['paragraphs'])} paragraph(s), "
          f"{len(corpus['issues'])} issue(s)")


if __name__ == "__main__":
    main()
