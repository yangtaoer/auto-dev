# This identity is independent of the RSA key used for the online update feed.
[CmdletBinding()]
param([switch]$Initialize)

$ErrorActionPreference = 'Stop'
$PublisherName = 'Theo Yang'
$PublisherLabel = "AutoDev Windows - $PublisherName"
$PublisherPin = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'AutoDev\Signing\publisher.cer'

function Get-AutoDevPublisher {
    $pin = [IO.File]::ReadAllBytes($PublisherPin)
    $matchesByKey = @(Get-ChildItem -LiteralPath Cert:\CurrentUser\My -CodeSigningCert |
        Where-Object { [Convert]::ToBase64String($_.RawData) -ceq [Convert]::ToBase64String($pin) })
    if ($matchesByKey.Count -ne 1) { throw '找不到已登记的 AutoDev 个人签名证书，不能自动更换证书。' }
    $certificate = $matchesByKey[0]
    $now = Get-Date
    if ($certificate.Subject -cne "CN=$PublisherName" -or $certificate.Issuer -cne $certificate.Subject -or
        !$certificate.HasPrivateKey -or $now -lt $certificate.NotBefore -or $now -ge $certificate.NotAfter) {
        throw '发布者不符、证书不在有效期内或当前账户没有签名私钥。'
    }
    $constraints = $certificate.Extensions['2.5.29.19']
    $eku = $certificate.Extensions['2.5.29.37'].EnhancedKeyUsages
    if (!$constraints -or $constraints.CertificateAuthority -or
        $certificate.Extensions['2.5.29.15'].KeyUsages -ne 'DigitalSignature' -or
        $eku.Count -ne 1 -or $eku[0].Value -ne '1.3.6.1.5.5.7.3.3') {
        throw '仅接受不可签发其他证书、仅用于代码签名的证书。'
    }
    $key = [Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($certificate)
    try {
        if ($key -isnot [Security.Cryptography.RSACng] -or $key.Key.ExportPolicy -ne 'None') {
            throw '发布者私钥必须保存在不可导出的 Windows CNG 密钥容器。'
        }
    } finally {
        if ($key) { $key.Dispose() }
    }
    return $certificate
}

if ($Initialize) {
    if (!(Test-Path -LiteralPath $PublisherPin)) {
        if (Get-ChildItem -LiteralPath Cert:\CurrentUser\My | Where-Object FriendlyName -CEQ $PublisherLabel) {
            throw '发现未登记的同名证书，请核对原证书。不会自动替换私钥。'
        }
        [void][IO.Directory]::CreateDirectory((Split-Path -Parent $PublisherPin))
        $options = @{
            Subject = "CN=$PublisherName"
            FriendlyName = $PublisherLabel
            Type = 'CodeSigningCert'
            CertStoreLocation = 'Cert:\CurrentUser\My'
            Provider = 'Microsoft Software Key Storage Provider'
            KeyAlgorithm = 'RSA'
            KeyLength = 3072
            KeyUsage = 'DigitalSignature'
            KeyUsageProperty = 'Sign'
            KeyExportPolicy = 'NonExportable'
            HashAlgorithm = 'SHA256'
            TextExtension = @('2.5.29.19={critical}{text}ca=0')
            NotAfter = (Get-Date).AddYears(3)
        }
        $newCert = New-SelfSignedCertificate @options
        # DER public certificate only. Never install a root on the build host.
        Export-Certificate -Cert $newCert -FilePath $PublisherPin -Type CERT -NoClobber | Out-Null
    }
    $signer = Get-AutoDevPublisher
    [PSCustomObject]@{
        Publisher = $signer.Subject
        ValidUntil = $signer.NotAfter
        Certificate = $PublisherPin
        SHA256 = (Get-FileHash -LiteralPath $PublisherPin -Algorithm SHA256).Hash
    }
}
