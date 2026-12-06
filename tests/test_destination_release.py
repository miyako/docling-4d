"""Version bumps of this initialized destination's own surfaces.

The fresh-template release suites (test_bump_release, test_release_source)
initialize a disposable copy of the uninitialized template and skip here,
because the initializer removed cli-starters/. This suite exercises the same
bounded version plan against a disposable copy of the actual docling-4d
sources, so the Rust adapter, contracts, host fixture and docs stay bumpable.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bump_release  # noqa: E402

CONFIG = json.loads((ROOT / "template.json").read_text(encoding="utf-8"))
REPOSITORY = "miyako/" + str(CONFIG.get("repository"))


@unittest.skipUnless(CONFIG.get("initialized"), "destination release tests need an initialized destination")
class DestinationReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="destination release ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for name in ("component", "cli", "tests/host", ".github/workflows", "scripts", "tooling"):
            shutil.copytree(ROOT / name, self.root / name,
                            ignore=shutil.ignore_patterns("target", "__pycache__"))
        for name in ("template.json", "package.json", "README.md", "release-policy.json",
                     "workflow-contract.json", "tests/test_cli.py", "tests/cli-contract.json"):
            shutil.copy2(ROOT / name, self.root / name)
        self.git("init", "-q", "--initial-branch=main")
        self.git("config", "user.name", "Destination release fixture")
        self.git("config", "user.email", "destination-fixture@example.invalid")
        self.git("remote", "add", "origin", "https://github.com/" + REPOSITORY + ".git")
        self.git("add", "--", ".")
        self.git("commit", "-q", "-m", "fixture")
        environment = patch.dict(os.environ, {"GITHUB_REPOSITORY": REPOSITORY})
        environment.start()
        self.addCleanup(environment.stop)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True,
                              text=True, encoding="utf-8").stdout.strip()

    def test_current_surfaces_are_synchronized(self):
        _, updates = bump_release.plan(self.root, CONFIG["version"], REPOSITORY)
        self.assertEqual(updates, {})

    def test_bump_rewrites_every_destination_surface_and_nothing_else(self):
        old = CONFIG["version"]
        new = bump_release.next_version(self.root, "patch", REPOSITORY, tags=[])["version"]
        self.assertNotEqual(new, old)
        result = bump_release.apply(self.root, new, REPOSITORY, stage=True)
        changed = set(result["changed_paths"])
        self.assertTrue({"template.json", "package.json", "cli/Cargo.toml", "cli/Cargo.lock",
                         "tests/test_cli.py"} <= changed, changed)
        self.assertEqual(set(self.git("diff", "--cached", "--name-only").splitlines()), changed)
        cargo = (self.root / "cli/Cargo.toml").read_text(encoding="utf-8")
        package = re.search(r"(?ms)^\[package\].*?(?=^\[|\Z)", cargo)[0]
        self.assertIn(f'version = "{new}"', package)
        self.assertIn(f'"version":"{new}"', (self.root / "tests/test_cli.py").read_text(encoding="utf-8"))
        self.assertEqual(bump_release.plan(self.root, new, REPOSITORY)[1], {})
        self.assertEqual(bump_release.apply(self.root, new, REPOSITORY)["changed_paths"], [])

    def test_upstream_pin_is_never_a_version_surface(self):
        result = bump_release.apply(self.root, "9.8.7", REPOSITORY)
        self.assertNotIn("cli/src/protocol.rs", result["changed_paths"])
        protocol = (self.root / "cli/src/protocol.rs").read_text(encoding="utf-8")
        self.assertIn('UPSTREAM_VERSION: &str = "2.94.2"', protocol)
        cargo = (self.root / "cli/Cargo.toml").read_text(encoding="utf-8")
        self.assertNotIn('"9.8.7"', cargo.split("[dependencies]", 1)[1])
