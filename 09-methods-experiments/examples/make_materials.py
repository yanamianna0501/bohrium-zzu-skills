#!/usr/bin/env python3
"""Materialize synthetic experiment materials including run.log in a working directory."""

import argparse
from pathlib import Path
import shutil

EXAMPLES = Path(__file__).resolve().parent
MATERIALS = EXAMPLES / "materials"


def prepare_materials(destination):
    """Copy synthetic materials into destination and restore run.log from run_log_fixture.txt."""
    dest = Path(destination)
    dest.mkdir(parents=True, exist_ok=True)
    for item in MATERIALS.iterdir():
        if item.is_file():
            shutil.copyfile(item, dest / item.name)
    shutil.copyfile(EXAMPLES / "run_log_fixture.txt", dest / "run.log")
    return dest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    prepare_materials(args.output_dir)


if __name__ == "__main__":
    main()
