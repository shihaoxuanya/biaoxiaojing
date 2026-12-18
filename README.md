# 标小净 1.4

标小净是一款在 Windows 本机运行的标书隐私检查工具。拖入 Word、Excel、PDF 或文件夹，即可检查文档属性和底层标识。程序在清理前备份原件，生成副本后重新检查，并将需要人工复核的文件单独归类。

本仓库提供源代码、构建脚本和测试，不含打包后的 EXE、运行库或用户文档。详见[使用说明](使用说明.txt)和[验收记录](验收记录.txt)。

## Windows 单文件版

分发时只需发送 `release/标小净.exe`，双击即可打开。单文件版沿用绿色版的
Windows 10/11 x64、.NET Framework 4.8、WebView2 及 Visual C++ 2015–2022 x64 运行库要求。
首次运行会把内置的运行包解压到 `%LOCALAPPDATA%\BidPrivacy\1.4-<运行包摘要前16位>`，
约占 721 MiB。后续启动会核验组件并复用缓存。缓存异常时旧目录会保留并加上 .old- 后缀。
原件备份和处理结果沿用原有目录。使用说明中手动解压的步骤只适用于 ZIP 版。

构建前先按照下方流程生成 1.4 运行包和校验文件。然后在项目根目录运行以下命令。

```powershell
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tools\build_single.py
```

构建脚本校验运行包，生成逐文件摘要，再将运行包和清单嵌入启动器。
单文件版的 SHA-256 保存在 `release/SHA256SUMS-标小净-1.4-single.txt`。当前 EXE 未做数字签名。
要回归测试实际运行环境，先启动一次单文件版，再运行以下命令。

```powershell
$id = (Get-FileHash .\release\标小净-1.4-win-x64.zip).Hash.Substring(0,16).ToLowerInvariant()
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_single_runtime.py "$env:LOCALAPPDATA\BidPrivacy\1.4-$id"
```

## 1.4 版的编码记录与备份

app/encoded_metadata.py 对属性值执行有限层解码。只有整条记录可识别且所有字段均符合清理条件，
容器检查通过后才能修改独立属性。对关联域、混合记录、冲突键、专用来源、签章和未知结构保守处理。
app/scan_context.py 汇总逐层证据，app/check.py 在写盘后用新的 Context 重新解码。清理操作先在同级
的独立备份目录按原子方式生成可恢复文件，并在输出前核对备份与源文件的 SHA-256。
对于同步目录，文件仍可能由系统服务同步。

## 排版复检

每份文件的处理进程直接调用独立配置的 LibreOffice 排版程序。临时配置不加载文档打印机设置。
仅在导出子进程内设置 SAL_DISABLE_DEFAULTPRINTER 和 SAL_DISABLE_PRINTERLIST，避免等待系统默认打印机和打印队列。配置的作用范围参见 [LibreOffice 26.2 的 VCL 打印机实现](https://github.com/LibreOffice/core/blob/libreoffice-26-2/vcl/source/gdi/print.cxx#L339-L400)。

原件与候选副本分别导出。单次导出按字节数与图片数分配 120 至 240 秒，外层 Office 清理进程使用 780 秒的总时限。第二次属性检查和结构检查均通过后，才进入版式核对。版式核对单独失败时，保留原件清单，把原定要清理的属性标为未清理，丢弃临时副本。

## 逐项核对

app/checklist.json 是首页图例、分类说明和报告共用的八类项目。app/checklist.py 依据本次实际解析的字段、附件数、错误和保护标记汇总。解析完成后，界面将核对结果逐项展示。动画可以跳过，并遵循 Windows 减少动态效果的设置。复检重新读取副本，结构和页面比对通过后才标明已清理。批量处理对每份文件分别计算，并报告未检查的扩展名和数量。

## 本版的处理范围

程序仅从已知的属性结构、设备及路径字段、链接目标和嵌入对象的元数据收集线索。
所有文件采用相同范围。旧版发来的模式、项目关键词和 OCR 开关不会重新启用内容扫描。
原始正文、单元格、批注或修订的文字不会进入匹配器。结构检查可以识别引用个人属性的
动态域，以免清理后破坏显示。对照渲染只比较页面几何与像素。
本版不使用文字识别组件、暗标规则库、Excel 数值求值器或正文字体检查。

- desktop 包含 .NET Framework WinForms、WebView2 启动器和系统对话框。
- app/index.html、app/ui.js 提供文件选择、检测结果、分类保存及报告入口。
- app/main.py 完成批次调度、输出校验和报告。子进程按文件隔离，失败时继续。
- app/identifiers.py 统一识别命名属性、账号、设备字段和元数据中的显式键值对。
  app/image_privacy.py 对可验证的 JPEG、PNG 进行无损属性清理。
- app/scan_context.py 对传入的属性值识别 IP、MAC 和路径，接收图片和嵌套对象。
- app/office_modern.py、app/legacy_office.py、app/portable_pdf.py 分别解析 OOXML、
  OLE 和 PDF。app/check.py 负责清理、重读及复检，app/render_office.py 在临时目录渲染副本。
- tests 只使用合成样本。app 不需要联网接口或本地 HTTP 服务。

复检逐项核对保留证据、嵌套对象摘要、允许的修改范围和本机页面渲染。
仅更改部分字段的文件使用 partial 状态，单独归入待人工复核目录。
普通自定义属性清理只清空值，保留用户定义。专用结构、签名、关联记录和附件不会按同名属性改写。

联系人字段结构参考微软的 [Word 人员记录](https://learn.microsoft.com/en-us/openspecs/office_standards/ms-docx/decfeb01-8545-446a-974d-be3c5656ed85)、
[Word 联系信息](https://learn.microsoft.com/en-us/openspecs/office_standards/ms-docx/92bc9ffe-4270-434f-9b6e-9b651483b8b9) 和
[Excel 人员记录](https://learn.microsoft.com/en-us/openspecs/office_standards/ms-xlsx/6274371e-7c5c-46e3-b661-cbeb4abfe968)。

## 从配套发行包离线重新生成

解压源码包，将 1.4 版运行包中的 BidPrivacy 文件夹放入源码的 dist 目录，并将此文件夹改名为 BidPrivacy-1.4。
确认 dist/BidPrivacy-1.4/runtime/python.exe 存在。下面的 PowerShell 命令从源码目录执行。

```powershell
Copy-Item -Path 'app\*.*' -Destination 'dist\BidPrivacy-1.4\app'
& .\tools\compile.ps1
$env:BID_TEST_DIST = '1'
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_encoded.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_backup.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_office_props.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_metadata.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_identifiers.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_hidden.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_checklist.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_formats.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_render_limits.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_render_large.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_guardrails.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_batch.py -v
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tools\pack.py
& .\dist\BidPrivacy-1.4\runtime\python.exe -I -B tests\test_portable.py -v
```

另可运行 tools/probe_properties.py 复现两轮显式修改对照。合成文件与结果写在 qa 下。

tools/pack.py 只收录指定目录，验证运行包中的应用文件与源码一致，生成 SHA256SUMS-标小净-1.4.txt。
请在短路径测试完整解压，避免 Windows 的路径长度限制。tools/compile.ps1 -Smoke
生成隐藏的界面测试入口，参数为合成 PDF 的绝对路径。日常运行版不包含该入口。

## 开发环境

- Windows 64 位 CPython 3.12，系统 .NET Framework 64 位编译器。
- vendor 使用 pip --target 安装 pikepdf 10.18.5、pypdfium2 5.15.2、Pillow 13.0.0、
  lxml 6.2.1、olefile 0.47、packaging 26.4 和 defusedxml 0.7.1。
- deps/wv 为 Microsoft.Web.WebView2 1.0.2903.40 NuGet 包解压目录。
- 本次随包排版组件取自本机 Program Files 下的 LibreOffice 26.2.3.2 x64。
  tools/build.py 复制 Python、应用、运行库、排版组件和许可文件。依次运行 tools/icon.py、
  tools/build.py、tools/compile.ps1 和 tools/pack.py 可从开发组件构建。
- test_legacy.py 合成旧版样本需额外安装 python-docx、openpyxl 等开发库。
  BID_LO_DIR 可指向随包的 LibreOffice/program。tests/ui.cjs 需 Playwright、Chrome 和 Node，截图放在 output/playwright 目录。
  这些测试依赖无需在最终用户电脑上安装。
