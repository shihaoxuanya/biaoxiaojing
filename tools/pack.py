"""Create and read back release archives. Only project files explicitly listed here are eligible."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import shutil,hashlib
ROOT=Path(__file__).resolve().parents[1]
DIST=ROOT/'dist'/'BidPrivacy-1.4.2'
release=ROOT/'release'
release.mkdir(exist_ok=True)
for name in ['使用说明.txt','验收记录.txt']:
    shutil.copyfile(ROOT/name,DIST/name)

def paths(base, subdirs, names):
    for n in names:
        p=base/n
        assert p.is_file(),n
        yield p
    for folder in subdirs:
        for p in sorted((base/folder).rglob('*')):
            if p.is_symlink() or p.is_junction() or not p.is_file():continue
            rel=p.relative_to(base)
            if any(x in rel.parts for x in ('__pycache__','.git','user','.pytest_cache')):continue
            if p.suffix.lower() in ('.pyc','.pyo','.log','.tmp','.bak'):continue
            if rel.as_posix().startswith('vendor/bin/'):continue
            if folder=='tests' and (len(rel.parts)>2 or p.suffix not in ('.py','.cjs')):continue
            if folder=='tools' and (len(rel.parts)>2 or p.suffix not in ('.py','.ps1')):continue
            yield p

def make(base,filename,folders,names,prefix):
    target=release/filename
    with ZipFile(target,'w',compression=ZIP_DEFLATED,compresslevel=5) as z:
        for src in paths(base,folders,names):
            assert src.resolve().is_relative_to(base.resolve())
            z.write(src,prefix+'/'+src.relative_to(base).as_posix())
    with ZipFile(target) as z:
        assert not z.testzip()
        assert not any('Smoke.exe' in n or '/qa/' in n for n in z.namelist())
        assert len(z.namelist())==len({n.lower() for n in z.namelist()})
        if base==DIST:
            for asset in (ROOT/'app').glob('*'):
                if asset.is_file():assert z.read(prefix+'/app/'+asset.name)==asset.read_bytes(),asset
            assert prefix+'/LibreOffice/program/soffice.com' in z.namelist()
            assert prefix+'/runtime/python.exe' in z.namelist()
            assert prefix+'/app/identifiers.py' in z.namelist()
            assert not any(n.startswith(prefix+'/ocr/') or n.endswith(('/rules.json','/rules.sha256','/app/fonts.py')) for n in z.namelist())
        print(target.name,len(z.namelist()),target.stat().st_size,'bytes',flush=True)
    with target.open('rb') as stream:sha=hashlib.file_digest(stream,'sha256').hexdigest()
    return sha+'  '+filename+'\n'
s=make(ROOT,'标小净-1.4.2-source.zip',['desktop','app','tests','tools'],
       ['README.md','docs/DEPLOY.md','docs/home.png','使用说明.txt','验收记录.txt'],'BidPrivacy')
s+=make(DIST,'标小净-1.4.2-win-x64.zip',['app','runtime','vendor','LibreOffice','licenses'],
        ['标小净.exe','Microsoft.Web.WebView2.Core.dll','Microsoft.Web.WebView2.WinForms.dll',
         'WebView2Loader.dll','使用说明.txt','验收记录.txt'],'BidPrivacy')
(release/'SHA256SUMS-标小净-1.4.2.txt').write_text(s,encoding='utf-8')
print(s)
