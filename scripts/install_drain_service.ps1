<#
.SYNOPSIS
Install or uninstall the per-user Herdr Team local message drain Scheduled Task on Windows.

.DESCRIPTION
Registers a hidden per-user logon Scheduled Task that runs:
  team messages drain --watch --interval <sec>
and appends stdout/stderr to %LOCALAPPDATA%\herdr-team\drain.log.

.EXAMPLE
.\scripts\install_drain_service.ps1

.EXAMPLE
.\scripts\install_drain_service.ps1 -Interval 5

.EXAMPLE
.\scripts\install_drain_service.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [Parameter()]
    [string]$Interval = "5",

    [Parameter()]
    [switch]$Uninstall,

    [Parameter()]
    [string]$TaskName = "HerdrTeamDrain",

    [Parameter()]
    [string]$TeamBin = "",

    [Parameter()]
    [switch]$NoRegister,

    [Parameter()]
    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Help) {
    Write-Output "Usage:"
    Write-Output "  .\scripts\install_drain_service.ps1 [-Interval SEC] [-TaskName NAME]"
    Write-Output "  .\scripts\install_drain_service.ps1 -Uninstall [-TaskName NAME]"
    exit 0
}

$parsedInterval = 0.0
$invCulture = [System.Globalization.CultureInfo]::InvariantCulture
if (
    $Interval -notmatch '^[0-9]+([.][0-9]+)?$' -or
    -not [double]::TryParse($Interval, [System.Globalization.NumberStyles]::Float, $invCulture, [ref]$parsedInterval) -or
    [double]::IsNaN($parsedInterval) -or
    [double]::IsInfinity($parsedInterval) -or
    $parsedInterval -lt 0.5
) {
    [Console]::Error.WriteLine("error: invalid -Interval '$Interval' (expected finite number >= 0.5)")
    exit 2
}

$runningOnWindows = ($PSVersionTable.PSVersion.Major -lt 6) -or $IsWindows
$skipRegister = $NoRegister.IsPresent -or ($env:HERDR_DRAIN_NO_LOAD -eq "1")
if ((-not $runningOnWindows) -and (-not $skipRegister)) {
    [Console]::Error.WriteLine("error: Scheduled Task registration requires Windows (use -NoRegister to test script generation)")
    exit 1
}

$localAppData = if ($env:LOCALAPPDATA) {
    $env:LOCALAPPDATA
} elseif ($env:USERPROFILE) {
    Join-Path (Join-Path $env:USERPROFILE "AppData") "Local"
} else {
    Join-Path (Join-Path $HOME "AppData") "Local"
}
$stateDir = Join-Path $localAppData "herdr-team"
$logPath = Join-Path $stateDir "drain.log"
$runnerPath = Join-Path $stateDir "drain-runner.ps1"

function Escape-SingleQuotedPsString {
    param([string]$Value)
    return $Value.Replace("'", "''")
}

function Resolve-TeamBin {
    param([string]$ExplicitBin)

    if ($ExplicitBin) {
        if (-not (Test-Path -LiteralPath $ExplicitBin -PathType Leaf)) {
            [Console]::Error.WriteLine("error: -TeamBin not found: $ExplicitBin")
            exit 1
        }
        return (Resolve-Path -LiteralPath $ExplicitBin).Path
    }
    if ($env:HERDR_TEAM_BIN) {
        if (-not (Test-Path -LiteralPath $env:HERDR_TEAM_BIN -PathType Leaf)) {
            [Console]::Error.WriteLine("error: HERDR_TEAM_BIN not found: $($env:HERDR_TEAM_BIN)")
            exit 1
        }
        return (Resolve-Path -LiteralPath $env:HERDR_TEAM_BIN).Path
    }

    $cmd = Get-Command team -ErrorAction SilentlyContinue
    if ($null -ne $cmd -and $cmd.Source) {
        return $cmd.Source
    }

    $candidates = @()
    if ($env:USERPROFILE) {
        $candidates += (Join-Path (Join-Path (Join-Path $env:USERPROFILE ".local") "bin") "team.exe")
    }
    if ($HOME) {
        $candidates += (Join-Path (Join-Path (Join-Path $HOME ".local") "bin") "team.exe")
    }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            return $candidate
        }
    }

    $fallback = if ($candidates.Count -gt 0) { $candidates[0] } else { "~/.local/bin/team.exe" }
    [Console]::Error.WriteLine("error: 'team' CLI not found on PATH or at $fallback (install with 'uv tool install -e .')")
    exit 1
}

function Stop-DrainProcesses {
    if (-not (Get-Command Get-CimInstance -ErrorAction SilentlyContinue)) {
        return
    }
    $procs = Get-CimInstance Win32_Process -Filter "Name = 'team.exe'" -ErrorAction SilentlyContinue
    foreach ($proc in $procs) {
        $cmdLine = [string]$proc.CommandLine
        if ($cmdLine -match '\bmessages\s+drain\b' -and $cmdLine -match '--watch\b') {
            Stop-Process -Id ([int]$proc.ProcessId) -Force -ErrorAction SilentlyContinue
        }
    }
}

if ($Uninstall) {
    if ($runningOnWindows -and (-not $skipRegister)) {
        $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($null -ne $existing) {
            Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        }
        Stop-DrainProcesses
    }
    if (Test-Path -LiteralPath $runnerPath) {
        Remove-Item -LiteralPath $runnerPath -Force -ErrorAction SilentlyContinue
    }
    Write-Output "Uninstalled Scheduled Task '$TaskName' ($runnerPath)"
    exit 0
}

$resolvedTeamBin = Resolve-TeamBin -ExplicitBin $TeamBin
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null

$escTeamBin = Escape-SingleQuotedPsString $resolvedTeamBin
$escLogPath = Escape-SingleQuotedPsString $logPath
$escInterval = Escape-SingleQuotedPsString $Interval

$runnerContent = @"
# Generated by scripts/install_drain_service.ps1 - do not edit by hand.
Set-StrictMode -Version Latest
`$ErrorActionPreference = "Continue"

`$teamBin = '$escTeamBin'
`$logPath = '$escLogPath'
`$interval = '$escInterval'

`$stateDir = Split-Path -Parent `$logPath
if (-not (Test-Path -LiteralPath `$stateDir)) {
    New-Item -ItemType Directory -Force -Path `$stateDir | Out-Null
}

if (Test-Path -LiteralPath `$logPath) {
    `$logItem = Get-Item -LiteralPath `$logPath -ErrorAction SilentlyContinue
    if (`$null -ne `$logItem -and `$logItem.Length -gt 5242880) {
        `$backupLog = "`$logPath.1"
        if (Test-Path -LiteralPath `$backupLog) {
            Remove-Item -LiteralPath `$backupLog -Force -ErrorAction SilentlyContinue
        }
        Move-Item -LiteralPath `$logPath -Destination `$backupLog -Force -ErrorAction SilentlyContinue
    }
}

`$teamDir = Split-Path -Parent `$teamBin
if (`$teamDir -and (`$env:PATH -notlike "*`$teamDir*")) {
    `$env:PATH = "`$teamDir`$([IO.Path]::PathSeparator)`$env:PATH"
}
`$localBin = Join-Path (Join-Path `$HOME ".local") "bin"
if ((Test-Path -LiteralPath `$localBin) -and (`$env:PATH -notlike "*`$localBin*")) {
    `$env:PATH = "`$localBin`$([IO.Path]::PathSeparator)`$env:PATH"
}

`$utf8NoBom = [System.Text.UTF8Encoding]::new(`$false)
`$stream = [System.IO.FileStream]::new(
    `$logPath,
    [System.IO.FileMode]::Append,
    [System.IO.FileAccess]::Write,
    [System.IO.FileShare]::ReadWrite
)
`$writer = [System.IO.StreamWriter]::new(`$stream, `$utf8NoBom)
`$writer.AutoFlush = `$true
try {
    `$global:LASTEXITCODE = 0
    `$writer.WriteLine(("{0} starting: {1} messages drain --watch --interval {2}" -f (Get-Date -Format "o"), `$teamBin, `$interval))
    & `$teamBin messages drain --watch --interval `$interval 2>&1 | ForEach-Object {
        `$line = if (`$_ -is [System.Management.Automation.ErrorRecord]) { `$_.ToString() } else { "`$_" }
        `$writer.WriteLine(`$line)
    }
    `$exitCode = [int]`$global:LASTEXITCODE
    `$writer.WriteLine(("{0} exited with code {1}" -f (Get-Date -Format "o"), `$exitCode))
    exit `$exitCode
} finally {
    `$writer.Dispose()
}
"@

$tmpRunner = Join-Path $stateDir (".tmp." + [System.Guid]::NewGuid().ToString("N") + ".ps1")
[System.IO.File]::WriteAllText($tmpRunner, $runnerContent, [System.Text.UTF8Encoding]::new($false))
Move-Item -LiteralPath $tmpRunner -Destination $runnerPath -Force

if ($runningOnWindows -and (-not $skipRegister)) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($null -ne $existing) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    }
    Stop-DrainProcesses

    $psExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    if (-not (Test-Path -LiteralPath $psExe -PathType Leaf)) {
        $psExe = (Get-Command pwsh -ErrorAction Stop).Source
    }
    $userId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $workDir = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }
    $actionArgs = ('-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}"' -f $runnerPath)
    $action = New-ScheduledTaskAction -Execute $psExe -Argument $actionArgs -WorkingDirectory $workDir
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
    $principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -RestartCount 3 `
        -RestartInterval (New-TimeSpan -Minutes 1) `
        -MultipleInstances IgnoreNew `
        -Hidden
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $action `
        -Trigger $trigger `
        -Principal $principal `
        -Settings $settings `
        -Description "Herdr Team local queued message drain (--watch --interval $Interval)" `
        -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName
}

Write-Output "Installed Scheduled Task '$TaskName' (runner: $runnerPath, log: $logPath)"
