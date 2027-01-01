"""Protocol tests for the docling adapter (cli/).

Two layers:

* Adapter-only tests build the adapter from ``cli/`` and need no engine: exact
  ``--version``, argument/request rejection, missing engine.
* Engine tests run real conversions through the pinned upstream engine and the
  verified model bundle. They run when either
    - ``DOCLING_4D_RESOURCES`` names an assembled component ``Resources``
      directory (the packaged adapter, engine, models and runtime are used), or
    - ``DOCLING_4D_ENGINE`` and ``DOCLING_4D_MODELS`` name a ``docling-rs``
      executable and a model bundle (plus ``DOCLING_4D_ORT`` for a runtime
      library loaded dynamically); the freshly built adapter is staged with them.
  Set ``DOCLING_4D_REQUIRE_ENGINE=1`` (CI) to make their absence a failure.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
EXE = ".exe" if os.name == "nt" else ""
PLATFORM = {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, "Linux")
VERSION = json.loads((ROOT / "template.json").read_text(encoding="utf-8"))["version"]
INVALID_ARGUMENTS = (
    b'{"protocol":1,"error":{"code":"invalid_arguments","message":'
    b'"expected --version, --capabilities or --request <request-file>"}}\n'
)


def json_line(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def selected():
    choice = os.environ.get("TEST_CLI_LANGUAGE")
    if choice == "none":
        raise unittest.SkipTest("CLI toolchains disabled by TEST_CLI_LANGUAGE=none")
    if choice not in (None, "rust"):
        raise unittest.SkipTest("TEST_CLI_LANGUAGE selects " + choice)
    missing = [tool for tool in ("cargo", "rustc") if shutil.which(tool) is None]
    if missing:
        if choice == "rust":
            raise RuntimeError("selected Rust toolchain unavailable: " + ", ".join(missing))
        raise unittest.SkipTest("unavailable toolchain: " + ", ".join(missing))


def build_adapter(scratch):
    environment = os.environ.copy()
    environment.pop("CARGO_BUILD_TARGET", None)
    environment["CARGO_TARGET_DIR"] = str(Path(scratch) / "target")
    result = subprocess.run(["cargo", "build", "--release", "--locked"], cwd=ROOT / "cli",
                            env=environment, capture_output=True, timeout=900)
    if result.returncode:
        raise RuntimeError("adapter build failed:\n" + result.stderr.decode("utf-8", "replace"))
    return Path(scratch) / "target" / "release" / ("docling" + EXE)


def link_tree(source, destination):
    """Mirror a model bundle file by file (symlinks on POSIX, hardlinks on
    Windows) so a test can replace one entry without touching the original."""
    for path in sorted(Path(source).rglob("*")):
        target = destination / path.relative_to(source)
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            try:
                os.link(path, target)
            except OSError:
                shutil.copy2(path, target)
        else:
            os.symlink(path.resolve(), target)


class Stage:
    """A component-shaped Resources tree: bin/<platform>/{docling,docling-rs}."""

    def __init__(self, root, adapter, engine=None, models=None, runtime=None, link_models=False):
        self.resources = Path(root) / "Resources with spaces é"
        self.bin = self.resources / "bin" / PLATFORM
        self.bin.mkdir(parents=True)
        self.adapter = self.bin / ("docling" + EXE)
        shutil.copy2(adapter, self.adapter)
        if engine:
            shutil.copy2(engine, self.bin / ("docling-rs" + EXE))
        if runtime:
            name = {"macOS": "libonnxruntime.dylib", "Linux": "libonnxruntime.so"}.get(PLATFORM)
            if name:
                shutil.copy2(runtime, self.bin / name)
        if models:
            if link_models:
                link_tree(models, self.resources / "models")
            elif os.name == "nt":
                shutil.copytree(models, self.resources / "models")
            else:
                os.symlink(Path(models).resolve(), self.resources / "models", target_is_directory=True)


def run(adapter, arguments, stdin=None, timeout=600):
    return subprocess.run([os.fspath(adapter), *arguments], input=stdin, capture_output=True, timeout=timeout)


class AdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        selected()
        scratch = tempfile.TemporaryDirectory(prefix="docling cli test ")
        cls.addClassCleanup(scratch.cleanup)
        cls.scratch = Path(scratch.name)
        cls.built = build_adapter(cls.scratch)
        cls.stage = Stage(cls.scratch / "noengine", cls.built)
        cls.adapter = cls.stage.adapter

    def failure(self, result, code, status):
        self.assertEqual(result.returncode, status, result)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr.endswith(b"}\n") and result.stderr.count(b"\n") == 1, result.stderr)
        payload = json.loads(result.stderr)
        self.assertEqual(payload["protocol"], 1)
        self.assertEqual(payload["error"]["code"], code, payload)
        return payload["error"]

    def request(self, body, name="request.json"):
        path = self.scratch / name
        path.write_text(json.dumps(body) if not isinstance(body, str) else body, encoding="utf-8")
        return path

    def test_version_is_exact(self):
        result = run(self.adapter, ["--version"])
        # Literal on purpose: combined Build rewrites it with the other surfaces.
        expected = b'{"protocol":1,"version":"21.0.0"}\n'
        self.assertEqual(json.loads(expected)["version"], VERSION)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b""))

    def test_invalid_arguments(self):
        for arguments in ([], [""], ["--request"], ["--request", ""], ["--version", "x"], ["--raw-args", "--to"],
                          ["--capabilities", "--version"], ["convert", "a.pdf"], ["--help"]):
            with self.subTest(arguments=arguments):
                result = run(self.adapter, arguments)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (2, b"", INVALID_ARGUMENTS))

    def test_request_file_errors(self):
        self.failure(run(self.adapter, ["--request", str(self.scratch / "missing.json")]), "invalid_request", 2)
        self.failure(run(self.adapter, ["--request", str(self.request("{not json"))]), "invalid_request", 2)
        error = self.failure(run(self.adapter, ["--request", str(self.request(
            {"protocol": 1, "operation": "convert", "input": {"kind": "file", "path": str(FIXTURES / "notes.md")},
             "output": {"format": "md", "path": str(self.scratch / "o.md")}, "bogus": 1}))]), "invalid_request", 2)
        self.assertEqual(error["details"]["field"], "bogus")
        error = self.failure(run(self.adapter, ["--request", str(self.request(
            {"protocol": 1, "operation": "convert", "input": {"kind": "file", "path": str(FIXTURES / "notes.md")},
             "output": {"format": "md", "path": str(self.scratch / "o.md")},
             "options": {"strict": True, "rawArgs": "--fetch-images"}}))]), "invalid_options", 2)
        self.assertEqual(error["details"]["field"], "options.rawArgs")
        error = self.failure(run(self.adapter, ["--request", str(self.request(
            {"protocol": 1, "operation": "convert", "input": {"kind": "file", "path": str(FIXTURES / "notes.md")},
             "output": {"format": "html", "path": str(self.scratch / "o.html")}}))]), "unsupported_output", 2)
        self.assertEqual(error["details"]["value"], "html")

    def test_missing_engine(self):
        self.failure(run(self.adapter, ["--capabilities"]), "missing_binary", 1)
        self.failure(run(self.adapter, ["--request", str(self.request(
            {"protocol": 1, "operation": "convert", "input": {"kind": "file", "path": str(FIXTURES / "notes.md")},
             "output": {"format": "md", "path": str(self.scratch / "o.md")}}))]), "missing_binary", 1)


def engine_sources():
    resources = os.environ.get("DOCLING_4D_RESOURCES")
    if resources:
        resources = Path(resources)
        bin_dir = resources / "bin" / PLATFORM
        runtime = bin_dir / ("libonnxruntime.dylib" if PLATFORM == "macOS" else "libonnxruntime.so")
        return {"adapter": bin_dir / ("docling" + EXE), "engine": bin_dir / ("docling-rs" + EXE),
                "models": resources / "models", "runtime": runtime if runtime.is_file() else None,
                "packaged": True}
    engine, models = os.environ.get("DOCLING_4D_ENGINE"), os.environ.get("DOCLING_4D_MODELS")
    if engine and models:
        return {"adapter": None, "engine": Path(engine), "models": Path(models),
                "runtime": Path(os.environ["DOCLING_4D_ORT"]) if os.environ.get("DOCLING_4D_ORT") else None,
                "packaged": False}
    if os.environ.get("DOCLING_4D_REQUIRE_ENGINE") == "1":
        raise RuntimeError("engine tests are required but DOCLING_4D_RESOURCES/DOCLING_4D_ENGINE are unset")
    raise unittest.SkipTest("set DOCLING_4D_RESOURCES or DOCLING_4D_ENGINE + DOCLING_4D_MODELS for engine tests")


class EngineTests(unittest.TestCase):
    """Real conversions through the pinned engine and verified models."""

    @classmethod
    def setUpClass(cls):
        sources = engine_sources()
        scratch = tempfile.TemporaryDirectory(prefix="docling engine test ")
        cls.addClassCleanup(scratch.cleanup)
        cls.scratch = Path(scratch.name)
        cls.sources = sources
        if sources["packaged"]:
            cls.adapter = sources["adapter"]
            adapter_source = sources["adapter"]
        else:
            selected()
            adapter_source = build_adapter(cls.scratch)
            cls.adapter = Stage(cls.scratch / "stage", adapter_source, sources["engine"], sources["models"],
                                sources["runtime"]).adapter
        cls.adapter_source = adapter_source
        cls.counter = 0

    def work(self):
        type(self).counter += 1
        directory = self.scratch / f"job {self.counter} 'q' ü"
        directory.mkdir()
        return directory

    def convert(self, source, fmt="md", options=None, stdin=None, filename=None, extra_input=None):
        job = self.work()
        output = job / ("result." + {"chunks": "chunks.json"}.get(fmt, fmt))
        if stdin is None:
            source_input = {"kind": "file", "path": str(source)}
        else:
            source_input = {"kind": "stdin", "filename": filename}
        source_input.update(extra_input or {})
        body = {"protocol": 1, "operation": "convert", "input": source_input,
                "output": {"format": fmt, "path": str(output)}, "options": options or {},
                "control": {"timeoutMs": 600000, "cancelPath": str(job / "cancel")}}
        request = job / "request.json"
        request.write_text(json.dumps(body), encoding="utf-8")
        return run(self.adapter, ["--request", str(request)], stdin=stdin), output

    def success(self, result, output, fmt):
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(result.stdout.count(b"\n"), 1)
        payload = json.loads(result.stdout)
        self.assertEqual(payload, {"protocol": 1, "value": {"format": fmt, "outputPath": str(output),
                                                             "upstreamVersion": "2.94.2"}})
        self.assertTrue(output.is_file())
        return output

    def test_capabilities(self):
        result = run(self.adapter, ["--capabilities"])
        self.assertEqual(result.returncode, 0, result)
        value = json.loads(result.stdout)["value"]
        self.assertEqual(value["componentVersion"], VERSION)
        self.assertEqual(value["upstreamVersion"], "2.94.2")
        self.assertEqual(value["outputFormats"], ["md", "json", "chunks", "dclx"])
        self.assertIn("chunking", value["upstreamFeatures"])
        for fmt in ("pdf", "docx", "xlsx", "pptx", "html", "md", "wav", "dclx", "png"):
            self.assertIn(fmt, value["inputFormats"])
        for fmt in ("mp4", "mov", "zip"):
            self.assertNotIn(fmt, value["inputFormats"])
            self.assertIn(fmt, value["excludedInputFormats"])
        self.assertEqual(value["features"], {"cpu": True, "ocr": True, "chunking": True, "audio": True, "batch": True})
        self.assertTrue(value["resources"]["models"]["complete"])

    def test_pdf_to_every_format(self):
        for fmt in ("md", "json", "chunks", "dclx"):
            with self.subTest(fmt=fmt):
                result, output = self.convert(FIXTURES / "table.pdf", fmt)
                self.success(result, output, fmt)
                data = output.read_bytes()
                if fmt == "md":
                    self.assertIn("|", data.decode("utf-8"))  # TableFormer table
                elif fmt == "json":
                    document = json.loads(data)
                    self.assertEqual(document.get("schema_name"), "DoclingDocument")
                    self.assertTrue(document.get("tables"))
                elif fmt == "chunks":
                    chunks = json.loads(data)
                    self.assertEqual(sorted(chunks), ["hierarchical", "hybrid"])
                    for record in chunks["hybrid"]:
                        self.assertEqual(sorted(record), ["contextualize", "doc_items", "headings", "text"])
                else:
                    self.assertEqual(data[:2], b"PK")
                    with zipfile.ZipFile(output) as archive:
                        names = set(archive.namelist())
                    self.assertTrue({"[Content_Types].xml", "_rels/.rels", "document.xml"} <= names)

    def test_dclx_reimport(self):
        result, dclx = self.convert(FIXTURES / "table.pdf", "dclx")
        self.success(result, dclx, "dclx")
        for fmt in ("md", "json", "chunks"):
            with self.subTest(fmt=fmt):
                result, output = self.convert(dclx, fmt)
                self.success(result, output, fmt)

    def test_ocr_and_options(self):
        result, output = self.convert(FIXTURES / "scanned.pdf")
        self.success(result, output, "md")
        self.assertIn("Docling", output.read_text(encoding="utf-8"))
        for options in ({"ocr": False}, {"textLayerOnly": True}, {"tableFormer": False}, {"pages": "1"},
                        {"ocrLang": "ch"}, {"images": "embedded"}, {"strict": True}):
            with self.subTest(options=options):
                result, output = self.convert(FIXTURES / "table.pdf", "md", options)
                self.success(result, output, "md")

    def test_chunkers(self):
        result, output = self.convert(FIXTURES / "table.pdf", "chunks", {"chunker": "hierarchical"})
        self.assertEqual(list(json.loads(self.success(result, output, "chunks").read_bytes())), ["hierarchical"])
        result, output = self.convert(FIXTURES / "headers.docx", "chunks", {"chunker": "hybrid", "chunkMaxTokens": 64})
        self.assertEqual(list(json.loads(self.success(result, output, "chunks").read_bytes())), ["hybrid"])

    def test_declarative_and_audio_inputs(self):
        for name, needle in (("headers.docx", "Section"), ("sheet.xlsx", "merged"), ("slides.pptx", "|"),
                             ("page.html", "Title"), ("notes.md", "Notes"), ("speech.wav", "Shakespeare")):
            with self.subTest(name=name):
                result, output = self.convert(FIXTURES / name)
                self.assertIn(needle, self.success(result, output, "md").read_text(encoding="utf-8"))

    def test_stdin_blob_and_text(self):
        data = (FIXTURES / "headers.docx").read_bytes()
        result, output = self.convert(None, stdin=data, filename="Report Ü.DOCX")
        self.assertIn("Section", self.success(result, output, "md").read_text(encoding="utf-8"))
        text = "# Héllo\n\nUnicode text 世界\n".encode("utf-8")
        result, output = self.convert(None, stdin=text, filename="notes.md")
        self.assertIn("世界", self.success(result, output, "md").read_text(encoding="utf-8"))
        result, output = self.convert(None, stdin=(FIXTURES / "table.pdf").read_bytes(), filename="blob",
                                      extra_input={"from": "pdf"})
        self.success(result, output, "md")
        result, output = self.convert(None, stdin=(FIXTURES / "table.pdf").read_bytes(), filename="blob",
                                      extra_input={"mimeType": "application/pdf"})
        self.success(result, output, "md")
        result, _ = self.convert(None, stdin=data, filename="blob")
        self.assertEqual(json.loads(result.stderr)["error"]["code"], "invalid_input")
        result, _ = self.convert(None, stdin=data, filename="clip.mp4")
        self.assertEqual(json.loads(result.stderr)["error"]["code"], "unsupported_input")
        result, _ = self.convert(None, stdin=data, filename="data.unknownext")
        self.assertEqual(json.loads(result.stderr)["error"]["code"], "unsupported_input")

    def test_failures_are_structured(self):
        for name in ("corrupt.pdf", "encrypted.pdf"):
            with self.subTest(name=name):
                result, output = self.convert(FIXTURES / name)
                self.assertEqual((result.returncode, result.stdout), (1, b""))
                error = json.loads(result.stderr)["error"]
                self.assertEqual(error["code"], "conversion_failed")
                self.assertEqual(error["details"]["upstreamExitCode"], 1)
                self.assertTrue(error["details"]["upstreamStderr"])
                self.assertFalse(output.exists())

    def test_warnings_are_not_failure(self):
        result, output = self.convert(FIXTURES / "table.pdf")
        self.success(result, output, "md")
        self.assertTrue(result.stderr)  # upstream progress/diagnostics forwarded verbatim

    def test_batch_files_and_folder(self):
        job = self.work()
        out = job / "out"
        out.mkdir()
        inputs = [FIXTURES / "table.pdf", FIXTURES / "headers.docx", FIXTURES / "notes.md"]
        body = {"protocol": 1, "operation": "batch", "input": {"kind": "files", "paths": [str(p) for p in inputs]},
                "output": {"format": "md", "directory": str(out)}}
        (job / "r.json").write_text(json.dumps(body), encoding="utf-8")
        result = run(self.adapter, ["--request", str(job / "r.json")])
        self.assertEqual(result.returncode, 0, result)
        value = json.loads(result.stdout)["value"]
        self.assertEqual([o["inputPath"] for o in value["outputs"]], [str(p) for p in inputs])
        self.assertEqual([o["outputPath"] for o in value["outputs"]],
                         [str(out / "table.md"), str(out / "headers.md"), str(out / "notes.md")])
        tree = job / "tree"
        (tree / "sub dir").mkdir(parents=True)
        shutil.copy2(FIXTURES / "headers.docx", tree / "a.docx")
        shutil.copy2(FIXTURES / "page.html", tree / "sub dir" / "b.html")
        out2 = job / "out2"
        out2.mkdir()
        body = {"protocol": 1, "operation": "batch", "input": {"kind": "folder", "path": str(tree)},
                "output": {"format": "json", "directory": str(out2)}}
        (job / "f.json").write_text(json.dumps(body), encoding="utf-8")
        result = run(self.adapter, ["--request", str(job / "f.json")])
        self.assertEqual(result.returncode, 0, result)
        outputs = {o["outputPath"] for o in json.loads(result.stdout)["value"]["outputs"]}
        self.assertEqual(outputs, {str(out2 / "a.json"), str(out2 / "sub dir" / "b.json")})
        bad = job / "bad"
        bad.mkdir()
        body = {"protocol": 1, "operation": "batch",
                "input": {"kind": "files", "paths": [str(FIXTURES / "notes.md"), str(FIXTURES / "corrupt.pdf")]},
                "output": {"format": "md", "directory": str(bad)}}
        (job / "b.json").write_text(json.dumps(body), encoding="utf-8")
        result = run(self.adapter, ["--request", str(job / "b.json")])
        self.assertEqual((result.returncode, result.stdout), (1, b""))
        error = json.loads(result.stderr)["error"]
        self.assertEqual(error["code"], "batch_failed")
        self.assertTrue(error["details"]["failures"])

    def test_model_verification_fails_closed(self):
        stage = Stage(self.work() / "corrupt", self.adapter_source, self.sources["engine"], self.sources["models"],
                      self.sources["runtime"], link_models=True)
        tokenizer = stage.resources / "models" / "chunk" / "tokenizer.json"
        original = tokenizer.read_bytes()
        tokenizer.unlink()
        job = self.work()
        body = {"protocol": 1, "operation": "convert", "input": {"kind": "file", "path": str(FIXTURES / "notes.md")},
                "output": {"format": "md", "path": str(job / "o.md")}}
        (job / "r.json").write_text(json.dumps(body), encoding="utf-8")
        result = run(stage.adapter, ["--request", str(job / "r.json")])
        error = json.loads(result.stderr)["error"]
        self.assertEqual((result.returncode, error["code"]), (1, "missing_models"))
        self.assertIn("chunk/tokenizer.json", error["details"]["missing"])
        tokenizer.write_bytes(original[:-1] + b" ")
        result = run(stage.adapter, ["--request", str(job / "r.json")])
        error = json.loads(result.stderr)["error"]
        self.assertEqual((result.returncode, error["code"]), (1, "models_corrupt"))
        tokenizer.write_bytes(original)
        (stage.resources / "models" / "extra.onnx").write_bytes(b"x")
        result = run(stage.adapter, ["--request", str(job / "r.json")])
        self.assertEqual(json.loads(result.stderr)["error"]["code"], "models_corrupt")


if __name__ == "__main__":
    unittest.main()
