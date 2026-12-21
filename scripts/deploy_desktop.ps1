# Runs ON a Windows Desktop (sent by scripts/deploy.sh; __REPO__ is replaced with the checkout path).
# Fast-forwards the checkout from ~/herdr-main.bundle, reinstalls the editable CLI,
# reinstalls the mod, and restarts the HerdrTeamDrain scheduled task.
$ErrorActionPreference = "Continue"
$repo = "__REPO__"
$tool = Join-Path $env:APPDATA (Join-Path "uv" (Join-Path "tools" "herdr-team"))
$bundle = Join-Path $env:USERPROFILE "herdr-main.bundle"

function Invoke-Checked {
  param(
    [Parameter(Mandatory = $true)][string]$Label,
    [Parameter(Mandatory = $true)][scriptblock]$Command
  )
  $threw = $false
  try {
    $global:LASTEXITCODE = 0
    $output = @(& $Command 2>&1)
  } catch {
    $output = @($_.Exception.Message)
    $threw = $true
  }
  $code = if ($null -ne $LASTEXITCODE) { [int]$LASTEXITCODE } else { 0 }
  if ($threw -and $code -eq 0) { $code = 1 }
  if ($code -ne 0) {
    $diag = ($output | ForEach-Object { "$_" }) -join [Environment]::NewLine
    if ($diag) {
      [Console]::Error.WriteLine("${Label} failed (exit ${code}):`n$diag")
    } else {
      [Console]::Error.WriteLine("${Label} failed (exit ${code})")
    }
    exit $code
  }
  return $output
}

Set-Location -LiteralPath $repo
$statusOut = Invoke-Checked "git status" { git status --porcelain --untracked-files=no }
if (($statusOut | Measure-Object).Count -ne 0) { "SKIP: checkout has uncommitted changes"; exit 1 }
$prevHead = ((Invoke-Checked "git rev-parse HEAD" { git rev-parse HEAD }) | Out-String).Trim()
if (Test-Path -LiteralPath $bundle) {
  Invoke-Checked "git fetch bundle" { git fetch -q $bundle main } | Out-Null
  Invoke-Checked "git merge --ff-only" { git merge --ff-only -q FETCH_HEAD } | Out-Null
  Remove-Item -LiteralPath $bundle -Force
}
$newHead = ((Invoke-Checked "git rev-parse HEAD" { git rev-parse HEAD }) | Out-String).Trim()
"head: " + ((Invoke-Checked "git log" { git log --oneline -n 1 }) | Out-String).Trim()

$hasDrainCmd = $null -ne (Get-Command Get-ScheduledTask -ErrorAction SilentlyContinue)
$hadDrain = $false
if ($hasDrainCmd) {
  $hadDrain = $null -ne (Get-ScheduledTask -TaskName "HerdrTeamDrain" -ErrorAction SilentlyContinue)
}
$drainStopped = $false
try {
  # The drain holds the tool env open; stop it and any python/team process under $tool before reinstalling.
  if ($hadDrain) {
    Stop-ScheduledTask -TaskName "HerdrTeamDrain" -ErrorAction SilentlyContinue
    $drainStopped = $true
  }
  if (Get-Command Get-CimInstance -ErrorAction SilentlyContinue) {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
      ($_.ExecutablePath -and ($_.ExecutablePath -like "$tool*" -or $_.ExecutablePath -like "$env:USERPROFILE\.local\bin\team*")) -or
      ($_.CommandLine -and ($_.CommandLine -match "drain-runner\.ps1|herdr-team|messages drain"))
    } | ForEach-Object {
      if ($_.ProcessId -ne $PID) { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    }
    Start-Sleep -Seconds 2
  }
  $needsInstall = $true
  $pyExe = Join-Path (Join-Path $tool "Scripts") "python.exe"
  $pyprojectChanged = $false
  if ($prevHead -and $newHead -and ($prevHead -ne $newHead)) {
    $diffOut = Invoke-Checked "git diff pyproject.toml" { git diff "$prevHead..$newHead" -- pyproject.toml }
    $pyprojectChanged = ($diffOut | Measure-Object).Count -ne 0
  }
  if (-not $pyprojectChanged -and (Test-Path -LiteralPath $pyExe)) {
    $curFile = (& $pyExe -c "import herdr_team, pathlib; print(pathlib.Path(herdr_team.__file__).resolve())" 2>$null | Out-String).Trim()
    $expectedRoot = (Resolve-Path -LiteralPath $repo).Path.ToLowerInvariant()
    if ($curFile -and $curFile.ToLowerInvariant().StartsWith($expectedRoot)) {
      $needsInstall = $false
    }
  }
  if ($needsInstall) {
    $uvOk = $false
    $out = @()
    for ($attempt = 1; $attempt -le 3; $attempt++) {
      $global:LASTEXITCODE = 0
      $out = @(uv tool install --force --editable $repo 2>&1)
      if ($LASTEXITCODE -eq 0) {
        $out | Select-Object -Last 1 | ForEach-Object { "  $_" }
        $uvOk = $true
        break
      }
      Start-Sleep -Seconds 2
    }
    if (-not $uvOk) {
      $out | ForEach-Object { [Console]::Error.WriteLine("  $_") }
      exit 1
    }
  } else {
    "  editable CLI already linked to $repo"
  }
  Invoke-Checked "CLI version check" {
    & $pyExe -c "import herdr_team,importlib.metadata as m; print('cli', herdr_team.__version__, m.version('herdr-team'))"
  } | ForEach-Object { "$_" }
  $bashExe = if ($env:HERDR_GIT_BASH) {
    $env:HERDR_GIT_BASH
  } elseif (Test-Path -LiteralPath "C:\Program Files\Git\bin\bash.exe") {
    "C:\Program Files\Git\bin\bash.exe"
  } else {
    "bash"
  }
  $posixRepo = $repo -replace '\\', '/' -replace '^([A-Za-z]):', '/$1'
  Invoke-Checked "install_mod.sh" {
    & $bashExe -lc 'cd "$1" && ./scripts/install_mod.sh' _ $posixRepo
  } | ForEach-Object { "  $_" }
} finally {
  if ($drainStopped) {
    Start-ScheduledTask -TaskName "HerdrTeamDrain" -ErrorAction SilentlyContinue
  }
}
if ($hadDrain) {
  Start-Sleep -Seconds 10
  "drain task: " + (Get-ScheduledTask -TaskName "HerdrTeamDrain" -ErrorAction SilentlyContinue).State
}
$teamExe = if ($env:HERDR_TEAM_EXE) {
  $env:HERDR_TEAM_EXE
} else {
  Join-Path $env:USERPROFILE (Join-Path ".local" (Join-Path "bin" "team.exe"))
}
$docOut = Invoke-Checked "team.exe doctor" { & $teamExe doctor }
$docOut | Select-Object -Last 1
