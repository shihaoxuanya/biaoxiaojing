"""Classify explicit metadata keys only. A name is not proof of an identity."""
from __future__ import annotations
import re
import ipaddress
import unicodedata

_NAMES = {
    'userid': 'userId', 'provideruserid': 'providerUserId',
    'accountid': 'accountId', 'ownerid': 'ownerId', 'editorid': 'editorId',
    'authoruserid': 'authorUserId', 'userguid': 'userGuid', '用户标识':'用户标识',
    '用户id':'用户ID','账号id':'账号ID','账户id':'账户ID',
}
_DEVICES = {
    'deviceid':'deviceId', 'machineid':'machineId', 'computerid':'computerId',
    'hardwareid':'hardwareId','hardwaredeviceid':'hardwareDeviceId',
    'hwid':'hwid', '硬件id':'硬件ID', '设备id':'设备ID', '机器码':'机器码',
    '设备码':'设备码', '硬件标识':'硬件标识', '设备标识':'设备标识',
    'hardwareuuid':'hardwareUuid', 'machineguid':'machineGuid','deviceguid':'deviceGuid',
    'diskserialnumber':'diskSerialNumber', 'volumeserialnumber':'volumeSerialNumber',
    'deviceserialnumber':'deviceSerialNumber','biosserialnumber':'biosSerialNumber',
    'printername':'printerName','computername':'computerName','hostname':'hostName',
    'machinename':'machineName','workstation':'workstation', '计算机名':'计算机名',
    '主机名':'主机名','设备名称':'设备名称','硬盘序列号':'硬盘序列号',
}
_NAMES.update({
    'accountguid':'accountGuid', 'authoruid':'authorUid','authoraccount':'authorAccount',
    'windowsuserid':'windowsUserId','officeuserid':'officeUserId','operatorid':'operatorId',
    'lasteditorid':'lastEditorId','domainuser':'domainUser','sid':'SID','usersid':'userSID',
    'tenantid':'tenantId','organizationid':'organizationId','companyid':'companyId',
    'lastmodifierid':'lastModifierId','employeeid':'employeeId','员工编号':'员工编号',
    '登录账号':'登录账号','编辑者id':'编辑者ID','域账号':'域账号',
    'loginid':'loginId','memberid':'memberId','operatoruid':'operatorUid',
    'openid':'openId','unionid':'unionId','userprincipalname':'userPrincipalName',
    'objectuserid':'objectUserId','aaduserid':'aadUserId','accountsid':'accountSID',
    '用户编号':'用户编号','操作员编号':'操作员编号','用户唯一标识':'用户唯一标识',
})
_NAMES.update({
    'uid':'uid','useridstr':'userIdStr','wpsuserid':'wpsUserId','wpsuid':'wpsUid',
    'ksouserid':'ksoUserId','accountuid':'accountUid','useruuid':'userUUID',
    'loginuid':'loginUid','collaboratorid':'collaboratorId','creatoruserid':'creatorUserId',
    'modifieruserid':'modifierUserId','authoraccountid':'authorAccountId',
    'wps账号':'WPS账号','账号标识':'账号标识','账号编号':'账号编号',
})
_DEVICES.update({
    'hdeviceid':'hDeviceId','hardwareguid':'hardwareGuid','machinecode':'machineCode',
    'deviceidentifier':'deviceIdentifier','hddid':'hddId','diskid':'diskId',
    'hardwarefingerprint':'hardwareFingerprint','devicefingerprint':'deviceFingerprint',
    '设备指纹':'设备指纹','硬件指纹':'硬件指纹','设备唯一标识':'设备唯一标识',
    'pcname':'pcName','netbiosname':'netBIOSName','workstationname':'workstationName',
    'pcid':'pcId','hostid':'hostId','machineuuid':'machineUUID','deviceuuid':'deviceUUID',
    'cpuid':'cpuId','processorid':'processorId','harddiskserialnumber':'hardDiskSerialNumber',
    'motherboardserialnumber':'motherboardSerialNumber','mainboardserialnumber':'mainboardSerialNumber',
    'adapterid':'adapterId','networkadapterid':'networkAdapterId','volumeid':'volumeId',
    '硬件序列号':'硬件序列号','设备序列号':'设备序列号','机器名称':'机器名称','电脑名称':'电脑名称',
    '主板序列号':'主板序列号','打印机名称':'打印机名称','设备编号':'设备编号',
    '硬盘号':'硬盘号','硬盘编号':'硬盘编号','主板号':'主板号','cpu编号':'CPU编号','cpu序列号':'CPU序列号',
    '磁盘序列号':'磁盘序列号','硬盘sn':'硬盘SN','cpuserialnumber':'cpuSerialNumber',
    'diskserial':'diskSerial','hddserial':'hddSerial','processorserialnumber':'processorSerialNumber',
    'baseboardserialnumber':'baseboardSerialNumber','computeruuid':'computerUUID',
})
_PROVENANCE={'文件制作机器码','制作机器码','投标文件制作机器码','文件创建标识码','投标文件创建标识码',
             '文件标识码','软件序列号','计价软件加密锁号','制标机器码','制作工具标识'}

# Only individual, stand-alone fields. No inference from arbitrary substrings.
_PERSONAL_FIELDS = frozenset({
    'author','authorname','createdby','creator','creatorname','lastmodifiedby','modifiedby',
    'lastsavedby','lasteditor','lasteditorname','editorname','username','loginname',
    'windowsusername','operatorname','userfullname','userinitials','userid','accountname',
    'windowsuser','creatorusername','editorusername','loginuser','logonname','lastauthor',
    'authorinitials','lasteditorname','lastmodifiedbyemail','workemail','useremailaddress',
    'useremail','email','emailaddress','authoremail','editoremail','creatoremail','ownermail',
    'manager','company','organization','organisation','department','authorphone','userphone',
    '作者','作者姓名','创建人','创建者','编制人姓名','最后保存者','上次保存者','上次修改者',
    '最后修改者','编辑者','用户名','用户名称','用户id','用户标识','登录名','作者邮箱','用户邮箱',
    '邮箱','电子邮件地址','电子邮箱','电子邮件','邮箱地址','作者电话','公司','公司名称','经理','部门',
})
def personal_property(name) -> bool:
    """Caller still must verify the property type, references, context and permissions."""
    return re.sub(r'[\s._-]','',unicodedata.normalize('NFKC',str(name)).casefold()) in _PERSONAL_FIELDS

_SOURCE = re.compile(r'(?i)投标工具|制标工具|招投标平台|投标系统|交易平台|数字签名|电子签章|'
                     r'存证|防伪|审计记录|招标系统|机器码|标识码|平台校验|digital.?signature|'
                     r'certificate|license.?key|provenance|audit.?trail|bidder.?code|tender.?platform')
def protected_origin(name, value='') -> bool:
    return bool(_SOURCE.search(str(name)) or _SOURCE.search(str(value)))

def normalized_key(name):
    # Clark, prefixed XML, XMP and PDF names can all carry the same local key.
    value = unicodedata.normalize('NFKC',str(name)).strip().lstrip('/')
    local = value.rsplit('}',1)[-1].rsplit(':',1)[-1]
    return re.sub(r'[\s._-]', '',local).casefold()

def classify(name) -> tuple[str,str] | None:
    key = normalized_key(name)
    if key in _PROVENANCE:
        return '专用标识 · '+key,'仅报告文件中同名的字段，无法校验交易系统记录，不改写'
    if key == 'hdid':
        return '待核实标识 · hdid','字段含义取决于写入软件，不能单凭名称确定硬件来源。保留原值'
    if key in _NAMES:
        return '账号标识 · '+_NAMES[key], '可能是用户或账号的内部标识，保留原值供核对'
    if key in _DEVICES:
        return '设备标识字段 · '+_DEVICES[key], '仅凭文件中的字段无法确认实际设备，保留原值供核对'
    return None

def standalone_contact(name, value):
    """Match one typed private value in a standard user-defined string only.

    The caller verifies the format, property definition, links, document
    protection and dependencies. Never apply to arbitrary XML or text.
    """
    if not isinstance(value,str) or protected_origin(name, value):
        return None
    key = re.sub(r'[\s._-]', '',unicodedata.normalize('NFKC',name).casefold())
    s = value.strip()
    if key in {'ip','ipaddress','localip','localipaddress','ipv4','ipv6','ip地址','本机ip','本机ip地址'}:
        if '%' in s or len(s)>45:return None
        try:
            return '疑似 IP 地址' if ipaddress.ip_address(s).version==4 else '疑似 IPv6 地址'
        except ValueError:
            return None
    if key in {'mac','macaddress','macaddr','localmac','mac地址','网卡地址','物理地址'}:
        if re.fullmatch(r'(?i)(?:[a-f0-9]{12}|(?:[a-f0-9]{2}[:-]){5}[a-f0-9]{2}|(?:[a-f0-9]{4}\.){2}[a-f0-9]{4})',s):
            return '疑似 MAC 地址'
    if key in {'hdid','computername','hostname','machinename','pcname','workstationname',
               'netbiosname','计算机名','主机名','机器名称','电脑名称','设备名称'}:
        if re.fullmatch(r'[\w.-]{1,128}',s):
            return classify(name)[0]
    return None

# Only explicit key/value tokens in a known metadata field. No searches over
# page streams, paragraphs, cell values, form values or arbitrary binary data.
_PAIR = re.compile(
    r'''(?ix)(?<![a-z0-9_])["']?'''
    r'''(?P<key>[a-z_\u3400-\u9fff][a-z0-9_\u3400-\u9fff.-]{0,47}|'''
    r'''(?:provider[ ]?)?user[ ]id|h[ ]?d[ ]?id|(?:hardware[ ]?)?(?:device|machine|computer|account|hardware|hw)[ ]id)'''
    r'''["']?\s{0,12}[:=：]\s{0,12}''')
_VALUE = re.compile(
    r'''(?:"(?P<dbl>[^"\r\n]+)"|'(?P<single>[^'\r\n]+)'|(?P<bare>[^\s"'&;|<>{}\[\],，；]+))''')

def iter_pairs(value):
    if not isinstance(value,str) or not any(c in value for c in (':','=','：')):
        return
    for hit in _PAIR.finditer(value):
        field=hit['key']
        if not classify(field):continue
        match=_VALUE.match(value,hit.end())
        if not match:continue
        raw=match['dbl'] or match['single'] or match['bare']
        if raw.strip():
            yield field,raw
