#requires -Version 7.3
# Offline acceptance checks. Never import the certificate or run the installer.
param(
    [Parameter(Mandatory)][string]$Zip,
    [string]$SevenZip = '7z.exe'
)
$ErrorActionPreference = 'Stop'
$desktop = Join-Path $PSScriptRoot '..\desktop'
. (Join-Path $desktop 'publisher\certificate.ps1')
$pin = (Get-FileHash -LiteralPath $PublisherPin -Algorithm SHA256).Hash
$cert = [Security.Cryptography.X509Certificates.X509Certificate2]::new($PublisherPin)
$zipTool = (Get-Command $SevenZip -CommandType Application).Source
if (!('AutoDev.Publisher.Authenticode' -as [type])) {
    Add-Type -Path (Join-Path $desktop 'publisher\Authenticode.cs') -CompilerOptions '/nowarn:SYSLIB0057'
}

function Test-ToolExit([int]$Expected) {
    $p = Start-Process -FilePath $manager -ArgumentList '--check' -WorkingDirectory $dir -WindowStyle Hidden -Wait -PassThru
    if ($p.ExitCode -ne $Expected) { throw "首次安装工具返回 $($p.ExitCode)，预期 $Expected" }
}

function Get-RootState {
    foreach ($scope in 'CurrentUser','LocalMachine') {
        Test-Path -LiteralPath "Cert:\$scope\Root\$($cert.Thumbprint)"
    }
}

$roots = @(Get-RootState)
$dir = [IO.Directory]::CreateTempSubdirectory('autodev-cert-test-').FullName
$archive = [IO.Compression.ZipFile]::OpenRead((Resolve-Path -LiteralPath $Zip).Path)
try {
    $setups = @($archive.Entries | Where-Object FullName -CMatch '^AutoDev-\d+\.\d+-Beta\.\d+-Windows-x64-Setup\.exe$')
    if ($setups.Count -ne 1 -or $archive.Entries.Count -ne 4) { throw '压缩包文件清单有误' }
    foreach ($name in @($setups[0].Name,'首次安装与证书管理.exe','Theo-Yang.cer','使用说明.txt')) {
        [IO.Compression.ZipFileExtensions]::ExtractToFile($archive.GetEntry($name), (Join-Path $dir $name))
    }
    $setup = Join-Path $dir $setups[0].Name
    $manager = Join-Path $dir '首次安装与证书管理.exe'
    $public = Join-Path $dir 'Theo-Yang.cer'
    if ((Get-FileHash -LiteralPath $public).Hash -cne $pin) { throw '包内证书与本机登记的公钥证书不一致' }
    $chain = [Security.Cryptography.X509Certificates.X509Chain]::new()
    try {
        $chain.ChainPolicy.TrustMode = 'CustomRootTrust'
        [void]$chain.ChainPolicy.CustomTrustStore.Add($cert)
        [void]$chain.ChainPolicy.ApplicationPolicy.Add([Security.Cryptography.Oid]::new('1.3.6.1.5.5.7.3.3'))
        if (!$chain.Build($cert)) { throw '代码签名证书链校验失败' }
    } finally { $chain.Dispose() }
    $trusted = [AutoDev.Publisher.Authenticode]::Verify($setup, $pin)
    & $zipTool e -y "-o$dir" $setup '-ir!AutoDev.exe' '-ir!Uninstall.exe' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '无法解包验证安装程序' }
    foreach ($path in @($manager,$setup,(Join-Path $dir 'AutoDev.exe'),(Join-Path $dir 'Uninstall.exe'))) {
        if ([AutoDev.Publisher.Authenticode]::Verify($path, $pin) -ne $trusted) { throw "信任状态不一致 $path" }
        Write-Host "签名匹配 $([IO.Path]::GetFileName($path))  $($cert.Subject)"
    }
    Test-ToolExit $(if ($trusted) { 0 } else { 2 })
    # Check the negative paths in the disposable copy, not the original ZIP.
    [IO.File]::WriteAllText($public, 'not the pinned certificate')
    Test-ToolExit 1
    [IO.File]::WriteAllBytes($public, $cert.RawData)
    $bytes = [IO.File]::ReadAllBytes($setup)
    $bytes[12345] = $bytes[12345] -bxor 1
    [IO.File]::WriteAllBytes($setup, $bytes)
    Test-ToolExit 1
    if ((Get-AuthenticodeSignature -LiteralPath $setup).Status -ne 'HashMismatch') { throw '未检出安装包损坏' }
    Write-Host "已拒绝错误证书和损坏的安装包。Windows 本账户信任状态 $trusted"
} finally {
    $archive.Dispose()
    if ([IO.Path]::GetDirectoryName($dir) -eq [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetTempPath()) -and
        [IO.Path]::GetFileName($dir) -like 'autodev-cert-test-*') {
        Get-ChildItem -LiteralPath $dir -File | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }
        Remove-Item -LiteralPath $dir
    }
    if (Compare-Object $roots @(Get-RootState) -SyncWindow 0) { throw '只读校验改变了系统信任状态' }
}
