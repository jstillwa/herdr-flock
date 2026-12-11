# Runs ON a Windows Desktop (sent by scripts/deploy.sh; __REPO__ is replaced with the checkout path).
# Fast-forwards the checkout from ~/herdr-main.bundle, reinstalls the editable CLI,
# reinstalls the mod, and restarts the HerdrTeamDrain scheduled task.
$ErrorActionPreference = "Continue"
$repo = "__REPO__"
$tool = "$env:APPDATA\uv\tools\herdr-team"
$bundle = "$env:USERPROFILE\herdr-main.bundle"
Set-Location $repo
if ((git status --porcelain --untracked-files=no | Measure-Object).Count -ne 0) { "SKIP: checkout has uncommitted changes"; exit 1 }
$prevHead = (git rev-parse HEAD 2>$null | Out-String).Trim()
if (Test-Path $bundle) {
  git fetch -q $bundle main 2>&1 | Out-Null
  git merge --ff-only -q FETCH_HEAD 2>&1 | Out-Null
  Remove-Item $bundle
}
$newHead = (git rev-parse HEAD 2>$null | Out-String).Trim()
"head: " + (git log --oneline -n 1)
# The drain holds the tool env open; stop it and any python/team process under $tool before reinstalling.
Stop-ScheduledTask -TaskName "HerdrTeamDrain" -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
  ($_.ExecutablePath -and ($_.ExecutablePath -like "$tool*" -or $_.ExecutablePath -like "$env:USERPROFILE\.local\bin\team*")) -or
  ($_.CommandLine -and ($_.CommandLine -match "drain-runner\.ps1|herdr-team|messages drain"))
} | ForEach-Object {
  if ($_.ProcessId -ne $PID) { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}
Start-Sleep -Seconds 2
$needsInstall = $true
$pyExe = "$tool\Scripts\python.exe"
$pyprojectChanged = $prevHead -and $newHead -and ($prevHead -ne $newHead) -and ((git diff "$prevHead..$newHead" -- pyproject.toml | Measure-Object).Count -ne 0)
if (-not $pyprojectChanged -and (Test-Path $pyExe)) {
  $curFile = (& $pyExe -c "import herdr_team, pathlib; print(pathlib.Path(herdr_team.__file__).resolve())" 2>$null | Out-String).Trim()
  $expectedRoot = (Resolve-Path $repo).Path.ToLowerInvariant()
  if ($curFile -and $curFile.ToLowerInvariant().StartsWith($expectedRoot)) {
    $needsInstall = $false
  }
}
if ($needsInstall) {
  $uvOk = $false
  for ($attempt = 1; $attempt -le 3; $attempt++) {
    $out = uv tool install --force --editable $repo 2>&1
    if ($LASTEXITCODE -eq 0) {
      $out | Select-Object -Last 1 | ForEach-Object { "  $_" }
      $uvOk = $true
      break
    }
    Start-Sleep -Seconds 2
  }
  if (-not $uvOk) {
    $out | ForEach-Object { "  $_" }
    Start-ScheduledTask -TaskName "HerdrTeamDrain" -ErrorAction SilentlyContinue
    exit 1
  }
} else {
  "  editable CLI already linked to $repo"
}
& "$tool\Scripts\python.exe" -c "import herdr_team,importlib.metadata as m; print('cli', herdr_team.__version__, m.version('herdr-team'))" 2>&1
if ($LASTEXITCODE -ne 0) { exit 1 }
& "C:\Program Files\Git\bin\bash.exe" -lc "cd '$($repo -replace '\\','/' -replace '^([A-Za-z]):','/$1')' && ./scripts/install_mod.sh" 2>&1 | ForEach-Object { "  $_" }
Start-ScheduledTask -TaskName "HerdrTeamDrain" -ErrorAction SilentlyContinue
Start-Sleep -Seconds 10
"drain task: " + (Get-ScheduledTask -TaskName "HerdrTeamDrain" -ErrorAction SilentlyContinue).State
& "$env:USERPROFILE\.local\bin\team.exe" doctor 2>&1 | Select-Object -Last 1
