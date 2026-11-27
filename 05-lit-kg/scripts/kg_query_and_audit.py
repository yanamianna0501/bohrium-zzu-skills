"""Build, query and audit a provenance-preserving literature graph."""

import argparse
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from itertools import combinations
import json
from pathlib import Path, PureWindowsPath
import re
import sys
import unicodedata

sys.dont_write_bytecode = True
from ingest_corpus import doi_key, load_corpus, read_json, space, write_json


CONCEPT_TYPES = {"concept", "method", "material", "metric", "model_family", "task"}
LOCATOR = ("source_id", "paragraph_id", "quote", "location_type", "page_number")
SCOPES = {"concept", "instance", "unknown"}
POLARITIES = {"affirmed", "negated", "uncertain"}
STATES = {"success", "partial", "indeterminable", "refused"}
QUERY_OPS = {"entity", "relation", "compare", "contradiction"}
GRAPH_FIELDS = ("nodes", "edges", "alignment_proposals", "separation_proposals", "gaps")
CONTEXT_FIELDS = ("population_or_system", "conditions", "outcome")
NUMBER = r"[+\-−]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+\-]?[0-9]+)?"
RESERVED_RESULT_FIELDS = {
    "case_id", "output_contract", "sources", "nodes", "edges", "alignment_proposals", "separation_proposals",
    "merged_aliases", "non_merge_decisions", "queries", "evidence_and_limits", "run_status",
}
ANCHOR_FIELDS = (*LOCATOR, "evidence_files", "file", "evidence_scope")
UNKNOWN_CONTEXT = {"", "?", "-", "n/a", "unknown", "unspecified", "unreported", "not reported", "not specified"}


def key(value):
    return space(unicodedata.normalize("NFKC", value).casefold())


def identifier(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def quote_has_term(quote, term, boundary=r"\w"):
    return re.search(rf"(?<![{boundary}]){re.escape(key(term))}(?![{boundary}])", key(quote)) is not None


def evidence_locator(row):
    return {field: row[field] for field in ANCHOR_FIELDS if field in row}


def same_paper(left, right):
    if left["source_id"] == right["source_id"]:
        return True
    doi = doi_key(left["doi"])
    digest = left["source_hash"]
    return bool((doi and doi == doi_key(right["doi"])) or (
        isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest)
        and isinstance(right["source_hash"], str) and digest.lower() == right["source_hash"].lower()
    ))


def context_supplied(value):
    if isinstance(value, str):
        return key(value) not in UNKNOWN_CONTEXT
    if isinstance(value, dict):
        value = list(value.values())
    return isinstance(value, list) and bool(value) and all(context_supplied(item) for item in value)


def decimal_value(value):
    try:
        return Decimal(value.replace("−", "-"))
    except InvalidOperation as exc:
        raise ValueError("reported_value has an unsupported numeric exponent") from exc


def require(condition, message):
    if not condition:
        raise ValueError(message)


def records(data, field):
    rows = data.get(field, [])
    require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows), f"{field} must be an object list")
    return rows


def unique_records(data, field):
    items = {}
    for row in records(data, field):
        item_id = row.get("id")
        require(identifier(item_id), f"{field} requires a nonblank id")
        require(item_id not in items, f"{field} has duplicate id {item_id}")
        items[item_id] = row
    return items


def json_equal(left, right):
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


class CorpusIndex:
    def __init__(self, corpus):
        self.documents = corpus["documents"]
        self.paragraphs = {(row["source_id"], row["paragraph_id"]): row for row in corpus["paragraphs"]}

    def anchor(self, row, label):
        source, paragraph, quote = (row.get(field) for field in LOCATOR[:3])
        require(all(identifier(value) for value in (source, paragraph, quote)),
                f"{label} requires independent source_id, paragraph_id and original quote")
        locator = self.paragraphs.get((source, paragraph))
        require(source in self.documents and locator is not None,
                f"{label} has no indexed source/paragraph {source}/{paragraph}")
        require(all(row.get(field) is None for field in ("page_number", "pdf_page", "pdf_page_number", "page")),
                f"{label} supplies an unverified PDF page number")
        require(row.get("location_type", locator["location_type"]) == locator["location_type"],
                f"{label} has the wrong location_type for {source}/{paragraph}")
        rendition_file = row.get("file")
        require(rendition_file is None or identifier(rendition_file), f"{label} has an invalid rendition file")
        renditions = locator["renditions"]
        counts = Counter(item["file"] for item in renditions)
        matches = sorted({item["file"] for item in renditions
                          if space(quote) in space(item["text"])
                          and counts[item["file"]] == 1
                          and (rendition_file is None or rendition_file == item["file"])})
        require(bool(matches), f"{label} quote does not occur in its indexed original or specified rendition")
        if rendition_file is None and any(not item["file"].lower().endswith(".xml") for item in renditions):
            require(any(not filename.lower().endswith(".xml") for filename in matches),
                    f"{label} requires an explicit file for XML-only text in a multi-format paragraph")
        anchor = {name: row[name] for name in LOCATOR[:3]}
        anchor.update(location_type=locator["location_type"], page_number=None, evidence_files=matches)
        scopes = {item["evidence_scope"] for item in renditions if "evidence_scope" in item}
        require(len(scopes) <= 1, f"{label} has conflicting caption scope at its paragraph location")
        scope = next(iter(scopes), None)
        require(row.get("evidence_scope", scope) == scope, f"{label} supplies an unverified evidence_scope")
        if scope is not None:
            anchor["evidence_scope"] = scope
        if rendition_file is not None:
            anchor["file"] = rendition_file
        return anchor


def normalize_graph(draft, index):
    graph = {**draft}
    nodes = {}
    for item_id, row in unique_records(draft, "nodes").items():
        require(identifier(row.get("label")) and identifier(row.get("type")), f"Node {item_id} requires label and type")
        require(row.get("scope", "unknown") in SCOPES, f"Node {item_id} has an unsupported scope")
        aliases = row.get("aliases", [])
        require(isinstance(aliases, list) and all(identifier(value) for value in aliases),
                f"Node {item_id} aliases must be nonblank strings")
        anchor = index.anchor(row, f"Node {item_id}")
        nodes[item_id] = {**row, **anchor, "type": key(row["type"]), "scope": row.get("scope", "unknown"),
                          "aliases": list(dict.fromkeys(aliases))}
    edges = []
    for item_id, row in unique_records(draft, "edges").items():
        require(identifier(row.get("relation")), f"Edge {item_id} requires a relation")
        require(all(identifier(row.get(field)) and row[field] in nodes for field in ("subject", "object")),
                f"Edge {item_id} has a missing endpoint")
        anchor = index.anchor(row, f"Edge {item_id}")
        require(all(nodes[row[field]]["source_id"] == anchor["source_id"] for field in ("subject", "object")),
                f"Edge {item_id} crosses source boundaries without independently anchored mentions")
        polarity = row.get("polarity", "uncertain")
        require(polarity in POLARITIES, f"Edge {item_id} has an unsupported polarity")
        context = row.get("context", {})
        require(isinstance(context, dict), f"Edge {item_id} context must be an object")
        reported = row.get("reported_value")
        if reported is not None:
            require(isinstance(reported, dict) and set(reported) == {"value", "unit", "statistic"}
                    and all(identifier(value) for value in reported.values())
                    and re.fullmatch(NUMBER, reported["value"]), f"Edge {item_id} has an invalid reported_value")
            decimal_value(reported["value"])
            number_unit = re.escape(reported["value"]) + r"\s*" + re.escape(reported["unit"])
            require(re.search(r"(?<![\w.+\-−])" + number_unit + r"(?![\w./^²³%])", space(row["quote"])),
                    f"Edge {item_id} reported_value and unit lack direct support in its quote")
        # Structured contexts keep comparisons within the same design and outcome.
        edges.append({**row, **anchor, "relation": key(row["relation"]), "context": context, "polarity": polarity})
    gaps = []
    for item_id, row in unique_records(draft, "gaps").items():
        require(identifier(row.get("reason")), f"Gap {item_id} requires a reason")
        require(row.get("kind") in {"unreported", "source_conflict", "incomparable", "uncertain", "missing_input"},
                f"Gap {item_id} has an unsupported kind")
        named_source = row.get("source_id")
        require(named_source is None or (identifier(named_source) and named_source in index.documents),
                f"Gap {item_id} refers to an unknown source")
        if row.get("paragraph_id") is not None or row.get("quote") is not None:
            row = {**row, **index.anchor(row, f"Gap {item_id}")}
        else:
            require(not any(row.get(field) is not None for field in
                            ("location_type", "file", "page_number", "pdf_page", "pdf_page_number", "page", "evidence_scope")),
                    f"Gap {item_id} supplies a location without paragraph evidence")
        gaps.append(row)
    graph.update(nodes=list(nodes.values()), edges=edges, gaps=gaps)
    return graph


def align(graph, index):
    nodes = {row["id"]: row for row in graph["nodes"]}
    proposals = {}
    forced_separations = {}
    for field, target in (("alignment_proposals", proposals), ("separation_proposals", forced_separations)):
        for proposal in records(graph, field):
            members = proposal.get("members")
            require(isinstance(members, list) and len(members) == 2 and
                    all(identifier(member) and member in nodes for member in members) and members[0] != members[1],
                    f"{field} requires two distinct existing member IDs")
            pair = tuple(sorted(members))
            require(pair not in target and identifier(proposal.get("reason")),
                    f"{field} has a duplicate pair or missing reason for {pair}")
            for evidence in records(proposal, "evidence"):
                index.anchor(evidence, f"{field} {pair}")
            target[pair] = proposal

    names = defaultdict(set)
    for node in nodes.values():
        for label in [node["label"], *node["aliases"]]:
            names[key(label)].add(node["id"])
    pairs = set(proposals) | set(forced_separations)
    for group in names.values():
        pairs.update(pair for pair in combinations(sorted(group), 2)
                     if nodes[pair[0]]["source_id"] != nodes[pair[1]]["source_id"])

    accepted = []
    rejected = []
    for pair in sorted(pairs):
        left, right = (nodes[member] for member in pair)
        proposal = proposals.get(pair)
        data = {"members": list(pair), "source_ids": [left["source_id"], right["source_id"]],
                "evidence": [evidence_locator(node) for node in (left, right)]}
        reason = None
        code = None
        if pair in forced_separations:
            code, reason = "documented_distinction", forced_separations[pair]["reason"]
        elif same_paper(index.documents[left["source_id"]], index.documents[right["source_id"]]):
            code, reason = "same_source", "Multiple files or mentions of one paper are not cross-paper evidence."
        elif left["scope"] != "concept" or right["scope"] != "concept":
            code, reason = "instance_or_unknown_scope", "The evidence does not establish a shared concept-level identity."
        elif left["type"] != right["type"] or left["type"] not in CONCEPT_TYPES:
            code, reason = "incompatible_types", "Entity types differ or do not describe a supported shared concept."
        elif not proposal:
            code, reason = "name_only", "Identical terms or aliases alone do not establish concept equivalence."
        else:
            evidence = records(proposal, "evidence")
            if len(evidence) == 2:
                checked = [index.anchor(row, f"Alignment {pair}") for row in evidence]
                checked_by_source = {row["source_id"]: row for row in checked}
                scoped = {item["source_id"] for item in checked} == {left["source_id"], right["source_id"]}
                if scoped and all(
                    any(quote_has_term(checked_by_source[node["source_id"]]["quote"], label)
                        for label in [node["label"], *node["aliases"]])
                    for node in (left, right)
                ):
                    basis = proposal.get("basis")
                    marker = proposal.get("shared_identifier")
                    if basis == "shared_identifier" and identifier(marker) and re.fullmatch(r"[\w.-]+:\S+", marker) and all(
                        quote_has_term(item["quote"], marker, r"\w:/-_") for item in checked
                    ):
                        accepted.append({**data, "basis": basis, "shared_identifier": marker,
                                         "reason": proposal["reason"], "evidence": checked})
                        continue
                    if basis == "equivalent_definition":
                        definition = proposal.get("shared_definition")
                        if identifier(definition) and len(definition) >= 12 and all(
                            quote_has_term(checked_by_source[node["source_id"]]["quote"], definition) and
                            not any(key(definition) in key(label) for label in [node["label"], *node["aliases"]])
                            for node in (left, right)
                        ):
                            accepted.append({**data, "basis": basis, "shared_definition": definition,
                                             "reason": proposal["reason"], "evidence": checked})
                            continue
            code, reason = "insufficient_equivalence_evidence", "Both articles must explicitly support the same identifier or definition."
        rejected.append({**data, "code": code, "reason": reason})
    return accepted, rejected


def definitions(raw, previous=None):
    queries = raw.get("queries")
    require(isinstance(queries, list) or queries is None, "queries must be a list")
    if queries is None and previous:
        queries = [row["definition"] for row in records(previous, "queries")]
    if queries is None:
        queries = [{"id": "relations", "op": "relation"}, {"id": "source_comparison", "op": "compare"},
                   {"id": "contradictions", "op": "contradiction"}]
    return queries


def execute_queries(query_list, graph, merged, rejected, index, corpus_issues):
    require(len(query_list) >= 3, "At least 3 distinct queries must execute")
    nodes = unique_records(graph, "nodes")
    edges = graph["edges"]
    fingerprints = set()
    results = []
    gaps = [*graph["gaps"], *corpus_issues]
    for query_id, spec in unique_records({"queries": query_list}, "queries").items():
        op = spec.get("op")
        require(op in QUERY_OPS, f"Query {query_id} has an unsupported operation")
        require(set(spec) <= {"id", "op", "entity", "relation", "source_ids"},
                f"Query {query_id} has an unsupported filter")
        sources = spec.get("source_ids", sorted(index.documents))
        require(isinstance(sources, list) and all(identifier(s) and s in index.documents for s in sources),
                f"Query {query_id} refers to an unknown source")
        for field in ("entity", "relation"):
            require(field not in spec or identifier(spec[field]), f"Query {query_id} has an invalid {field} filter")
        require(op != "entity" or identifier(spec.get("entity")), f"Query {query_id} requires an entity")
        sources = sorted(set(sources))
        entity, relation = (key(spec.get(field, "")) for field in ("entity", "relation"))
        require(sources or not index.documents, f"Query {query_id} selects no sources")
        selected = {node_id for node_id, row in nodes.items()
                    if row["source_id"] in sources and
                    (not entity or entity in {key(node_id), key(row["label"]), *map(key, row["aliases"])})}
        alignments = []
        for item in merged:
            members = set(item["members"])
            if set(item["source_ids"]) <= set(sources) and members & selected:
                alignments.append(item)
        if entity:
            selected.update(member for item in alignments for member in item["members"])
        # Alignment display can depend on the original match even when filters select the same nodes.
        fingerprint = (op, tuple(sorted(selected)) if selected and entity else entity, relation, tuple(sources),
                       tuple(tuple(item["members"]) for item in alignments) if op in {"entity", "compare"} else ())
        require(fingerprint not in fingerprints, f"Query {query_id} repeats the same operation and filters")
        fingerprints.add(fingerprint)
        related = [edge for edge in edges if edge["source_id"] in sources and
                   (not relation or edge["relation"] == relation) and
                   (not entity or edge["subject"] in selected or edge["object"] in selected)]
        unavailable = []
        details = {}
        if op == "contradiction":
            related, conflicts, uncertain = contradictions(related, merged)
            details["conflicts"] = conflicts
            unavailable.extend(uncertain)
            if not conflicts:
                unavailable.append({"reason": "No comparable opposing statements were found in the indexed graph. "
                                              "This cannot establish agreement."})
        keep = selected if op in {"entity", "compare"} and not relation else set()
        keep.update(edge[field] for edge in related for field in ("subject", "object"))
        subgraph = {"nodes": [row for node_id, row in nodes.items() if node_id in keep], "edges": related}
        evidence = [{**evidence_locator(item),
                     "item_id": item["id"], "item_type": item_type}
                    for item_type, rows in subgraph.items() for item in rows]
        if op in {"entity", "compare"}:
            supported = [item for item in alignments if set(item["members"]) <= keep]
            details["aligned_pairs"] = [item["members"] for item in supported]
            evidence.extend({**anchor, "item_id": item["members"], "item_type": "alignment"}
                            for item in supported for anchor in item["evidence"])
        if op == "compare":
            details["by_source"] = {source: {
                "node_ids": [row["id"] for row in subgraph["nodes"] if row["source_id"] == source],
                "edge_ids": [edge["id"] for edge in related if edge["source_id"] == source],
            } for source in sources}
            unavailable.extend(item for item in rejected if set(item["members"]) <= keep)
            if len(sources) < 2:
                unavailable.append({"reason": "Cross-paper comparison requires at least two sources."})
            for source, counts in details["by_source"].items():
                if not counts["node_ids"] and not counts["edge_ids"]:
                    unavailable.append({"source_id": source, "reason": "No matching graph evidence in this source."})
        if not evidence:
            unavailable.append({"reason": "The executed query returned an empty subgraph."})
        unavailable.extend(row for row in gaps if row.get("source_id") is None or row["source_id"] in sources)
        results.append({
            "id": query_id, "definition": spec, "status": "matched" if evidence else "empty",
            "subgraph": subgraph, "evidence": evidence, "indeterminable": unavailable, **details,
        })
    return results


def contradictions(edges, merged):
    equivalent = {frozenset(item["members"]) for item in merged}
    buckets = defaultdict(list)
    for edge in edges:
        buckets[edge["relation"]].append(edge)

    def equivalent_ids(a, b):
        return a == b or frozenset((a, b)) in equivalent

    conflicts, uncertain, ids = [], [], set()
    for candidates in buckets.values():
        for left, right in combinations(candidates, 2):
            if not all(equivalent_ids(left[field], right[field]) for field in ("subject", "object")):
                continue
            left_value, right_value = (edge.get("reported_value") for edge in (left, right))
            opposing = {left["polarity"], right["polarity"]} == {"affirmed", "negated"}
            incomparable_values = left_value and right_value and any(
                left_value[field] != right_value[field] for field in ("unit", "statistic")
            )
            differing_value = (left["polarity"] == right["polarity"] == "affirmed" and left_value and right_value
                               and decimal_value(left_value["value"]) != decimal_value(right_value["value"]))
            uncertain_polarity = "uncertain" in {left["polarity"], right["polarity"]}
            if not (opposing or differing_value or incomparable_values or uncertain_polarity):
                continue
            kind = ("uncertain_polarity" if uncertain_polarity else "incomparable_measurements" if incomparable_values
                    else "opposing_polarity" if opposing else "different_reported_values")
            item = {"edge_ids": [left["id"], right["id"]], "source_ids": [left["source_id"], right["source_id"]],
                    "kind": kind}
            ids.update(item["edge_ids"])
            if uncertain_polarity or incomparable_values:
                uncertain.append({**item, "reason": "The pair lacks determinate polarity or comparable measurements."})
            elif left["context"] != right["context"] or not all(
                context_supplied(left["context"].get(field)) for field in CONTEXT_FIELDS
            ):
                uncertain.append({**item, "reason": "The statements disagree and their contexts are missing or different."})
            else:
                conflicts.append({**item, "context": left["context"]})
    return [edge for edge in edges if edge["id"] in ids], conflicts, uncertain


def contract_fields(contract):
    """Read explicit required keys from common field-list or schema declarations."""
    if isinstance(contract, list):
        fields = []
        for entry in contract:
            if identifier(entry):
                fields.append(entry)
            elif isinstance(entry, dict):
                candidate = entry.get("field") or entry.get("name") or entry.get("key")
                if identifier(candidate) and entry.get("required", True):
                    fields.append(candidate)
        return list(dict.fromkeys(fields))
    if not isinstance(contract, dict):
        return []
    wrappers = ("required", "required_fields", "fields", "result_json", "result.json", "schema", "result_schema", "json_schema")
    fields = [name for wrapper in wrappers for name in contract_fields(contract.get(wrapper))]
    if any(wrapper in contract for wrapper in wrappers) or "properties" in contract or "$schema" in contract:
        return list(dict.fromkeys(fields))
    descriptors = {"type", "description", "format", "filename", "files", "required_files", "artifacts", "status", "version"}
    return [field for field, value in contract.items() if field not in descriptors
            and not (isinstance(value, dict) and value.get("required") is False)]


def audit_artifacts(contract, result_path):
    if not isinstance(contract, dict):
        return
    root = result_path.parent.resolve()
    for field in ("required_files", "files", "artifacts"):
        entries = contract.get(field, [])
        for entry in entries if isinstance(entries, list) else [entries]:
            if isinstance(entry, dict):
                if entry.get("required") is False:
                    continue
                entry = entry.get("path") or entry.get("filename") or entry.get("file")
            if not identifier(entry) and field != "required_files":
                continue
            require(identifier(entry), "required_files must contain explicit artifact paths")
            asset = Path(entry.replace("\\", "/"))
            require(not PureWindowsPath(entry).drive and not asset.is_absolute() and ".." not in asset.parts
                    and not any(":" in part for part in asset.parts),
                    f"Invalid contract artifact path {entry}")
            path = root / asset
            require(path.resolve().is_relative_to(root) and path.is_file(), f"Missing contract artifact {entry}")


def append_draft(draft, previous, index):
    if previous is None:
        return draft
    previous_graph = normalize_graph({**previous, "gaps": previous["evidence_and_limits"]["gaps"]}, index)
    delta_nodes = unique_records(draft, "nodes")
    endpoint_nodes = [row for row in previous_graph["nodes"] if row["id"] not in delta_nodes]
    result = normalize_graph({**draft, "nodes": [*delta_nodes.values(), *endpoint_nodes]}, index)
    result["nodes"] = [row for row in result["nodes"] if row["id"] in delta_nodes]
    for field in GRAPH_FIELDS:
        if field in {"alignment_proposals", "separation_proposals"}:
            identify = lambda row: tuple(sorted(row["members"]))
        else:
            identify = lambda row: row["id"]
        combined = {identify(row): row for row in records(previous_graph, field)}
        incoming = records(result, field)
        require(len({identify(row) for row in incoming}) == len(incoming), f"Incremental {field} contains duplicate records")
        for row in incoming:
            item_id = identify(row)
            require(item_id not in combined or combined[item_id] == row,
                    f"Incremental update redefines {field} record {item_id}; use a new ID or rebuild")
            combined[item_id] = row
        result[field] = list(combined.values())
    return result


def compile_result(corpus, draft, previous=None):
    require(isinstance(draft, dict), "Graph draft must be an object")
    case = corpus["case"]
    require(identifier(case.get("case_id")), "Input case_id is missing or invalid")
    require("output_contract" in case and isinstance(case["output_contract"], (dict, list, str)) and
            (not isinstance(case["output_contract"], str) or bool(case["output_contract"].strip())),
            "Input output_contract is missing or invalid")
    index = CorpusIndex(corpus)
    if previous is not None:
        require(isinstance(previous, dict) and previous.get("case_id") == case["case_id"]
                and json_equal(previous.get("output_contract"), case["output_contract"]),
                "Previous graph belongs to a different case or contract")
        require(isinstance(previous.get("sources"), dict), "Previous graph is missing its source index")
        for source, document in previous["sources"].items():
            require(source in index.documents and all(document.get(field) == index.documents[source].get(field)
                    for field in ("doi", "title", "authors", "license", "source_hash")),
                    f"Incremental input no longer contains the previous source identity {source}")
    graph = normalize_graph(append_draft(draft, previous, index), index)
    for field in ("alignment_proposals", "separation_proposals"):
        graph[field] = records(graph, field)
    merged, rejected = align(graph, index)
    queries = execute_queries(definitions(draft, previous), graph, merged, rejected, index, corpus["issues"])
    reasons = original_status(draft, corpus, graph)
    result = {
        "case_id": case["case_id"], "output_contract": case["output_contract"], "sources": index.documents,
        **{field: graph[field] for field in GRAPH_FIELDS if field != "gaps"},
        "merged_aliases": merged, "non_merge_decisions": rejected, "queries": queries,
        "evidence_and_limits": {"gaps": graph["gaps"], "ingestion_issues": corpus["issues"],
                                "formula_checks": corpus["formula_checks"]},
        "run_status": reasons,
    }
    prior_fields = {field: previous[field] for field in contract_fields(case["output_contract"])
                    if previous and field in previous and field not in RESERVED_RESULT_FIELDS}
    custom = draft.get("contract_fields", {})
    require(isinstance(custom, dict), "contract_fields must be an object")
    require(not set(custom) & RESERVED_RESULT_FIELDS, "contract_fields cannot override generated graph fields")
    for field, value in {**prior_fields, **custom}.items():
        result[field] = value
    for field in contract_fields(case["output_contract"]):
        require(field in result, f"result.json is missing the declared contract field {field}")
    if draft.get("example") is True:
        result["example"] = True
    return result


def original_status(draft, corpus, graph):
    supplied = draft.get("run_status", {})
    require(isinstance(supplied, dict), "run_status must be an object")
    status = supplied.get("status", "success")
    require(status in STATES, "run_status.status is invalid")
    reasons = supplied.get("reasons", [])
    require(isinstance(reasons, list) and all(identifier(reason) for reason in reasons),
            "run_status.reasons must be a string list")
    reasons = list(reasons)
    handover = supplied.get("handover")
    if corpus["issues"] or any(check["status"] != "matched" for check in corpus["formula_checks"]):
        if status == "success":
            status = "partial"
        reasons.append("See ingestion issues and formula checks for unresolved input differences or omissions.")
    if any(gap["kind"] == "missing_input" for gap in graph["gaps"]):
        if status == "success":
            status = "partial"
        reasons.append("See the recorded missing inputs in the graph evidence limits.")
    if not graph["nodes"] and status != "refused":
        status = "indeterminable"
        reasons.append("No paragraph-grounded graph nodes were available.")
    covered = {row["source_id"] for row in graph["edges"]}
    indexed = {row["source_id"] for row in corpus["paragraphs"]}
    if corpus["revised_package"] and indexed - covered and status in {"success", "partial"}:
        status = "partial"
        reasons.append("At least one indexed article has no extracted paragraph-grounded relation.")
    if status != "success":
        require(bool(reasons), "A non-success run status requires a reason")
        handover = handover or "Review the named sources, evidence gaps and unresolved queries."
    require(handover is None or identifier(handover), "run_status.handover must be a nonblank string")
    return {"status": status, "reasons": list(dict.fromkeys(reasons)), "handover": handover}


def audit(corpus, result):
    require(isinstance(result, dict), "result.json must be an object")
    required = RESERVED_RESULT_FIELDS
    missing = sorted(required - set(result))
    require(not missing, f"result.json is missing required fields: {', '.join(missing)}")
    case = corpus["case"]
    require(result["case_id"] == case.get("case_id"), "case_id differs from case.json")
    require(json_equal(result["output_contract"], case.get("output_contract")), "output_contract differs from case.json")
    require(isinstance(result["sources"], dict), "sources must be keyed by source_id")
    for source, doc in corpus["documents"].items():
        actual = result["sources"].get(source)
        require(isinstance(actual, dict), f"Missing independently indexed source {source}")
        for field in ("doi", "title", "authors", "license", "source_hash"):
            expected = doc[field]
            matches = field in actual and actual[field] == expected
            require(matches, f"Source {source} {field} differs from its isolated input metadata")
    require(result["sources"] == corpus["documents"], "Result source index differs from input")
    if corpus["revised_package"]:
        dois = [doi_key(doc["doi"]) for doc in result["sources"].values() if doc["doi"]]
        require(len(dois) == len(set(dois)), "Independent revised-package papers share a DOI; resolve source provenance")
    require(isinstance(result["evidence_and_limits"], dict), "evidence_and_limits must be an object")
    query_rows = records(result, "queries")
    draft = {field: result[field] for field in GRAPH_FIELDS if field != "gaps"}
    draft.update(gaps=result["evidence_and_limits"].get("gaps", []),
                 queries=[row.get("definition") for row in query_rows], run_status=result["run_status"],
                 contract_fields={field: result[field] for field in contract_fields(result["output_contract"])
                                  if field in result and field not in RESERVED_RESULT_FIELDS})
    rebuilt = compile_result(corpus, draft)
    for field in sorted(required):
        require(json_equal(result[field], rebuilt[field]), f"{field} differs from recomputed graph, evidence or queries")
    return {"status": "pass", "sources": len(result["sources"]), "nodes": len(result["nodes"]),
            "edges": len(result["edges"]), "queries": len(query_rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("build", "audit"):
        command = modes.add_parser(mode)
        source = command.add_mutually_exclusive_group(required=True)
        source.add_argument("--corpus", type=Path)
        source.add_argument("--input-dir", type=Path)
        if mode == "build":
            command.add_argument("--draft", required=True, type=Path)
            command.add_argument("--output", required=True, type=Path)
            command.add_argument("--previous", type=Path)
        else:
            command.add_argument("--result", required=True, type=Path)
    args = parser.parse_args()
    try:
        corpus = load_corpus(args.input_dir) if args.input_dir else read_json(args.corpus)
        if args.mode == "audit":
            result = read_json(args.result)
            report = audit(corpus, result)
            audit_artifacts(result["output_contract"], args.result)
        else:
            previous = read_json(args.previous) if args.previous else None
            result = compile_result(corpus, read_json(args.draft), previous)
            report = audit(corpus, result)
            write_json(args.output, result)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(2, f"Graph contract failed: {exc}\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
