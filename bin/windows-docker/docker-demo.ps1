# Windows 一键启停统一 Docker Demo。
[CmdletBinding()]
param(
    [ValidateRange(10, 1800)]
    [int]$DockerTimeout = 180,
    [ValidateRange(10, 3600)]
    [int]$ServiceTimeout = 300,
    [ValidateSet('Start','Stop','StopAll')]
    [string]$Action = 'Start'
)

$ErrorActionPreference = 'Stop'
$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

# 从脚本位置识别映射盘和 WSL 共享路径，双击时不依赖当前工作目录。
if ($root -match '^([A-Za-z]):\\(.*)$') {
    $relative = $Matches[2]
    $drive = Get-PSDrive -Name $Matches[1] -PSProvider FileSystem
    if ($drive.DisplayRoot) {
        $root = $drive.DisplayRoot.TrimEnd('\') + '\' + $relative
    }
}
if ($root -match '^\\\\(?:wsl\.localhost|wsl\$)\\([^\\]+)\\(.+)$') {
    $distro = $Matches[1]
    $linuxRoot = '/' + ($Matches[2] -replace '\\', '/')
} else {
    $distro = 'Ubuntu'
    $linuxRoot = & $wsl -d $distro --cd / --exec wslpath -a ($root -replace '\\', '/')
    if ($LASTEXITCODE -ne 0 -or !$linuxRoot) { throw "无法转换项目路径 $root，请检查 WSL Ubuntu。" }
}
$project = @('-d', $distro, '--cd', $linuxRoot, '--exec')
if (!(Test-Path -LiteralPath (Join-Path $root '.env') -PathType Leaf)) {
    throw '项目根目录缺少 .env，请按 README 完成首次准备。'
}

# 两种停止入口都先正常关闭项目，让 Studio 有时间注销 SIP。失败时保留 Docker 便于排查。
if ($Action -ne 'Start') {
    Write-Host '正在停止统一 Demo，移除项目容器和网络，保留镜像和数据卷...'
    & $wsl @project bash bin/demo down --remove-orphans
    if ($LASTEXITCODE -ne 0) { throw '项目停止失败，请检查 Docker Desktop、WSL 集成和上方错误。' }

    # Compose 在网络仍被占用时可能只给出警告。只检查本项目，不强制断开其他容器。
    $remaining = & $wsl @project docker ps -a --filter label=com.docker.compose.project=xavatar-unified --format '{{.Names}}'
    if ($LASTEXITCODE -ne 0) { throw '无法检查项目容器。' }
    $networks = & $wsl @project docker network ls --filter label=com.docker.compose.project=xavatar-unified --format '{{.Name}}'
    if ($LASTEXITCODE -ne 0) { throw '无法检查项目网络。' }
    if ($remaining -or $networks) { throw "仍有项目容器或网络未释放：$remaining $networks" }
    Write-Host '统一 Demo 已停止，项目容器和网络已移除。'
    if ($Action -eq 'StopAll') {
        Write-Host '正在关闭 Docker Desktop，其他 Docker 项目也将停止运行...'
        & docker.exe desktop stop --timeout 120
        if ($LASTEXITCODE -ne 0) { throw 'Demo 已停止，但 Docker Desktop 未能正常关闭。' }
        Write-Host 'Docker Desktop 已关闭。'
    }
    return
}

function Start-DemoDockerDesktop {
    if (Get-Process -Name 'Docker Desktop' -ErrorAction SilentlyContinue) {
        Write-Host 'Docker Desktop 已在运行，等待 WSL 引擎就绪。'
        return
    }
    Write-Host '正在启动 Docker Desktop...'
    if (Get-Command docker.exe -ErrorAction SilentlyContinue) {
        & docker.exe desktop start --detach
        if ($LASTEXITCODE -eq 0) { return }
    }
    # 兼容没有 desktop 子命令的版本，以及按用户安装的 Docker Desktop。
    foreach ($exe in @(
        "$env:LOCALAPPDATA\Programs\DockerDesktop\Docker Desktop.exe",
        "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe"
    )) {
        if (Test-Path -LiteralPath $exe -PathType Leaf) {
            Start-Process -FilePath $exe -WindowStyle Hidden
            return
        }
    }
    throw '未找到 Docker Desktop。请安装 Docker Desktop 并开启 WSL 集成。'
}

Write-Host "[1/3] 检查 $distro 中的 Docker 引擎..."
# 检查实际运行 Compose 的发行版。等待循环在一个 WSL 进程中完成。
$probe = 'timeout 5s docker info >/dev/null 2>&1'
& $wsl @project bash -c $probe
if ($LASTEXITCODE -ne 0) {
    Start-DemoDockerDesktop
    & $wsl @project timeout "$DockerTimeout" bash -c "until $probe; do sleep 2; done"
    if ($LASTEXITCODE -ne 0) {
        throw "Docker 在 $DockerTimeout 秒内未就绪。请检查 Docker Desktop 的 WSL Integration 是否启用了 $distro，并在该发行版运行 docker info。"
    }
}

Write-Host "[2/3] 启动完整 Demo，最多等待 $ServiceTimeout 秒..."
& $wsl @project bash bin/demo up -d --no-build --pull never --wait --wait-timeout "$ServiceTimeout" studio
$upCode = $LASTEXITCODE

Write-Host '[3/3] 检查服务状态...'
$rows = & $wsl @project bash bin/demo ps --all --format '{{.Service}}|{{.State}}|{{.Health}}|{{.ExitCode}}'
if ($LASTEXITCODE -ne 0) { throw '无法获取服务状态，请检查 Docker Compose 和项目 .env。' }
$states = @{}
foreach ($row in $rows) {
    $name, $state, $health, $code = $row -split '\|'
    $states[$name] = "$state|$health|$code"
}
$failed = @()
foreach ($name in 'demo-init','demo-turn','funasr','qwen','melotts','mosstts','kokoro','wav2lip','studio') {
    # 初始化任务写完配置即退出，常驻服务则必须通过健康检查。
    $expected = if ($name -eq 'demo-init') { 'exited||0' } else { 'running|healthy|0' }
    if ($states[$name] -eq $expected) {
        $result = if ($name -eq 'demo-init') { '初始化完成' } else { '健康' }
        Write-Host ("  {0,-12} {1}" -f $name, $result)
    } else {
        $failed += $name
        $detail = if ($states.ContainsKey($name)) { $states[$name] } else { '未创建' }
        Write-Host ("  {0,-12} {1}" -f $name, $detail) -ForegroundColor Red
    }
}
if ($upCode -ne 0 -or $failed.Count) {
    throw "启动未通过检查（up 退出码 $upCode）。在 WSL 项目根目录查看日志：bash bin/demo logs --tail 80 $($failed -join ' ')"
}
$address = & $wsl @project bash bin/demo ps --format '{{.Ports}}' studio
if ($address -match '127\.0\.0\.1:(\d+)->') {
    Write-Host "Studio 已就绪：http://127.0.0.1:$($Matches[1])/"
} else {
    Write-Host "Studio 已就绪，端口映射 $address"
}
Write-Host '如已启用 SIP，请用 bash bin/demo logs --tail 100 studio 确认 REGISTER 结果。'
