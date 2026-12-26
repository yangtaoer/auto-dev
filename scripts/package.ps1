$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$DistDir = Join-Path $ProjectRoot "dist"
$Version = (Get-Content -Raw -LiteralPath (Join-Path $ProjectRoot "VERSION")).Trim()
$Output = Join-Path $DistDir "autodev-hybrid-$Version.zip"
$DesktopVersion = Join-Path $ProjectRoot "local-runner\bin\VERSION"
$IncludeDesktop = (Test-Path -LiteralPath $DesktopVersion) -and
    (Get-Content -Raw -LiteralPath $DesktopVersion).Trim() -eq $Version -and
    (Test-Path -LiteralPath (Join-Path $ProjectRoot "local-runner\bin\autodev-runner.exe"))

New-Item -ItemType Directory -Force -Path $DistDir | Out-Null
if (Test-Path -LiteralPath $Output) {
    Remove-Item -LiteralPath $Output -Force
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$Stream = [System.IO.File]::Open($Output, [System.IO.FileMode]::CreateNew)
$Archive = New-Object System.IO.Compression.ZipArchive($Stream, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    $Files = Get-ChildItem -LiteralPath $ProjectRoot -Recurse -File -Force | Where-Object {
        $Relative = [System.IO.Path]::GetRelativePath($ProjectRoot, $_.FullName).Replace('\', '/')
        $Relative -ne '.git' -and
        $Relative -notmatch '^(\.git|\.venv|\.venv-runner|data|dist)/' -and
        $Relative -notmatch '(^|/)__pycache__/' -and
        $Relative -notmatch '(^|/)node_modules/' -and
        $Relative -notmatch '^(local-runner/)?desktop/target/' -and
        $Relative -notmatch '^app/mobile_packages/' -and
        ($Relative -notmatch '^local-runner/bin/' -or ($IncludeDesktop -and $Relative -match '^local-runner/bin/(autodev-runner\.exe|WebView2Loader\.dll|VERSION)$')) -and
        $Relative -notmatch '^autodev-website/(data|dist)/' -and
        $Relative -notmatch '^autodev-website/qa/(screenshots/|reference\.png$|dashboard-source\.png$)' -and
        $Relative -notmatch '(^|/)secrets/' -and
        ($Relative -notmatch '(^|/)\.env($|\.)' -or $Relative -match '(^|/)\.env[^/]*\.example$') -and
        $Relative -notmatch '\.pyc$' -and
        $Relative -ne '.env' -and
        $Relative -notmatch '(^|/)\.env\.runner$' -and
        $Relative -ne 'deploy/cloud/.env.production' -and
        $Relative -ne 'deploy/backend/.env.backend' -and
        $Relative -notmatch '^deploy/cloud/(data|backups)/' -and
        $Relative -notmatch '^deploy/backend/(data|backups)/' -and
        $Relative -notmatch '^deploy/cloud/secrets/.*\.txt$' -and
        $Relative -notmatch '^deploy/backend/secrets/.*\.txt$' -and
        $Relative -notmatch '^local-runner/secrets/.*\.txt$'
    }
    foreach ($File in $Files) {
        $Relative = [System.IO.Path]::GetRelativePath($ProjectRoot, $File.FullName).Replace('\', '/')
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $Archive, $File.FullName, $Relative, [System.IO.Compression.CompressionLevel]::Optimal
        ) | Out-Null
    }
    # Only include catalogued, verified client packages, never the persistent server data directory.
    $Catalog = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $ProjectRoot "app/official_site/releases.json") | ConvertFrom-Json
    foreach ($Entry in $Catalog.packages.PSObject.Properties) {
        $Name = $Entry.Name
        if ($Name -cnotmatch ('^AutoDev-' + [regex]::Escape($Version) + '-(Android-debug\.apk|HarmonyOS-unsigned\.hap|iOS-Source\.zip|Windows-x64-Setup\.exe)$')) {
            throw "客户端版本或文件名不匹配：$Name"
        }
        $Package = Join-Path $DistDir $Name
        if (!(Test-Path -LiteralPath $Package -PathType Leaf)) {
            if ($Name.EndsWith('.exe')) { throw "缺少已登记的 Windows 安装程序：$Name" }
            continue
        }
        if ((Get-Item -LiteralPath $Package).Length -ne $Entry.Value.bytes -or
            (Get-FileHash -LiteralPath $Package -Algorithm SHA256).Hash -ne $Entry.Value.sha256) {
            throw "客户端文件与发布清单不符：$Name"
        }
        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $Archive, $Package, "app/mobile_packages/$Name", [IO.Compression.CompressionLevel]::NoCompression
        ) | Out-Null
    }
}
finally {
    $Archive.Dispose()
    $Stream.Dispose()
}

Write-Host "部署包已生成：$Output"
