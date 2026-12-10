param(
    [switch]$Open,
    [switch]$Proxy,
    [switch]$Restart
)

Set-Location $PSScriptRoot

$url = "http://127.0.0.1:8787"
$logDirectory = py -3.13 scripts\run_log_directory.py
if ($LASTEXITCODE -ne 0 -or -not $logDirectory) {
    throw "Cannot resolve the active Harness run log directory."
}
$logDirectory = ([string]$logDirectory).Trim()
$launcherLog = Join-Path $logDirectory "start.log"
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null

function Write-LauncherLog {
    param([string]$Message)
    $line = "{0} pid={1} {2}" -f ([DateTime]::UtcNow.ToString("o")), $PID, $Message
    Add-Content -Path $launcherLog -Value $line -Encoding UTF8
}

function Get-DashboardProcessIds {
    return @(
        Get-NetTCPConnection -LocalPort 8787,8788,8789 -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty OwningProcess -Unique |
            Where-Object { $_ -and $_ -ne 0 }
    )
}

function Test-DashboardHealthy {
    try {
        $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

function Stop-ProcessTree {
    param([int]$ProcessId)
    $children = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.ParentProcessId -eq $ProcessId }
    foreach ($child in $children) {
        Stop-ProcessTree -ProcessId $child.ProcessId
    }
    Stop-Process -Id $ProcessId -Force -ErrorAction Stop
}

function Stop-ExistingDashboardProcesses {
    $processIds = [System.Collections.Generic.HashSet[int]]::new()

    # The Harness and proxy own these ports. Killing their trees also stops
    # any DropLogic MCP child started by the proxy.
    $owners = Get-NetTCPConnection -LocalPort 8787,8788,8789 -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique |
        Where-Object { $_ -and $_ -ne 0 }
    foreach ($owner in $owners) {
        [void]$processIds.Add([int]$owner)
    }

    # A stdio MCP process may not own a TCP port. Include only recognizable
    # Harness/MCP entry points, never every Python process on the machine.
    $knownProcesses = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object {
            $_.ProcessId -ne $PID -and
            [string]$_.CommandLine -match '(?i)(backend[\\/]server\.py|backend[\\/]mcp_proxy\.py|droplogic\.mcp\.server|droplogic-mcp)'
        }
    foreach ($process in $knownProcesses) {
        [void]$processIds.Add([int]$process.ProcessId)
    }

    foreach ($processId in $processIds) {
        try {
            Write-LauncherLog "stopping Harness process tree process_id=$processId restart=$Restart"
            Stop-ProcessTree -ProcessId $processId
        } catch {
            Write-Warning "Could not stop Harness/MCP process $processId. Run PowerShell as Administrator if it is still running."
        }
    }
    $remainingOwners = Get-NetTCPConnection -LocalPort 8787,8788,8789 -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique |
        Where-Object { $_ -and $_ -ne 0 }
    foreach ($owner in $remainingOwners) {
        Write-Warning "Port cleanup failed for process $owner. Run PowerShell as Administrator before starting the harness."
    }
    if ($processIds.Count -gt 0) {
        Start-Sleep -Milliseconds 800
    }
}

Write-LauncherLog "launcher invoked restart=$Restart proxy=$Proxy open=$Open"
$existingProcessIds = @(Get-DashboardProcessIds)
$dashboardHealthy = Test-DashboardHealthy

if ($existingProcessIds.Count -gt 0 -and -not $Restart) {
    if (-not $dashboardHealthy) {
        Write-LauncherLog "refusing implicit restart; Harness ports occupied owners=$($existingProcessIds -join ',')"
        throw "Dashboard ports are occupied but its health check failed. Inspect the process, then use ./start.ps1 -Restart only when no hardware run is active."
    }
    Write-LauncherLog "preserving healthy Harness and MCP owners=$($existingProcessIds -join ',')"
    py -3.13 scripts\start_researcher.py
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Results Analysis could not start. Existing Harness and MCP were preserved; see the error above."
        Write-LauncherLog "researcher start failed exit_code=$LASTEXITCODE; Harness preserved"
    } else {
        Write-LauncherLog "researcher ready; Harness preserved"
    }
    if ($Open) {
        Start-Process $url
    }
    Write-Host "Harness is already running. Existing MCP and hardware state were preserved."
    return
}

if ($Restart) {
    Write-Warning "-Restart explicitly stops the Harness and its MCP process. Do not use it during an active hardware run."
    Stop-ExistingDashboardProcesses
} else {
    $orphanedMcp = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { [string]$_.CommandLine -match '(?i)(droplogic\.mcp\.server|droplogic-mcp)' }
    if ($orphanedMcp) {
        $ids = @($orphanedMcp | Select-Object -ExpandProperty ProcessId)
        Write-LauncherLog "refusing to kill orphaned MCP process ids=$($ids -join ',')"
        throw "An MCP process is running without a healthy Dashboard (PID(s): $($ids -join ',')). It may own live hardware state. Inspect it before using ./start.ps1 -Restart."
    }
}

# The researcher is a detached container: restarting Dashboard preserves jobs.
py -3.13 scripts\start_researcher.py
if ($LASTEXITCODE -ne 0) {
    Write-Warning "Results Analysis could not start. Dashboard will open with analysis offline; see the error above."
    Write-LauncherLog "researcher start failed exit_code=$LASTEXITCODE"
} else {
    Write-LauncherLog "researcher ready"
}

if ($Open) {
    Start-Process $url
}

if ($Proxy) {
    Write-LauncherLog "starting Harness MCP proxy"
    py -3.13 backend\mcp_proxy.py
    Write-LauncherLog "Harness MCP proxy exited exit_code=$LASTEXITCODE"
} else {
    Write-LauncherLog "starting Harness server"
    py -3.13 backend\server.py
    Write-LauncherLog "Harness server exited exit_code=$LASTEXITCODE"
}
