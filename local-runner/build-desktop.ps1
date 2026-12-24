param([switch]$InstallShortcut)
$ErrorActionPreference = "Stop"
$DesktopDir = Join-Path $PSScriptRoot "desktop"
$BinDir = Join-Path $PSScriptRoot "bin"
$OriginalEncoding = [Console]::OutputEncoding
Push-Location -LiteralPath $DesktopDir
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    if (!(Get-Command cargo.exe -ErrorAction SilentlyContinue)) { throw "请先安装 Rust 和 Windows 构建工具。" }
    $Metadata = (& cargo.exe metadata --locked --no-deps --format-version 1) | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw "无法读取 Cargo 配置。" }
    $Target = Join-Path $Metadata.target_directory "release"
    & cargo.exe build --locked --release
    if ($LASTEXITCODE -ne 0) { throw "执行器桌面端编译失败。" }
    New-Item -Path $BinDir -ItemType Directory -Force | Out-Null
    $Triple = (& rustc.exe -vV | Where-Object { $_ -like "host:*" })
    if ($Triple -match "windows-gnu$") {
        $Arch = if ($Triple -match "x86_64") { "x64" } elseif ($Triple -match "aarch64") { "arm64" } else { "x86" }
        $Loader = Get-ChildItem -Path (Join-Path $Target "build\webview2-com-sys*") -Recurse -Filter "WebView2Loader.dll" |
            Where-Object { $_.Directory.Name -eq $Arch } | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if (!$Loader) { throw "缺少 WebView2Loader.dll。" }
        Copy-Item -LiteralPath $Loader.FullName -Destination $BinDir -Force
    }
    Copy-Item -LiteralPath (Join-Path $Target "autodev-runner.exe") -Destination $BinDir -Force
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "..\VERSION") -Destination (Join-Path $BinDir "VERSION") -Force
    Write-Host "桌面端已生成：$BinDir\autodev-runner.exe"
} finally {
    [Console]::OutputEncoding = $OriginalEncoding
    Pop-Location
}
if ($InstallShortcut) { & (Join-Path $PSScriptRoot "install-client-shortcut.ps1") }
