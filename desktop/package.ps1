# Package only the public application. Personal profiles never belong in build\app.
$ErrorActionPreference = 'Stop'
$build = Join-Path $PSScriptRoot 'build'
$root = Join-Path $build 'app'
$tools = Join-Path $build 'tools'
$src = Join-Path $root 'DesktopSource'
if ((Test-Path -LiteralPath "$root\data") -or (Test-Path -LiteralPath "$root\runtime\venv") -or
    (Test-Path -LiteralPath "$root\runtime\env") -or (Test-Path -LiteralPath "$root\engine\data")) {
    throw 'User data or a development environment is present'
}
& "$PSScriptRoot\build-shell.ps1"
New-Item -ItemType Directory -Path $src -Force | Out-Null
$files = @('app.manifest','AstrBot.ico','brand.png','Desktop.cs','Frontend.cs','Window.cs','build-shell.ps1',
    'make-lock.py','localize.py','desktop_engine.py','profile_transfer.py','icon.py','stage-runtime.ps1',
    'windows-requirements.txt','setup.iss','test_engine.py','package.ps1','BUILD.md')
foreach ($name in $files) { Copy-Item -LiteralPath "$PSScriptRoot\$name" -Destination $src -Force }
Copy-Item -LiteralPath "$tools\AstrBot-4.30.5.zip" -Destination $src -Force
Copy-Item -LiteralPath "$root\engine\LICENSE" -Destination $src -Force
Copy-Item -LiteralPath "$tools\inno-bin\license.txt" -Destination "$root\Licenses\InnoSetup.txt" -Force
Copy-Item -LiteralPath "$PSScriptRoot\ThirdParty.txt" -Destination "$root\Licenses" -Force
Copy-Item -LiteralPath "$PSScriptRoot\ThirdParty.txt" -Destination $src -Force
foreach ($file in 'VC_redist.x64.exe','WebView2SetupX64.exe') {
    $sig = Get-AuthenticodeSignature -FilePath "$tools\$file"
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {
        throw "Unexpected signature on $file"
    }
}
& "$tools\inno-bin\ISCC.exe" --quiet "$PSScriptRoot\setup.iss" *> "$build\setup-compile.log"
if ($LASTEXITCODE) { Get-Content "$build\setup-compile.log" -Tail 30; throw 'Installer compilation failed' }
Get-Content "$build\setup-compile.log" -Tail 16
Get-Item "$PSScriptRoot\..\..\outputs\AstrBotDesktop-1.1.0-win-x64-Setup.exe" | Select-Object FullName,Length,LastWriteTime
