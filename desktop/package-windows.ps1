#requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$App,
    [Parameter(Mandatory)][string]$Clip,
    [string]$MakeNSIS = 'makensis.exe',
    [string]$OutputDirectory = (Join-Path $PSScriptRoot '..\dist'),
    [switch]$SignUpdate,
    [switch]$RequirePublisher,
    [string]$TimestampServer
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'publisher\certificate.ps1')
$Compiler = (Get-Command $MakeNSIS -CommandType Application).Source
$Version = (Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot '..\VERSION')).Trim()
if ($Version -notmatch '^(\d+)\.(\d+)-Beta\.(\d+)$') { throw "无效版本 $Version" }
$Numeric = "$($Matches[1]).$($Matches[2]).0.$($Matches[3])"
$App = (Get-Item -LiteralPath $App).FullName
$Clip = (Get-Item -LiteralPath $Clip).FullName
$info = (Get-Item -LiteralPath $App).VersionInfo
if ($info.ProductVersion -cne $Version -or $info.ProductName -cne 'AutoDev') { throw '桌面端产品或版本不一致' }
if ([Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($App)).Contains('http://127.0.0.1:28941')) {
    throw '不能发布本地测试客户端'
}
$Signer = $null
if (Test-Path -LiteralPath $PublisherPin) {
    $Signer = Get-AutoDevPublisher
    $Pin = (Get-FileHash -LiteralPath $PublisherPin -Algorithm SHA256).Hash
    if (![Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($Signer.RawData)).Equals($Pin)) {
        throw '签名期间证书发生变化。'
    }
    if (!('AutoDev.Publisher.Authenticode' -as [type])) {
        # CreateFromSignedFile reads signed PE files on both .NET Framework and PowerShell.
        Add-Type -Path (Join-Path $PSScriptRoot 'publisher\Authenticode.cs') -CompilerOptions '/nowarn:SYSLIB0057'
    }
} elseif ($SignUpdate -or $RequirePublisher -or $TimestampServer) {
    throw '缺少 Windows 代码签名证书。请用正式打包账户运行 desktop/publisher/certificate.ps1 -Initialize。'
} else {
    Write-Warning '本机未配置发布者，仅生成未签名的开发安装包。'
}

function Set-AutoDevSignature([string]$Path) {
    $options = @{ LiteralPath = $Path; Certificate = $Signer; HashAlgorithm = 'SHA256'; IncludeChain = 'Signer' }
    if ($TimestampServer) { $options.TimestampServer = $TimestampServer }
    $signature = Set-AuthenticodeSignature @options
    if ($TimestampServer -and !$signature.TimeStamperCertificate) { throw "未能获取时间戳 $Path" }
    # The build account need not trust its own certificate. Verify the pinned
    # signer and require WinVerifyTrust success or exactly CERT_E_UNTRUSTEDROOT.
    $trusted = [AutoDev.Publisher.Authenticode]::Verify($Path, $Pin)
    Write-Host "$(Split-Path -Leaf $Path) | $PublisherName | 本账户已信任 $trusted"
}

function New-AutoDevInstaller([string]$Path, [string[]]$Defines) {
    $flags = @('/INPUTCHARSET','UTF8','/V2',"/DVERSION=$Version","/DNUMERIC=$Numeric","/DOUTPUT=$Path")
    if ($Signer) { $flags += "/DPUBLISHER=$PublisherName" }
    & $Compiler @flags @Defines (Join-Path $PSScriptRoot 'installer.nsi')
    if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $Path -PathType Leaf)) { throw 'NSIS 打包失败' }
}

function New-AutoDevFirstInstall {
    $tool = Join-Path $stage '首次安装与证书管理.exe'
    $public = Join-Path $stage 'Theo-Yang.cer'
    [IO.File]::WriteAllBytes($public, $Signer.RawData)
    $hash = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash
    $binding = Join-Path $stage 'Bundle.cs'
    @"
[assembly:System.Reflection.AssemblyCompany("$PublisherName")]
[assembly:System.Reflection.AssemblyProduct("AutoDev")]
[assembly:System.Reflection.AssemblyFileVersion("$Numeric")]
namespace AutoDev.Publisher {
    internal static class Bundle {
        internal const string Installer = "$setupName";
        internal const string SetupHash = "$hash";
        internal const string Pin = "$Pin";
    }
}
"@ | Set-Content -LiteralPath $binding -Encoding utf8
    $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    $icon = Join-Path $PSScriptRoot '..\app\static\brand\favicon.ico'
    & $csc /nologo /target:winexe /platform:x64 /codepage:65001 /optimize+ "/out:$tool" "/win32icon:$icon" $binding (Join-Path $PSScriptRoot 'publisher\Authenticode.cs') (Join-Path $PSScriptRoot 'publisher\FirstInstall.cs')
    if ($LASTEXITCODE -ne 0) { throw '首次安装工具编译失败' }
    Set-AutoDevSignature $tool
    $check = Start-Process -FilePath $tool -ArgumentList '--check' -WindowStyle Hidden -PassThru -Wait
    if ($check.ExitCode -notin 0,2) { throw '首次安装工具校验失败' }
    $guide = Join-Path $PSScriptRoot 'publisher\使用说明.txt'
    $zip = Join-Path $stage "$prefix-FirstInstall.zip"
    Compress-Archive -LiteralPath @($tool, $public, $setup, $guide) -DestinationPath $zip -CompressionLevel NoCompression
    $zipHash = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash
    @"
AutoDev $Version · Windows x64
发布者    $PublisherName（个人自签名，姓名未经第三方核验）

请通过与压缩包不同的可信渠道核对以下两项。

压缩包    $prefix-FirstInstall.zip
SHA-256
$zipHash

证书    Theo-Yang.cer
SHA-256 指纹
$Pin

在下载文件夹中打开 PowerShell，运行以下命令，确认 Hash 与上面的压缩包 SHA-256 完全相同。
Get-FileHash -Algorithm SHA256 -LiteralPath '.\$prefix-FirstInstall.zip'

完整解压后，双击「首次安装与证书管理.exe」，对照窗口中的证书指纹。两项一致且公司政策允许时，再决定是否信任。若不一致请停止。
"@ | Set-Content -LiteralPath (Join-Path $stage "$prefix-核对信息.txt") -Encoding utf8BOM
}

$prefix = "AutoDev-$Version-Windows-x64"
$setupName = "$prefix-Setup.exe"
$stage = [IO.Directory]::CreateTempSubdirectory('autodev-publish-').FullName
$setup = Join-Path $stage $setupName
try {
    $defines = @("/DCLIP=$Clip")
    if ($Signer) {
        # Never mutate Cargo's cached executable or an already published file.
        $copy = Join-Path $stage 'AutoDev.exe'
        Copy-Item -LiteralPath $App -Destination $copy
        Set-AutoDevSignature $copy
        $generator = Join-Path $stage 'MakeUninstaller.exe'
        $uninstall = Join-Path $stage 'Uninstall.exe'
        New-AutoDevInstaller $generator @('/DGENERATE_UNINSTALLER')
        $process = Start-Process -FilePath $generator -WorkingDirectory $stage -WindowStyle Hidden -PassThru -Wait
        if ($process.ExitCode -ne 0 -or !(Test-Path -LiteralPath $uninstall)) { throw '卸载程序生成失败' }
        Set-AutoDevSignature $uninstall
        $defines += @("/DAPP=$copy","/DSIGNED_UNINSTALLER=$uninstall")
    } else {
        $defines += "/DAPP=$App"
    }
    New-AutoDevInstaller $setup $defines
    $outputs = @($setupName)
    if ($Signer) {
        Set-AutoDevSignature $setup
        New-AutoDevFirstInstall
        $outputs += @("$prefix-FirstInstall.zip", "$prefix-核对信息.txt", 'Theo-Yang.cer')
    }
    if ($SignUpdate) {
        # Only the final signed bytes may be registered in the upgrade feed.
        & python (Join-Path $PSScriptRoot 'register-update.py') $setup $Clip
        if ($LASTEXITCODE -ne 0) { throw '更新清单签名失败' }
        $outputs += "$prefix-Setup.update.json"
    }
    $destination = [IO.Directory]::CreateDirectory($OutputDirectory).FullName
    foreach ($name in $outputs) {
        $final = Join-Path $destination $name
        Copy-Item -LiteralPath (Join-Path $stage $name) -Destination $final -Force
        if ($name -ne $setupName) { Write-Host "已生成 $final" }
    }
    Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $destination $setupName)
} finally {
    # The fresh staging directory only holds flat build outputs.
    if ([IO.Path]::GetFileName($stage) -like 'autodev-publish-*' -and
        [IO.Path]::GetDirectoryName($stage) -eq [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetTempPath())) {
        Get-ChildItem -LiteralPath $stage -File | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }
        Remove-Item -LiteralPath $stage
    }
}
