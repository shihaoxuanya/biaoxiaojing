"""Use separate offline headless Office profiles to preview two disposable copies.

There is no UNO listener or connection to a running user session. Nothing
is saved back to either Office file. Only the two PDFs are passed back.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree as ET


_PDF_FILTER = {
    ".doc": "writer_pdf_Export", ".docx": "writer_pdf_Export",
    ".xls": "calc_pdf_Export", ".xlsx": "calc_pdf_Export",
}
_POLICY = {
    "Common/Security/Scripting": {
        "MacroSecurityLevel": "3",
        "DisableMacrosExecution": "true",
        "DisableActiveContent": "true",
        "DisablePythonRuntime": "true",
        "BlockUntrustedRefererLinks": "true",
    },
    # Writer uses LinkUpdateModes.NEVER. Calc uses ScLkUpdMode.LM_NEVER.
    "Writer/Content/Update": {"Link": "0", "Field": "false", "Chart": "false"},
    "Calc/Content/Update": {"Link": "1"},
    "Update/Update": {"Enabled": "false"},
    "Common/Misc": {"UseSystemFileDialog": "false"},
    "Common/Save/Document": {"LoadPrinter": "false"},
}

# The upper bound applies separately to source and candidate. The coordinator
# keeps its own outer deadline for the entire process tree.
MAX_EXPORT_SECONDS = 240


def export_timeout(file_bytes, images):
    return min(MAX_EXPORT_SECONDS, 120 + file_bytes // (1024 * 1024) * 2 + images)


def _conversion_env(staging):
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in {"PYTHONPATH", "PYTHONHOME", "URE_BOOTSTRAP", "UNO_PATH", "TESSDATA_PREFIX"}}
    # Both switches are consumed by LibreOffice's VCL printer backend. Never
    # reconfigure the user's printer, their profile, or the parent process.
    env.update(TMP=str(staging), TEMP=str(staging), SAL_USE_VCLPLUGIN="svp",
               SAL_DISABLE_DEFAULTPRINTER="1", SAL_DISABLE_PRINTERLIST="1")
    return env


def _write_profile(profile):
    user = profile / "user"
    user.mkdir(parents=True)
    root = ET.Element("oor:items", {"xmlns:oor": "http://openoffice.org/2001/registry"})
    for section, settings in _POLICY.items():
        item = ET.SubElement(root, "item", {"oor:path": "/org.openoffice.Office." + section})
        for key, value in settings.items():
            prop = ET.SubElement(item, "prop", {"oor:name": key, "oor:op": "fuse"})
            ET.SubElement(prop, "value").text = value
    ET.ElementTree(root).write(user / "registrymodifications.xcu", encoding="utf-8",
                               xml_declaration=True)


def _compact(path):
    """Avoid the Windows path limit inside LibreOffice's deep profile tree."""
    if os.name == "nt" and len(str(path)) > 100:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
        if 0 < n < len(str(path)):
            return Path(buf.value)
    return path


def _export(binary, original, staging, ext, timeout, label, report):
    profile = staging / "profile"
    _write_profile(profile)
    profile = _compact(profile)
    staging = _compact(staging)
    env = _conversion_env(staging)
    command = [
        str(binary), "-env:UserInstallation=" + profile.as_uri(),
        "--headless", "--nologo", "--nodefault", "--norestore", "--nofirststartwizard",
        "--convert-to", "pdf:" + _PDF_FILTER[ext], "--outdir", str(staging), str(original),
    ]
    report(label, 0)
    with subprocess.Popen(command, cwd=staging, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        start = time.monotonic()
        try:
            while True:
                elapsed = time.monotonic() - start
                if elapsed >= timeout:
                    raise TimeoutError(f"{label}对照页导出超时（{timeout} 秒）")
                try:
                    proc.wait(timeout=min(3, timeout - elapsed))
                    break
                except subprocess.TimeoutExpired:
                    report(label, int(time.monotonic() - start))
        finally:
            if proc.poll() is None:
                proc.kill()
    # soffice can return success on a rejected input. Only accept a fresh PDF.
    out = staging / "input.pdf"
    if proc.returncode or not out.is_file() or out.is_symlink():
        raise RuntimeError("排版组件未生成页面，文件可能受保护或格式不支持")
    with out.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise RuntimeError("排版结果无法读取")
    return out


def render(work, ext, directory, timeout, report):
    binary = Path(directory).resolve() / "soffice.com"
    if not binary.is_file():
        raise RuntimeError("未找到本地排版组件")
    if ext not in _PDF_FILTER:
        raise ValueError("不支持此格式的版式验证")
    files = {part: work / part / ("input" + ext) for part in ("source", "candidate")}
    for part, file in files.items():
        if not file.is_file() or file.resolve() != file or (work / (part + ".pdf")).exists():
            raise ValueError("排版工作目录异常，请重新检查")
    with tempfile.TemporaryDirectory(dir=work, prefix="lo_", ignore_cleanup_errors=True) as tmp:
        labels = {"source": "原件", "candidate": "副本"}
        outputs = {part: _export(binary, file, Path(tmp) / part, ext, timeout, labels[part], report)
                   for part, file in files.items()}
        for part, file in outputs.items():
            file.rename(work / (part + ".pdf"))


if __name__ == "__main__":
    job = Path(sys.argv[1]).resolve()
    try:
        render(job, sys.argv[2], os.environ["BID_LO_DIR"], MAX_EXPORT_SECONDS, lambda *_: None)
    except Exception as exc:
        (job / "render.error").write_text(str(exc) or type(exc).__name__, encoding="utf-8")
        sys.exit(1)
