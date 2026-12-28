param(
    [ValidateSet("yangtaoer/auto-dev")][string]$Repository = "yangtaoer/auto-dev",
    [string]$Message
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location -LiteralPath $ProjectRoot
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { throw "缺少 GitHub CLI (gh)" }

$Gate = @('scripts/repo.py', 'release-gate')
if ($Message) { $Gate += @('--message', $Message) }
& python @Gate
if ($LASTEXITCODE -ne 0) { throw "发布前检查未通过" }

$Version = (Get-Content -Raw -LiteralPath (Join-Path $ProjectRoot "VERSION")).Trim()
$Installer = "AutoDev-$Version-Windows-x64-Setup.exe"
$WindowsPackage = Join-Path $ProjectRoot "dist\$Installer"
if (!(Test-Path -LiteralPath $WindowsPackage -PathType Leaf)) {
    # A clean manual rebuild may reuse the exact, already published installer.
    # package.ps1 verifies it against the tracked digest before publishing.
    & gh release download latest --repo $Repository --pattern $Installer --dir dist
    if ($LASTEXITCODE -ne 0) { throw "请先运行 desktop/build.ps1 并登记本版客户端校验值" }
}
if (Get-Command cargo.exe -ErrorAction SilentlyContinue) {
    & (Join-Path $ProjectRoot "local-runner\build-desktop.ps1")
}
else {
    Write-Warning "本机没有 Cargo。若无当前版本的桌面构建，安装包将使用兼容客户端。"
}
& (Join-Path $ProjectRoot "scripts\package.ps1")
if ($LASTEXITCODE -ne 0) { throw "部署包生成失败" }

$VersionedZip = Join-Path $ProjectRoot "dist\autodev-hybrid-$Version.zip"
$LatestZip = Join-Path $ProjectRoot "dist\autodev-hybrid-latest.zip"
$ChecksumFile = Join-Path $ProjectRoot "dist\SHA256SUMS.txt"
Copy-Item -LiteralPath $VersionedZip -Destination $LatestZip -Force
$Hash = (Get-FileHash -LiteralPath $LatestZip -Algorithm SHA256).Hash.ToLowerInvariant()
"$Hash  autodev-hybrid-latest.zip" | Set-Content -LiteralPath $ChecksumFile -Encoding utf8NoBOM

$Commit = (& git rev-parse HEAD).Trim()
& git tag -f latest $Commit
if ($LASTEXITCODE -ne 0) { throw "更新本地 latest 标签失败" }
& git push origin refs/tags/latest --force
if ($LASTEXITCODE -ne 0) { throw "推送 latest 标签失败" }

& gh release view latest --repo $Repository 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) {
    & gh release edit latest --repo $Repository --title "AutoDev latest · v$Version" --notes "由 main 分支 $Commit 构建。服务器使用固定 latest 地址下载并一键升级。"
}
else {
    & gh release create latest --repo $Repository --title "AutoDev latest · v$Version" --notes "由 main 分支 $Commit 构建。服务器使用固定 latest 地址下载并一键升级。"
}
if ($LASTEXITCODE -ne 0) { throw "创建或更新 GitHub Release 失败" }

# The update timer reads the digest first. Expose it only after both payloads exist.
& gh release upload latest --repo $Repository $LatestZip $WindowsPackage --clobber
if ($LASTEXITCODE -ne 0) { throw "上传 GitHub Release 产物失败" }
& gh release upload latest --repo $Repository $ChecksumFile --clobber
if ($LASTEXITCODE -ne 0) { throw "发布版本摘要失败" }

Write-Host "GitHub latest 发布完成：v$Version"
Write-Host "https://github.com/$Repository/releases/download/latest/autodev-hybrid-latest.zip"
