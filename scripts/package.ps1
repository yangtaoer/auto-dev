$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
& python (Join-Path $Root 'scripts/package_inputs.py') package
if ($LASTEXITCODE -ne 0) { throw "部署包生成失败" }
