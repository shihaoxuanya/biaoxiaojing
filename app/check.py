"""Single file worker. The only writable paths are its private work directory."""
from pathlib import Path
import os, io, zipfile
from scan_context import Context, ROOT, parser, digest, MAX_FILE, shorten_err
from checklist import checklist
from device_choice import edit_scope, keep_unselected
import render_office
def issues(ctx):
    return list(dict.fromkeys(ctx.blocks+ctx.unknown))

def check_package(data,ext):
    if ext in {'.docx','.xlsx','.docm','.xlsm'}:
        if data.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'):
            import olefile
            with olefile.OleFileIO(io.BytesIO(data)) as container:
                if container.exists('EncryptionInfo') or container.exists('EncryptedPackage'):
                    raise ValueError('文档已加密，未解密或改写')
            raise ValueError('文件内部实际格式与扩展名不符')
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos=z.infolist()
            if len(infos)>20000 or sum(i.file_size for i in infos)>512*1024**2 or any(i.file_size>MAX_FILE for i in infos):
                raise ValueError('文档展开后超出安全容量，未解析')
            if len(set(q.filename.casefold() for q in infos))!=len(infos):raise ValueError('文档内部有重复路径')
            for i in infos:
                if i.flag_bits&1 or '..' in i.filename.split('/') or i.filename.startswith(('/','\\')):raise ValueError('文档含加密项或异常路径')

def inspect(data,ext,opts=None,progress=None,cache=None):
    check_package(data,ext)
    ctx=Context()
    parser(ext).analyze(data,ext,ctx)
    return ctx

def render(work,ext,src,cleaned,onpage,progress,images):
    """Use the worker's process tree and report both exports to the desktop."""
    import portable_pdf
    lo=ROOT/'LibreOffice'/'program'
    if not (lo/'soffice.com').is_file():
        lo=Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'LibreOffice'/'program'
    if not (lo/'soffice.com').is_file():return ['未找到本地排版组件，版式未验证']
    for name,data in [('source',src),('candidate',cleaned)]:
        sub=work/name;sub.mkdir(exist_ok=True);(sub/('input'+ext)).write_bytes(data)
    timeout=render_office.export_timeout(max(len(src),len(cleaned)),images)
    def report(label,seconds):
        stage='1 / 2' if label=='原件' else '2 / 2'
        detail=f'正在生成{label}对照页　{stage}'
        if seconds:detail+=f'　已用 {seconds} 秒'
        progress('正在核对版式',detail)
    render_office.render(work,ext,lo,timeout,report)
    first=(work/'source.pdf').read_bytes();second=(work/'candidate.pdf').read_bytes()
    return list(portable_pdf.compare_pages(first,second,onpage))

def scan_file(path,opts,expected,work,progress):
    ext=path.suffix.lower()
    if not path.is_file() or path.is_symlink():raise ValueError('源文件已移动或是链接，未读取')
    if path.stat().st_size>MAX_FILE:raise ValueError('文件超过单份 256 MB 限制，未读取')
    data=path.read_bytes()
    if not data:raise ValueError('文件为空')
    stamp=digest(data)
    if expected and stamp!=expected:raise ValueError('文件已变化，请重新选择并检测')
    progress('正在解析文件', '核对文件结构，逐层解码属性中的账号、设备和网络信息')
    ctx=inspect(data,ext)
    # The first pass inventories eligible fields. Only a second, digest-bound
    # pass can generate an output, with a choice made for this batch.
    include_devices=isinstance(opts,dict) and opts.get('includeDevices') is True
    if expected and not include_devices:
        ctx.items=keep_unselected(ctx.items)
    result=ctx.result()
    result.update(sha=stamp,size=len(data),pages=0,layout='未生成副本',errors=[],cleaned=0)
    result['format']=ext[1:].upper()
    candidates=[x for x in ctx.items if x['action']=='clean']
    review=[x for x in ctx.items if x['action']=='review']
    problems=issues(ctx)
    result['status']='review' if problems or review else 'ready' if candidates else 'unchanged'
    # Partial cleaning is allowed only for formats with independent part/object
    # checks. Hard blockers take precedence over every candidate.
    result['canClean']=bool(candidates and not problems and (not review or ext in ('.docx','.xlsx','.pdf')))
    if not result['canClean']:
        for candidate in candidates:
            candidate.pop('deviceOptional',None)
            candidate.update(action='review',reason='文件受保护或未能完成安全检查，本项原样保留')
    result['errors']=problems
    if not expected:
        result['checks']=checklist(result)
        return result
    if not result['canClean']:
        (work/'out').write_bytes(data)
        return result
    def onpage(i,total):
        result['pages']=i
        if i<=1 or i==total or i%8==0:progress('正在核对版式',f'比对版式  {i} / {total} 页')
    errors=[]
    layout_only=False
    try:
        progress('正在清理副本','保留原件，只处理允许修改的属性')
        module=parser(ext)
        with edit_scope(include_devices):
            out=module.clean(data,ext,ctx)
        if not out or out==data:raise ValueError('目标字段未被清理')
        tmp=work/'out';tmp.write_bytes(out)
        out=tmp.read_bytes()
        progress('正在二次检查','重新读取副本，逐层解码并复查底层标识')
        post=inspect(out,ext)
        if not include_devices:
            post.items=keep_unselected(post.items)
        result['postDecodedLayers']=post.decoded_layers
        errors.extend(issues(post))
        remaining=[r for r in post.items if r['action']=='review']
        key=lambda r:(r['kind'],r['where'],r['value'])
        # A re-encoded copy may otherwise demote a previously editable value to
        # informational metadata under another key. Do not publish this change.
        targeted={(i['kind'],i['value']) for i in candidates}
        old_exempt={(i['kind'],i['where'],i['value']) for i in ctx.items if i['action']!='clean'}
        def still_present(item):
            return (item['kind'],item['value']) in targeted and key(item) not in old_exempt
        residual=[r for r in post.items if r['action']=='clean' or still_present(r)]
        if any(still_present(r) for r in residual):
            errors.append('二次解码仍检出应清理的字段')
        # Intended retentions are not failed removals. Both failures still block publication.
        if residual:
            errors.append('授权清理项仍有残留')
            result['residual']=residual
        def retained_keys(items):
            return sorted(key(item) for item in items if item.get('deviceOptional') and item['action']=='info')
        if sorted(map(key,remaining))!=sorted(map(key,review)) or retained_keys(post.items)!=retained_keys(ctx.items):
            errors.append('需保留的属性出现差异')
        if ctx.assets_hash!=post.assets_hash or ctx.nested!=post.nested:errors.append('内嵌附件发生变化')
        fresh=dict(post.result(),format=result['format'],errors=errors)
        post_checks=checklist(fresh,previous=result if not errors else None)
        # No "removed" status before structural and page comparison succeed.
        progress('正在二次检查',dict(checks=checklist(fresh),phase='rescan'))
        with edit_scope(include_devices):
            if ext=='.pdf':
                errors.extend(module.verify(data,out,ext,onpage))
            else:
                errors.extend(module.verify(data,out,ext))
        if ext!='.pdf' and not errors and not issues(ctx):
            layout_only=True
            errors.extend(render(work,ext,data,out,onpage,progress,ctx.assets))
        if not result['pages'] and not errors:errors.append('未能完成逐页版式核对')
        errors.extend(issues(ctx))
    except TimeoutError as exc:
        errors.append(shorten_err(exc))
    except Exception as exc:
        errors.append(('版式核对未完成，' if layout_only else '复检未完成，')+shorten_err(exc))
    result['errors']=list(dict.fromkeys(errors))
    if errors:
        (work/'out').write_bytes(data)
        result.update(status='review',layout='有差异或未核实',canClean=False)
        if layout_only:
            # Only a complete original scan and a successful structural check
            # reach this point. Never show the discarded copy's fields as clean.
            result.update(layoutOnly=True,layout='导出超时' if any('超时' in s for s in errors) else '未通过')
            result['checks']=checklist(result)
    else:
        result.update(status='partial' if review else 'cleaned',cleaned=len(candidates),
                      layout='本机逐页一致',canClean=False,verifiedDigest=digest(out),checks=post_checks)
    return result
