#!/usr/bin/env python3
"""Fetch, describe and verify the docling-4d model bundle (build time only).

The installed component never downloads anything. This helper runs in the
build pipeline only:

* ``fetch``    runs the pinned upstream ``download_dependencies.sh`` against the
               immutable model snapshot recorded in ``upstream.json`` and copies
               the *contents* of the resulting ``.models/`` directory (plus the
               snapshot's ``SHA256SUMS``) into a destination directory.
* ``manifest`` cross-checks a model directory against the snapshot's
               ``SHA256SUMS`` and ``models.json`` and writes the component
               manifest (``cli/models-manifest.json``) that the adapter embeds.
* ``verify``   compares a model directory with the committed component manifest
               and fails on missing, unexpected or hash-mismatched files.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "cli" / "models-manifest.json"
RECORDS = ("MODELS_NOTICE.md", "models.json", "export_record.json")
LIBERATION_FACES = 12
FONT_LICENSES = {
    "liberation": "OFL-1.1",
    "dejavu": "LicenseRef-DejaVu-Fonts",
}
PROVISIONAL_NOTE = (
    "fonts/liberation/* digests were first computed from Ubuntu's fonts-liberation 2.1.5-3 "
    "package because deb.debian.org (the pinned downloader's source) was unreachable from the "
    "authoring sandbox; the CI models job re-fetches from deb.debian.org and fails on any difference."
)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_pins(root=ROOT):
    return json.loads((Path(root) / "upstream.json").read_text(encoding="utf-8"))


def parse_sums(path):
    sums = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, name = line.split(None, 1)
        sums[name.lstrip("*").strip()] = digest.lower()
    return sums


def walk(directory):
    directory = Path(directory)
    files = []
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"symlink in model bundle: {path.relative_to(directory)}")
        if path.is_file():
            files.append(path.relative_to(directory).as_posix())
    return files


def check_snapshot_sums(directory, pins):
    sums_path = Path(directory) / "SHA256SUMS"
    if not sums_path.is_file():
        raise ValueError("SHA256SUMS is missing from the model bundle")
    digest = sha256(sums_path)
    expected = pins["models"]["sha256sums_sha256"]
    if digest != expected:
        raise ValueError(f"SHA256SUMS digest {digest} is not the pinned {expected}")
    if not pins["models"]["snapshot"].endswith("-" + digest[:12]):
        raise ValueError("snapshot identifier does not match sha256(SHA256SUMS)")
    return parse_sums(sums_path)


def describe(directory, root=ROOT):
    """Build the component manifest for ``directory`` after cross-checking it."""
    directory = Path(directory)
    pins = load_pins(root)
    sums = check_snapshot_sums(directory, pins)
    catalog = json.loads((directory / "models.json").read_text(encoding="utf-8"))
    by_path = {}
    for artifact in catalog["artifacts"]:
        for item in artifact["files"]:
            relative = item["path"]
            if not relative.startswith(".models/"):
                continue  # e.g. .pdfium/: not part of the default CPU model bundle
            by_path[relative[len(".models/"):]] = (artifact, item)
    entries = []
    problems = []
    liberation = 0
    for relative in walk(directory):
        path = directory / relative
        size = path.stat().st_size
        digest = sha256(path)
        entry = {"path": relative, "size": size, "sha256": digest}
        if relative == "SHA256SUMS":
            entry.update(license="LicenseRef-Record", source="snapshot SHA256SUMS (pinned by snapshot id)")
        elif relative in by_path:
            artifact, item = by_path[relative]
            if item["sha256"] != digest or item["size"] != size:
                problems.append(f"{relative}: does not match models.json")
            if sums.get(item["asset"]) != digest:
                problems.append(f"{relative}: does not match SHA256SUMS entry {item['asset']}")
            entry.update(license=artifact["license"], source=f"models.json artifact {artifact['id']}")
        elif relative in RECORDS or (relative.startswith("LICENSE-") and "/" not in relative):
            if sums.get(relative) != digest:
                problems.append(f"{relative}: does not match SHA256SUMS")
            entry.update(license="LicenseRef-Record", source="snapshot attribution record")
        elif relative.startswith("fonts/"):
            parts = relative.split("/")
            family = parts[1] if len(parts) == 3 else None
            if family not in FONT_LICENSES or not (parts[2] == "LICENSE" or parts[2].endswith(".ttf")):
                problems.append(f"{relative}: unexpected font file")
                continue
            if family == "liberation" and parts[2].endswith(".ttf"):
                liberation += 1
            entry.update(license=FONT_LICENSES[family], source=f"downloader --with-fonts ({family})")
        else:
            problems.append(f"{relative}: not described by models.json, SHA256SUMS or the font policy")
            continue
        entries.append(entry)
    names = {entry["path"] for entry in entries}
    for required in ("chunk/tokenizer.json", "fonts/liberation/LICENSE", "fonts/dejavu/LICENSE",
                     "fonts/dejavu/DejaVuSans.ttf", "MODELS_NOTICE.md", "models.json"):
        if required not in names:
            problems.append(f"{required}: required file missing")
    if liberation != LIBERATION_FACES:
        problems.append(f"fonts/liberation: expected {LIBERATION_FACES} faces, found {liberation}")
    if problems:
        raise ValueError("model bundle check failed:\n  " + "\n  ".join(problems))
    return {
        "schema": 1,
        "upstream": {key: pins["docling_rs"][key] for key in ("repository", "tag", "commit", "version")},
        "snapshot": {key: pins["models"][key] for key in ("snapshot", "url", "sha256sums_sha256")},
        "downloader": {"script": pins["models"]["downloader"],
                       "arguments": pins["models"]["downloader_arguments"]},
        "note": PROVISIONAL_NOTE,
        "totalSize": sum(entry["size"] for entry in entries),
        "files": entries,
    }


def verify(directory, manifest_path=MANIFEST):
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    directory = Path(directory)
    expected = {entry["path"]: entry for entry in manifest["files"]}
    actual = set(walk(directory))
    problems = [f"missing: {name}" for name in sorted(set(expected) - actual)]
    problems += [f"unexpected: {name}" for name in sorted(actual - set(expected))]
    for name in sorted(actual & set(expected)):
        path = directory / name
        size, digest = path.stat().st_size, sha256(path)
        if size != expected[name]["size"] or digest != expected[name]["sha256"]:
            problems.append(f"mismatch: {name} (expected {expected[name]['size']} bytes sha256 "
                            f"{expected[name]['sha256']}, found {size} bytes sha256 {digest})")
    if problems:
        raise ValueError("model bundle does not match " + str(manifest_path) + ":\n  " + "\n  ".join(problems))
    return {"files": len(expected), "totalSize": manifest["totalSize"], "status": "passed"}


def fetch(destination, upstream, root=ROOT):
    pins = load_pins(root)
    upstream = Path(upstream).resolve()
    script = upstream / pins["models"]["downloader"]
    if not script.is_file():
        raise ValueError(f"pinned downloader not found: {script}")
    head = subprocess.run(["git", "-C", str(upstream), "rev-parse", "HEAD"], capture_output=True, text=True)
    if head.returncode == 0 and head.stdout.strip() != pins["docling_rs"]["commit"]:
        raise ValueError("upstream checkout is not the pinned commit")
    destination = Path(destination)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError(f"destination is not empty: {destination}")
    with tempfile.TemporaryDirectory(prefix="docling-4d-models-") as scratch:
        scratch = Path(scratch)
        sums = scratch / "SHA256SUMS"
        with urllib.request.urlopen(pins["models"]["url"] + "/SHA256SUMS", timeout=120) as response:
            sums.write_bytes(response.read())
        if sha256(sums) != pins["models"]["sha256sums_sha256"]:
            raise ValueError("downloaded SHA256SUMS does not match the pinned digest")
        work = scratch / "work"
        work.mkdir()
        env = os.environ.copy()
        env.update(DOCLING_RS_MODELS_URL=pins["models"]["url"], DOCLING_RS_MODELS_VERIFY="require",
                   DOCLING_RS_MODELS_SUMS=str(sums))
        for name in ("DOCLING_RS_ASR_MODELS_URL", "DOCLING_RS_EMBED_MODELS_URL", "DOCLING_RS_NER_MODELS_URL"):
            env.pop(name, None)
        subprocess.run(["sh", str(script), *pins["models"]["downloader_arguments"]], cwd=work, env=env,
                       check=True, timeout=3600)
        models = work / ".models"
        destination.mkdir(parents=True, exist_ok=True)
        for item in models.iterdir():
            target = destination / item.name
            if item.is_dir():
                shutil.copytree(item, target, symlinks=False)
            else:
                shutil.copy2(item, target)
        shutil.copy2(sums, destination / "SHA256SUMS")
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("fetch")
    p.add_argument("--dest", type=Path, required=True)
    p.add_argument("--upstream", type=Path, default=ROOT / "upstream" / "docling.rs")
    p.add_argument("--no-verify", action="store_true", help="skip the committed-manifest comparison")
    p = sub.add_parser("manifest")
    p.add_argument("directory", type=Path)
    p.add_argument("--output", type=Path, default=MANIFEST)
    p = sub.add_parser("verify")
    p.add_argument("directory", type=Path)
    p.add_argument("--manifest", type=Path, default=MANIFEST)
    args = parser.parse_args()
    try:
        if args.command == "fetch":
            fetch(args.dest, args.upstream, args.root)
            result = {"fetched": str(args.dest)}
            if not args.no_verify:
                result.update(verify(args.dest))
        elif args.command == "manifest":
            manifest = describe(args.directory, args.root)
            args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            result = {"manifest": str(args.output), "files": len(manifest["files"]),
                      "totalSize": manifest["totalSize"]}
        else:
            result = verify(args.directory, args.manifest)
    except (ValueError, OSError, subprocess.SubprocessError, KeyError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
