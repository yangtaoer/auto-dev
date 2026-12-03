[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $AndroidJar,
    [Parameter(Mandatory)] [string] $BuildTools,
    [Parameter(Mandatory)] [string] $Keystore,
    [string] $JdkRoot = $env:JAVA_HOME,
    [string] $KeyAlias = 'autodev-debug',
    [securestring] $SigningPassword,
    [string] $OutputApk
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$version = (Get-Content -LiteralPath (Join-Path $repo 'VERSION') -Raw).Trim()
if ($version -notmatch '^([0-9]+)\.([0-9]{1,3})-Beta\.([0-9]{1,3})$') {
    throw "Unsupported release version: $version"
}
$versionCode = [long]$Matches[1] * 1000000 + [long]$Matches[2] * 1000 + [long]$Matches[3]
if ($versionCode -le 0 -or $versionCode -gt 2100000000) {
    throw "The release version exceeds the supported APK version range: $version"
}

if (-not $JdkRoot) { throw 'Provide JdkRoot or set JAVA_HOME.' }
$androidJarPath = (Get-Item -LiteralPath $AndroidJar).FullName
$keyFile = (Get-Item -LiteralPath $Keystore).FullName
$java = (Get-Item -LiteralPath (Join-Path $JdkRoot 'bin/java.exe')).FullName
$javac = (Get-Item -LiteralPath (Join-Path $JdkRoot 'bin/javac.exe')).FullName
$aapt2 = (Get-Item -LiteralPath (Join-Path $BuildTools 'aapt2.exe')).FullName
$zipalign = (Get-Item -LiteralPath (Join-Path $BuildTools 'zipalign.exe')).FullName
$d8 = (Get-Item -LiteralPath (Join-Path $BuildTools 'lib/d8.jar')).FullName
$apkSigner = (Get-Item -LiteralPath (Join-Path $BuildTools 'lib/apksigner.jar')).FullName

if (-not $OutputApk) { $OutputApk = Join-Path $repo "dist/AutoDev-Admin-$version-HarmonyOS4-Android-debug.apk" }
$output = [IO.Path]::GetFullPath($OutputApk)
if ([IO.Path]::GetExtension($output) -ne '.apk' -or (Test-Path -LiteralPath $output)) {
    throw 'Choose a new output path ending in .apk.'
}
[IO.Directory]::CreateDirectory((Split-Path -Parent $output)) | Out-Null
if (-not $SigningPassword) { $SigningPassword = Read-Host 'APK key store password' -AsSecureString }

function Invoke-BuildTool([string] $Tool, [string[]] $Arguments) {
    & $Tool @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Build tool failed: $([IO.Path]::GetFileName($Tool))" }
}

$temporaryRoot = (Get-Item -LiteralPath ([IO.Path]::GetTempPath())).FullName
$stage = Join-Path $temporaryRoot ('.autodev-apk-' + [Guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($stage) | Out-Null
try {
    $source = Join-Path $PSScriptRoot 'src/main'
    $resources = Join-Path $stage 'res'
    Copy-Item -LiteralPath (Join-Path $source 'res') -Destination $resources -Recurse
    $icons = Join-Path $resources 'drawable-nodpi'
    [IO.Directory]::CreateDirectory($icons) | Out-Null
    Copy-Item -LiteralPath (Join-Path $repo 'app/static/brand/autodev-app-icon.png') -Destination (Join-Path $icons 'autodev_icon.png')

    $classes = Join-Path $stage 'classes'
    $dex = Join-Path $stage 'dex'
    [IO.Directory]::CreateDirectory($classes) | Out-Null
    [IO.Directory]::CreateDirectory($dex) | Out-Null
    $javaSources = @(Get-ChildItem -LiteralPath (Join-Path $source 'java') -Filter '*.java' -File -Recurse |
        Select-Object -ExpandProperty FullName)
    $generated = Join-Path $stage 'generated'
    [IO.Directory]::CreateDirectory($generated) | Out-Null
    $compiledResources = Join-Path $stage 'resources.zip'
    $rawApk = Join-Path $stage 'raw.apk'
    Invoke-BuildTool $aapt2 @('compile', '--dir', $resources, '-o', $compiledResources)
    Invoke-BuildTool $aapt2 @('link', '-I', $androidJarPath, '--manifest', (Join-Path $source 'AndroidManifest.xml'),
        '--java', $generated, '--version-code', "$versionCode", '--version-name', $version,
        '-o', $rawApk, $compiledResources)

    $rSource = Join-Path $generated 'com/yangtaoer/autodev/admin/R.java'
    Invoke-BuildTool $javac (@('-source', '8', '-target', '8', '-bootclasspath', $androidJarPath,
        '-encoding', 'UTF-8', '-d', $classes, $rSource) + $javaSources)
    $bytecode = @(Get-ChildItem -LiteralPath $classes -Filter '*.class' -File -Recurse |
        Select-Object -ExpandProperty FullName)
    Invoke-BuildTool $java (@('-cp', $d8, 'com.android.tools.r8.D8', '--min-api', '24',
        '--lib', $androidJarPath, '--output', $dex) + $bytecode)

    $archive = [IO.Compression.ZipFile]::Open($rawApk, [IO.Compression.ZipArchiveMode]::Update)
    try {
        foreach ($file in (Get-ChildItem -LiteralPath $dex -Filter 'classes*.dex' -File)) {
            [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $file.FullName, $file.Name) | Out-Null
        }
    } finally {
        $archive.Dispose()
    }

    $aligned = Join-Path $stage 'aligned.apk'
    $signed = Join-Path $stage 'signed.apk'
    Invoke-BuildTool $zipalign @('-f', '4', $rawApk, $aligned)

    $passwordVariable = 'AUTODEV_APKSIGNER_KEYSTORE_PASSWORD'
    $previousPassword = [Environment]::GetEnvironmentVariable($passwordVariable, 'Process')
    try {
        [Environment]::SetEnvironmentVariable($passwordVariable, [Net.NetworkCredential]::new('', $SigningPassword).Password, 'Process')
        Invoke-BuildTool $java @('-jar', $apkSigner, 'sign', '--ks', $keyFile, '--ks-key-alias', $KeyAlias,
            '--ks-pass', "env:$passwordVariable", '--key-pass', "env:$passwordVariable", '--out', $signed, $aligned)
    } finally {
        [Environment]::SetEnvironmentVariable($passwordVariable, $previousPassword, 'Process')
    }

    Invoke-BuildTool $zipalign @('-c', '4', $signed)
    Invoke-BuildTool $java @('-jar', $apkSigner, 'verify', '--verbose', $signed)
    [IO.File]::Move($signed, $output)
    Get-FileHash -LiteralPath $output -Algorithm SHA256
} finally {
    $scratch = Get-Item -LiteralPath $stage
    if ($scratch.Parent.FullName -eq $temporaryRoot -and $scratch.Name -match '^\.autodev-apk-[0-9a-f]{32}$' -and
        -not ($scratch.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $scratch.FullName -Recurse -Force
    }
}
