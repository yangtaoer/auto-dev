[CmdletBinding()]
param([string]$MakeNSIS = 'makensis.exe', [switch]$SignUpdate)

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
    $Info = (& cargo.exe metadata --locked --no-deps --format-version 1) | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw '无法读取 Cargo 配置' }
    & cargo.exe build --release --locked
    if ($LASTEXITCODE -ne 0) { throw 'Windows 工作台编译失败' }
    $Target = Join-Path $Info.target_directory 'release'
    $Exe = Join-Path $Target 'autodev-workspace.exe'
    if ((Get-Item -LiteralPath $Exe).VersionInfo.ProductVersion -ne $Version) { throw '桌面端版本不一致' }
    $Clip = & (Join-Path $PSScriptRoot 'encode-motion.ps1') -OutputDirectory $Target
    $Flags = @('/INPUTCHARSET', 'UTF8', '/V2', "/DCLIP=$Clip", "/DVERSION=$Version", "/DNUMERIC=$Numeric", "/DAPP=$Exe", "/DOUTPUT=$Out")
    if ([Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($Exe)).Contains('http://127.0.0.1:28941')) {
        throw '不能发布本地测试客户端'
    }
    & $Compiler @Flags (Join-Path $PSScriptRoot 'installer.nsi')
    if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $Out)) { throw 'NSIS 打包失败' }
    if ($SignUpdate) {
        & python (Join-Path $PSScriptRoot 'register-update.py') $Out $Clip
        if ($LASTEXITCODE -ne 0) { throw '更新清单签名失败' }
    }
    Get-FileHash -Algorithm SHA256 -LiteralPath $Out
} finally {
    Pop-Location
}
