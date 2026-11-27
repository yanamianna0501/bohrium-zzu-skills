"""Build deterministic RDF 1.1 nanopublication exports with the standard library."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

sys.dont_write_bytecode = True

from nanopub_records import (Sources, canonical, check_records, dump_json,
                             evidence_entries, read_json, require)


PREFIXES = {
    "np": "http://www.nanopub.org/nschema#",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "prov": "http://www.w3.org/ns/prov#",
    "dct": "http://purl.org/dc/terms/",
    "ex": "https://example.org/nanopub/v1/",
}
EXTENSIONS = {"json": ".json", "jsonld": ".jsonld", "trig": ".trig", "turtle": ".ttl"}


def expand(value):
    prefix, local = value.split(":", 1)
    return PREFIXES[prefix] + local if prefix in PREFIXES else value


def iri(value):
    return ("iri", expand(value))


def literal(value):
    return ("literal", str(value))


def triple(subject, predicate, obj):
    return expand(subject), expand(predicate), obj


def dataset(records):
    graphs = {}
    for record in records:
        root = record["identifier"]
        head, assertion, provenance, pubinfo = (root + "#" + role for role in
                                                ("Head", "Assertion", "Provenance", "PublicationInfo"))
        claim, paper = root + "#claim", root + "#paper"
        subject, obj = root + "#subject", literal(record["assertion"]["object"])
        proposition = record["assertion"]
        relation = "ex:" + proposition["relation"]
        polarity = proposition.get("polarity", "affirmed")
        graphs[head] = [
            triple(root, "rdf:type", iri("np:Nanopublication")),
            triple(root, "np:hasAssertion", iri(assertion)),
            triple(root, "np:hasProvenance", iri(provenance)),
            triple(root, "np:hasPublicationInfo", iri(pubinfo)),
        ]
        graphs[assertion] = [
            triple(assertion, "ex:claim", iri(claim)),
            triple(claim, "rdf:type", iri("rdf:Statement")),
            triple(claim, "rdf:subject", iri(subject)),
            triple(claim, "rdf:predicate", iri(relation)),
            triple(claim, "rdf:object", obj),
            triple(claim, "ex:polarity", literal(polarity)),
            triple(subject, "rdfs:label", literal(proposition["subject"])),
        ]
        if polarity == "affirmed" and record["evidence_type"] == "direct_evidence" and not proposition["qualifiers"]:
            graphs[assertion].append(triple(subject, relation, obj))
        for index, qualifier in enumerate(proposition["qualifiers"], 1):
            node = root + f"#qualifier-{index}"
            graphs[assertion].extend([
                triple(claim, "ex:qualifier", iri(node)),
                triple(node, "rdf:value", literal(qualifier)),
                triple(node, "ex:position", literal(index)),
            ])
        metadata = record["provenance"]
        graphs[provenance] = [
            triple(assertion, "prov:wasDerivedFrom", iri(paper)),
            triple(assertion, "ex:evidenceType", literal(record["evidence_type"])),
            triple(assertion, "ex:confidenceBasis", literal(record["confidence_basis"])),
            triple(paper, "rdf:type", iri("prov:Entity")),
            triple(paper, "dct:title", literal(metadata["paper"])),
        ]
        if "inference_basis" in record:
            graphs[provenance].append(triple(assertion, "ex:inferenceBasis", literal(record["inference_basis"])))
        for key, predicate in (("paper_identifier", "dct:identifier"), ("year", "dct:issued"),
                               ("version", "ex:version"), ("data_source", "ex:dataSource")):
            value = metadata[key]
            if value is None:
                graphs[provenance].append(triple(paper, "ex:missingMetadata", literal(key)))
            else:
                graphs[provenance].append(triple(paper, predicate, literal(value)))
        if metadata["authors"] is None:
            graphs[provenance].append(triple(paper, "ex:missingMetadata", literal("authors")))
        for index, author in enumerate(metadata["authors"] or [], 1):
            node = root + f"#author-{index}"
            graphs[provenance].extend([
                triple(paper, "dct:creator", iri(node)),
                triple(node, "rdfs:label", literal(author)),
                triple(node, "ex:position", literal(index)),
            ])
        sources = {record["evidence_location"]["source_id"]: paper}
        for index, entry in enumerate(evidence_entries(record), 1):
            node = root + f"#evidence-{index}"
            source_id = entry["evidence_location"]["source_id"]
            if source_id not in sources:
                source = sources[source_id] = root + f"#source-{index}"
                graphs[provenance].extend([
                    triple(source, "rdf:type", iri("prov:Entity")),
                    triple(source, "dct:identifier", literal(source_id)),
                ])
            graphs[provenance].extend([
                triple(assertion, "ex:evidence", iri(node)),
                triple(node, "prov:wasDerivedFrom", iri(sources[source_id])),
                triple(node, "rdf:value", literal(entry["evidence_snippet"])),
                triple(node, "ex:position", literal(index)),
            ])
            for key, value in sorted(entry["evidence_location"].items()):
                graphs[provenance].append(triple(node, "ex:" + key, literal(value)))
        for key, value in sorted(proposition.get("evidence_terms", {}).items()):
            graphs[provenance].append(triple(assertion, "ex:evidenceTerm_" + key, literal(value)))
        graphs[pubinfo] = [
            triple(root, "dct:identifier", literal(root)),
            triple(root, "dct:conformsTo", iri("ex:profile")),
            triple(root, "ex:digestAlgorithm", literal("sha256-canonical-json-v1")),
            triple(root, "prov:wasDerivedFrom", iri(paper)),
        ]
    return graphs


def turtle_projection(graphs):
    """Represent named graph membership as ordinary RDF triples."""
    statements = []
    for graph, triples in graphs.items():
        statements.append(triple(graph, "rdf:type", iri("ex:NamedGraph")))
        for index, (subject, predicate, obj) in enumerate(triples, 1):
            node = graph + f"-triple-{index}"
            statements.extend([
                triple(graph, "ex:statement", iri(node)),
                triple(node, "rdf:type", iri("rdf:Statement")),
                triple(node, "rdf:subject", iri(subject)),
                triple(node, "rdf:predicate", iri(predicate)),
                triple(node, "rdf:object", obj),
            ])
    return statements


def to_jsonld(graphs):
    named_graphs = []
    for graph, triples in graphs.items():
        nodes = {}
        for subject, predicate, obj in triples:
            node = nodes.setdefault(subject, {"@id": subject})
            key = "@id" if obj[0] == "iri" else "@value"
            node.setdefault(predicate, []).append({key: obj[1]})
        named_graphs.append({"@id": graph, "@graph": list(nodes.values())})
    return dump_json({"@graph": named_graphs})


def rdf_iri(value):
    for prefix, base in PREFIXES.items():
        if value.startswith(base):
            return prefix + ":" + value[len(base):]
    return f"<{value}>"


def rdf_statement(statement, indent=""):
    subject, predicate, (kind, value) = statement
    obj = rdf_iri(value) if kind == "iri" else json.dumps(value, ensure_ascii=False)
    return f"{indent}{rdf_iri(subject)} {rdf_iri(predicate)} {obj} ."


def to_rdf_text(graphs, rdf_format):
    lines = [f"@prefix {key}: <{value}> ." for key, value in PREFIXES.items()]
    if rdf_format == "turtle":
        lines.extend(rdf_statement(statement) for statement in turtle_projection(graphs))
    else:
        for graph, triples in graphs.items():
            lines.extend(["", f"{rdf_iri(graph)} {{"])
            lines.extend(rdf_statement(statement, "  ") for statement in triples)
            lines.append("}")
    return "\n".join(lines) + "\n"


def format_name(value):
    name = value.strip().casefold().replace("-", "").replace("_", "").replace(" ", "")
    return {
        "json": "json", "structuredjson": "json", "结构化json": "json", "application/json": "json",
        "jsonld": "jsonld", "application/ld+json": "jsonld",
        "trig": "trig", "application/trig": "trig", "rdftrig": "trig",
        "turtle": "turtle", "ttl": "turtle", "text/turtle": "turtle",
    }.get(name)


def write_text(path, text):
    temp = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(text)
        os.replace(temp, path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path, help="JSON array or object containing a nanopubs array")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--formats", nargs="+", default=["jsonld", "trig"],
                        help="JSON-LD, TriG, Turtle or JSON (normalized JSON is always saved)")
    parser.add_argument("--source", type=Path, help="UTF-8 text or source segment manifest")
    parser.add_argument("--source-id", help="source_id for a plain text file, default: filename")
    args = parser.parse_args()
    try:
        formats = [format_name(value) for value in args.formats]
        require(all(formats), "unknown output format")
        data = read_json(args.records)
        records = data.get("nanopubs") if isinstance(data, dict) else data
        sources = Sources(args.source, args.source_id) if args.source else None
        records, warnings, matches = check_records(records, sources, building=True)
        graphs = dataset(records)
        exports = {"json": dump_json(records)}
        for rdf_format in dict.fromkeys(formats):
            if rdf_format != "json":
                exports[rdf_format] = to_jsonld(graphs) if rdf_format == "jsonld" else to_rdf_text(graphs, rdf_format)
        args.out_dir.mkdir(parents=True, exist_ok=True)
        for name, data in exports.items():
            write_text(args.out_dir / ("nanopubs" + EXTENSIONS[name]), data)
        report = {"nanopubs": len(records), "formats": list(exports), "warnings": warnings,
                  "source_matches": {kind: matches.count(kind) for kind in ("exact", "normalized")}}
        print(canonical(report))
        return 0
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
