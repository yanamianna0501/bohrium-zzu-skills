"""Read diagram claims from editable SVG elements rather than result manifests."""

from pathway_common import finite_number
from pathway_geometry import local


def annotated(root, key):
    result = {}
    for group in root.iter():
        value = group.get(key)
        if value:
            if local(group) != "g":
                raise ValueError(f"{key}={value} must annotate a group")
            if value in result:
                raise ValueError(f"Duplicate {key}={value}")
            result[value] = group
    return result


def semantic(root):
    entities = annotated(root, "data-entity-id")
    edges = annotated(root, "data-edge-id")
    comps = {}
    for group in root.iter():
        value = group.get("data-compartment")
        if value and not group.get("data-entity-id") and local(group) == "g":
            if value in comps:
                raise ValueError(f"Duplicate compartment {value}")
            comps[value] = group
    return entities, edges, comps


def text_element(group, id_attr, fallback, primary=False):
    expected = group.get(id_attr) or fallback
    selected = next((el for el in group.iter() if el.get("id") == expected and local(el) == "text"), None)
    if selected is None and primary and not group.get(id_attr):
        selected = next((el for el in group if local(el) == "text"), None)
    return selected


def text_value(el):
    return "".join(el.itertext()).strip() if el is not None else None


def provenance(group):
    fields = {}
    source = group.get("data-source-file")
    alias = group.get("data-source-id")
    if source or alias:
        fields["source_file"] = source or alias
    if source and alias and source != alias:
        fields["source_ref"] = alias
    if group.get("data-quote"):
        fields["quote"] = group.get("data-quote")
    if group.get("data-source-page") is not None:
        fields["page"] = int(group.get("data-source-page"))
    return fields


def quantitative(group, key):
    fields = {}
    value = group.get("data-fold-change")
    if value is None:
        label = text_value(text_element(group, "data-fold-change-id", f"fc-{key}"))
        if label is not None and label.startswith("FC="):
            value = label[3:]
    if value is not None:
        fields["fold_change"] = finite_number(value)
    if group.get("data-quantitative-label") is not None:
        fields["quantitative_label"] = group.get("data-quantitative-label")
    return fields


def manifests(root):
    nodes, connectors, _ = semantic(root)
    entities = {}
    edges = {}
    for key, group in nodes.items():
        entities[key] = {"id": key, "kind": group.get("data-kind", "unspecified"),
                         "compartment": group.get("data-compartment", "unspecified"),
                         "label": text_value(text_element(group, "data-label-id", f"label-{key}", primary=True)),
                         **provenance(group), **quantitative(group, key)}
    for key, group in connectors.items():
        label = text_value(text_element(group, "data-label-id", f"label-edge-{key}"))
        edges[key] = {"id": key, "source": group.get("data-source"), "target": group.get("data-target"),
                      "relation": group.get("data-relation", "unknown"), "label": label,
                      **provenance(group), **quantitative(group, key)}
        if group.get("data-modification"):
            edges[key]["modification"] = group.get("data-modification")
    return entities, edges


def stamp(group, row):
    source = row.get("source_file")
    alias = row.get("source_ref")
    if source and alias and source != alias:
        raise ValueError("source_file and source_ref disagree")
    fields = {"data-source-file": source or alias, "data-quote": row.get("quote"),
              "data-source-page": row.get("page"), "data-fold-change": row.get("fold_change"),
              "data-quantitative-label": row.get("quantitative_label"), "data-modification": row.get("modification")}
    group.attrib.pop("data-source-id", None)
    for key, value in fields.items():
        if value is None:
            group.attrib.pop(key, None)
        else:
            group.set(key, str(value))
