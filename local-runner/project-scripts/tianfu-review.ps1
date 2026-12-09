param(
    [Parameter(Mandatory)][string]$NodeDirectory,
    [Parameter(Mandatory)][string]$NpmRegistry
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Text.UTF8Encoding]::new($false)

$JavaRepos = @('th-oms-po-limit', 'th-oms-po-limit-module-parent', 'th-oms-tile-starter')
$VueRepos = @('th-oms-po-limit-vue', 'th-oms-starter-vue')
$KnownRepos = $JavaRepos + $VueRepos
$Selected = @(ConvertFrom-Json -InputObject $env:AUTODEV_CHANGED_REPOSITORIES)
if (!$Selected.Count -or @($Selected | Where-Object { $_ -notin $KnownRepos }).Count) {
    throw '未识别到天府断面的变更仓库'
}

$Workspace = (Get-Location).Path
if ((Split-Path -Leaf $Workspace) -in $KnownRepos) { $Workspace = Split-Path -Parent $Workspace }
foreach ($Repository in $Selected) {
    $Path = Join-Path $Workspace $Repository
    if (!(Test-Path -LiteralPath $Path -PathType Container) -or
        ((Get-Item -LiteralPath $Path).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "找不到独立工作区中的仓库 $Repository"
    }
}

function Invoke-Verification([string]$Executable, [string[]]$Arguments, [string]$Label) {
    Write-Host $Label
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Label 失败，退出码 $LASTEXITCODE" }
}

$TempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd([IO.Path]::DirectorySeparatorChar)
$Stage = Join-Path $TempRoot ('autodev-tianfu-review-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Stage | Out-Null
try {
    $ChangedJava = @($JavaRepos | Where-Object { $_ -in $Selected })
    if ($ChangedJava.Count) {
        $Maven = (Get-Command mvn.cmd -ErrorAction Stop).Source
        $Modules = foreach ($Repository in $ChangedJava) {
            $RepoRoot = Join-Path $Workspace $Repository
            if (!(Test-Path -LiteralPath (Join-Path $RepoRoot 'pom.xml') -PathType Leaf)) {
                throw "$Repository 缺少 pom.xml"
            }
            $Relative = [IO.Path]::GetRelativePath($Stage, $RepoRoot).Replace('\', '/')
            '<module>' + [Security.SecurityElement]::Escape($Relative) + '</module>'
        }
        $Reactor = Join-Path $Stage 'pom.xml'
        @"
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>local.autodev</groupId>
  <artifactId>tianfu-pr-verification</artifactId>
  <version>1</version>
  <packaging>pom</packaging>
  <modules>$($Modules -join '')</modules>
</project>
"@ | Set-Content -LiteralPath $Reactor -Encoding utf8NoBOM
        $Arguments = @('-B', '-f', $Reactor, '-DskipTests')
        if ('th-oms-tile-starter' -in $ChangedJava) { $Arguments += @('-P', 'limit-sc-tf') }
        Invoke-Verification $Maven ($Arguments + 'package') '天府断面 Java 变更仓库构建'
    }

    $ChangedVue = @($VueRepos | Where-Object { $_ -in $Selected })
    if ($ChangedVue.Count) {
        $Node = (Get-Item -LiteralPath (Join-Path $NodeDirectory 'node.exe')).FullName
        $Npm = (Get-Item -LiteralPath (Join-Path $NodeDirectory 'node_modules/npm/bin/npm-cli.js')).FullName
        $env:Path = "$NodeDirectory;$env:Path"
        $env:npm_config_cache = Join-Path $PSScriptRoot '../../data/runner/build-dependencies/tianfu/npm-cache'
        foreach ($Repository in $ChangedVue) {
            $Source = Join-Path $Workspace $Repository
            $Isolated = Join-Path $Stage $Repository
            New-Item -ItemType Directory -Path $Isolated | Out-Null
            foreach ($Item in (Get-ChildItem -LiteralPath $Source -Force)) {
                if ($Item.Name -in @('.git', 'node_modules', 'dist', 'release')) { continue }
                if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                    ($Item.PSIsContainer -and (Get-ChildItem -LiteralPath $Item.FullName -Recurse -Force |
                        Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }))) {
                    throw "$Repository 源码包含链接，无法隔离构建"
                }
                Copy-Item -LiteralPath $Item.FullName -Destination $Isolated -Recurse -Force
            }
            Push-Location -LiteralPath $Isolated
            try {
                if ($Repository -eq 'th-oms-starter-vue') {
                    Invoke-Verification $Node @($Npm, 'run', 'init', 'tianfu') '天府断面前端初始化'
                }
                $Install = if (Test-Path -LiteralPath 'package-lock.json') { 'ci' } else { 'install' }
                Invoke-Verification $Node @($Npm, $Install, "--registry=$NpmRegistry", '--no-audit',
                    '--no-fund', '--prefer-offline', '--fetch-retries=2') "$Repository 安装构建依赖"
                Invoke-Verification $Node @($Npm, 'run', 'build') "$Repository 前端构建"
            }
            finally { Pop-Location }
        }
    }
}
finally {
    $Resolved = (Resolve-Path -LiteralPath $Stage).Path
    if ($Resolved -ne $Stage -or (Split-Path -Parent $Resolved) -ne $TempRoot) {
        throw '临时构建目录位置异常，请检查执行器'
    }
    Remove-Item -LiteralPath $Resolved -Recurse -Force
}
