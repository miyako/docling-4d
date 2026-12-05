#!/usr/bin/env python3
"""Run every tests/cli-contract.json vector (build and component stages)
against an assembled component Resources (or Resources/bin) directory: the packaged adapter
beside its engine, runtime and verified model bundle."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_cli import smoke_test  # noqa: E402
from ci_config import ROOT, load_config  # noqa: E402

PLATFORMS = {"darwin": ("macOS", ""), "win32": ("Windows", ".exe"), "linux": ("Linux", "")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--resources", type=Path, required=True)
    parser.add_argument("--prefix", nargs="*", default=[], help="e.g. arch -x86_64 for the Intel slice")
    args = parser.parse_args()
    config = load_config(args.root, initialized=True)
    platform, suffix = PLATFORMS[sys.platform]
    # Accept the component Resources folder or its bin/ folder (what
    # `ci_config.py assemble` reports as its `resources` output).
    bin_dir = args.resources if args.resources.name == "bin" else args.resources / "bin"
    adapter = bin_dir / platform / (config["cli"] + suffix)
    try:
        smoke_test(adapter, config["version"], args.root / "tests/cli-contract.json", prefix=tuple(args.prefix),
                   stage="component", fixtures=args.root / "tests/fixtures")
    except (ValueError, OSError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}))
        return 1
    print(json.dumps({"status": "passed", "adapter": str(adapter)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
