"""Incrementally assemble the Windows x64 directory. Does not build the launcher or zip."""
from pathlib import Path
import os
import shutil
import sys


PROJECT = Path(__file__).resolve().parents[1]
DEPS = PROJECT / "deps"
OUT = PROJECT / "dist" / "BidPrivacy-1.4.2"
OFFICE = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "LibreOffice"
SKIP = {"__pycache__", ".git", ".pytest_cache", "tests", "test"}
count = 0


def stage(src, dst):
    global count
    st = src.stat()
    if dst.is_file():
        old = dst.stat()
        if old.st_size == st.st_size and old.st_mtime_ns == st.st_mtime_ns:
            return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    count += 1


def tree(src, dst, skip=()):
    if not src.is_dir():
        raise FileNotFoundError(src)
    for path, dirs, files in os.walk(src):
        folder = Path(path)
        target = dst / folder.relative_to(src)
        dirs[:] = [d for d in dirs if d not in SKIP and d not in skip
                   and not (folder / d).is_symlink() and not (folder / d).is_junction()]
        for f in files:
            if f in skip or f.lower().endswith((".pyc", ".pyo", ".log")) or (folder / f).is_symlink():
                continue
            stage(folder / f, target / f)


def write_text(dst, contents):
    global count
    raw = contents.encode("utf-8")
    if not dst.is_file() or dst.read_bytes() != raw:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
        count += 1


def runtime():
    base = Path(sys.base_prefix)
    dest = OUT / "runtime"
    for name in ("python.exe", "python3.dll", "python312.dll", "vcruntime140.dll",
                 "vcruntime140_1.dll", "LICENSE.txt"):
        stage(base / name, dest / name)
    for dll in (base / "DLLs").iterdir():
        if dll.suffix.lower() in {".dll", ".pyd"} and not dll.name.startswith(
                ("_test", "_ctypes_test", "_tkinter", "tk86", "tcl86")):
            stage(dll, dest / "DLLs" / dll.name)
    tree(base / "Lib", dest / "Lib", {"site-packages", "tkinter", "idlelib", "turtledemo",
                                      "turtle.py", "ensurepip", "venv", "__phello__"})
    # Keep -I script imports relative to the application, even from a different working directory.
    write_text(dest / "python312._pth", ".\nLib\nDLLs\n../vendor\n../app\n")
    tree(PROJECT / "vendor", OUT / "vendor", {"bin", "xlrd", "xlrd-2.0.2.dist-info"})
    for part in (PROJECT / "app").iterdir():
        if part.is_file() and part.suffix.lower() in {".py", ".html", ".css", ".js", ".json"}:
            stage(part, OUT / "app" / part.name)


def components():
    wv = DEPS / "wv"
    for name in ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll"):
        stage(wv / "lib" / "net462" / name, OUT / name)
    stage(wv / "runtimes/win-x64/native/WebView2Loader.dll", OUT / "WebView2Loader.dll")
    licenses = OUT / "licenses"
    for name in ("LICENSE.txt", "NOTICE.txt", "Microsoft.Web.WebView2.nuspec"):
        stage(wv / name, licenses / "WebView2" / name)
    apache = next((PROJECT / "vendor").glob("packaging-*.dist-info/licenses/LICENSE.APACHE"))
    stage(apache, licenses / "Apache-2.0.txt")
    write_text(licenses / "README.txt", """随附组件许可索引

Python 3.12 的授权及第三方声明见 runtime/LICENSE.txt。
Python 依赖的许可和版本信息随包保存在 vendor 下各自的 .dist-info 文件夹。
pypdfium2 的 PDFium 及附属库声明见其 licenses/BUILD_LICENSES 文件夹。
Microsoft WebView2 SDK 的许可和声明见 WebView2 文件夹。
LibreOffice 的授权、声明和致谢见 LibreOffice 目录中的 license.txt、NOTICE 和 CREDITS.fodt。
LibreOffice 源码可从 https://www.libreoffice.org/download/download-libreoffice/ 或
https://downloadarchive.documentfoundation.org/libreoffice/old/ 获取。
QPDF 采用 Apache 2.0 许可证，见 Apache-2.0.txt。
https://github.com/qpdf/qpdf
""")


def main():
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        raise SystemExit("Use 64-bit Windows CPython 3.12 for this build.")
    if not OUT.resolve().is_relative_to(PROJECT):
        raise SystemExit("Output directory outside project")
    runtime()
    components()
    print(f"Updated runtime, app and native libraries ({count} files).", flush=True)
    tree(OFFICE, OUT / "LibreOffice", {"help", "logs", "user", "registrymodifications.xcu"})
    print(f"Updated {count} files in {OUT}.")


if __name__ == "__main__":
    main()
