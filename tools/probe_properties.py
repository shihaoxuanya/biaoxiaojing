"""Manual, offline release probe for optional DOCX properties.

Run with dist/<build>/runtime/python.exe -I -B -X utf8 tools/probe_properties.py
from the project directory. Only in-memory synthetic sources are accepted.
The generated controls intentionally include removals the application must reject.
"""
from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import time
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
BUILD = Path(sys.executable).resolve().parents[1]
LO = BUILD / "LibreOffice" / "program"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
OD = "http://schemas.openxmlformats.org/officeDocument/2006/"
PK = "http://schemas.openxmlformats.org/package/2006/"
MIME = "application/vnd.openxmlformats-officedocument."
DOC = "word/document.xml"
CUSTOM = "docProps/custom.xml"
CORE = "docProps/core.xml"
APP = "docProps/app.xml"
SETTINGS = "word/settings.xml"
RECORD = "KSOTemplateDocerSaveRecord"
SAMPLE = b64encode(b'{"hdid":"FAKE_DEVICE_01","userId":"TEST_ACCOUNT_01"}').decode("ascii")
PROPS = {RECORD: SAMPLE, "ICV": "00001111222233334444555566667777_0",
         "KSOProductBuildVer": "0000-12.1.0.10000"}
DATES = {"created": "2003-04-05T06:07:08Z", "modified": "2011-03-04T07:08:09Z",
         "lastPrinted": "2015-05-06T13:14:15Z", "revision": "36"}
APPLICATION = {"Template": "Normal.dotm", "AppVersion": "12.0000",
               "Application": "WPS Office_12.1.0.10000_12345678-1234-4321-8123-123456789ABC"}
ATTR = "rsidRoot"
STANDARD = tuple(DATES) + tuple(APPLICATION) + ("KSOProductBuildVer",)


@dataclass(frozen=True)
class Case:
    name: str
    remove: tuple
    fields: tuple = ()
    blank: bool = False


CASES = (
    Case("standalone-record", (RECORD,)),
    Case("standalone-record-blank", (RECORD,), blank=True),
    Case("standalone-standard", STANDARD),
    Case("standalone-rsid-root", (ATTR,)),
    Case("standalone-icv", ("ICV",)),
    Case("standalone-combined", STANDARD + (RECORD,)),
    Case("field-record", (RECORD,), (f'DOCPROPERTY "{RECORD}"',)),
    Case("field-record-blank", (RECORD,), (f'DOCPROPERTY "{RECORD}"',), True),
    Case("field-icv", ("ICV",), ('DOCPROPERTY "ICV"',)),
    Case("field-build", ("KSOProductBuildVer",), ('DOCPROPERTY "KSOProductBuildVer"',)),
    Case("field-dates", tuple(DATES)[:-1],
         tuple(f'{name} \\@ "yyyy-MM-dd"' for name in ("CREATEDATE", "SAVEDATE", "PRINTDATE"))),
    Case("field-revision", ("revision",), ("REVNUM",)),
)


def relationship(*targets):
    return (f'<Relationships xmlns="{PK}relationships">' +
            "".join(f'<Relationship Id="rId{i}" Type="{kind}" Target="{part}"/>'
                    for i, (kind, part) in enumerate(targets, 1)) + '</Relationships>')


def field_code(name, simple):
    # The two rounds use different legal field representations, with no cached text.
    if simple:
        attr = escape(name, {'"': '&quot;'})
        return f'<w:fldSimple w:instr="{attr}" w:dirty="true"><w:r><w:t/></w:r></w:fldSimple>'
    runs = "".join('<w:r><w:instrText xml:space="preserve">' + escape(s) +
                   '</w:instrText></w:r>' for s in (" " + name[:4], name[4:] + " "))
    return ('<w:r><w:fldChar w:fldCharType="begin" w:dirty="true"/></w:r>' + runs +
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t/></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r>')


def parts(case, simple, changed):
    omitted = set(case.remove) if changed else set()
    overrides = {DOC: MIME + "wordprocessingml.document.main+xml",
                 SETTINGS: MIME + "wordprocessingml.settings+xml",
                 CORE: "application/vnd.openxmlformats-package.core-properties+xml",
                 CUSTOM: MIME + "custom-properties+xml", APP: MIME + "extended-properties+xml"}
    types = "".join(f'<Override PartName="/{p}" ContentType="{m}"/>' for p, m in overrides.items())
    values = []
    for pid, (name, content) in enumerate(PROPS.items(), 2):
        if name in omitted:
            if not case.blank:
                continue
            content = ""
        values.append('<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" '
                      f'pid="{pid}" name="{name}"><vt:lpwstr>{content}</vt:lpwstr></property>')
    core = []
    for key, value in DATES.items():
        if key not in omitted:
            if key in ("created", "modified"):
                core.append(f'<dcterms:{key} xsi:type="dcterms:W3CDTF">{value}</dcterms:{key}>')
            else:
                core.append(f'<cp:{key}>{value}</cp:{key}>')
    app = "".join(f'<{k}>{v}</{k}>' for k, v in APPLICATION.items() if k not in omitted)
    fields = "".join(f'<w:p><w:r><w:t>Reference {i} = </w:t></w:r>{field_code(n, simple)}</w:p>'
                     for i, n in enumerate(case.fields, 1))
    rsid = '' if ATTR in omitted else '<w:rsidRoot w:val="12340000"/>'
    width, height = (11906, 16838) if simple else (12240, 15840)
    return {
        "[Content_Types].xml": f'''<Types xmlns="{PK}content-types">
        <Default Extension="xml" ContentType="application/xml"/>
        <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
        {types}</Types>''',
        "_rels/.rels": relationship((OD + "relationships/officeDocument", DOC),
                                    (PK + "relationships/metadata/core-properties", CORE),
                                    (OD + "relationships/custom-properties", CUSTOM),
                                    (OD + "relationships/extended-properties", APP)),
        "word/_rels/document.xml.rels": relationship((OD + "relationships/settings", "settings.xml")),
        DOC: f'''<w:document xmlns:w="{W}"><w:body>
        <w:p w:rsidR="12340000"><w:r><w:t>Fixture only / 1</w:t></w:r></w:p>
        {fields}
        <w:p><w:r><w:br w:type="page"/><w:t>Fixture only / 2</w:t></w:r></w:p>
        <w:sectPr><w:pgSz w:w="{width}" w:h="{height}"/></w:sectPr></w:body></w:document>''',
        SETTINGS: f'''<w:settings xmlns:w="{W}"><w:updateFields w:val="true"/>
        <w:rsids>{rsid}<w:rsid w:val="12340000"/></w:rsids></w:settings>''',
        CUSTOM: f'<Properties xmlns="{OD}custom-properties" xmlns:vt="{OD}docPropsVTypes">'
                + "".join(values) + '</Properties>',
        APP: f'<Properties xmlns="{OD}extended-properties">{app}</Properties>',
        CORE: f'''<cp:coreProperties xmlns:cp="{PK}metadata/core-properties"
        xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
        {"".join(core)}</cp:coreProperties>''',
    }


def package(xml):
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as archive:
        for key, value in xml.items():
            ET.fromstring(value)
            archive.writestr(key, value)
    return buf.getvalue()


def trial(work, case, simple):
    import render_office
    from portable_pdf import compare_pages
    pair = (parts(case, simple, False), parts(case, simple, True))
    diff = [p for p in pair[0] if pair[0][p] != pair[1][p]]
    if not diff or set(diff) - {CUSTOM, CORE, APP, SETTINGS}:
        raise ValueError("Fixture changed a non-metadata part")
    docs = {}
    for label, xml in zip(("source", "candidate"), pair):
        file = work / label / "input.docx"
        file.parent.mkdir(parents=True)
        file.write_bytes(package(xml))
        docs[file] = sha256(file.read_bytes()).hexdigest()
    render_office.render(work, ".docx", LO, 90, lambda *_: None)
    if any(sha256(file.read_bytes()).hexdigest() != digest for file, digest in docs.items()):
        raise RuntimeError("Renderer changed its input")
    progress = []
    issues = compare_pages((work / "source.pdf").read_bytes(), (work / "candidate.pdf").read_bytes(),
                           lambda i, total: progress.append((i, total)))
    if progress != [(1, 2), (2, 2)]:
        raise RuntimeError(f"Expected a complete two-page comparison, got {progress} / {issues}")
    return dict(case=case.name, variant="simple-A4" if simple else "split-Letter", changedParts=diff,
                referenced=bool(case.fields), issues=issues, pagePairs=len(progress))


def main():
    if not (LO / "soffice.com").is_file() or BUILD.parent != ROOT / "dist":
        raise SystemExit("Run with the bundled interpreter in dist/<build>/runtime")
    sys.path[:0] = [str(BUILD / "app"), str(BUILD / "vendor")]
    qa = ROOT / "qa"
    qa.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="props-", dir=qa))
    print(root, flush=True)
    start = time.monotonic()
    rows = []
    for simple in (True, False):
        for case in CASES:
            now = time.monotonic()
            work = root / f"p{len(rows)+1:02d}"
            row = trial(work, case, simple)
            row["seconds"] = round(time.monotonic() - now, 2)
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
    summary = dict(build=BUILD.name, seconds=round(time.monotonic() - start, 2),
                   pairs=len(rows), pagePairs=sum(r["pagePairs"] for r in rows),
                   differences=sum(bool(r["issues"]) for r in rows), trials=rows)
    (root / "results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print({k: v for k, v in summary.items() if k != "trials"}, flush=True)
    if any(r["issues"] and not r["referenced"] for r in rows):
        raise SystemExit("Unexpected layout differences for standalone properties")


if __name__ == "__main__":
    main()
