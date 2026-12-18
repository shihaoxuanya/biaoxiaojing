"""Evidence-based coverage, shared by the progress screen, details and report."""
from pathlib import Path
import json
import re

CATALOG=json.loads(Path(__file__).with_name("checklist.json").read_text(encoding="utf-8"))
DETAILS={
    "pdf":{"structure":"PDF 对象、签名域、加密与活动内容","properties":"Info、XMP、作者、创建程序","accounts":"userId、邮箱、PDF 隐藏属性","history":"批注署名与增量保存记录"},
    "docx":{"accounts":"userId、WPS 记录与多层编码属性","history":"批注作者、修订者与修订标识"},
    "xlsx":{"accounts":"userId、协作者与多层编码属性","history":"批注署名与可读的编辑记录"},
    "doc":{"accounts":"用户属性、OLE 自定义字段","history":"批注与修订作者记录"},
    "xls":{"accounts":"工作簿用户、OLE 自定义字段","history":"批注作者与编辑记录"},
}
def category(item):
    kind,loc=item["kind"],item["where"]
    if kind.startswith("内嵌文件"):return "embedded"
    if kind.startswith(("疑似 IP","疑似 MAC","本地或共享路径","邮件链接","外部","PDF 链接")) or re.search("路径|外链|超链接|网络|文件引用|关联模板",kind):return "network"
    if "设备" in kind or "hdid" in kind.casefold() or "打印机" in kind:return "devices"
    if re.search("批注|修订|增量|文档标识|版本记录|注释作者|刷新者",kind) or "修订次数" in loc:return "history"
    if re.search("加密|签章|签名|机器码|来源标记|专用标识",kind):return "structure"
    if re.search("账号标识|编辑权限|用户|联系人|文档变量|登录|邮箱|个人自定义",kind):return "accounts"
    if kind.startswith("图片属性"):return "images"
    if re.search(r"(?i)(?:user[_-]?id|user[_-]?name|e-?mail|登录|邮箱|用户名)",loc.rsplit(" / ",1)[-1]):return "accounts"
    return "properties"

def checklist(row, *, previous=None):
    """Use the actual initial scan or a freshly read copy. No guessed pass states."""
    ext=row.get("format","").lower().lstrip(".")
    details=DETAILS.get({"docm":"docx","xlsm":"xlsx"}.get(ext,ext),{})
    retained=bool(row.get("layoutOnly"))
    incomplete=bool(row.get("unknown") or row.get("blocks") or (row.get("errors") and not retained) or
                    row.get("status") in ("failed","cancelled"))
    bins={c["id"]:{"clean":0,"info":0,"review":0,"removed":0} for c in CATALOG}
    for i in row.get("items",[]):
        bins[category(i)][i["action"]]+=1
    for i in (previous or {}).get("items",[]):
        if i["action"]=="clean":bins[category(i)]["removed"]+=1
    checks=[]
    for c in CATALOG:
        key=c["id"]
        counts=bins[key]
        clean,keep,info,removed=counts["clean"],counts["review"],counts["info"],counts["removed"]
        if retained and clean:
            counts.update(clean=0,retained=clean)
        objects={"images":row.get("images",0),"embedded":row.get("attachments",0)}.get(key)
        if incomplete:
            state="limited"
            label="需复核" if key=="structure" and row.get("errors") else "部分检查" if keep+info+clean else "未能核实"
        elif keep or (previous is not None and clean):
            state,label="review",f"{keep+clean if previous is not None else keep} 项待核对"
        elif clean and retained:state,label="retained",f"{clean} 项未清理"
        elif clean:state,label="found",f"{clean} 项可清理"
        elif removed:state,label="removed",f"已清理 {removed} 项"
        elif objects==0:state,label="na","不适用"
        elif objects:state,label="checked",f"已查 {objects} "+("张" if key=="images" else "件")
        elif info:state,label="checked",f"{info} 项记录"
        elif key=="structure":state,label="checked","已检查"
        else:state,label="checked","未检出"
        checks.append(dict(id=key,name=c["name"],brief=details.get(key,c["brief"]),state=state,
                           label=label,**counts))
    return checks
