# Installs the Voice Agent plugin (mods + stdlib Python helpers) for Herdr Desktop on Windows.
#
#   .\plugins\voice-agent\install.ps1
#   .\plugins\voice-agent\install.ps1 -BifrostUrl https://gateway.example
#   .\plugins\voice-agent\install.ps1 -Wake
#   .\plugins\voice-agent\install.ps1 -NoOpen
#   .\plugins\voice-agent\install.ps1 -Uninstall
param(
  [string]$BifrostUrl = "",
  [switch]$Wake,
  [switch]$NoOpen,
  [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$PluginDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$HerdrHome = if ($env:HERDR_APP_HOME) { $env:HERDR_APP_HOME } else { Join-Path $HOME ".config\herdr-app" }
$DataDir = if ($env:HERDR_VOICE_HOME) { $env:HERDR_VOICE_HOME } else { Join-Path $HOME ".local\share\herdr-voice-agent" }

if ($Uninstall) {
  foreach ($mod in @("voice-agent", "voice-agent-agents", "voice-agent-voices")) {
    $dst = Join-Path $HerdrHome "mods\$mod"
    if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
  }
  if (Test-Path $DataDir) { Remove-Item -Recurse -Force $DataDir }
  Write-Host "Uninstalled herdr-voice-agent."
  exit 0
}

if (-not (Test-Path $HerdrHome)) {
  throw "Herdr folder $HerdrHome does not exist. Start Herdr Desktop first."
}

$pyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pyCmd) { $pyCmd = Get-Command python3 -ErrorAction SilentlyContinue }
if (-not $pyCmd) { throw "python is required on PATH." }

if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
  Write-Warning "ffmpeg is not installed; the Talk microphone button and non-1.0x speed require ffmpeg."
}

Write-Host "==> Installing Python helpers into $DataDir\bin"
foreach ($sub in @("bin", "spool", "state", "voices", "models")) {
  New-Item -ItemType Directory -Force -Path (Join-Path $DataDir $sub) | Out-Null
}
Copy-Item -Path (Join-Path $PluginDir "bin\*.py") -Destination (Join-Path $DataDir "bin") -Force

if ($BifrostUrl) {
  $cfgPath = Join-Path $DataDir "config.json"
  $cfg = @{}
  if (Test-Path $cfgPath) {
    try { $cfg = Get-Content -Raw $cfgPath | ConvertFrom-Json -AsHashtable } catch { $cfg = @{} }
  }
  $cfg["bifrost_url"] = $BifrostUrl.TrimEnd("/")
  $json = $cfg | ConvertTo-Json -Depth 4
  [System.IO.File]::WriteAllText($cfgPath, $json + "`n", (New-Object System.Text.UTF8Encoding $false))
  Write-Host "==> Saved bifrost_url to $cfgPath"
}

Write-Host "==> Installing mods into $HerdrHome\mods"
$modsDstRoot = Join-Path $HerdrHome "mods"
New-Item -ItemType Directory -Force -Path $modsDstRoot | Out-Null

foreach ($mod in @("voice-agent", "voice-agent-agents", "voice-agent-voices")) {
  $src = Join-Path $PluginDir "mods\$mod"
  $dst = Join-Path $modsDstRoot $mod
  New-Item -ItemType Directory -Force -Path $dst | Out-Null

  # Copy mod.json first, auxiliary files next, and main.js last for clean hot-reload.
  Copy-Item -Path (Join-Path $src "mod.json") -Destination (Join-Path $dst "mod.json") -Force
  Get-ChildItem -Path $src -Filter "*.svg" -File -ErrorAction SilentlyContinue | ForEach-Object {
    Copy-Item -Path $_.FullName -Destination (Join-Path $dst $_.Name) -Force
  }
  Get-ChildItem -Path $src -Filter "*.js" -File -ErrorAction SilentlyContinue | Where-Object { $_.Name -ne "main.js" } | ForEach-Object {
    Copy-Item -Path $_.FullName -Destination (Join-Path $dst $_.Name) -Force
  }
  Get-ChildItem -Path $dst -Filter "*.js" -File -ErrorAction SilentlyContinue | ForEach-Object {
    if (-not (Test-Path (Join-Path $src $_.Name))) { Remove-Item -Force $_.FullName }
  }
  Copy-Item -Path (Join-Path $src "main.js") -Destination (Join-Path $dst "main.js") -Force
}

$herdrApp = Get-Command herdr-app -ErrorAction SilentlyContinue
if ($herdrApp) {
  Write-Host "==> Checking installed mods with herdr-app check"
  foreach ($mod in @("voice-agent", "voice-agent-agents", "voice-agent-voices")) {
    & $herdrApp.Source check (Join-Path $modsDstRoot $mod)
    if ($LASTEXITCODE -ne 0) { throw "herdr-app check failed for $mod" }
  }
  if (-not $NoOpen) {
    & $herdrApp.Source do mod.open --name voice-agent 2>$null | Out-Null
  }
}

if ($Wake) {
  Write-Host "==> Setting up on-device wake word engine (sherpa-onnx KWS)"
  & $pyCmd.Source (Join-Path $DataDir "bin\wake.py") --setup
  if ($LASTEXITCODE -ne 0) { throw "wake.py --setup failed" }
}

Write-Host "Installed voice-agent plugin on Windows."
