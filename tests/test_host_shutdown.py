import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/host-lifecycle"


@unittest.skipUnless(sys.platform == "darwin" and os.environ.get("TOOL4D_INTEGRATION"),
                     "requires macOS and TOOL4D_INTEGRATION")
class ShutdownIntegrationTests(unittest.TestCase):
    def run_shutdown(self, failure):
        with tempfile.TemporaryDirectory(prefix="docling shutdown ") as directory:
            run = Path(directory)
            host = run / "Host"
            shutil.copytree(ROOT / "tests/host", host)
            (host / "environment4d.json").unlink()
            component = host / "Components/docling-4d.4dbase"
            shutil.copytree(ROOT / "component/docling-4d", component,
                            ignore=shutil.ignore_patterns("DerivedData", "userPreferences.*"))
            methods = host / "Project/Sources/Methods"
            shutil.copy2(FIXTURE / "Smoke.4dm", methods / "Smoke.4dm")
            shutil.copy2(FIXTURE / "Host_probeDone.4dm", methods / "Host_probeDone.4dm")
            binary = component / "Resources/bin/macOS/docling"
            binary.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["cc", str(FIXTURE / "adapter.c"), "-o", str(binary)], check=True)
            status = run / "status.json"
            pid_path = run / "pid"
            callback = run / "callback.json"
            request = run / "request.json"
            request.write_text(json.dumps({
                "status": str(status), "pidFile": str(pid_path), "callback": str(callback),
                "source": str(ROOT / "tests/fixtures/notes.md"), "failure": failure,
            }), encoding="utf-8")
            try:
                subprocess.run([os.environ["TOOL4D_INTEGRATION"],
                                str(host / "Project/Host.4DProject"),
                                "--startup-method=Smoke", "--dataless",
                                "--user-param=" + str(request)],
                               check=True, timeout=50, capture_output=True, text=True)
                report = json.loads(status.read_text(encoding="utf-8"))
                self.assertEqual(report["success"], not failure)
                self.assertEqual(report["finished"], not failure)
                if failure:
                    self.assertEqual(report["phase"], "intentional missing file")
                    self.assertTrue(any(error.get("errCode") == 600
                                        and "nonexistent-docling-shutdown-probe" in error.get("message", "")
                                        for error in report["errors"]))
                self.assertEqual(report["shutdown"], {"ok": True, "cancelled": 1, "forced": 0})
                result = json.loads(callback.read_text(encoding="utf-8"))
                self.assertEqual(result["count"], 1)
                self.assertEqual(result["result"]["error"]["code"], "cancelled")
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(pid_path.read_text()), 0)
            finally:
                if pid_path.exists():
                    pid = int(pid_path.read_text())
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        pass
                    else:
                        os.kill(pid, signal.SIGTERM)

    def test_normal_exit_drains_active_job(self):
        self.run_shutdown(False)

    def test_unexpected_error_preserves_failure_and_drains_active_job(self):
        self.run_shutdown(True)


if __name__ == "__main__":
    unittest.main()
