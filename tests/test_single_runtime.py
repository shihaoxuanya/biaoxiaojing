"""Exercise an extracted single-file build with its own isolated interpreter.

Run python -B tests/test_single_runtime.py <extracted-root> or set
BID_SINGLE_ROOT before unittest discovery. Only temporary fixtures are processed.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


class SingleRuntime(unittest.TestCase):
    def test_extracted_runtime(self):
        location = os.environ.get("BID_SINGLE_ROOT")
        if not location:
            self.skipTest("Pass the extracted directory or set BID_SINGLE_ROOT")
        root = Path(location).resolve(strict=True)
        for name in ("标小净.exe", "app/main.py", "runtime/python.exe",
                     "runtime/python312._pth", "LibreOffice/program/soffice.com"):
            self.assertTrue((root / name).is_file(), name)

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        try:
            from test_formats import AUTHOR, modern_file
        finally:
            sys.path.pop(0)

        with tempfile.TemporaryDirectory(prefix="BP-Single-") as directory:
            work = Path(directory).resolve()
            source = work / "两页 测试.docx"
            modern_file(source)
            original = source.read_bytes()
            digest = sha256(original).hexdigest()

            def run(*messages):
                # Use the launcher protocol so the packaged coordinator and its
                # worker processes run without importing the development app.
                commands = "".join(json.dumps(m) + "\n" for m in (*messages, {"cmd": "quit"}))
                result = subprocess.run(
                    [str(root / "runtime/python.exe"), "-I", "-B", str(root / "app/main.py"),
                     str(work / "cancel")],
                    input=commands.encode("ascii"), stdout=subprocess.PIPE, cwd=work,
                    env=dict(os.environ, TEMP=str(work), TMP=str(work), TMPDIR=str(work),
                             PYTHONDONTWRITEBYTECODE="1"),
                    timeout=360, check=True)
                events = [json.loads(line) for line in result.stdout.splitlines()]
                replies = [m for m in events if m["event"] != "progress"]
                expected = {"scan": "scanned", "clean": "done", "report": "exported"}
                self.assertEqual([m["event"] for m in replies],
                                 ["ready"] + [expected[m["cmd"]] for m in messages], replies)
                self.assertEqual(len(replies[0]["catalog"]), 8)
                rows = []
                for request, message in zip(messages, replies[1:]):
                    if request["cmd"] == "report":
                        self.assertEqual(message["path"], request["path"])
                        continue
                    self.assertEqual(len(message["rows"]), 1, message)
                    rows.append(message["rows"][0])
                return rows

            report = work / "内部检查报告.html"
            scan, done = run({"cmd": "scan", "paths": [str(source)]}, {"cmd": "clean"},
                             {"cmd": "report", "path": str(report)})
            html = report.read_text(encoding="utf-8")
            for tag in ("title", "h1"):
                self.assertIn(f"<{tag}>标小净 · 隐私检查报告</{tag}>", html)
            self.assertEqual(scan["status"], "ready", scan)
            self.assertIn(AUTHOR, [i["value"] for i in scan["items"] if i["action"] == "clean"])
            self.assertEqual(done["status"], "cleaned", done)
            self.assertEqual(done["pages"], 2)
            self.assertEqual(done["layout"], "本机逐页一致")
            self.assertEqual(done["backupSha"], digest)
            backup, copy = (Path(done[key]).resolve(strict=True) for key in ("backup", "dest"))
            for path in (backup, copy):
                self.assertIn(work, path.parents)
                self.assertNotEqual(path, source)
            self.assertEqual(backup.read_bytes(), original)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(sha256(copy.read_bytes()).hexdigest(), done["verifiedDigest"])
            with ZipFile(source) as before, ZipFile(copy) as after:
                self.assertEqual(before.read("word/document.xml"), after.read("word/document.xml"))
                self.assertNotIn(AUTHOR.encode(), after.read("docProps/core.xml"))
            post, = run({"cmd": "scan", "paths": [str(copy)]})
            self.assertEqual(post["status"], "unchanged", post)
            self.assertEqual(post["sha"], done["verifiedDigest"])
            self.assertFalse(post["canClean"])


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        os.environ["BID_SINGLE_ROOT"] = sys.argv.pop(1)
    unittest.main()
