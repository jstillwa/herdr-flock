# Herdr Voice Agent Plugin

Standalone Voice Agent plugin for Herdr Desktop on Windows, macOS, and Linux using Google Gemini TTS and transcription on Bifrost (with Windows `winsound` / `System.Speech`, macOS `say` / `afplay`, and Linux `spd-say` / `pw-play` fallback).

## Features

- **Universal auto-read on agent done (any `hc` agent):** Watches Herdr's live `agents()` + `terminals()` status and monotonic `turn` counter for turn completions (`working -> done / idle / blocked`, including focused agents and sub-second turns) across Pi, Claude Code, Codex, OpenCode, AGY, and remote `hc` hosts, extracting the final reply via `hc read` + `read_last.py` (with automatic deduplication when optional local Claude hooks are active).
- **Off by default + searchable Agent Speech Routing (`voice-agent-agents`):** Agents start silent (`Selected` mode). Open **Agents** from the banner to search across spaces, tabs, programs, machines, and terminal IDs, toggle individual agents, or switch between **Selected**, **Follow focused**, and **All agents**.
- **Read last (`Read last`):** Extracts and reads the focused (or target) agent's final response from `hc read` scrollback (works with Pi, Claude Code, Codex, OpenCode, and remote `hc` machines without hooks), populating **Read all** when summarized.
- **Bifrost Google Gemini TTS (`say.py`):** Synthesizes sentences with look-ahead buffering across `gemini-3.8-flash-lite-tts` (default), `gemini-3.8-flash-tts`, `gemini-3.1-flash-tts-preview`, `gemini-2.5-flash-preview-tts`, and `gemini-2.5-pro-preview-tts`, with 30 prebuilt voices in **Voices** (`voice-agent-voices`).
- **Talk (`listen.py`):** Records from the active physical microphone (`ffmpeg` DirectShow on Windows; `ffmpeg` AVFoundation on macOS; `pw-record` / `parecord` on Linux) and transcribes via `gemini-3.5-transcribe`.
- **Hands-free Wake word (`wake.py`):** Optional on-device keyword spotting via `sherpa-onnx` (~13 MB English open-vocabulary KWS model in `~/.local/share/herdr-voice-agent/venv`). Audio stays 100% local while idling; on hearing your configured phrase (default `"hey herdr"`, customizable to any phrase in **Voices**), plays a chime, captures your command until ~1.5s of silence, transcribes, and auto-sends to the target agent (pauses automatically during TTS playback by default to prevent speaker echo, with optional barge-in for headphones).
- **Read selection (`clipread.py`):** Reads newly selected/copied terminal text when Herdr is active and the text matches `hc read` in the shown tab.

## Install

**macOS / Linux:**

```bash
./plugins/voice-agent/install.sh
```

**Windows (PowerShell):**

```powershell
.\plugins\voice-agent\install.ps1
```

Options:

- `--bifrost-url https://<gateway>` -- store a Bifrost gateway origin in `~/.local/share/herdr-voice-agent/config.json` (otherwise auto-discovered from `HERDR_VOICE_BIFROST_URL`, `BIFROST_BASE_URL`, `.env`, or `~/.pi/agent/{auth,models*,mcp}.json`).
- `--wake` (`-Wake` on Windows) -- pre-install the isolated `sherpa-onnx` venv + ~13 MB English KWS model (also available on demand from the **Wake** button in the banner).
- `--claude-hooks` -- optional Claude Code hooks in `~/.claude/settings.json`.
- `--no-open` -- install and validate with `herdr-app check` without opening the banner.
- `--uninstall` -- remove the mods and `~/.local/share/herdr-voice-agent`.

## Keybindings (optional `~/.config/herdr-app/keys.json`)

Supported `voice-agent.<command>` actions: `talk`, `wake`, `last`, `stop`, `mute`, `full`, `summary`, `select`, `agents`, `focused`.
