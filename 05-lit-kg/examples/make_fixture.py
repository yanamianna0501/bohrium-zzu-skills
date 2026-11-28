#!/usr/bin/env python3
"""Materialize synthetic literature-KG corpus fixtures in a working directory."""

import argparse
from pathlib import Path
import shutil

EXAMPLES = Path(__file__).resolve().parent
INPUT_NAMES = (
    "case.json",
    "task.md",
    "corpus-manifest.json",
    "material.json",
    "primary-material.json",
    "secondary-material.json",
)


def prepare_inputs(destination):
    """Copy synthetic inputs into destination and restore secondary-publisher.xml."""
    dest = Path(destination)
    dest.mkdir(parents=True, exist_ok=True)
    for name in INPUT_NAMES:
        shutil.copyfile(EXAMPLES / name, dest / name)
    shutil.copyfile(EXAMPLES / "secondary_publisher_xml.txt", dest / "secondary-publisher.xml")
    return dest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    prepare_inputs(args.output_dir)


if __name__ == "__main__":
    main()
