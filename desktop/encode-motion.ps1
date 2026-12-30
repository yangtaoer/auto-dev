[CmdletBinding()]
param([Parameter(Mandatory)][string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
$Source = Join-Path $PSScriptRoot '../app/static/citrus/login-seasons.jpg'
$Directory = New-Item -Path $OutputDirectory -ItemType Directory -Force
$Output = Join-Path $Directory.FullName 'login.mjpg'
# The signed v1 updater needs a reusable segment under the legacy filename.
# Keep a single still here for old clients. Both movies live exclusively on OSS.
Copy-Item -LiteralPath $Source -Destination $Output -Force
$Output
