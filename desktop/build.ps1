[CmdletBinding()]
param([string]$MakeNSIS = 'makensis.exe')

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Version = (Get-Content -Raw -LiteralPath (Join-Path $Root 'VERSION')).Trim()
if ($Version -notmatch '^(\d+)\.(\d+)-Beta\.(\d+)$') { throw "无效版本 $Version" }
$Numeric = "$($Matches[1]).$($Matches[2]).0.$($Matches[3])"
$Dist = Join-Path $Root 'dist'
New-Item -ItemType Directory -Path $Dist -Force | Out-Null
$Out = Join-Path $Dist "AutoDev-$Version-Windows-x64-Setup.exe"
$Compiler = (Get-Command $MakeNSIS -CommandType Application).Source

Push-Location $PSScriptRoot
try {
    $HostLine = & rustc.exe -vV | Where-Object { $_ -like 'host:*' }
    if ($HostLine -notmatch 'x86_64-pc-windows-(gnu|msvc)$') { throw '请使用 Windows x64 Rust 工具链' }
    $Gnu = $HostLine.EndsWith('gnu')
    $Info = (& cargo.exe metadata --locked --no-deps --format-version 1) | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw '无法读取 Cargo 配置' }
    & cargo.exe build --release --locked
    if ($LASTEXITCODE -ne 0) { throw 'Windows 工作台编译失败' }
    $Target = Join-Path $Info.target_directory 'release'
    $Exe = Join-Path $Target 'autodev-workspace.exe'
    if ((Get-Item -LiteralPath $Exe).VersionInfo.ProductVersion -ne $Version) { throw '桌面端版本不一致' }
    $Flags = @('/INPUTCHARSET', 'UTF8', '/V2', "/DVERSION=$Version", "/DNUMERIC=$Numeric", "/DAPP=$Exe", "/DOUTPUT=$Out")
    if ($Gnu) {
        $Loader = Get-ChildItem -Path (Join-Path $Target 'build\webview2-com-sys*') -Recurse -Filter WebView2Loader.dll |
            Where-Object { $_.Directory.Name -eq 'x64' } | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if (!$Loader) { throw '缺少 x64 WebView2Loader.dll' }
        $Flags += "/DLOADER=$($Loader.FullName)"
    }
    & $Compiler @Flags (Join-Path $PSScriptRoot 'installer.nsi')
    if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $Out)) { throw 'NSIS 打包失败' }
    Get-FileHash -Algorithm SHA256 -LiteralPath $Out
} finally {
    Pop-Location
}
