#!/usr/bin/env python3
"""Third-party Rust notices for the bundled adapter and docling-rs engine.

    python3 scripts/licenses.py --root . generate   # writes the notices file
    python3 scripts/licenses.py --root . check      # fails when it is stale

The redistributed crate set is every package reachable through normal
(non-dev) dependency edges from the adapter (`cli/`) and from the engine's
`docling-cli` package in the pinned upstream workspace, resolved with
`cargo metadata --locked` for each release target triple. Cargo unifies
features across the upstream workspace, so the set can include a few crates
the engine binary does not link: a superset is the safe direction for
notices. For every crate the license expression, repository and the full
text of each LICENSE/COPYING/NOTICE/COPYRIGHT file shipped in its source are
recorded; identical texts are written once.

This is a deterministic redistribution aid, not a legal audit. Notices that
are not Rust crates (ONNX Runtime, models, fonts, the Rust standard library)
are handled by docling_assets.py and Resources/licenses/README.md.

The recorded ``cli/Cargo.lock`` digest masks the adapter's own package
version line: release bumps rewrite it without touching the dependency
graph, so it must not invalidate the notices. Any other lockfile change
still changes the digest.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = Path("Resources/licenses/THIRD-PARTY-RUST.md")
TRIPLES = ("aarch64-apple-darwin", "x86_64-apple-darwin", "x86_64-pc-windows-msvc")
NOTICE = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE|COPYRIGHT|UNLICENSE)([-._].*)?$", re.IGNORECASE)


def metadata(workspace, triple):
    result = subprocess.run(
        ["cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", triple],
        cwd=workspace, capture_output=True, text=True, check=False, timeout=1800)
    if result.returncode:
        raise ValueError(f"cargo metadata failed in {workspace} for {triple}:\n{result.stderr.strip()}")
    return json.loads(result.stdout)


def reachable(meta, root_name):
    packages = {package["id"]: package for package in meta["packages"]}
    roots = [pid for pid in meta["workspace_members"] if packages[pid]["name"] == root_name]
    if len(roots) != 1:
        raise ValueError(f"workspace has no single {root_name} package")
    nodes = {node["id"]: node for node in meta["resolve"]["nodes"]}
    seen, stack = set(), list(roots)
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        for dep in nodes[current]["deps"]:
            kinds = {kind["kind"] for kind in dep["dep_kinds"]}
            if kinds - {"dev"}:
                stack.append(dep["pkg"])
    return {pid: packages[pid] for pid in seen}


def adapter_name(root):
    return json.loads((root / "template.json").read_text(encoding="utf-8"))["cli"]


def lock_digest(root, name):
    """SHA-256 of cli/Cargo.lock with the adapter's own package version masked."""
    text = (root / "cli/Cargo.lock").read_text(encoding="utf-8")
    pattern = re.compile(r'(?m)^\[\[package\]\]\r?\nname\s*=\s*"' + re.escape(name)
                         + r'"\r?\nversion\s*=\s*"[^"]*"')
    masked, count = pattern.subn('[[package]]\nname = "' + name + '"\nversion = "masked"', text)
    if count != 1:
        raise ValueError(f"expected exactly one {name} package in cli/Cargo.lock")
    return hashlib.sha256(masked.encode("utf-8")).hexdigest()


def crates(root):
    upstream = json.loads((root / "upstream.json").read_text(encoding="utf-8"))
    engine = root / upstream["docling_rs"]["submodule"]
    adapter = adapter_name(root)
    found = {}
    for workspace, name in ((root / "cli", adapter), (engine, upstream["docling_rs"]["cargo_package"])):
        for triple in TRIPLES:
            for package in reachable(metadata(workspace, triple), name).values():
                if package["source"] is None:
                    continue  # workspace members: the adapter (this repository) and docling.rs itself
                found[(package["name"], package["version"])] = package
    return [found[key] for key in sorted(found)]


def notice_files(package):
    directory = Path(package["manifest_path"]).parent
    files = sorted(path for path in directory.iterdir() if path.is_file() and NOTICE.match(path.name))
    return [(path.name, path.read_text(encoding="utf-8", errors="replace").strip()) for path in files]


def render(root):
    packages = crates(root)
    texts, rows = {}, []
    for package in packages:
        refs = []
        for name, text in notice_files(package):
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
            texts.setdefault(digest, text)
            refs.append(f"[{name}](#text-{digest})")
        license_id = package.get("license") or ("see " + package["license_file"] if package.get("license_file") else "UNSPECIFIED")
        rows.append(f"| {package['name']} | {package['version']} | {license_id} | "
                    f"{package.get('repository') or ''} | {', '.join(refs) or '**no license file in crate source**'} |")
    locks = {
        "cli/Cargo.lock": lock_digest(root, adapter_name(root)),
        "upstream Cargo.lock": hashlib.sha256(
            (root / json.loads((root / "upstream.json").read_text())["docling_rs"]["submodule"] / "Cargo.lock").read_bytes()).hexdigest(),
    }
    lines = [
        "# Third-party Rust crates",
        "",
        "Generated by `scripts/licenses.py` from the locked dependency graphs of the",
        "bundled `docling` adapter and the pinned `docling-rs` engine for",
        ", ".join(f"`{t}`" for t in TRIPLES) + ". Do not edit by hand.",
        "",
        *[f"- {name} SHA-256: `{digest}`" for name, digest in locks.items()],
        f"- crates: {len(packages)}",
        "",
        "| Crate | Version | License | Repository | License texts |",
        "|---|---|---|---|---|",
        *rows,
        "",
        "## License texts",
        "",
    ]
    for digest in sorted(texts):
        lines += [f'<a id="text-{digest}"></a>', f"### text-{digest}", "", "```text", texts[digest].replace("```", "'''"), "```", ""]
    return "\n".join(lines)


def target(root):
    config = json.loads((root / "template.json").read_text(encoding="utf-8"))
    return root / "component" / config["repository"] / OUTPUT


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("command", choices=("generate", "check"))
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        content = render(root)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"licenses: {error}", file=sys.stderr)
        return 1
    path = target(root)
    if args.command == "generate":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(path)
        return 0
    if not path.is_file() or path.read_text(encoding="utf-8") != content:
        print(f"licenses: {path} is stale; run scripts/licenses.py generate", file=sys.stderr)
        return 1
    print("third-party Rust notices are current")
    return 0


if __name__ == "__main__":
    sys.exit(main())
