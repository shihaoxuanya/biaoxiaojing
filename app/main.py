# -*- coding: utf-8 -*-
"""Offline coordinator; stdin/stdout are private anonymous pipes to the desktop host."""
import os, json, sys, tempfile, time, threading, subprocess, ctypes as C
from hashlib import sha256
from pathlib import Path
from datetime import datetime
from html import escape
from ctypes import wintypes as W
APP=Path(__file__).resolve().parent
ROOT=APP.parent
sys.path[:0]=[str(APP),str(ROOT/'vendor')]
from scan_context import SUPPORTED, MAX_FILE, digest, shorten_err
from checklist import CATALOG, checklist
from device_choice import device_kind, keep_unselected
MARKER='.bidprivacy-output'
OUTPUT_PREFIX='标书检查结果_'
BACKUP_PREFIX='原件备份_勿提交_'
STATUS={'ready':'可清理','unchanged':'无需清理','cleaned':'复检通过','partial':'部分清理，仍需复核','review':'待人工复核','failed':'未完成','cancelled':'已取消'}
def emit(**kwargs):
    sys.stdout.buffer.write((json.dumps(kwargs,ensure_ascii=True,separators=(',',':'))+'\n').encode('ascii'))
    sys.stdout.buffer.flush()

def worker():
    from check import scan_file
    work=Path(sys.argv[2]).resolve()
    req=json.loads(sys.stdin.buffer.readline().decode('utf-8-sig'))
    path=Path(req['path'])
    def progress(title,detail):emit(title=title,detail=detail)
    try:
        out=scan_file(path,{'includeDevices':req.get('includeDevices') is True},req['expected'],work,progress)
    except Exception as e:
        out=dict(status='failed',items=[],blocks=[],errors=['未完成安全检查：'+shorten_err(e)],canClean=False,cleaned=0)
        if path.is_file() and not path.is_symlink() and path.stat().st_size<=MAX_FILE:
            raw=path.read_bytes()
            out.update(status='review',sha=digest(raw),size=len(raw))
    (work/'item.json').write_text(json.dumps(out,ensure_ascii=True),encoding='ascii')

def attach_job(proc):
    # Each file has its own process tree, memory ceiling and lifetime.
    if os.name!='nt':return None
    k=C.WinDLL('kernel32',use_last_error=True)
    class Limits(C.Structure):
        _fields_=[('time1',C.c_int64),('time2',C.c_int64),('flags',W.DWORD),('ws1',C.c_size_t),('ws2',C.c_size_t),
                  ('num',W.DWORD),('mask',C.c_size_t),('priority',W.DWORD),('sched',W.DWORD)]
    class JobInfo(C.Structure):
        _fields_=[('base',Limits),('io',C.c_uint64*6),('proc_mem',C.c_size_t),('job_mem',C.c_size_t),('peak',C.c_size_t*2)]
    k.CreateJobObjectW.restype=W.HANDLE
    h=k.CreateJobObjectW(None,None)
    if not h:return None
    job=JobInfo();job.base.flags=0x2000|0x200;job.job_mem=3*1024**3
    if not k.SetInformationJobObject(W.HANDLE(h),9,C.byref(job),C.sizeof(job)) or not k.AssignProcessToJobObject(W.HANDLE(h),W.HANDLE(proc._handle)):
        k.CloseHandle(W.HANDLE(h));return None
    return lambda:k.CloseHandle(W.HANDLE(h))

class Cancelled(Exception):pass
def check_stop(signal):
    if signal and Path(signal).is_file():raise Cancelled()

def run_worker(work,path,expected,signal,notify,include_devices=False):
    cmd=[sys.executable,'-I','-B',str(APP/'main.py'),'--worker',str(work)]
    proc=subprocess.Popen(cmd,cwd=work,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,creationflags=0x08000000 if os.name=='nt' else 0)
    close=attach_job(proc)
    def relay():
        for s in proc.stdout:
            try:
                event=json.loads(s)
                notify(event['title'],event['detail'])
            except Exception:pass
    t=threading.Thread(target=relay,daemon=True);t.start()
    try:
        request=dict(path=str(path),expected=expected,includeDevices=include_devices is True)
        proc.stdin.write((json.dumps(request)+'\n').encode('ascii'));proc.stdin.close()
        # Leave time for the two independent, bounded Office exports and the
        # final pixel comparison. Keep the original scan and PDF timeouts.
        end=time.monotonic()+(780 if expected and path.suffix.lower()!='.pdf' else 420)
        while proc.poll() is None:
            check_stop(signal)
            if time.monotonic()>end:raise TimeoutError('单份文件检查超时')
            time.sleep(.08)
        t.join(2)
        if proc.returncode or not (work/'item.json').exists():raise RuntimeError('检查进程未正常完成，文件可能损坏或过大')
        return json.loads((work/'item.json').read_text(encoding='ascii'))
    finally:
        if close:close()
        if proc.poll() is None:proc.kill()
        proc.wait(timeout=6)
        t.join(2)
        proc.stdout.close()
        proc.stdin.close()

def skipped_summary(kinds):
    return '、'.join(f'{name} {n} 份' for name,n in sorted(kinds.items()))

def generated_folder(path):
    return any(p.name.startswith((OUTPUT_PREFIX,BACKUP_PREFIX)) or (p/MARKER).is_file()
               for p in (path,*path.parents))

def enumerate_files(paths,kinds=None):
    selected=[];seen=set();unavailable=[];skipped=0
    paths=[Path(s).absolute() for s in paths if s]
    if kinds is None:kinds={}
    if not paths:raise ValueError('请先选择文件或文件夹')
    def add(p,rel):
        nonlocal skipped
        if p.suffix.lower() not in SUPPORTED or p.name.startswith('~$'):
            suffix=p.suffix[1:]
            label='临时文件' if p.name.startswith('~$') else (
                suffix.upper() if suffix.isascii() and suffix.isalnum() and len(suffix)<=14 else '其他格式')
            if len(kinds)>=30 and label not in kinds:label='其他格式'
            kinds[label]=kinds.get(label,0)+1
            skipped+=1;return
        if p in seen:return
        seen.add(p);selected.append((p,rel))
    for p in paths:
        if p.is_symlink() or p.is_junction():
            unavailable.append(str(p)+' 是链接目录或文件');continue
        if p.is_file():add(p,Path(p.name))
        elif p.is_dir():
            if generated_folder(p):continue
            for folder,dirs,files in os.walk(p,followlinks=False,onerror=lambda e:unavailable.append(str(e))):
                sub=Path(folder)
                if MARKER in files or sub.name.startswith((OUTPUT_PREFIX,BACKUP_PREFIX)):
                    dirs[:]=[];continue
                linked=[x for x in dirs if (sub/x).is_symlink() or (sub/x).is_junction()]
                unavailable.extend(str(sub/x)+' 是链接目录，已跳过' for x in linked)
                dirs[:]=sorted(set(dirs)-set(linked))
                for n in sorted(files):
                    f=sub/n;rel=f.relative_to(p)
                    if len(paths)>1:rel=Path(p.name)/rel
                    add(f,rel)
        else:unavailable.append(str(p)+' 无法访问')
    if not selected:raise ValueError('没有找到支持的文件。请选择 Word、Excel 或 PDF 文档。'+
                                     ('未检查 '+skipped_summary(kinds) if kinds else ''))
    return selected,paths[0].parent,unavailable,skipped

def make_output(root,backup_for=None):
    root=Path(root).resolve(strict=True)
    if generated_folder(root):raise OSError('请在结果与备份目录之外另选存放位置')
    title=(BACKUP_PREFIX+backup_for.name.removeprefix(OUTPUT_PREFIX) if backup_for
           else OUTPUT_PREFIX+datetime.now().strftime('%Y%m%d_%H%M%S'))
    for i in range(1000):
        out=root/(title+(f'_{i}' if i else ''))
        try:out.mkdir()
        except FileExistsError:continue
        if out.resolve(strict=True)!=out:raise OSError('新建目录已改变')
        with (out/MARKER).open('x',encoding='ascii') as marker:
            marker.write('BidPrivacy 1.4.2 '+('backup' if backup_for else 'output'))
        return out
    raise OSError('未能新建输出目录')

def where(r):
    if r.get('layoutOnly'):return Path('待人工复核')/'版式待核'
    if r['status']=='cleaned':return Path('已清理文件')
    if r['status']=='partial':return Path('待人工复核')/'部分清理'
    if r['status']=='unchanged':return Path('无需清理')
    m=' '.join(r.get('errors',[])+[s['kind']+' '+s.get('reason','') for s in r.get('items',[]) if s['action']=='review'])
    for test,name in [('签名','已签章'),('签章','已签章'),('加密','加密文件'),('宏','含宏文件'),('附件','内嵌附件'),('标识','标识待核'),('地址','网络地址待核'),('路径','路径待核'),('版式','版式待核'),('渲染','版式待核'),('变化','复检有差异')]:
        if test in m:return Path('待人工复核')/name
    return Path('待人工复核')/('检查未完成' if r.get('errors') else '属性待核对')

def file_digest(path,signal,size=None,writer=None):
    """Hash in bounded chunks to allow cancellation even on large originals."""
    check_stop(signal)
    if not path.is_file() or path.is_symlink() or path.is_junction():
        raise ValueError('文件已移动或是链接')
    if size is not None and (not 0<=size<=MAX_FILE or path.stat().st_size!=size):
        raise ValueError('文件大小已变化或超过容量限制')
    h=sha256()
    count=0
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):
            check_stop(signal)
            count+=len(chunk)
            if size is not None and count>size:raise ValueError('文件大小已变化')
            h.update(chunk)
            if writer is not None:writer.write(chunk)
    if size is not None and count!=size:raise ValueError('未能完整读取文件')
    return h.hexdigest()

def checked_copy(src,root,rel,expected,signal,*,size=None,before_commit=None):
    """Write and check a private temporary file before exposing its final name."""
    check_stop(signal)
    if not rel.parts or rel.anchor or '..' in rel.parts or any(
            ':' in part or part.endswith((' ','.')) or Path(part).is_reserved() for part in rel.parts):
        raise ValueError('文件相对路径无效')
    directory=root
    if root.resolve()!=root or root.is_symlink() or root.is_junction():
        raise ValueError('存放目录已改变')
    root.mkdir(exist_ok=True)
    for part in rel.parent.parts:
        directory=directory/part
        directory.mkdir(exist_ok=True)
        if directory.is_symlink() or directory.is_junction() or directory.resolve(strict=True)!=directory:
            raise ValueError('存放目录含链接或已改变')
    fd,tmpname=tempfile.mkstemp(dir=directory,prefix='.pending-',suffix='.tmp')
    temp=Path(tmpname)
    try:
        with os.fdopen(fd,'wb') as f:
            if file_digest(src,signal,size,f)!=expected:raise ValueError('源文件已改变，未导出')
            f.flush();os.fsync(f.fileno())
        if file_digest(temp,signal,size)!=expected:raise OSError('写入后 SHA-256 校验不一致')
        if before_commit:before_commit()
        check_stop(signal)
        if directory.resolve(strict=True)!=directory:raise ValueError('存放目录已改变')
        for index in range(10000):
            dest=directory/(rel.name if not index else f'{rel.stem}_{index}{rel.suffix}')
            try:
                # Windows rename never replaces an existing name. On other
                # hosts use an exclusive hard link to the verified temp file.
                if os.name=='nt':temp.rename(dest)
                else:os.link(temp,dest)
                return str(dest)
            except FileExistsError:continue
        raise OSError('同名文件过多，未覆盖已有文件')
    finally:
        temp.unlink(missing_ok=True)

def backup_original(source,rel,row,root,signal):
    if not row.get('sha') or row.get('size') is None:raise ValueError('没有完整的原件摘要，请重新检测')
    def check_source():
        if file_digest(source,signal,row['size'])!=row['sha']:raise ValueError('原件在备份时已发生变化')
    return checked_copy(source,root,rel,row['sha'],signal,size=row['size'],before_commit=check_source)

def copy_result(source,rel,row,tmp,output,signal):
    if not row.get('sha'):raise ValueError('没有完整的原件摘要，请重新检测')
    changed=row['status'] in ('cleaned','partial')
    if changed and file_digest(tmp,signal)!=row.get('verifiedDigest'):
        raise ValueError('副本与复检的版本不一致，未导出')
    def validate():
        if file_digest(source,signal,row['size'])!=row['sha']:raise ValueError('源文件已更新，请重新检查')
        if row.get('backup'):
            try:
                backup=Path(row['backup'])
                if backup.resolve(strict=True)!=backup or file_digest(backup,signal,row['size'])!=row['sha']:
                    raise ValueError('备份内容有变化')
            except (OSError,ValueError) as exc:
                raise BackupError('原件备份复核失败，未导出。'+shorten_err(exc)) from exc
    return checked_copy(tmp if changed else source,output,where(row)/rel,
                        row['verifiedDigest'] if changed else row['sha'],signal,
                        size=None if changed else row['size'],before_commit=validate)

class BackupError(Exception):pass

def build_report(rows,unavailable,skipped,skip_note=''):
    def e(x):return escape(str(x),quote=True)
    lines=['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; style-src &#39;unsafe-inline&#39;"><title>标小净 · 隐私检查报告</title><style>body{max-width:1040px;margin:34px auto;padding:0 24px;color:#152c4b;font:15px/1.7 Microsoft YaHei,sans-serif;overflow-wrap:anywhere}p{color:#495e79}h1{letter-spacing:.02em}h2{font-size:19px;border-top:1px solid #ccd9e8;padding-top:18px;margin-top:28px}strong{color:#995010}table{width:100%;border-collapse:collapse;table-layout:fixed}td,th{padding:8px;text-align:left;border-bottom:1px solid #dde5f0;white-space:pre-wrap;vertical-align:top}th{background:#f1f6fc}tr{break-inside:avoid}small{font-size:12px}</style><h1>标小净 · 隐私检查报告</h1><strong>含完整检测原值，仅供内部复核。请勿随标书一同提交。</strong>']
    lines.append('<p>'+datetime.now().strftime('%Y-%m-%d %H:%M')+f'　共 {len(rows)} 份支持的文件　跳过临时或其他格式 {skipped} 份。<br>仅检查文件属性和底层元数据中的身份及网络线索，不匹配正文、单元格和图片文字。版式比对只用于确认副本未发生可见变化。</p>')
    if any(r.get('backup') for r in rows):
        lines.append('<p><strong>原件备份含全部原始信息，请勿提交。</strong> 如需恢复，请将对应备份复制到新目录后打开，勿覆盖现有文件。备份与原件在写入时已核对 SHA-256。</p>')
    if skip_note:lines.append('<p><strong>本批未检查　'+e(skip_note)+'</strong></p>')
    if unavailable:lines.append('<p>不能访问：'+e('；'.join(unavailable))+'</p>')
    counts= {s:sum(r['status']==s for r in rows) for s in STATUS}
    lines.append('<p>'+'　'.join(STATUS[k]+' '+str(n)+' 份' for k,n in counts.items() if n)+'</p>')
    for row in rows:
        lines.append('<h2>'+e(row['rel'])+'　'+e(STATUS.get(row['status']))+'</h2>')
        lines.append('<p>已清理 '+str(row.get('cleaned',0))+' 项属性　'+e(row.get('layout',''))+'　比对 '+str(row.get('pages',0))+' 页<br>检查图片属性 '+str(row.get('images',0))+' 张　嵌入附件 '+str(row.get('attachments',0))+' 个<br>去向 '+e(row.get('dest','未生成副本'))+'</p>')
        if row.get('backup'):
            lines.append('<p>原件备份（勿提交）　'+e(row['backup'])+'<br><small>备份 SHA-256　'+e(row['backupSha'])+'</small></p>')
        for issue in row.get('errors',[]):lines.append('<div><strong>'+e(issue)+'</strong></div>')
        if row.get('decodedLayers') is not None:
            detail=('已从磁盘重读副本并重新解码复检' if row.get('cleaned') and 'postDecodedLayers' in row
                    else '检查未完成，详见原因' if row.get('errors') and not row.get('layoutOnly')
                    else '已检查原件的可识别编码')
            lines.append('<p>多层编码检查　'+detail+'。覆盖可识别的 Base64、URL、JSON、十六进制和部分压缩属性。</p>')
        if row.get('layoutOnly'):
            lines.append('<p>已完成原件属性检查。版式核对未通过，已放弃清理结果。分类保存的文件与原件相同。</p>')
        if row.get('checks'):
            lines.append('<h3>'+('副本复检清单' if row.get('cleaned') else '原件检查清单')+'</h3>')
            lines.append('<table><colgroup><col width="22%"><col width="53%"><col width="25%"></colgroup><thead><tr><th>检查类别</th><th>覆盖项目</th><th>核对结果</th></tr></thead><tbody>')
            for c in row['checks']:
                label=c['label']
                if c['state']=='review' and c.get('retained'):label+='，另有 '+str(c['retained'])+' 项未清理'
                if c['state']=='review' and c['removed']:label+='，另已清理 '+str(c['removed'])+' 项'
                elif c['state']=='review' and c['clean']:label+='，另可清理 '+str(c['clean'])+' 项'
                if c['state'] in ('review','limited','retained'):label='<strong>'+e(label)+'</strong>'
                else:label=e(label)
                lines.append('<tr><td>'+e(c['name'])+'</td><td>'+e(c['brief'])+'</td><td>'+label+'</td></tr>')
            lines.append('</tbody></table><h3>字段明细</h3>')
        for left in row.get('residual',[]):lines.append('<div><strong>复检仍发现　'+e(left['where'])+'　'+e(left['kind'])+'　'+e(left['value'])+'</strong></div>')
        if row.get('items'):
            lines.append('<table><thead><tr><th>类别</th><th>所在位置</th><th>完整原值</th><th>结果及说明</th></tr></thead><tbody>')
            for f in sorted(row['items'], key=lambda i: 0 if '标识' in i['kind'] and i['action']=='review' else 1 if i['action']=='review' else 2):
                reason=f.get('reason','')
                state={'review':'保留，待核对' if reason else '已保留','info':'仅提示','clean':'已清理' if row['status'] in ('cleaned','partial') else '可清理' if row.get('canClean') else '未清理'}[f['action']]
                lines.append('<tr>'+''.join('<td>'+e(x)+'</td>' for x in [f['kind'],f['where'],f['value'],(state+' '+reason).strip()])+'</tr>')
            lines.append('</tbody></table>')
        lines.append('<small>原件 SHA-256　'+e(row.get('sha','未能读取'))+'</small>')
        if row.get('dest') and row.get('verifiedDigest'):
            lines.append('<br><small>副本 SHA-256　'+e(row['verifiedDigest'])+'</small>')
    return ''.join(lines)+'</html>'

class Batch:
    def __init__(self,signal,send=emit):
        self.signal=signal;self.send=send;self.rows=[];self.output=None;self.backup=None
        self.device_rows={};self.device_count=0;self.include_devices=False
    def scan(self,paths,opt=None):
        # Always use the same metadata-only scope, including for older callers.
        kinds={}
        self.files,self.root,self.unavailable,self.skipped=enumerate_files(paths,kinds)
        self.skip_note=skipped_summary(kinds)
        self.output=None;self.backup=None;self.rows=[]
        self.device_rows={};self.device_count=0;self.include_devices=False
        self.process(False)
    def select_devices(self,enabled):
        if (self.output is not None or not self.device_rows or
                any(row['status']=='cancelled' for row in self.rows)):
            raise ValueError('当前没有可选择的设备属性，请重新检测')
        self.include_devices=enabled is True
        # Only switch between plans vetted by the worker. The UI never supplies
        # a field, a value, or an editable list of file paths.
        self.rows=[self.device_rows[i][self.include_devices] if i in self.device_rows else row
                   for i,row in enumerate(self.rows)]
        self._send_rows('selection',False)
    def _default_preview(self,index,row):
        if not row.get('canClean'):return row
        count=sum(1 for item in row['items'] if item.get('deviceOptional') and
                  item['action']=='clean' and device_kind(item['kind']))
        if not count:return row
        held=dict(row,items=keep_unselected(row['items']))
        held['canClean']=any(item['action']=='clean' for item in held['items'])
        if not held['canClean'] and held['status']=='ready':held['status']='unchanged'
        held['checks']=checklist(held)
        self.device_rows[index]=(held,row)
        self.device_count+=count
        return held
    def clean(self,custom=None):
        if self.output is not None or not self.rows or len(self.rows)!=len(self.files):raise ValueError('请先完成本轮检测')
        if any(r['status']=='cancelled' for r in self.rows):raise ValueError('请重新检测已取消的批次')
        try:self.output=make_output(custom or self.root)
        except OSError:
            self.send(event='chooseOutput');return
        self.process(True)
    def process(self,clean):
        rows=[];cancelled=False
        for i,(src,rel) in enumerate(self.files):
            def progress(title,detail=''):
                extra=detail if isinstance(detail,dict) else {}
                self.send(event='progress',title=title,detail='' if extra else detail,file=src.name,
                          index=i+1,total=len(self.files),operation="clean" if clean else "scan",**extra)
            old=self.rows[i].copy() if clean else {}
            backup={}
            try:
                if cancelled:raise Cancelled()
                check_stop(self.signal)
                if clean and old.get('status')=='failed':
                    # No readable original to back up. Preserve the first scan's error.
                    rows.append(old)
                    continue
                if clean:
                    progress('正在备份原件','保存独立的原件备份，核对 SHA-256')
                    check_stop(self.signal)
                    try:
                        if not self.backup:self.backup=make_output(self.output.parent,backup_for=self.output)
                        path=backup_original(src,rel,old,self.backup,self.signal)
                        backup=dict(backup=path,backupSha=old['sha'])
                    except Cancelled:raise
                    except Exception as exc:
                        raise BackupError('原件备份失败，已跳过此文件。'+shorten_err(exc)) from exc
                progress(('正在清理并复检' if old.get('canClean') else '正在分类保存原件') if clean else '正在检查文档属性')
                check_stop(self.signal)
                with tempfile.TemporaryDirectory(prefix='BidCheck-',ignore_cleanup_errors=True) as tmp:
                    work=Path(tmp)
                    if not clean:
                        row=run_worker(work,src,'',self.signal,progress)
                    elif old.get('canClean'):
                        row=run_worker(work,src,old['sha'],self.signal,progress,
                                       self.include_devices and i in self.device_rows)
                    else:row=old.copy()
                    if clean:
                        if row.get('sha')!=old.get('sha') or not old.get('sha'):
                            raise ValueError('源文件变化或无法完整读取，未生成副本。'+ ' '.join(row.get('errors',[])))
                        row.update(backup)
                        row['dest']=copy_result(src,rel,row,work/'out',self.output,self.signal)
                        if row.get('layout')=='未生成副本':
                            row['layout']='原样保存，未比对版式'
            except Cancelled:
                cancelled=True;row=dict(old,status='cancelled',cleaned=0,errors=['操作已取消，未发布该文件'],canClean=False)
            except Exception as exc:
                if isinstance(exc,BackupError):backup={}
                row=dict(old,status='failed',errors=[shorten_err(exc)],cleaned=0,canClean=False)
            row.update(backup)
            row.update(name=src.name,rel=str(rel),index=i,scope='metadata')
            row.setdefault('items',[])
            row.setdefault('format',src.suffix[1:].upper())
            if not row.get('checks') or row['status'] in ('failed','cancelled'):
                row['checks']=checklist(row)
            if not clean and not cancelled:
                row=self._default_preview(i,row)
                progress('逐项核对检测结果',dict(phase='audit',checks=row['checks']))
            rows.append(row)
        self.rows=rows
        if clean or cancelled:
            self.device_rows={};self.device_count=0;self.include_devices=False
        self._send_rows('done' if clean else 'scanned',cancelled)
    def _send_rows(self,event,cancelled):
        self.send(event=event,rows=self.rows,output=str(self.output or ''),skipped=self.skipped,
                  deviceCount=self.device_count,includeDevices=self.include_devices,
                  backup=str(self.backup) if any(r.get('backup') for r in self.rows) else '',
                  skipNote=self.skip_note,unavailable=self.unavailable,cancelled=cancelled)
    def report(self,path):
        if not self.rows:raise ValueError('没有可以导出的记录')
        p=Path(path)
        if p.suffix.lower()!='.html':raise ValueError('请选择 HTML 格式')
        if self.backup and p.resolve().is_relative_to(self.backup.resolve()):raise ValueError('请勿将报告和原件备份混放')
        if self.output and any(p.resolve().is_relative_to((self.output/name).resolve()) for name in ['已清理文件','无需清理','待人工复核']):raise ValueError('报告含原值，请另选存放目录')
        with p.open('x',encoding='utf-8') as f:f.write(build_report(self.rows,self.unavailable,self.skipped,self.skip_note))
        self.send(event='exported',path=str(p))

def main():
    if len(sys.argv)>1 and sys.argv[1]=='--worker':worker();return
    batch=Batch(sys.argv[1] if len(sys.argv)>1 else None)
    emit(event='ready',scope='metadata',catalog=CATALOG)
    for line in sys.stdin.buffer:
        try:
            msg=json.loads(line.decode('utf-8-sig'))
            if msg['cmd']=='scan':batch.scan(msg['paths'])
            elif msg['cmd']=='devices':batch.select_devices(msg.get('includeDevices'))
            elif msg['cmd']=='clean':batch.clean(msg.get('dest'))
            elif msg['cmd']=='report':batch.report(msg['path'])
            elif msg['cmd']=='reset':batch=Batch(batch.signal)
            elif msg['cmd']=='quit':break
        except Exception as exc:emit(event='error',message=shorten_err(exc))
if __name__=='__main__':main()
