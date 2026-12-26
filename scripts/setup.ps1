[CmdletBinding()]
param(
    [ValidateSet('Offline','Standard','Enhanced','Custom')][string]$Mode,
    [ValidateSet('deepseek','gemini','fake')][string]$Provider,
    [string]$ProjectPath,
    [Security.SecureString]$ApiKey,
    [ValidatePattern('^[a-z0-9][a-z0-9_-]{0,39}$')][string]$ProjectName = 'stellarweaver',
    [ValidateRange(1,65535)][int]$WebPort = 8787,
    [ValidateRange(1,65535)][int]$DbPort = 55434,
    [switch]$Writeback,
    [switch]$DirectEdit,
    [switch]$ReadOnly,
    [switch]$DevelopmentTools,
    [switch]$NoBrowser
)
. "$PSScriptRoot\workbench.ps1"

function New-WorkbenchSecret {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    [Convert]::ToBase64String($bytes)
}

function New-WorkbenchToken {
    (New-WorkbenchSecret).TrimEnd('=').Replace('+','-').Replace('/','_')
}

function New-ExampleRepository {
    $folder = Join-Path $LocalDir 'examples\hello'
    $parent = Split-Path -Parent $folder
    if ((Test-Path -LiteralPath $parent) -and
        ((Get-Item -LiteralPath $parent -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw '示例项目的父目录不能是符号链接或目录联接。'
    }
    if (Test-Path -LiteralPath $folder) { throw '示例目录已存在，请指定 -ProjectPath，原目录不会被覆盖。' }
    [IO.Directory]::CreateDirectory($folder) | Out-Null
    git -C $folder init -q
    if ($LASTEXITCODE) { throw '示例项目初始化失败。' }
    [IO.File]::WriteAllText((Join-Path $folder 'hello.py'), "print('Hello, StellarWeaver!')" + [Environment]::NewLine, $Utf8)
    git -C $folder add -- hello.py
    if ($LASTEXITCODE) { throw '示例文件登记失败。' }
    git -C $folder -c user.name=StellarWeaver -c user.email=demo@example.invalid -c commit.gpgSign=false commit -qm 'Offline example'
    if ($LASTEXITCODE) { throw '示例项目首次提交失败。' }
    return $folder
}

function Publish-WorkbenchConfig($Files) {
    # Stage locally and publish without replacing any existing file.
    $stage = Join-Path $LocalDir ([guid]::NewGuid().ToString('N'))
    [IO.Directory]::CreateDirectory($stage) | Out-Null
    $published = @()
    try {
        foreach ($path in $Files.Keys) {
            [IO.File]::WriteAllText((Join-Path $stage ([IO.Path]::GetFileName($path))), $Files[$path], $Utf8)
        }
        foreach ($path in $Files.Keys) {
            [IO.File]::Move((Join-Path $stage ([IO.Path]::GetFileName($path))), $path)
            $published += $path
        }
    } catch {
        foreach ($path in $published) {
            if ([IO.File]::ReadAllText($path) -ceq $Files[$path]) { [IO.File]::Delete($path) }
        }
        throw
    } finally {
        foreach ($path in $Files.Keys) { [IO.File]::Delete((Join-Path $stage ([IO.Path]::GetFileName($path)))) }
        [IO.Directory]::Delete($stage)
    }
}

Write-Host 'StellarWeaver | Windows 本机工作台'
$ProjectName = $ProjectName.ToLowerInvariant()
$existing = @($KeyFile,$MembersFile,$DeploymentFile | Where-Object { Test-Path -LiteralPath $_ })
if ($existing.Count -and $existing.Count -ne 3) {
    throw '检测到部分配置（可能是 CLI 的 .env）。不会覆盖或补写。请在全新目录安装，或按 docs/USAGE.md 手动补齐。'
}
Assert-LocalDocker
if ($existing.Count) {
    $saved = Get-WorkbenchConfig
    if (-not $saved.Managed) { throw '此目录已有手动部署，配置未修改。请使用 status.ps1 或原部署命令。' }
    if ($PSBoundParameters.ContainsKey('ProjectName') -and $ProjectName -ne $saved.Name) {
        throw '当前目录已绑定其他项目。请使用独立目录。'
    }
    Write-Host '复用现有配置，忽略本次初始化选项。不会重置模型、权限、凭据或数据。'
    $needsBuild = @(Get-WorkbenchContainers $saved.Name).Count -eq 0
    Start-WorkbenchStack $saved $needsBuild (-not $NoBrowser)
    return
}
if (-not (Get-Command git -CommandType Application -ErrorAction SilentlyContinue)) { throw '请先安装 Git for Windows。' }
Assert-CleanSetupEnvironment
if ($WebPort -eq $DbPort) { throw 'Web 与数据库端口不能相同。' }
Assert-FreePort $WebPort
Assert-FreePort $DbPort
Assert-NewStack $ProjectName
if (Test-Path -LiteralPath $LocalDir) {
    if ((Get-Item -Force -LiteralPath $LocalDir).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw '配置目录不能是符号链接或目录联接。'
    }
}
$interactive = -not $Mode
if ($interactive) {
    Write-Host '1 离线体验（模拟模型）   2 日常开发（隔离修改）   3 增强开发（专用验证镜像）   4 自定义'
    $Mode = @{'1'='Offline';'2'='Standard';'3'='Enhanced';'4'='Custom'}[(Read-Host '请选择 1–4')]
    if (-not $Mode) { throw '请选择有效模式。' }
}
if ($Mode -eq 'Offline') {
    if (($Provider -and $Provider -ne 'fake') -or $ApiKey -or $DirectEdit -or $Writeback -or $DevelopmentTools) {
        throw '离线体验不接受在线密钥、宿主写权限或增强工具。'
    }
    $Provider = 'fake'
} elseif (-not $Provider) {
    $Provider = @{'1'='deepseek';'2'='gemini'}[(Read-Host '模型供应商 1 DeepSeek / 2 Gemini')]
    if (-not $Provider) { throw '请选择有效模型。' }
}
$Provider = $Provider.ToLowerInvariant()
if ($Provider -eq 'fake' -and $Mode -ne 'Offline' -and $Mode -ne 'Custom') { throw '日常或增强模式需要在线模型。' }
if ($Mode -eq 'Custom' -and $interactive) {
    $ReadOnly = (Read-Host '只允许读取项目？[y/N]') -eq 'y'
    if (-not $ReadOnly) { $DevelopmentTools = (Read-Host '构建专用验证镜像并启用开发工具？[y/N]') -eq 'y' }
}
$repair = $Mode -ne 'Offline' -and -not $ReadOnly
$enhanced = $Mode -eq 'Enhanced' -or $DevelopmentTools
if ($DirectEdit -and -not $Writeback) { throw '直接编辑需要 Writer，请同时指定 -Writeback 和 -DirectEdit。' }
if (-not $repair -and ($enhanced -or $Writeback -or $DirectEdit)) { throw '只读模式不能启用修改、开发工具或宿主写权限。' }
if (-not $ProjectPath -and $Provider -ne 'fake') { $ProjectPath = Read-Host '初始 Git 项目绝对路径（上级目录将作为项目根）' }
if (-not $ProjectPath -and ($DirectEdit -or $Writeback)) { throw '写回模式必须通过 -ProjectPath 指定可信项目。' }
if ($Provider -eq 'fake' -and $ApiKey) { throw '模拟模型不使用 API Key。' }
$example = -not $ProjectPath -and $Provider -eq 'fake'
if ($example) { $ProjectPath = New-ExampleRepository }
if (-not $ProjectPath) { throw '请指定初始 Git 项目。' }
$project = Get-Item -LiteralPath $ProjectPath.Trim('"') -Force
if (-not $project.PSIsContainer -or -not $project.Parent -or -not $project.Parent.Parent -or
    $project.Name.StartsWith('.') -or ($project.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
    -not [IO.Directory]::Exists((Join-Path $project.FullName '.git')) -or
    ([IO.File]::GetAttributes((Join-Path $project.FullName '.git')) -band [IO.FileAttributes]::ReparsePoint)) {
    throw '请选择独立 Git 项目，项目名不能以点开头，上级目录不能是整个磁盘。'
}
git -C $project.FullName rev-parse --verify --quiet 'HEAD^{commit}' | Out-Null
if ($LASTEXITCODE) { throw '请先为项目创建一个 Git 提交。' }
$projects = $project.Parent.FullName.Replace('\','/')
$workspace = $project.FullName.Replace('\','/')
$memberPath = $MembersFile.Replace('\','/')
if ("$memberPath$workspace" -match "['\r\n]") { throw '路径不能包含单引号或换行。' }
if ($interactive -and $repair -and -not $example) {
    Write-Host "写回和直接编辑会允许 Writer 写入整个 $projects ，仅应在可信本机启用。"
    $Writeback = (Read-Host '允许从隔离工作树写回？[y/N]') -eq 'y'
    if ($Writeback) { $DirectEdit = (Read-Host '允许在设置中启用直接编辑原项目？[y/N]') -eq 'y' }
}
Write-Host "项目根 $projects | 模型 $Provider | 写回 $Writeback | 直接编辑 $DirectEdit"
if ($Provider -ne 'fake') {
    if (-not $ApiKey) { $ApiKey = Read-Host "$Provider API Key（只保存在本机 .env）" -AsSecureString }
    $key = [Net.NetworkCredential]::new('', $ApiKey).Password
    if ($key -notmatch '\A[A-Za-z0-9._~+/=-]+\z') { throw '密钥为空或包含不支持的字符。' }
}

$runner = 'python:3.12-slim-bookworm'
if ($enhanced) {
    $tag = "stellarweaver-verification:$ProjectName-setup"
    docker build --target verification --tag $tag --file (Join-Path $Root 'deploy\Dockerfile') $Root
    if ($LASTEXITCODE) { throw '验证镜像构建失败，未生成部署配置。' }
    $runner = docker image inspect --format '{{.Id}}' $tag
    if ($LASTEXITCODE -or $runner -notmatch '^sha256:[a-f0-9]{64}$') { throw '无法固定验证镜像。' }
}

$owner = [guid]::NewGuid().ToString()
$members = [IO.File]::ReadAllText((Join-Path $Root 'deploy\workbench.members.json.example')).Replace('30000000-0000-0000-0000-000000000001',$owner)
$keys = [IO.File]::ReadAllText((Join-Path $Root '.env.example'))
if ($Provider -eq 'deepseek') { $keys = $keys.Replace('STELLARWEAVER_API_KEY=',"STELLARWEAVER_API_KEY=$key") }
if ($Provider -eq 'gemini') { $keys = $keys.Replace('GEMINI_API_KEY=',"GEMINI_API_KEY=$key") }
$values = @(
    "SW_SETUP_PROJECT=$ProjectName"
    "SW_WORKBENCH_IMAGE=stellarweaver-workbench:$ProjectName-app"
    "SW_G5_EXECUTOR_IMAGE=stellarweaver-workbench:$ProjectName-executor"
    "SW_PG_ADMIN_PASSWORD=$(New-WorkbenchToken)"
    "SW_PG_APP_PASSWORD=$(New-WorkbenchToken)"
    "SW_G5_EXECUTOR_TOKEN=$(New-WorkbenchToken)"
    "SW_WORKBENCH_SETTINGS_KEY=$(New-WorkbenchSecret)"
    "SW_G5_LOCAL_OWNER_ID=$owner"
    "SW_G5_MEMBERS_FILE='$memberPath'"
    "SW_WORKBENCH_PROJECTS_ROOT='$projects'"
    "SW_WORKBENCH_WORKSPACE='$workspace'"
    "SW_WORKBENCH_PORT=$WebPort"
    "SW_PG_PORT=$DbPort"
    "SW_WORKBENCH_PROVIDER=$Provider"
    "SW_WORKBENCH_REPAIR=$([int]$repair)"
    "SW_WORKBENCH_WRITEBACK=$([int]$Writeback.IsPresent)"
    "SW_WORKBENCH_DIRECT_EDIT=$([int]$DirectEdit.IsPresent)"
    "SW_RUNNER_IMAGE=$runner"
    "SW_WEB_DEVELOPMENT_TOOLS=$([int]$enhanced)"
    if ($Writeback -or $DirectEdit) { 'COMPOSE_PROFILES=writeback' }
    if ($enhanced) { 'SW_WEB_REPAIR_CONTROLLER=feedback'; 'SW_WEB_TASK_EVIDENCE=1' }
)
Publish-WorkbenchConfig ([ordered]@{ $KeyFile=$keys; $MembersFile=$members; $DeploymentFile=($values -join [Environment]::NewLine) + [Environment]::NewLine })
Write-Host '已生成配置。请单独安全保管 SW_WORKBENCH_SETTINGS_KEY，不要分享或提交两个 env 文件。'
Start-WorkbenchStack (Get-WorkbenchConfig) $true (-not $NoBrowser)
