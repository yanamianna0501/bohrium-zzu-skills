"""Inventory the actual target, starting presentation and textual sources."""

import argparse
from pathlib import Path
import sys
from zipfile import BadZipFile
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
from pptx_structure import Package, template_inventory
from template_common import InputError, environment, file_hash, text_pages, write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path)
    parser.add_argument("--starting-deck", type=Path)
    parser.add_argument("--source", type=Path, action="append", default=[])
    parser.add_argument("--resources", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    inventory = {"environment": environment(args.resources), "sources": [], "issues": []}
    for field, path in (("target", args.template), ("starting_deck", args.starting_deck)):
        if path is None:
            continue
        try:
            with Package(path) as package:
                inventory[field] = {"file": path.name, "sha256": file_hash(path),
                                    **template_inventory(package)}
        except (OSError, ValueError, KeyError, BadZipFile, ET.ParseError) as exc:
            inventory["issues"].append({"file": path.name, "reason": str(exc)})
    for source in args.source:
        try:
            pages, engine = text_pages(source)
            inventory["sources"].append({"file": source.name, "sha256": file_hash(source),
                                         "extractor": engine,
                                         "pages": [{"page": i, "text": page, "text_available": bool(page.strip())}
                                                   for i, page in enumerate(pages, 1)]})
        except (OSError, ValueError) as exc:
            inventory["issues"].append({"file": source.name, "reason": str(exc)})
    inventory["status"] = "partial" if inventory["issues"] else "success"
    write_json(args.output, inventory)
    print(f"inspect: {inventory['status']} ({len(inventory['issues'])} input issues)")
    return 1 if inventory["issues"] else 0


if __name__ == "__main__":
    sys.exit(main())
