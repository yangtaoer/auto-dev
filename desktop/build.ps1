[CmdletBinding()]
param(
    [string]$MakeNSIS = 'makensis.exe',
    [switch]$SignUpdate,
    [string]$TimestampServer
)

$ErrorActionPreference = 'Stop'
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
    $Clip = & (Join-Path $PSScriptRoot 'encode-motion.ps1') -OutputDirectory $Target
    & (Join-Path $PSScriptRoot 'package-windows.ps1') -App $Exe -Clip $Clip -MakeNSIS $Compiler -SignUpdate:$SignUpdate -TimestampServer $TimestampServer
} finally {
    Pop-Location
}
