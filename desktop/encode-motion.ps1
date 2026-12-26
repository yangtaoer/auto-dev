[CmdletBinding()]
param([Parameter(Mandatory)][string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
$Source = Join-Path $PSScriptRoot '../app/static/media/login-delivery-line.mp4'
$Directory = New-Item -Path $OutputDirectory -ItemType Directory -Force
$Output = Join-Path $Directory.FullName 'login.mjpg'
# Use the same 10-second film and framing as the web login, without audio or a browser runtime.
& ffmpeg.exe -nostdin -hide_banner -loglevel error -y -i $Source -an -vf 'fps=24,crop=1256:1080:0:0,scale=942:810:flags=lanczos' -pix_fmt yuvj420p -q:v 5 -threads 4 -fflags +bitexact -flags:v +bitexact -f mjpeg $Output
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $Output)) { throw '登录短片转码失败' }
$Output
