# 标小净 1.4.2 · Windows 部署指南

[返回首页](../README.md) · [部署到办公电脑](#部署到办公电脑) · [首次运行与验收](#首次运行与验收) · [从源码构建](#从源码构建) · [离线部署](#离线部署) · [常见问题](#常见问题)

**只使用软件**，请按前两节操作。**只有仓库源码**，请先在一台构建机上完成[从源码构建](#从源码构建)，再把生成的程序交给使用者。处理文档时无需启动服务器、配置数据库或登录账号。

## 部署到办公电脑

### 1. 确认环境

使用 Windows 10 或 11 x64，系统盘建议预留至少 2 GB。存放标书的磁盘还需留出原件备份、处理副本的空间，批量处理时建议另外预留所选文件总大小的两倍以上。运行程序的账户需要能写入本地临时目录、用户目录和标书所在的上级目录。

| 组件 | 用途 | 缺少时的操作 |
| --- | --- | --- |
| [.NET Framework 4.8](https://dotnet.microsoft.com/zh-cn/download/dotnet-framework/net48) | 运行 Windows 桌面程序 | 安装运行时，已具备兼容版本可跳过 |
| [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/#download) | 显示主界面 | 选择 Evergreen Runtime，离线电脑使用 Standalone Installer 的 x64 包 |
| [Visual C++ x64 运行库](https://learn.microsoft.com/zh-cn/cpp/windows/latest-supported-vc-redist?view=msvc-170) | 加载文档与排版组件 | 安装兼容 2015–2022 的 v14 x64 可再发行组件 |

程序已包含处理文档所需的 Python 和 LibreOffice 组件。办公电脑无需另装 Python、Microsoft Office、WPS 或 LibreOffice。若公司统一管理系统组件，请由管理员安装缺失项。

### 2. 根据收到的文件启动

- **收到 `标小净-1.4.2.exe`**，把它放在本地目录，双击打开。首次启动会核验并展开约 721 MiB 的组件，后续启动会核验并复用缓存。无需手动进入缓存目录。
- **收到 `标小净-1.4.2-win-x64.zip`**，右键选择“全部解压缩”，解压至新的短路径，例如 `C:\Apps\BXJ`，打开其中的 `BidPrivacy\标小净.exe`。保留同目录的 `app`、`runtime`、`vendor`、`LibreOffice` 和 DLL 文件。
- **收到 `标小净-1.4.2-source.zip` 或仓库下载的 ZIP**，解压后找到同时包含 `app`、`desktop`、`tools` 的目录。这里是源码根目录，请继续按[从源码构建](#从源码构建)操作。

当前程序没有代码签名。请从可信的分发者获取程序。若对方提供了校验值，可在程序所在目录打开 PowerShell 执行以下命令，将结果与对方提供的 SHA-256 逐字对照。如不一致，先重新获取文件。

```powershell
Get-FileHash -LiteralPath .\标小净-1.4.2.exe -Algorithm SHA256
```

### 3. 批量部署与升级

先在一台目标电脑上完成下方验收，再分发同一份已核验程序。每位 Windows 用户首次启动时都会在自己的 `%LOCALAPPDATA%\BidPrivacy` 下准备组件。不要把缓存目录、内部报告、标书或备份一起分发。

升级前关闭旧程序，保留原有备份，将新程序放在独立目录后重新验收。使用 ZIP 时请整包解压，避免新旧组件混用。

## 首次运行与验收

1. 在本地新建一个可写的测试文件夹。准备一份无签章、无宏、无加密的测试 DOCX。在文档属性中将作者设为“测试作者”，写一段便于核对的文字，保存后关闭文件。也可让同事提供这份样本。
2. 双击程序，确认看到“将标书拖到这里”。点“选择文件”导入样本，在“检测详情”里核对作者原值。
3. 点“一键清理”，等属性复检和版式对照结束。若样本只有可处理项，应看到“复检通过”。若有保留项，点“查看待复核项”确认原因。
4. 点“查看原件备份”确认备份存在，在结果目录打开清理副本，核对正文、页数和版式。原件与备份应保持原作者信息。
5. 重新打开标小净，用“选择文件”直接导入清理副本，确认不再检出“测试作者”。如打开副本时又保存了文件，编辑器可能重新写入作者信息，请用刚生成的副本测试。

只做检测时不会生成清理结果。保存后的文件分类及恢复步骤见[首页说明](../README.md#如何查看结果和恢复原件)。

## 从源码构建

以下步骤用于准备可以交给其他电脑运行的 Windows 程序。请在**同一个 64 位 PowerShell 窗口**中按顺序执行。某一步报错时先解决错误，再继续下一步。建议使用新的短路径工作目录，避免旧依赖或旧版构建产物影响结果。

### 1. 准备构建机

先满足[办公电脑的运行环境](#部署到办公电脑)，再准备下列组件。

| 工具 | 要求 |
| --- | --- |
| Git | 克隆私有仓库时使用有权限的账号。已有源码 ZIP 可跳过克隆。 |
| [CPython 3.12](https://www.python.org/downloads/release/python-31210/) | 使用完整的 Windows x64 安装，启用 pip。构建脚本会复制标准库和 DLL。 |
| [LibreOffice x64](https://www.libreoffice.org/download/download-libreoffice/) | 安装在 `%ProgramFiles%\LibreOffice`。1.4.2 测试环境使用 26.2.3.2。换版本后请复测排版。 |
| .NET Framework C# 编译器 | 脚本调用系统目录中的 `Framework64\v4.0.30319\csc.exe`。 |
| [WebView2 SDK 1.0.2903.40](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.2903.40) | 第 4 步下载并解压。SDK 提供编译引用，办公电脑上的 WebView2 Runtime 负责显示界面。 |

### 2. 获取源码并核对工具

从 GitHub 或 Gitee 任选其一。在准备存放项目的目录中执行。若使用 Gitee，把下方仓库地址换成 `https://gitee.com/rhoxy/biaoxiaojing.git`。若已解压源码，直接进入含 `tools\build.py` 的目录。

```powershell
git clone --branch main https://github.com/shihaoxuanya/biaoxiaojing.git
if ($LASTEXITCODE -ne 0) { throw '克隆失败，请检查网络和仓库权限。' }
Set-Location .\biaoxiaojing
Get-Item .\tools\build.py, .\tools\pack.py, .\desktop\shield.ico
```

本机有多个 Python 版本时，显式选中 3.12，避免默认版本不匹配。

```powershell
$python = py -3.12 -c "import sys; print(sys.executable)"
if (!$python) { throw '请检查 Python 安装位置。' }
```

如果没有 `py` 命令或 3.12 未注册，把 `$python` 直接设为完整解释器路径，例如 `$python = 'C:\Python312\python.exe'`。然后执行环境检查。

```powershell
$ErrorActionPreference = 'Stop'
& $python -c "import sys, struct; print(sys.version); assert sys.version_info[:2] == (3, 12) and struct.calcsize('P') == 8"
if ($LASTEXITCODE -ne 0) { throw '请使用 64 位 Python 3.12。' }
$base = & $python -c "import sys; print(sys.base_prefix)"
foreach ($name in 'python.exe','python3.dll','python312.dll','vcruntime140.dll','vcruntime140_1.dll','LICENSE.txt','DLLs','Lib') {
    if (!(Test-Path -LiteralPath (Join-Path $base $name))) { throw "Python 缺少 $name" }
}
$csc = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$lo = "$env:ProgramFiles\LibreOffice\program\soffice.com"
Get-Item -LiteralPath $csc, $lo | Select-Object FullName
& $python -m pip --version
if ($LASTEXITCODE -ne 0) { throw '请在 Python 安装程序中启用 pip。' }
```

应看到 Python 3.12.x、编译器与 `soffice.com` 的完整路径，以及 pip 版本。若出现“缺少”提示，请先修正安装路径或补齐组件。

### 3. 安装文档处理依赖

在项目根目录执行。依赖写入 `vendor`，保留各包的 `.dist-info` 目录和许可证。首次安装使用空目录，避免多个版本混在一起。

```powershell
$packages = @(
    'pikepdf==10.18.5', 'pypdfium2==5.15.2', 'Pillow==13.0.0',
    'lxml==6.2.1', 'olefile==0.47', 'packaging==26.4', 'defusedxml==0.7.1'
)
& $python -m pip install --only-binary=:all: --no-compile --target .\vendor $packages
if ($LASTEXITCODE -ne 0) { throw 'Python 依赖安装失败。' }
```

### 4. 下载并核验 WebView2 SDK

```powershell
New-Item -ItemType Directory -Path .\deps -Force | Out-Null
$url = 'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.2903.40/microsoft.web.webview2.1.0.2903.40.nupkg'
Invoke-WebRequest -Uri $url -OutFile .\deps\wv.zip -UseBasicParsing -TimeoutSec 900
$expected = 'EF128016DD1E51C59178C827ED5B8AA3322C57AFA8675D930F8109505542AD74'
if ((Get-FileHash .\deps\wv.zip -Algorithm SHA256).Hash -ne $expected) {
    throw 'SDK 校验失败，请核对下载地址和版本。'
}
Expand-Archive -LiteralPath .\deps\wv.zip -DestinationPath .\deps\wv
Get-Item -LiteralPath .\deps\wv\lib\net462\Microsoft.Web.WebView2.Core.dll,
    .\deps\wv\lib\net462\Microsoft.Web.WebView2.WinForms.dll,
    .\deps\wv\runtimes\win-x64\native\WebView2Loader.dll | Select-Object Name
```

成功后能看到三个 DLL 文件名。解压后的目录应为 `deps\wv\lib` 和 `deps\wv\runtimes`。使用浏览器手动下载时，若文件后缀为 `.nupkg`，把文件保存为 `deps\wv.zip` 后从校验步骤继续。

### 5. 组装运行目录并编译

```powershell
& $python -B .\tools\build.py
if ($LASTEXITCODE -ne 0) { throw '组装运行目录失败。' }
& .\tools\compile.ps1
$dist = '.\dist\BidPrivacy-1.4.2'
$runtime = Join-Path $dist 'runtime\python.exe'
Get-Item -LiteralPath $runtime, (Join-Path $dist '标小净.exe') | Select-Object FullName
```

此时可双击 `dist\BidPrivacy-1.4.2\标小净.exe` 预览程序。这个目录里的启动器依赖同目录组件，请保留整套目录，测试后关闭窗口再继续。仓库已含图标 `desktop\shield.ico`。

### 6. 验证备份和五种文档格式

测试使用合成文档，检查原件、备份、清理副本和版式。请确认两个测试都显示 `OK`，且没有 `skipped`。若提示找不到解释器，请先回到第 5 步检查运行目录。

```powershell
$env:BID_TEST_DIST = '1'
& $runtime -I -B -X utf8 .\tests\test_backup.py -v
if ($LASTEXITCODE -ne 0) { throw '备份测试失败。' }
& $runtime -I -B -X utf8 .\tests\test_formats.py -v
if ($LASTEXITCODE -ne 0) { throw '文档测试失败。' }
```

### 7. 生成交付文件

先生成源码、运行包和校验清单，再由 `build_single.py` 读取并核验运行包。构建过程会写入 `release`，如需保留旧版本请另存。

```powershell
& $runtime -I -B -X utf8 .\tools\pack.py
if ($LASTEXITCODE -ne 0) { throw '运行包生成失败。' }
& $runtime -I -B -X utf8 .\tools\build_single.py
if ($LASTEXITCODE -ne 0) { throw 'EXE 生成失败。' }
$hash = (Get-FileHash .\release\标小净-1.4.2.exe -Algorithm SHA256).Hash
$line = Get-Content .\release\SHA256SUMS-标小净-1.4.2-single.txt -Encoding UTF8
if ($line -ne "$hash  标小净-1.4.2.exe") { throw 'EXE 校验失败。' }
Get-Item .\release\标小净-1.4.2.exe | Select-Object FullName, Length
```

| 生成文件 | 用途 |
| --- | --- |
| `release\标小净-1.4.2.exe` | 直接交给办公用户运行 |
| `release\SHA256SUMS-标小净-1.4.2-single.txt` | 核对交付 EXE 的 SHA-256 |
| `release\标小净-1.4.2-win-x64.zip` | 完整运行目录，解压后使用 |
| `release\标小净-1.4.2-source.zip` | 源码、文档、测试和构建脚本 |
| `release\SHA256SUMS-标小净-1.4.2.txt` | 核对两个 ZIP 的 SHA-256 |

### 8. 验证最终程序

用刚生成的 `release\标小净-1.4.2.exe` 启动一次，等主界面出现后关闭。按[首次运行与验收](#首次运行与验收)手动验证，或继续执行以下命令。命令通过本次运行包的摘要定位真实缓存，检查备份、清理、报告和重新打开副本后的复检结果。

```powershell
$zip = '.\release\标小净-1.4.2-win-x64.zip'
$id = (Get-FileHash $zip -Algorithm SHA256).Hash.Substring(0,16).ToLowerInvariant()
$cache = Join-Path $env:LOCALAPPDATA "BidPrivacy\1.4.2-$id"
& $runtime -I -B -X utf8 .\tests\test_single_runtime.py $cache -v
if ($LASTEXITCODE -ne 0) { throw '启动后的运行环境验证失败。' }
```

如果还要分发 ZIP，可额外运行下面的解压测试。该测试需要系统安装微软雅黑字体。

```powershell
& $runtime -I -B -X utf8 .\tests\test_portable.py -v
if ($LASTEXITCODE -ne 0) { throw '运行包验证失败。' }
```

## 离线部署

**办公电脑不联网。** 在构建机上完成第 7、8 步，将已校验的 EXE 和对应校验清单带到目标电脑。若系统缺少运行库，提前从[组件表](#部署到办公电脑)所列官网准备离线安装包。在目标电脑上核对文件摘要，再进行首次验收。日常处理不依赖网络。

**构建机也不联网。** 预先准备源码、完整的 Python 3.12 x64、LibreOffice x64、系统运行库和 WebView2 SDK 压缩包。SDK 应放到项目的 `deps\wv.zip`。Python 依赖可按下列任一方式准备。

- **已有同版构建产物**，从可信的 1.4.2 运行包中复制整个 `BidPrivacy\vendor` 文件夹到源码根目录，确认能看到 `vendor\pikepdf` 和 `vendor\packaging-26.4.dist-info`。不要复制到 `vendor\vendor`。跳过第 3 步和第 4 步的下载命令，直接从 `$expected = ...` 开始校验、解压，然后执行第 5 步及后续步骤。
- **需要准备离线安装包**，在联网的 Windows x64 电脑上准备相同的 Python 3.12，设置第 2 步的 `$python`，并只执行第 3 步定义 `$packages` 的部分。然后下载依赖。

```powershell
& $python -m pip download --only-binary=:all: --dest .\wheels $packages
if ($LASTEXITCODE -ne 0) { throw '下载依赖失败。' }
```

将 `wheels` 整个目录复制到离线电脑的项目根目录。在离线电脑上同样设置 `$python` 和 `$packages`，再执行以下命令。随后从第 4 步的 SDK 校验继续。

```powershell
& $python -m pip install --no-index --find-links .\wheels --only-binary=:all: --no-compile --target .\vendor $packages
if ($LASTEXITCODE -ne 0) { throw '离线依赖不完整。' }
```

## 常见问题

| 遇到的情况 | 处理办法 |
| --- | --- |
| 下载仓库后看不到 EXE | 仓库提供源码。可以向维护者索取已构建程序，或按上文从源码构建。 |
| 双击后界面空白或提示组件缺失 | 检查 WebView2 Runtime、.NET Framework 和 x64 运行库。使用 ZIP 时，确认已完整解压，程序旁的 DLL 和目录都在。 |
| 版本不匹配或缺少 `python312.dll` | 在构建机执行 `& $python -V` 并核对第 2 步的文件清单。使用完整的 3.12 x64 解释器。 |
| 找不到 `soffice.com` | 构建脚本从 `%ProgramFiles%\LibreOffice` 复制排版组件。检查安装目录和位数，再执行第 5 步。 |
| 提示无法运行 `compile.ps1` | 在组织允许的 PowerShell 环境中运行已审阅的项目脚本。如果策略禁止运行，请联系管理员。 |
| 下载超时、找不到依赖或 SDK 校验失败 | 检查网络、Python 版本和包名，或按[离线部署](#离线部署)准备已核验的组件。不要跳过校验。 |
| 文件夹中有文件但显示未找到支持的文档 | 检查扩展名。程序会跳过临时文件、历史结果和备份目录。检查指定副本时请直接选择文件。 |
| 检测完成但没有副本 | 只检测不会写文件。点“一键清理”或“分类保存原件”后，核对输出位置、目录写入权限和剩余磁盘空间。 |
| 进度显示 8 / 8 仍在等待 | 属性检查已完成，程序可能仍在导出原件和副本的临时对照页。等最终结果再取文件。 |
| 版式核对超时或不一致 | 打开“查看待复核项”。程序会丢弃未通过验证的候选副本，分类保存的“版式待核”文件保持原样。 |
| 重新编辑后又发现作者 | 编辑器保存时可能重新写入属性。请对最终要提交的文件重新检查。 |

## 维护与复测

修改 `app` 或 `desktop` 后，从第 5 步重新组装、编译和测试。依赖或排版组件版本变化时建议在新目录构建。`tools/build.py` 会增量复制现有组件，旧文件可能留在已有的运行目录中。

- [检查项目](../app/checklist.json)定义了界面与报告共用的八类项目。[属性解码](../app/encoded_metadata.py)处理可识别的编码记录，[复检](../app/check.py)负责从磁盘重新读取副本，核对字段和结构。
- [批处理](../app/main.py)负责备份、分类和报告。[排版检查](../app/render_office.py)为原件和副本生成临时对照页，不向打印机发送任务。
- [桌面程序](../desktop/Launcher.cs)负责窗口、文件选择和调用处理进程。[启动程序](../desktop/SingleFile.cs)按版本和运行包摘要核验缓存。
- [检查规则](../使用说明.txt)列出清理条件、附件限制及保留项。[验收记录](../验收记录.txt)说明各类合成样本、风险测试和已知限制。

需要扩大复测范围时，在第 5 步的环境中运行下列脚本。它们会在发现失败时停止，便于定位具体项目。

```powershell
$env:BID_TEST_DIST = '1'
$suites = @(
    'encoded', 'office_props', 'metadata', 'identifiers', 'hidden',
    'checklist', 'render_limits', 'render_large', 'guardrails', 'batch'
)
foreach ($suite in $suites) {
    & $runtime -I -B -X utf8 ".\tests\test_$suite.py" -v
    if ($LASTEXITCODE -ne 0) { throw "测试失败 $suite" }
}
```

界面测试 `tests/ui.cjs` 另需 Node.js、Playwright 和 Chrome。开发用的 `test_legacy.py` 需要 `python-docx` 和 `openpyxl`，`test_pdf.py` 需要 `reportlab`。这些工具无需安装到办公电脑。
