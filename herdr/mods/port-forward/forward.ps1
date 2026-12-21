<#
.SYNOPSIS
SSH local port-forward supervisor for the herdr port-forward mod on Windows.
#>

$ErrorActionPreference = "Stop"

function Write-StdoutLine {
    param([string]$Text)
    [Console]::Out.WriteLine($Text)
    [Console]::Out.Flush()
}

function Write-StderrLine {
    param([string]$Text)
    [Console]::Error.WriteLine($Text)
    [Console]::Error.Flush()
}

function Format-WinArg {
    param([AllowEmptyString()][string]$Arg)
    if ($null -eq $Arg) { return '""' }
    if ($Arg.Length -gt 0 -and $Arg -notmatch '[\s"]') {
        return $Arg
    }
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    $backslashes = 0
    for ($i = 0; $i -lt $Arg.Length; $i++) {
        $ch = $Arg[$i]
        if ($ch -eq '\') {
            $backslashes++
        } elseif ($ch -eq '"') {
            if ($backslashes -gt 0) {
                [void]$sb.Append('\', $backslashes * 2)
                $backslashes = 0
            }
            [void]$sb.Append('\"')
        } else {
            if ($backslashes -gt 0) {
                [void]$sb.Append('\', $backslashes)
                $backslashes = 0
            }
            [void]$sb.Append($ch)
        }
    }
    if ($backslashes -gt 0) {
        [void]$sb.Append('\', $backslashes * 2)
    }
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Format-WinArgList {
    param([string[]]$ArgList)
    return (($ArgList | ForEach-Object { Format-WinArg $_ }) -join ' ')
}

function Resolve-HcBin {
    $cmd = Get-Command hc -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) {
        return $cmd.Source
    }
    $candidates = @(
        "$env:LOCALAPPDATA\Programs\herdr-core\hc.exe",
        "$env:USERPROFILE\.local\bin\hc.exe",
        "$env:USERPROFILE\bin\hc.exe"
    )
    foreach ($cand in $candidates) {
        if ($cand -and (Test-Path -LiteralPath $cand -PathType Leaf)) {
            return $cand
        }
    }
    return "hc"
}

function Resolve-SshBin {
    $cmd = Get-Command ssh -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) {
        return $cmd.Source
    }
    $fallback = "$env:WINDIR\System32\OpenSSH\ssh.exe"
    if (Test-Path -LiteralPath $fallback -PathType Leaf) {
        return $fallback
    }
    return "ssh"
}

function Get-FreePort {
    $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, 0)
    try {
        $listener.Start()
        return ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
    } finally {
        try { $listener.Stop() } catch {}
    }
}

function Test-PortOwnedByPid {
    param(
        [int]$LocalPort,
        [int]$ProcessId
    )
    if ($ProcessId -le 0 -or $LocalPort -le 0) {
        return $false
    }
    $hasNetTcp = Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue
    if ($hasNetTcp) {
        try {
            $conns = Get-NetTCPConnection -LocalPort $LocalPort -State Listen -ErrorAction SilentlyContinue
            foreach ($c in $conns) {
                if ([int]$c.OwningProcess -eq $ProcessId) {
                    return $true
                }
            }
            return $false
        } catch {
            return $false
        }
    }
    try {
        $lines = & netstat -ano -p tcp 2>$null
        foreach ($line in $lines) {
            if ($line -match '^\s*TCP\s+\S+:(\d+)\s+\S+\s+LISTENING\s+(\d+)\s*$') {
                if ([int]$Matches[1] -eq $LocalPort -and [int]$Matches[2] -eq $ProcessId) {
                    return $true
                }
            }
        }
    } catch {}
    return $false
}

function Test-ProbeTunnelPort {
    param(
        [int]$LocalPort,
        [double]$WaitSec = 0.8
    )
    $client = New-Object System.Net.Sockets.TcpClient
    $connected = $false
    try {
        $iar = $client.BeginConnect("127.0.0.1", $LocalPort, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne(1000, $false)) {
            return "not_listening"
        }
        $client.EndConnect($iar)
        $connected = $true
        $sock = $client.Client
        $timeoutMs = [int][Math]::Max(1, [Math]::Round($WaitSec * 1000))
        $sock.ReceiveTimeout = $timeoutMs
        $buf = New-Object byte[] 1
        $n = $sock.Receive($buf, 0, 1, [System.Net.Sockets.SocketFlags]::None)
        if ($n -gt 0) {
            return "alive"
        }
        return "dead"
    } catch {
        if (-not $connected) {
            return "not_listening"
        }
        $ex = $_.Exception
        while ($null -ne $ex) {
            if ($ex -is [System.Net.Sockets.SocketException]) {
                if ($ex.SocketErrorCode -eq [System.Net.Sockets.SocketError]::TimedOut) {
                    return "alive"
                }
                return "dead"
            }
            $ex = $ex.InnerException
        }
        return "dead"
    } finally {
        try { $client.Close() } catch {}
    }
}

function Parse-HcGetOutput {
    param(
        [int]$ReturnCode,
        [string]$Stdout,
        [string]$Stderr
    )
    $raw = ""
    if ($Stdout -and $Stdout.Trim()) {
        $raw = $Stdout.Trim()
    } elseif ($Stderr -and $Stderr.Trim()) {
        $raw = $Stderr.Trim()
    }

    $data = $null
    if ($raw) {
        try {
            $data = $raw | ConvertFrom-Json
        } catch {
            $data = $null
        }
    }

    if ($ReturnCode -eq 0 -and $null -ne $data) {
        return @{
            ok = $true
            found = $true
            state = $data.state
            status = $data.status
        }
    }

    $kind = $null
    $msg = $raw
    if ($null -ne $data -and $null -ne $data.error) {
        $kind = $data.error.kind
        if ($data.error.message) {
            $msg = [string]$data.error.message
        }
    }
    if ($kind -eq "not_found" -or ([string]$msg).ToLowerInvariant().Contains("no terminal")) {
        return @{
            ok = $true
            found = $false
            state = $null
            status = $null
        }
    }

    return @{
        ok = $false
        found = $null
        state = $null
        status = $null
        error = [string]$msg
    }
}

function Get-TerminalState {
    param(
        [string]$HcBin,
        [string]$TerminalAddr
    )
    $proc = $null
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $HcBin
        $psi.Arguments = Format-WinArgList @("get", $TerminalAddr, "--json")
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true

        $proc = [System.Diagnostics.Process]::Start($psi)
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()

        if (-not $proc.WaitForExit(5000)) {
            try { $proc.Kill() } catch {}
            return @{ ok = $false; found = $null; state = $null; status = $null; error = "hc get timed out" }
        }
        $proc.WaitForExit()
        [void]$outTask.Wait(500)
        [void]$errTask.Wait(500)
        $stdout = if ($outTask.IsCompleted) { $outTask.Result } else { "" }
        $stderr = if ($errTask.IsCompleted) { $errTask.Result } else { "" }
        return Parse-HcGetOutput -ReturnCode $proc.ExitCode -Stdout $stdout -Stderr $stderr
    } catch {
        return @{ ok = $false; found = $null; state = $null; status = $null; error = [string]$_.Exception.Message }
    } finally {
        if ($null -ne $proc) {
            try { $proc.Dispose() } catch {}
        }
    }
}

function Test-EvaluateTeardown {
    param(
        [bool]$SshAlive = $true,
        $SourceFound = $true,
        $SourceState = "live",
        [bool]$RemotePortAlive = $true
    )
    if (-not $SshAlive) {
        return @{ close = $true; reason = "ssh_exited" }
    }
    if ($SourceFound -eq $false) {
        return @{ close = $true; reason = "source_removed" }
    }
    if ($SourceFound -eq $true -and $SourceState -ne "live") {
        return @{ close = $true; reason = "source_finished" }
    }
    if (-not $RemotePortAlive) {
        return @{ close = $true; reason = "remote_port_dead" }
    }
    return @{ close = $false; reason = "keep" }
}

function Test-BindFailureText {
    param([string]$Text)
    $lower = ([string]$Text).ToLowerInvariant()
    foreach ($needle in @(
        "address already in use",
        "cannot listen to port",
        "could not request local forwarding",
        "permission denied"
    )) {
        if ($lower.Contains($needle)) {
            return $true
        }
    }
    return $false
}

function Stop-ChildProcess {
    param([System.Diagnostics.Process]$Proc)
    if ($null -eq $Proc) { return }
    try {
        if (-not $Proc.HasExited) {
            $Proc.Kill()
            [void]$Proc.WaitForExit(2000)
        }
    } catch {}
    try { $Proc.Dispose() } catch {}
}

function Invoke-Forward {
    param(
        [string]$Machine,
        [string]$Target,
        [int]$RemotePort,
        [int]$LocalPort,
        [string]$SourceTerminal,
        [double]$PollSec = 2.0,
        [double]$ProbeTimeoutSec = 0.8,
        [int]$GraceMisses = 2
    )
    $hcBin = Resolve-HcBin
    $sshBin = Resolve-SshBin
    $sshArgs = @(
        "-N",
        "-o", "BatchMode=yes",
        "-o", "ExitOnForwardFailure=yes",
        "-L", "127.0.0.1:${LocalPort}:localhost:${RemotePort}",
        $Target
    )

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $sshBin
    $psi.Arguments = Format-WinArgList $sshArgs
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true

    $sshProc = [System.Diagnostics.Process]::Start($psi)
    $stdoutTask = $sshProc.StandardOutput.ReadToEndAsync()
    $stderrTask = $sshProc.StandardError.ReadToEndAsync()
    try { $sshProc.StandardInput.Close() } catch {}

    try {
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $deadStartupChecks = 0
        $ready = $false

        while ($sw.Elapsed.TotalSeconds -lt 15.0) {
            if ($sshProc.HasExited) {
                $sshProc.WaitForExit()
                [void]$stdoutTask.Wait(500)
                [void]$stderrTask.Wait(500)
                $combined = @()
                if ($stdoutTask.IsCompleted -and $stdoutTask.Result) { $combined += $stdoutTask.Result }
                if ($stderrTask.IsCompleted -and $stderrTask.Result) { $combined += $stderrTask.Result }
                $lines = @(($combined -join "`n") -split "\r?\n" | Where-Object { $_.Trim() -ne "" })
                $errText = ($lines -join " | ").Trim()
                if (-not $errText) {
                    $errText = "ssh exited with code $($sshProc.ExitCode)"
                }
                if (Test-BindFailureText $errText) {
                    Write-StdoutLine "BIND_FAILED"
                }
                Write-StdoutLine "ERROR: $errText"
                Start-Sleep -Milliseconds 1500
                if ($sshProc.ExitCode -ne 0) {
                    return $sshProc.ExitCode
                }
                return 1
            }

            $src = Get-TerminalState -HcBin $hcBin -TerminalAddr $SourceTerminal
            $td = Test-EvaluateTeardown -SshAlive $true -SourceFound $src.found -SourceState $src.state -RemotePortAlive $true
            if ($td.close) {
                return 0
            }

            if (-not (Test-PortOwnedByPid -LocalPort $LocalPort -ProcessId $sshProc.Id)) {
                if ($sshProc.HasExited) {
                    continue
                }
                Start-Sleep -Milliseconds 100
                continue
            }

            $probe = Test-ProbeTunnelPort -LocalPort $LocalPort -WaitSec $ProbeTimeoutSec
            if ($probe -eq "alive") {
                if ($sshProc.HasExited -or -not (Test-PortOwnedByPid -LocalPort $LocalPort -ProcessId $sshProc.Id)) {
                    continue
                }
                $ready = $true
                break
            }
            if ($probe -eq "dead") {
                $deadStartupChecks++
                if ($deadStartupChecks -ge 2) {
                    Write-StdoutLine "ERROR: Remote port $RemotePort on $Machine is not answering"
                    Start-Sleep -Milliseconds 1500
                    return 1
                }
                Start-Sleep -Milliseconds 250
                continue
            }
            Start-Sleep -Milliseconds 100
        }

        if (-not $ready) {
            Write-StdoutLine "ERROR: Timed out waiting for forward to ${Machine}:${RemotePort}"
            Start-Sleep -Milliseconds 1500
            return 1
        }

        Write-StdoutLine "READY 127.0.0.1:${LocalPort} -> ${Machine}:localhost:${RemotePort}"

        $consecutiveDead = 0
        $pollMs = [int][Math]::Max(100, [Math]::Round($PollSec * 1000))
        while ($true) {
            Start-Sleep -Milliseconds $pollMs

            $sshAlive = -not $sshProc.HasExited
            if (-not $sshAlive) {
                return $sshProc.ExitCode
            }

            $src = Get-TerminalState -HcBin $hcBin -TerminalAddr $SourceTerminal
            $probe = Test-ProbeTunnelPort -LocalPort $LocalPort -WaitSec $ProbeTimeoutSec
            if ($probe -eq "alive") {
                $consecutiveDead = 0
            } elseif ($probe -eq "dead" -or $probe -eq "not_listening") {
                $consecutiveDead++
            }

            $remotePortAlive = ($consecutiveDead -lt $GraceMisses)
            $td = Test-EvaluateTeardown -SshAlive $sshAlive -SourceFound $src.found -SourceState $src.state -RemotePortAlive $remotePortAlive
            if ($td.close) {
                Write-StdoutLine "CLOSING: $($td.reason)"
                return 0
            }
        }
    } finally {
        Stop-ChildProcess -Proc $sshProc
    }
    return 0
}

function Parse-CliArgs {
    param([string[]]$Argv)
    $parsed = @{
        free_port = $false
        machine = $null
        target = $null
        remote_port = $null
        local_port = $null
        source_terminal = $null
        poll_sec = 2.0
    }

    $i = 0
    while ($i -lt $Argv.Count) {
        $tok = [string]$Argv[$i]
        switch ($tok) {
            "--free-port" {
                $parsed.free_port = $true
                $i++
            }
            "--machine" {
                if ($i + 1 -ge $Argv.Count) { throw "Missing value for --machine" }
                $parsed.machine = [string]$Argv[$i + 1]
                $i += 2
            }
            "--target" {
                if ($i + 1 -ge $Argv.Count) { throw "Missing value for --target" }
                $parsed.target = [string]$Argv[$i + 1]
                $i += 2
            }
            "--remote-port" {
                if ($i + 1 -ge $Argv.Count) { throw "Missing value for --remote-port" }
                $parsed.remote_port = [int]$Argv[$i + 1]
                $i += 2
            }
            "--local-port" {
                if ($i + 1 -ge $Argv.Count) { throw "Missing value for --local-port" }
                $parsed.local_port = [int]$Argv[$i + 1]
                $i += 2
            }
            "--source-terminal" {
                if ($i + 1 -ge $Argv.Count) { throw "Missing value for --source-terminal" }
                $parsed.source_terminal = [string]$Argv[$i + 1]
                $i += 2
            }
            "--poll-sec" {
                if ($i + 1 -ge $Argv.Count) { throw "Missing value for --poll-sec" }
                $parsed.poll_sec = [double]$Argv[$i + 1]
                $i += 2
            }
            default {
                throw "Unknown argument: $tok"
            }
        }
    }
    return $parsed
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        $opts = Parse-CliArgs -Argv $args
    } catch {
        Write-StderrLine "Argument error: $($_.Exception.Message)"
        exit 2
    }

    if ($opts.free_port) {
        Write-StdoutLine ([string](Get-FreePort))
        exit 0
    }

    foreach ($req in @(
        @{ key = "machine"; flag = "--machine" },
        @{ key = "target"; flag = "--target" },
        @{ key = "remote_port"; flag = "--remote-port" },
        @{ key = "local_port"; flag = "--local-port" },
        @{ key = "source_terminal"; flag = "--source-terminal" }
    )) {
        $val = $opts[$req.key]
        if ($null -eq $val -or ($val -is [string] -and -not $val.Trim())) {
            Write-StderrLine "$($req.flag) is required"
            exit 2
        }
    }

    $code = Invoke-Forward `
        -Machine $opts.machine `
        -Target $opts.target `
        -RemotePort $opts.remote_port `
        -LocalPort $opts.local_port `
        -SourceTerminal $opts.source_terminal `
        -PollSec $opts.poll_sec
    exit $code
}
