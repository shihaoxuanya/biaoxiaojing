"""Build one offline x64 executable from the verified portable release, without repacking its contents."""
from hashlib import sha256, file_digest
import os
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "release"
ZIP = RELEASE / "标小净-1.4.2-win-x64.zip"
OUTPUT = RELEASE / "标小净-1.4.2.exe"
CHECKSUM = RELEASE / "SHA256SUMS-标小净-1.4.2-single.txt"
COMPILER = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"


def digest(file):
    with file.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def index(archive):
    seen = set()
    lines = []
    with ZipFile(archive, metadata_encoding="cp936") as z:
        for member in z.infolist():
            name = member.filename.removeprefix("BidPrivacy/")
            if (name == member.filename or name.casefold() in seen or member.flag_bits & 1
                    or any(c in name for c in '\\:\r\n\t|"<>*?')
                    or any(not p or p.endswith((" ", ".")) for p in name.split("/"))
                    or (member.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError(f"Invalid archive member: {member.filename!r}")
            seen.add(name.casefold())
            with z.open(member) as data:
                h = file_digest(data, "sha256").hexdigest()
            lines.append(f"{h}\t{member.file_size}\t{name}\n")
    return "".join(lines).encode("utf-8")


def build():
    zip_hash = digest(ZIP)
    expected = (RELEASE / "SHA256SUMS-标小净-1.4.2.txt").read_text(encoding="utf-8").splitlines()
    if f"{zip_hash}  {ZIP.name}" not in expected:
        raise ValueError("Portable ZIP and SHA-256 manifest differ. No executable was created.")
    (ROOT / "qa").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="one-", dir=ROOT / "qa") as stage:
        work = Path(stage)
        manifest = index(ZIP)
        print(f"Verified {len(manifest.splitlines())} files in {ZIP.name}", flush=True)
        (work / "files.tsv").write_bytes(manifest)
        (work / "Bundle.cs").write_text(
            "internal static class Bundle {\n"
            f'    public const string ZipHash = "{zip_hash}";\n'
            f'    public const string IndexHash = "{sha256(manifest).hexdigest()}";\n'
            "}\n", encoding="ascii")
        exe = work / OUTPUT.name
        subprocess.run([str(COMPILER), "/nologo", "/target:winexe", "/platform:x64",
                        "/optimize+", "/codepage:65001", f"/out:{exe}",
                        f"/win32icon:{ROOT / 'desktop' / 'shield.ico'}",
                        "/r:System.dll", "/r:System.Core.dll", "/r:System.Drawing.dll",
                        "/r:System.Windows.Forms.dll", "/r:System.IO.Compression.dll",
                        f"/resource:{ZIP},release.zip,private", "/resource:files.tsv,files.tsv,private",
                        str(ROOT / "desktop" / "SingleFile.cs"), "Bundle.cs"], cwd=work, check=True)
        if exe.stat().st_size < ZIP.stat().st_size + len(manifest) or digest(ZIP) != zip_hash:
            raise RuntimeError("Embedded release size or source package changed")
        checksum = f"{digest(exe)}  {exe.name}\n"
        (work / CHECKSUM.name).write_text(checksum, encoding="utf-8")
        exe.replace(OUTPUT)
        (work / CHECKSUM.name).replace(CHECKSUM)
        print(OUTPUT, OUTPUT.stat().st_size, "bytes")
        print(checksum, end="")


if __name__ == "__main__":
    build()
