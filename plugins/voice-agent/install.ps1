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
$HerdrHome = if ($env:HERDR_APP_HOME) { $env:HERDR_APP_HOME } else { Join-Path $HOME (Join-Path ".config" "herdr-app") }
$DataDir = if ($env:HERDR_VOICE_HOME) { $env:HERDR_VOICE_HOME } else { Join-Path $HOME (Join-Path ".local" (Join-Path "share" "herdr-voice-agent")) }

function Assert-SafeVoiceHome {
  param([string]$TargetPath)
  if ([string]::IsNullOrWhiteSpace($TargetPath)) {
    throw "Refusing to uninstall: HERDR_VOICE_HOME is empty."
  }
  if (-not (Test-Path -LiteralPath $TargetPath)) {
    return $null
  }
  $item = Get-Item -LiteralPath $TargetPath -Force
  if ($item.LinkType -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw "Refusing to remove symlink or reparse point: $TargetPath"
  }
  if (-not $item.PSIsContainer) {
    throw "Refusing to remove non-directory path: $TargetPath"
  }
  $resolved = [IO.Path]::GetFullPath($item.FullName).TrimEnd('\', '/')
  $root = [IO.Path]::GetPathRoot($item.FullName).TrimEnd('\', '/')
  if ([string]::IsNullOrEmpty($resolved) -or $resolved -eq $root) {
    throw "Refusing to remove filesystem root: $($item.FullName)"
  }
  $sep = [IO.Path]::DirectorySeparatorChar
  $cmp = if ($sep -eq '\') { [StringComparison]::OrdinalIgnoreCase } else { [StringComparison]::Ordinal }
  foreach ($homeCand in @($HOME, $env:USERPROFILE)) {
    if ([string]::IsNullOrWhiteSpace($homeCand)) { continue }
    $homeFull = [IO.Path]::GetFullPath($homeCand).TrimEnd('\', '/')
    if ($resolved.Equals($homeFull, $cmp) -or $homeFull.StartsWith("$resolved$sep", $cmp)) {
      throw "Refusing to remove home directory or ancestor: $($item.FullName)"
    }
  }
  $binDir = Join-Path $item.FullName "bin"
  $marker = Join-Path $binDir "say.py"
  if (-not (Test-Path -LiteralPath $binDir -PathType Container)) {
    throw "Refusing to remove '$($item.FullName)': missing bin\say.py installation marker."
  }
  $binItem = Get-Item -LiteralPath $binDir -Force
  if ($binItem.LinkType -or ($binItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw "Refusing to remove '$($item.FullName)': bin directory is a symlink or reparse point."
  }
  if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) {
    throw "Refusing to remove '$($item.FullName)': missing bin\say.py installation marker."
  }
  $markerItem = Get-Item -LiteralPath $marker -Force
  if ($markerItem.LinkType -or ($markerItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw "Refusing to remove '$($item.FullName)': bin\say.py is a symlink or reparse point."
  }
  return $item.FullName
}

if ($Uninstall) {
  $safeDataDir = Assert-SafeVoiceHome -TargetPath $DataDir
  foreach ($mod in @("voice-agent", "voice-agent-agents", "voice-agent-voices")) {
    $dst = Join-Path (Join-Path $HerdrHome "mods") $mod
    if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force }
  }
  if ($safeDataDir) {
    Remove-Item -LiteralPath $safeDataDir -Recurse -Force
  }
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
