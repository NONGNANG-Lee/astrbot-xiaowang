$ErrorActionPreference = 'Stop'
$root = Join-Path $PSScriptRoot 'build\app'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
Push-Location $PSScriptRoot
try {
    & "$root\runtime\python.exe" -I -B -X utf8 "$PSScriptRoot\localize.py"
    if ($LASTEXITCODE) { throw 'Dashboard strings not found' }
    & $compiler /nologo /utf8output /codepage:65001 /target:winexe /platform:x64 /optimize+ /win32manifest:app.manifest /win32icon:AstrBot.ico /resource:brand.png,brand.png "/out:$root\AstrBotDesktop.exe" /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Core.dll /r:System.dll "/r:$root\Microsoft.Web.WebView2.Core.dll" "/r:$root\Microsoft.Web.WebView2.WinForms.dll" Desktop.cs Window.cs Frontend.cs
    if ($LASTEXITCODE) { throw 'Desktop build failed' }
    foreach ($item in 'desktop_engine.py', 'profile_transfer.py', '使用说明.txt') {
        if (Test-Path -LiteralPath $item) { Copy-Item -LiteralPath $item -Destination $root -Force }
    }
} finally { Pop-Location }
