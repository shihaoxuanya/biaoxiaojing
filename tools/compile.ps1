param([switch]$Smoke)
$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
$dest = Join-Path $project 'dist\BidPrivacy-1.4.2'
$compiler = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$exeName = -join ([char[]](0x6807,0x5C0F,0x51C0))
$target = if($Smoke){ @('/target:exe','/define:TEST',"/out:$dest\Smoke.exe") }else{ @('/target:winexe',"/out:$dest\$exeName.exe") }
& $compiler /nologo /platform:x64 /codepage:65001 /optimize+ @target "/win32icon:$project\desktop\shield.ico" /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll "/r:$dest\Microsoft.Web.WebView2.Core.dll" "/r:$dest\Microsoft.Web.WebView2.WinForms.dll" "$project\desktop\NativeFolder.cs" "$project\desktop\Launcher.cs"
if($LASTEXITCODE -ne 0){throw 'Launcher compilation failed.'}
