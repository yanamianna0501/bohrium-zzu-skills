"""Parse the RDF profile emitted by the builder and compare it to the records."""

import re

from nanopub_builder import expand, turtle_projection
from nanopub_records import Invalid, fields, parse_json, require


TOKEN = re.compile(
    r'(?P<space>[ \t\r\n]+)|(?P<comment>\#[^\r\n]*)|(?P<directive>@prefix(?=[ \t\r\n#]))'
    r'|(?P<uri><[^<>"{}|^\x60\\\x00-\x20]*>)'
    r'|(?P<literal>"(?:[^"\\\x00-\x1f]|\\(?:[tbnrf"\\]|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}))*")'
    r'|(?P<qname>(?:[A-Za-z][A-Za-z0-9_-]*)?:(?:[A-Za-z0-9_][A-Za-z0-9_-]*)?)'
    r'|(?P<punct>[{}.,;])|(?P<keyword>GRAPH(?![\w:-])|a(?![\w:-]))'
)
ABSOLUTE_IRI = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:[^<>\s\"{}|^\x60\\\x00-\x1f]+\Z")
ESCAPE = re.compile(r'\\(?:u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|([tbnrf"\\]))')
ESCAPED_CHARACTERS = {"t": "\t", "b": "\b", "n": "\n", "r": "\r", "f": "\f", '"': '"', "\\": "\\"}


def absolute_iri(value):
    require(isinstance(value, str) and ABSOLUTE_IRI.fullmatch(value), f"invalid absolute IRI {value!r}")
    return value


def tokens(text):
    index = 0
    line = 1
    while index < len(text):
        match = TOKEN.match(text, index)
        if match is None:
            raise Invalid(f"RDF syntax error on line {line}: unexpected input {text[index:index + 32]!r}")
        index = match.end()
        if match.lastgroup not in {"space", "comment"}:
            yield match.lastgroup, match.group(), line
        line += match.group().count("\n")
    yield "eof", "", line


def unescape(match):
    if match[3]:
        return ESCAPED_CHARACTERS[match[3]]
    codepoint = int(match[1] or match[2], 16)
    require(codepoint <= 0x10FFFF and not 0xD800 <= codepoint <= 0xDFFF, "invalid RDF Unicode scalar")
    return chr(codepoint)


class Parser:
    def __init__(self, text):
        self.stream = iter(tokens(text))
        self.current = next(self.stream)
        self.prefixes = {}

    def take(self, kind=None, value=None):
        actual, token, line = self.current
        require((kind is None or actual == kind) and (value is None or token == value),
                f"RDF syntax error on line {line}: expected {value or kind}, got {token or 'end of input'}")
        if actual != "eof":
            self.current = next(self.stream)
        return token

    def take_iri(self):
        kind = self.current[0]
        if kind == "uri":
            return absolute_iri(self.take("uri")[1:-1])
        name = self.take("qname")
        prefix, local = name.split(":", 1)
        require(prefix in self.prefixes, f"RDF undeclared prefix {prefix!r}")
        return absolute_iri(self.prefixes[prefix] + local)

    def take_object(self):
        if self.current[0] != "literal":
            return "iri", self.take_iri()
        value = ESCAPE.sub(unescape, self.take("literal")[1:-1])
        require(not re.search(r"[\ud800-\udfff]", value), "invalid RDF Unicode surrogate")
        return "literal", value

    def take_triples(self):
        subject = self.take_iri()
        triples = set()
        while True:
            if self.current[1] == "a":
                self.take(value="a")
                predicate = expand("rdf:type")
            else:
                predicate = self.take_iri()
            triples.add((subject, predicate, self.take_object()))
            while self.current[1] == ",":
                self.take(value=",")
                triples.add((subject, predicate, self.take_object()))
            if self.current[1] != ";":
                break
            while self.current[1] == ";":
                self.take(value=";")
            if self.current[1] == ".":
                break
        self.take(value=".")
        return triples

    def parse(self, rdf_format):
        while self.current[0] == "directive":
            self.take("directive")
            name = self.take("qname")
            require(name.endswith(":"), "RDF @prefix needs a namespace label ending in ':'")
            namespace = absolute_iri(self.take("uri")[1:-1])
            require(name[:-1] not in self.prefixes, f"RDF duplicate @prefix {name}")
            self.prefixes[name[:-1]] = namespace
            self.take(value=".")
        require(self.prefixes, "RDF profile requires an @prefix declaration")
        parsed = {}
        if rdf_format == "turtle":
            content = set()
            while self.current[0] != "eof":
                content.update(self.take_triples())
            return content
        while self.current[0] != "eof":
            if self.current[1] == "GRAPH":
                self.take(value="GRAPH")
            name = self.take_iri()
            require(name not in parsed, f"RDF duplicate named graph {name}")
            self.take(value="{")
            statements = set()
            while self.current[1] != "}":
                statements.update(self.take_triples())
            self.take(value="}")
            if self.current[1] == ".":
                self.take(value=".")
            parsed[name] = statements
        return parsed


def parse_jsonld(text):
    document = parse_json(text)
    fields(document, "JSON-LD document", {"@graph"})
    require(isinstance(document["@graph"], list), "JSON-LD @graph must be a list")
    graphs = {}
    for graph in document["@graph"]:
        fields(graph, "JSON-LD named graph", {"@id", "@graph"})
        gid = absolute_iri(graph["@id"])
        require(gid not in graphs, f"JSON-LD duplicate named graph {gid}")
        require(isinstance(graph["@graph"], list), "JSON-LD named graph content must be a list")
        statements = set()
        for node in graph["@graph"]:
            require(isinstance(node, dict) and "@id" in node, "JSON-LD node needs an @id")
            subject = absolute_iri(node["@id"])
            for key, objects in node.items():
                if key == "@id":
                    continue
                predicate = absolute_iri(key)
                require(isinstance(objects, list) and objects, "JSON-LD property needs a list of objects")
                for obj in objects:
                    require(isinstance(obj, dict) and len(obj) == 1, "invalid JSON-LD object")
                    if "@id" in obj:
                        term = ("iri", absolute_iri(obj["@id"]))
                    else:
                        require(isinstance(obj.get("@value"), str), "JSON-LD property needs a string @value or @id")
                        term = ("literal", obj["@value"])
                    statements.add((subject, predicate, term))
        graphs[gid] = statements
    return graphs


def verify_export(text, rdf_format, expected):
    if rdf_format == "turtle":
        actual = Parser(text).parse(rdf_format)
        require(actual == set(turtle_projection(expected)), "Turtle graph membership or triples differ from records")
        return
    actual = parse_jsonld(text) if rdf_format == "jsonld" else Parser(text).parse(rdf_format)
    require(actual.keys() == expected.keys(), "export must contain exactly the four named graphs for each record")
    for graph, triples in expected.items():
        require(actual[graph] == set(triples), f"export RDF triples differ from records in graph {graph}")
