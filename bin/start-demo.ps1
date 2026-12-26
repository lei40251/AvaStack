[CmdletBinding()]
param(
    [string]$Python,
    [string]$Model,
    [string]$Avatar,
    [string]$Distro,
    [switch]$Offline,
    [switch]$Stop
)

$ErrorActionPreference = 'Stop'
$root = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath(
    (Split-Path -LiteralPath $PSScriptRoot)
).Replace('/', '\')
$dataDir = Join-Path $root 'state\demo'
$processFile = Join-Path $dataDir 'windows-processes.json'

function Stop-DemoProcess([int]$ProcessId, [long]$StartedAt, [string]$StopToken) {
    $running = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if ($running -and $running.StartTime.ToUniversalTime().Ticks -eq $StartedAt) {
        if ($StopToken -match '^[a-f0-9]{32}$') {
            $request = Join-Path $dataDir "stop-$StopToken"
            New-Item -ItemType File -Path $request -Force | Out-Null
            try {
                if ($running.WaitForExit(20000)) { return }
                Write-Warning 'Studio shutdown timed out. SIP unregistration may be incomplete.'
            } finally {
                Remove-Item -LiteralPath $request -ErrorAction SilentlyContinue
            }
        }
        & taskkill.exe /PID $ProcessId /T /F | Out-Null
        if ($LASTEXITCODE -ne 0 -and !$running.HasExited) { throw "Could not stop Demo process $ProcessId." }
    }
}

if ($Stop) {
    if (Test-Path -LiteralPath $processFile -PathType Leaf) {
        $recorded = Get-Content -LiteralPath $processFile -Raw | ConvertFrom-Json
        foreach ($entry in $recorded) { Stop-DemoProcess $entry.Id $entry.StartedAt $entry.StopToken }
        Remove-Item -LiteralPath $processFile
    }
    Write-Host 'Background Studio and Renderer stopped. WSL model containers remain available.'
    return
}

function Test-DemoPython([string]$Interpreter) {
    if (!(Test-Path -LiteralPath $Interpreter -PathType Leaf)) { return $false }
    & $Interpreter -I -c 'import sys; from importlib.util import find_spec; sys.exit(not (sys.version_info[:2] == (3, 12) and all(find_spec(name) for name in (''audioop'', ''aiohttp'', ''aiortc'', ''av'', ''cryptography'', ''cv2'', ''librosa'', ''openvino'', ''PIL'', ''scipy''))))' 2>$null
    return $LASTEXITCODE -eq 0
}

function Initialize-DemoPython([string]$Interpreter) {
    if ($Interpreter) {
        $selected = (Get-Command $Interpreter -CommandType Application | Select-Object -First 1).Source
        if (!(Test-DemoPython $selected)) { throw "Python at '$selected' must be 3.12 with the Studio and Renderer dependencies installed." }
        return $selected
    }

    $environment = Join-Path $root '.local\windows-demo-venv'
    $managedPython = Join-Path $environment 'Scripts\python.exe'
    foreach ($candidate in @($managedPython, (Join-Path $root '.venv\Scripts\python.exe'))) {
        if (Test-DemoPython $candidate) { return $candidate }
    }
    if ($Offline) { throw 'No ready Python 3.12 environment. Run once without -Offline or specify an existing environment with -Python.' }

    $runtimeDir = Join-Path $root '.local\windows-demo-python'
    $runtimePython = Join-Path $runtimeDir 'python.exe'
    if (!(Test-Path -LiteralPath $runtimePython -PathType Leaf)) {
        $uv = Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (!$uv) { throw 'Install uv to download Python 3.12, or specify an existing environment with -Python.' }

        # uv needs Windows file locks, which are unavailable on WSL shares.
        $downloadDir = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'xavatar-studio\python-downloads'
        $previousPythonDir = $env:UV_PYTHON_INSTALL_DIR
        $env:UV_PYTHON_INSTALL_DIR = Join-Path $downloadDir 'installations'
        $cache = Join-Path $downloadDir 'cache'
        try {
            & $uv.Source python install --no-bin --cache-dir $cache 3.12 | Out-Host
            if ($LASTEXITCODE -ne 0) { throw 'Could not download Python 3.12.' }
            $downloadedPython = & $uv.Source python find --managed-python --no-python-downloads --cache-dir $cache 3.12
            if ($LASTEXITCODE -ne 0 -or !$downloadedPython) { throw 'Could not locate the downloaded Python 3.12.' }
            New-Item -ItemType Directory -Path $runtimeDir -Force | Out-Null
            $downloadedRuntime = Split-Path -LiteralPath $downloadedPython
            Get-ChildItem -LiteralPath $downloadedRuntime -Force | Where-Object Name -ne 'python.exe' |
                Copy-Item -Destination $runtimeDir -Recurse -Force
            Copy-Item -LiteralPath $downloadedPython -Destination $runtimePython
        } finally {
            $env:UV_PYTHON_INSTALL_DIR = $previousPythonDir
        }
    }

    Write-Host "Preparing Python 3.12 environment: $environment"
    & $runtimePython -I -m venv $environment | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the project Python 3.12 environment.' }
    $requirements = Join-Path $root 'services\studio\requirements\base.txt'
    & $managedPython -I -m pip install -r $requirements openvino opencv-python-headless librosa scipy Pillow | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the Studio and Renderer dependencies.' }
    if (!(Test-DemoPython $managedPython)) { throw "The prepared Python environment is incomplete: $environment" }
    return $managedPython
}

if (!$Model) { $Model = Join-Path $root 'models\wav2lip-direct\wav2lip-real-int8.xml' }
if (!$Avatar) { $Avatar = Join-Path $root 'models\wav2lip-direct\wav2lip256_avatar1' }
$weight = [IO.Path]::ChangeExtension($Model, '.bin')
foreach ($file in @($Model, $weight, (Join-Path $Avatar 'coords.pkl'))) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing required file: $file" }
}
foreach ($folder in @('face_imgs', 'full_imgs')) {
    if (!(Test-Path -LiteralPath (Join-Path $Avatar $folder) -PathType Container)) {
        throw "Missing avatar folder: $folder in $Avatar"
    }
}
$Model = (Resolve-Path -LiteralPath $Model).ProviderPath
$Avatar = (Resolve-Path -LiteralPath $Avatar).ProviderPath.TrimEnd('\')

$occupied = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port |
    Where-Object { $_ -in 29500, 29521 } | Sort-Object -Unique
if ($occupied) { throw "Demo port already in use: $($occupied -join ', ')" }

# Expand mapped WSL drives before translating the share path.
$sharePath = $root
if ($root -match '^([A-Za-z]):\\(.*)$') {
    $drivePath = $Matches[2]
    $drive = Get-PSDrive -Name $Matches[1] -PSProvider FileSystem
    if ($drive.DisplayRoot) {
        $sharePath = $drive.DisplayRoot.TrimEnd('\') + '\' + $drivePath
    }
}

if ($sharePath -match '^\\\\(?:wsl\.localhost|wsl\$)\\([^\\]+)\\(.+)$') {
    if ($Distro -and $Distro -ne $Matches[1]) { throw "This checkout is in WSL distribution $($Matches[1])." }
    $Distro = $Matches[1]
    $linuxRoot = '/' + ($Matches[2] -replace '\\', '/')
} else {
    if (!$Distro) { $Distro = 'Ubuntu' }
    $linuxRoot = & wsl.exe --distribution $Distro --cd / --exec wslpath -a ($root -replace '\\', '/')
    if ($LASTEXITCODE -ne 0 -or !$linuxRoot) { throw "Could not resolve '$root' in WSL distribution '$Distro'." }
}

function Wait-ForHttp($Process, [string]$Url, [string]$Name) {
    $deadline = [DateTime]::UtcNow.AddSeconds(120)
    do {
        if ($Process.HasExited) { throw "$Name exited with code $($Process.ExitCode)." }
        try {
            Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop | Out-Null
            return
        } catch {
            Start-Sleep -Milliseconds 500
        }
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "Timed out waiting for $Name at $Url."
}

$Python = Initialize-DemoPython $Python
Write-Host 'Starting Docker model services in WSL...'
$demoArgs = @('--native-ports')
if (!$Offline) { $demoArgs += '--build-missing' }
& wsl.exe --distribution $Distro --cd $linuxRoot --exec bash bin/tts-groups @demoArgs start
if ($LASTEXITCODE -ne 0) { throw "Model services failed to start (exit code $LASTEXITCODE)." }

$logDir = Join-Path $dataDir ('launch-logs\{0}-{1}' -f (Get-Date -Format 'yyyyMMdd-HHmmss'), $PID)
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
Write-Host "Windows process logs: $logDir"

$settings = @{
    PYTHONPATH = Join-Path $root 'services'
    STUDIO_DATA_DIR = $dataDir
    STUDIO_BIND_HOST = '127.0.0.1'
    STUDIO_PORT = '29500'
    STUDIO_DEMO_MODE_PICKER = '1'
    STUDIO_DIRECT_RENDER_URL = 'ws://127.0.0.1:29521/stream'
    ASR_URL = 'ws://127.0.0.1:29605'
    TTS_URL = 'http://127.0.0.1:29606'
    LLM_BASE_URL = 'http://127.0.0.1:29607/v1'
    LLM_MODEL = 'qwen2.5-0.5b-instruct'
    TTS_SPEAKER = 'ZH'
    TTS_SAMPLE_RATE = '22050'
    STUDIO_TTS_MOSS_URL = 'http://127.0.0.1:29608'
    STUDIO_TTS_KOKORO_URL = 'http://127.0.0.1:29609'
}
$settings.PYTHONPATH += ';' + (Join-Path $root '.local\pjsip\win')
$stopToken = [guid]::NewGuid().ToString('N')
$settings.STUDIO_DEMO_STOP_FILE = Join-Path $dataDir "stop-$stopToken"
$previous = @{}
$processes = @()
$ready = $false
try {
    foreach ($name in $settings.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $settings[$name], 'Process')
    }
    $processOptions = @{
        FilePath = $Python
        WorkingDirectory = $root
        PassThru = $true
        WindowStyle = 'Hidden'
    }
    Write-Host 'Starting the OpenVINO Renderer...'
    $renderer = Start-Process @processOptions `
        -ArgumentList ('-u -m studio.renderer.wav2lip_renderer "{0}" "{1}" --port 29521' -f $Model, $Avatar) `
        -RedirectStandardOutput (Join-Path $logDir 'renderer.stdout.log') `
        -RedirectStandardError (Join-Path $logDir 'renderer.stderr.log')
    $processes += $renderer
    Wait-ForHttp $renderer 'http://127.0.0.1:29521/avatars' 'Renderer'

    Write-Host 'Starting Studio...'
    $studio = Start-Process @processOptions -ArgumentList '-u -m studio' `
        -RedirectStandardOutput (Join-Path $logDir 'studio.stdout.log') `
        -RedirectStandardError (Join-Path $logDir 'studio.stderr.log')
    $processes += $studio
    Wait-ForHttp $studio 'http://127.0.0.1:29500/healthz' 'Studio'
    $records = foreach ($process in @($studio, $renderer)) {
        $record = @{ Id = $process.Id; StartedAt = $process.StartTime.ToUniversalTime().Ticks }
        if ($process.Id -eq $studio.Id) { $record.StopToken = $stopToken }
        $record
    }
    ConvertTo-Json -InputObject @($records) | Set-Content -LiteralPath $processFile -Encoding UTF8
    $ready = $true
    Write-Host 'Studio is running in the background at http://127.0.0.1:29500/. Run start-demo.ps1 -Stop to stop it.'
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
    foreach ($process in $processes) {
        if (!$ready -and !$process.HasExited) {
            $token = if ($process -eq $studio) { $stopToken }
            Stop-DemoProcess $process.Id $process.StartTime.ToUniversalTime().Ticks $token
        }
        $process.Dispose()
    }
}
