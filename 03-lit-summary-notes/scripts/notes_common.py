"""Shared evidence and comparison rules."""

import hashlib
import json
import math
import re
import sys
import unicodedata
from decimal import Decimal


FIELDS = ("research_question", "data_sample", "methods_conditions", "main_findings", "limitations")
TERM_ALIASES = {
    "root mean square error": ("root mean squared error", "RMSE", "均方根误差"),
    "mean absolute error": ("MAE", "平均绝对误差"),
    "confidence interval": ("CI", "置信区间"),
    "area under the roc curve": ("AUROC", "ROC AUC", "ROC曲线下面积"),
}
FIGURE = re.compile(
    r"(?P<kind>\bfig(?:ure)?s?\.?|\btables?|图|表)"
    r"\s*(?:\*\*)?\s*(?P<label>[A-Z]?\d+(?:[.-]\d+)*[a-z]?)(?![\da-z])", re.I
)
NUMBER = re.compile(
    r"(?<![A-Za-z0-9_.,])[-+−]?(?:\d{1,3}(?:,\d{3})+|\d+|(?=\.\d))"
    r"(?:\.\d+)?(?:[eE][-+−]?\d+)?(?:\s*(?:%|‰))?(?!\d)"
)


def squash(value):
    """Preserve case and punctuation while matching Unicode and layout whitespace."""
    return " ".join(unicodedata.normalize("NFKC", value).split())


def key(value):
    return squash(value).casefold()


def term_key(value):
    return key(re.sub(r"[-‐‑–]", " ", value))


def alias_index(definitions):
    aliases = {}
    explicit = {}
    for canonical, variants in TERM_ALIASES.items():
        for variant in (canonical, *variants):
            aliases[term_key(variant)] = canonical
    for item in definitions:
        long_form = term_key(item["canonical"])
        explicit.setdefault(term_key(item["alias"]), set()).add(aliases.get(long_form, long_form))
    for short_form, meanings in explicit.items():
        if len(meanings) == 1:
            aliases[short_form] = next(iter(meanings))
        else:
            aliases.pop(short_form, None)
    ambiguous = {alias for alias, meanings in explicit.items() if len(meanings) > 1}
    return aliases, ambiguous


def figure_id(match):
    label = match["label"].lower()
    return ("table:" if match["kind"].lower().startswith(("table", "表")) else "fig:") + label


def numbers(value, quote=None):
    text = squash(value)
    no_figure_labels = FIGURE.sub(lambda match: " " * len(match[0]), text)
    found = set()
    for match in NUMBER.finditer(no_figure_labels):
        if quote is not None:
            # A quote must contain the whole source token, including its sign and percent unit.
            first = max(0, match.end() - len(quote))
            last = match.start() + len(quote)
            if first > match.start() or text.find(quote, first, last) < 0:
                continue
        token = re.sub(r"[\s,]", "", match[0]).replace("−", "-")
        unit = token[-1] if token.endswith(("%", "‰")) else ""
        amount = Decimal(token[:-1] if unit else token)
        found.add((amount, unit))
    return found


def load_json(path):
    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    def unique_keys(pairs):
        obj = {}
        for name, value in pairs:
            if name in obj:
                raise ValueError(f"Duplicate JSON member: {name}")
            obj[name] = value
        return obj

    def finite_float(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("JSON number exceeds the supported range.")
        return parsed

    with path.open(encoding="utf-8-sig") as handle:
        data = json.load(handle, parse_float=finite_float, parse_constant=reject_constant,
                         object_pairs_hook=unique_keys)
    # Escaped lone surrogates can pass json.load but cannot be output as UTF-8.
    json.dumps(data, ensure_ascii=False).encode("utf-8")
    return data


def source_digest(path):
    try:
        if not path.is_file():
            return None
        with path.open("rb") as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def write_json(path, data):
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if path is None:
        sys.stdout.buffer.write(text.encode("utf-8"))
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
