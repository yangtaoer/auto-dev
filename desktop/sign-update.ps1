# The private key never leaves the current user's CNG key store.
[CmdletBinding(DefaultParameterSetName="Sign")]
param(
    [Parameter(Mandatory,ParameterSetName="Init")][switch]$Initialize,
    [Parameter(Mandatory,ParameterSetName="Sign")][string]$Manifest,
    [Parameter(ParameterSetName="Sign")][switch]$Fixture
)
$ErrorActionPreference = 'Stop'
$keyName = 'AutoDev.Workspace.Updates.v1'
$pin = Join-Path $PSScriptRoot "update-key.b64"
if ($Initialize) {
    if ((Test-Path -LiteralPath $pin) -or [Security.Cryptography.CngKey]::Exists($keyName)) {
        throw '发布公钥或本地密钥已存在，不能自动替换。'
    }
    $config = [Security.Cryptography.CngKeyCreationParameters]::new()
    $config.KeyUsage = [Security.Cryptography.CngKeyUsages]::Signing
    $config.Parameters.Add([Security.Cryptography.CngProperty]::new('Length',[BitConverter]::GetBytes(3072),0))
    $key = [Security.Cryptography.CngKey]::Create([Security.Cryptography.CngAlgorithm]::Rsa,$keyName,$config)
} else {
    if (![Security.Cryptography.CngKey]::Exists($keyName)) { throw '当前 Windows 用户没有 AutoDev 发布密钥。' }
    $key = [Security.Cryptography.CngKey]::Open($keyName)
}
$rsa = [Security.Cryptography.RSACng]::new($key)
try {
    $public=[Convert]::ToBase64String($rsa.ExportSubjectPublicKeyInfo())
    if($Initialize) {
        $public | Set-Content -LiteralPath $pin -Encoding ascii
        return
    }
    if($public -cne (Get-Content -LiteralPath $pin -Raw).Trim()){throw '本机签名密钥与客户端内置公钥不一致。'}
    $data=Get-Content -Raw -Encoding utf8 -LiteralPath $Manifest | ConvertFrom-Json
    if($data.version -cnotmatch '^\d+\.\d+-Beta\.\d+$' -or $data.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
        $data.media_sha256 -cnotmatch '^[0-9a-f]{64}$'){throw '无效的更新清单。'}
    $domain=if ($Fixture){'AutoDev.Windows.fixture.v1'}else{'AutoDev.Windows.x64.v1'}
    $canonical=($domain,$data.version,$data.bytes,$data.sha256,$data.media_offset,$data.media_bytes,$data.media_sha256) -join [char]10
    $signature=$rsa.SignData([Text.Encoding]::UTF8.GetBytes($canonical),[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)
    [Convert]::ToBase64String($signature)
} finally {
    $rsa.Dispose()
    $key.Dispose()
}
