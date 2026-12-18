# Requires a staged full Windows CPython installation with a populated env subdirectory.
$ErrorActionPreference = 'Stop'
$build = Join-Path $PSScriptRoot 'build'
$root = Join-Path $build 'app'
$runtime = Join-Path $root 'runtime'
$tools = Join-Path $build 'tools'
function Move-StagedTree([string]$From,[string]$To) {
    $base = [IO.Path]::GetFullPath($build) + '\'
    $source = (Resolve-Path -LiteralPath $From).Path
    $dest = [IO.Path]::GetFullPath($To)
    if (-not $source.StartsWith($base,[StringComparison]::OrdinalIgnoreCase) -or
        -not $dest.StartsWith($base,[StringComparison]::OrdinalIgnoreCase) -or
        (Test-Path -LiteralPath $dest)) { throw "Unexpected staging path $source / $dest" }
    Move-Item -LiteralPath $source -Destination $dest
}
if (Test-Path -LiteralPath "$runtime\venv") { Move-StagedTree "$runtime\venv" "$build\dev-venv" }
if (Test-Path -LiteralPath "$runtime\env\Lib\site-packages\pip") {
    Move-StagedTree "$runtime\Lib\site-packages" "$build\base-packages"
    Move-StagedTree "$runtime\env\Lib\site-packages" "$runtime\Lib\site-packages"
    foreach ($launcher in (Get-ChildItem -LiteralPath "$runtime\env\Scripts" -File)) {
        if ($launcher.Name -notmatch '^(activate|deactivate|pydoc|pythonw?\.exe)') {
            Copy-Item -LiteralPath $launcher.FullName -Destination $runtime
        }
    }
    Move-StagedTree "$runtime\env" "$build\prod-env-shell"
}
if (Test-Path -LiteralPath "$root\browsers\.links") {
    Move-StagedTree "$root\browsers\.links" "$build\playwright-links"
}
New-Item -ItemType Directory -Path "$root\bin","$root\Licenses" -Force | Out-Null
if (-not (Test-Path -LiteralPath "$root\bin\ffmpeg.exe")) {
    $ffmpeg = Get-Item -Path "$runtime\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win*.exe"
    Move-StagedTree $ffmpeg.FullName "$root\bin\ffmpeg.exe"
}
Copy-Item -LiteralPath "$tools\WebView2\runtimes\win-x64\native\WebView2Loader.dll" -Destination $root
foreach ($api in 'WinForms','Core') {
    Copy-Item -LiteralPath "$tools\WebView2\lib\net462\Microsoft.Web.WebView2.$api.dll" -Destination $root
}
foreach ($file in 'LICENSE.txt','NOTICE.txt') {
    Copy-Item -LiteralPath "$tools\WebView2\$file" -Destination "$root\Licenses\WebView2-$file"
}
Copy-Item -LiteralPath "$root\engine\LICENSE" -Destination "$root\Licenses\AstrBot.txt"
Copy-Item -LiteralPath "$PSScriptRoot\windows-requirements.txt" -Destination "$root\Licenses"
& "$runtime\python.exe" -I -B -X utf8 "$PSScriptRoot\make-lock.py"
if ($LASTEXITCODE) {throw 'Failed to generate core lock'}
& "$runtime\python.exe" -I -B -m pip check
if ($LASTEXITCODE) {throw 'Dependency check failed'}
