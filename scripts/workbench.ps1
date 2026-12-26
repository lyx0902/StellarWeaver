# Common commands for the Windows local workbench. No host Python or Node.js needed.
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$LocalDir = Join-Path $Root '.stellarweaver'
$DeploymentFile = Join-Path $LocalDir 'workbench.compose.env'
$MembersFile = Join-Path $LocalDir 'workbench.members.json'
$KeyFile = Join-Path $Root '.env'
$ComposeFiles = @('compose', 'compose.workbench', 'compose.g5', 'compose.g5-local')
$Utf8 = New-Object System.Text.UTF8Encoding($false)

function Assert-LocalDocker {
    if (-not (Get-Command docker -CommandType Application -ErrorAction SilentlyContinue)) {
        throw '请先安装并启动 Docker Desktop（Linux 容器）。'
    }
    $versionText = docker compose version --short
    if ($LASTEXITCODE -or "$versionText" -notmatch '(\d+\.\d+\.\d+)' -or [version]$Matches[1] -lt [version]'2.24.4') {
        throw '请更新 Docker Compose 至 2.24.4 或更高版本。'
    }
    $endpoint = docker context inspect --format '{{.Endpoints.docker.Host}}'
    if ($LASTEXITCODE -or $env:DOCKER_HOST -or "$endpoint" -notmatch '^npipe:') {
        throw '仅支持本机 Docker Desktop，请检查 DOCKER_HOST 和 docker context。'
    }
    $os = docker info --format '{{.OSType}}'
    if ($LASTEXITCODE -or $os -ne 'linux') { throw '请启动 Docker Desktop 并切换到 Linux 容器。' }
}

function Assert-FreePort([int]$Port) {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $Port)
    try {
        $listener.ExclusiveAddressUse = $true
        $listener.Start()
    } catch { throw "127.0.0.1:$Port 不可用，请用 -WebPort 和 -DbPort 选择空闲端口。" }
    finally { $listener.Stop() }
}

function Assert-CleanSetupEnvironment {
    # The parent shell takes precedence over --env-file in Docker Compose.
    $names = @(Get-ChildItem Env: | Where-Object {
        $_.Name -match '^(SW_|COMPOSE_(FILE|ENV_FILES|PROFILES|PROJECT_NAME)$|STELLARWEAVER_|GEMINI_API_KEY$|TAVILY_(API_)?KEY$|GIT_(DIR|INDEX_FILE|WORK_TREE|COMMON_DIR|OBJECT_DIRECTORY)$)'
    } | ForEach-Object { $_.Name })
    if ($names.Count) { throw "检测到可能覆盖本机配置的环境变量，请在干净的 PowerShell 会话中操作：$($names -join ', ')" }
}

function Get-WorkbenchContainers([string]$Name) {
    $ids = docker ps -aq --filter "label=com.docker.compose.project=$Name"
    if ($LASTEXITCODE) { throw '无法检查 Compose 项目。' }
    foreach ($id in $ids) {
        $labels = docker inspect --format '{{json .Config.Labels}}' $id | ConvertFrom-Json
        if ($LASTEXITCODE -or $labels.'com.docker.compose.project.working_dir' -ne (Join-Path $Root 'deploy')) {
            throw "项目 $Name 属于其他目录。新安装请指定不同的 -ProjectName 和端口。"
        }
        $id
    }
}

function Assert-NewStack([string]$Name) {
    if (Get-WorkbenchContainers $Name) { throw "项目 $Name 已有容器，拒绝重新初始化。" }
    $volumes = docker volume ls --format '{{.Name}}'
    if ($LASTEXITCODE) { throw '无法核对 Docker 卷。' }
    foreach ($suffix in 'postgres_data','workbench_state','writeback_recovery') {
        if ($volumes -contains ($Name + '_' + $suffix)) { throw "项目 $Name 已有数据卷，请使用其他 -ProjectName。" }
    }
    $networks = docker network ls --format '{{.Name}}'
    if ($LASTEXITCODE -or $networks -contains ($Name + '_default') -or $networks -contains ($Name + '_execution')) {
        throw "无法确认 $Name 的网络为空，请检查 Docker 网络或换一个 -ProjectName。"
    }
}

function Get-WorkbenchConfig {
    foreach ($path in $DeploymentFile,$MembersFile,$KeyFile) {
        if (-not [IO.File]::Exists($path)) { throw "缺少 $path 。首次安装请执行 setup.ps1，已有部署请恢复原配置。" }
    }
    $lines = [IO.File]::ReadAllLines($DeploymentFile)
    $name = 'stellarweaver'
    $managed = $false
    foreach ($line in $lines) {
        if ($line -match '^SW_SETUP_PROJECT=([a-z0-9][a-z0-9_-]{0,39})$') {
            $name = $Matches[1]
            $managed = $true
        }
    }
    $dc = @('compose','--env-file',$KeyFile,'--env-file',$DeploymentFile,'-p',$name)
    if ($managed) { Assert-CleanSetupEnvironment }
    foreach ($layer in $ComposeFiles) { $dc += @('-f',(Join-Path $Root "deploy/$layer.yaml")) }
    # Compose diagnostics can include the text of malformed assignments.
    $output = docker @dc config --format json 2>$null
    if ($LASTEXITCODE) { throw 'Compose 配置校验失败，请核对两个 env 文件及必填项。' }
    try { $cfg = ($output -join [Environment]::NewLine) | ConvertFrom-Json }
    catch { throw '无法解析 Compose 配置。' }
    $api = $cfg.services.api
    $worker = $cfg.services.worker
    if ($worker.environment.SW_WEB_DIRECT_EDIT -eq '1' -and $worker.environment.SW_WEB_WRITEBACK -ne '1') {
        throw '直接编辑需要同时启用 SW_WORKBENCH_WRITEBACK=1。'
    }
    if ($worker.environment.SW_WEB_WRITEBACK -eq '1' -and -not $cfg.services.writer) {
        throw '写回需要 COMPOSE_PROFILES=writeback。'
    }
    $provider = $worker.command[-1]
    if ($provider -eq 'fake' -and ($worker.environment.STELLARWEAVER_API_KEY -or $worker.environment.GEMINI_API_KEY)) {
        Write-Warning '当前仍为模拟模型。在线部署请指定 SW_WORKBENCH_PROVIDER=deepseek 或 gemini 并重新应用 Compose 配置。'
    }
    $keyName = @{deepseek='STELLARWEAVER_API_KEY';gemini='GEMINI_API_KEY'}[$provider]
    if ($provider -ne 'fake' -and (-not $keyName -or [string]::IsNullOrWhiteSpace($worker.environment.$keyName))) {
        throw "在线模型需要 .env 中的 $keyName，请核对 SW_WORKBENCH_PROVIDER。"
    }
    if ($managed) {
        foreach ($suffix in 'postgres_data','workbench_state','writeback_recovery') {
            $volume = $cfg.volumes.$suffix
            if ($volume -and ($volume.external -or $volume.name -ne ($name + '_' + $suffix))) {
                throw "向导部署的数据卷与项目 $name 不匹配。"
            }
        }
        if ($api.image -ne "stellarweaver-workbench:$name-app" -or
            $cfg.services.executor.image -ne "stellarweaver-workbench:$name-executor") {
            throw '镜像标签与当前向导项目不一致。'
        }
    }
    [pscustomobject]@{
        Name=$name; Args=$dc; Managed=$managed; Provider=$provider
        Url="http://127.0.0.1:$($api.ports[0].published)"
        DbPort=$cfg.services.db.ports[0].published
        Runner=$worker.environment.SW_WEB_RUNNER_IMAGE
        Services=@($cfg.services.PSObject.Properties.Name)
    }
}

function Show-WorkbenchStatus($Config) {
    $dc = $Config.Args
    Write-Host "项目 $($Config.Name) | $($Config.Url) | 模型 $($Config.Provider)"
    docker @dc ps -a --format '{{.Service}}  {{.State}}  {{.Health}}  {{.Ports}}'
    if ($LASTEXITCODE) { throw '无法读取服务状态。' }
    $running = @(docker @dc ps --status running --services)
    if ($LASTEXITCODE) { throw '无法查询运行中的服务。' }
    foreach ($name in $Config.Services) {
        if ($name -eq 'migrate') { continue }
        if ($name -notin $running) { throw "$name 未运行。可使用 start.ps1 启动。" }
        $cid = docker @dc ps -q $name
        if ($LASTEXITCODE -or -not $cid) { throw "未找到 $name 容器。" }
        $health = docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' $cid
        if ($LASTEXITCODE -or $health -notin 'healthy','running') { throw "$name 尚未就绪。" }
    }
    foreach ($endpoint in 'healthz','readyz') {
        $result = Invoke-RestMethod "$($Config.Url)/$endpoint" -TimeoutSec 8
        if ($result.status -ne @{healthz='ok';readyz='ready'}[$endpoint]) { throw "$endpoint 未就绪。" }
    }
    Write-Host "工作台已就绪 $($Config.Url)  （healthz / readyz 通过）"
}

function Start-WorkbenchStack($Config, [bool]$Build, [bool]$OpenBrowser) {
    $dc = $Config.Args
    $containers = @(Get-WorkbenchContainers $Config.Name)
    if (-not $containers.Count -and -not $Config.Managed) {
        throw '旧部署未找到原容器。请使用原有 Compose 参数核对卷和配置后启动。'
    }
    if ($Build -and (-not $Config.Managed -or $containers.Count)) {
        throw '仅初装或首次构建失败后可自动构建。已有容器不会被重建。'
    }
    if ($Build) {
        if ($Config.Runner -eq 'python:3.12-slim-bookworm') {
            $image = docker image ls --quiet $Config.Runner
            if ($LASTEXITCODE) { throw '无法检查沙箱镜像。' }
            if (-not $image) {
                docker pull $Config.Runner
                if ($LASTEXITCODE) { throw '拉取沙箱基础镜像失败。' }
            }
        }
        docker @dc build api executor
        if ($LASTEXITCODE) { throw '镜像构建失败。配置已保留，修复后可重新执行 setup.ps1。' }
    }
    $running = @(docker @dc ps --status running --services)
    if ($LASTEXITCODE) { throw '无法检查现有容器。' }
    if ($running.Count -and -not ($Config.Services | Where-Object { $_ -ne 'migrate' -and $_ -notin $running })) {
        Show-WorkbenchStatus $Config
        if ($OpenBrowser) { Start-Process -FilePath $Config.Url }
        return
    }
    if ($Config.Managed) {
        if (-not $containers.Count) {
            Assert-NewStack $Config.Name
            Assert-FreePort ([uri]$Config.Url).Port
            Assert-FreePort ([int]$Config.DbPort)
        }
        docker @dc up -d --no-build --no-recreate --wait --wait-timeout 120
    } else {
        # Legacy stacks may use external volumes. Only start their existing containers.
        docker @dc start --wait --wait-timeout 120
    }
    if ($LASTEXITCODE) { throw '启动失败。请检查端口、镜像和挂载路径，运行 status.ps1 核对状态。' }
    Show-WorkbenchStatus $Config
    if ($OpenBrowser) { Start-Process -FilePath $Config.Url }
}

function Assert-IdleWorkbench($Config) {
    $dc = $Config.Args
    $query = @'
SELECT EXISTS(
 SELECT FROM sw.runs WHERE status='active' OR writeback->>'status' IN ('queued','applying')
 UNION ALL SELECT FROM sw.run_jobs WHERE state IN ('queued','running')
 UNION ALL SELECT FROM sw.approvals WHERE state='pending' AND expires_at>now()
 UNION ALL SELECT FROM sw.operations WHERE direct_request->>'status' IN ('pending','claimed','applying')
 UNION ALL SELECT FROM sw.run_inputs WHERE state='pending'
);
'@
    $busy = docker @dc exec -T db psql -XqAt -v ON_ERROR_STOP=1 -U stellarweaver_admin -d stellarweaver -c $query
    if ($LASTEXITCODE -or $busy -ne 'f') { throw '工作台有未完成的任务、审批、写入，或无法确认空闲。已取消停止。' }
}

function Stop-WorkbenchStack($Config) {
    $dc = $Config.Args
    $running = @(docker @dc ps --status running --services)
    if ($LASTEXITCODE) { throw '无法检查服务状态。' }
    if (-not $running.Count) { Write-Host '工作台已停止。'; return }
    Assert-IdleWorkbench $Config
    if ('api' -in $running) {
        docker @dc stop api
        if ($LASTEXITCODE) { throw '无法暂停 API。' }
        try { Assert-IdleWorkbench $Config }
        catch { docker @dc start api; throw }
    }
    docker @dc stop
    if ($LASTEXITCODE) { throw '停止未全部完成，请运行 status.ps1。' }
    Write-Host '工作台已停止，配置、容器和数据卷已保留。'
}
