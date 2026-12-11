# Herdr Voice Agent Plugin

Standalone Voice Agent plugin for Herdr Desktop using Google Gemini TTS and transcription on Bifrost (with macOS `say` / `afplay` and Linux `spd-say` / `pw-play` fallback).

## Features

- **Off by default + searchable Agent Speech Routing (`voice-agent-agents`):** Agents start silent (`Selected` mode). Open **Agents** from the banner to search across spaces, tabs, programs, machines, and terminal IDs, toggle individual agents, or switch between **Selected**, **Follow focused**, and **All agents**.
- **Read last (`Read last`):** Extracts and reads the focused (or target) agent's final response from `hc read` scrollback (works with Pi, Claude Code, Codex, OpenCode, and remote `hc` machines without hooks), populating **Read all** when summarized.
- **Bifrost Google Gemini TTS (`say.py`):** Synthesizes sentences with look-ahead buffering across `gemini-3.8-flash-lite-tts` (default), `gemini-3.8-flash-tts`, `gemini-3.1-flash-tts-preview`, `gemini-2.5-flash-preview-tts`, and `gemini-2.5-pro-preview-tts`, with 30 prebuilt voices in **Voices** (`voice-agent-voices`).
- **Talk (`listen.py`):** Records from the active physical microphone (`ffmpeg` AVFoundation on macOS; `pw-record` / `parecord` on Linux) and transcribes via `gemini-3.5-transcribe`.
- **Read selection (`clipread.py`):** Reads newly selected/copied terminal text when Herdr is active and the text matches `hc read` in the shown tab.

## Install

```bash
./plugins/voice-agent/install.sh
```

Options:

- `--bifrost-url https://<gateway>` -- store a Bifrost gateway origin in `~/.local/share/herdr-voice-agent/config.json` (otherwise auto-discovered from `HERDR_VOICE_BIFROST_URL`, `BIFROST_BASE_URL`, `.env`, or `~/.pi/agent/{auth,models*,mcp}.json`).
- `--claude-hooks` -- optional Claude Code hooks in `~/.claude/settings.json`.
- `--no-open` -- install and validate with `herdr-app check` without opening the banner.
- `--uninstall` -- remove the mods and `~/.local/share/herdr-voice-agent`.

## Keybindings (optional `~/.config/herdr-app/keys.json`)

Supported `voice-agent.<command>` actions: `talk`, `last`, `stop`, `mute`, `full`, `summary`, `select`, `agents`, `focused`.
