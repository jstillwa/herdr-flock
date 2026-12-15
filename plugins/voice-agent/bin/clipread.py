#!/usr/bin/env python3
"""Prints {"primary": ..., "clipboard": ...} as JSON.

On Windows, reads the clipboard with PowerShell Get-Clipboard.
On macOS, reads the pasteboard with `pbpaste` (works directly with Herdr's copy_on_select).
On Linux, uses GTK 3 over Xwayland (GDK_BACKEND=x11) without needing a focused window.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys


def main() -> None:
    if sys.platform == "win32":
        ps_bin = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
        try:
            text = subprocess.check_output(
                [ps_bin, "-NoProfile", "-NonInteractive", "-Command", "Get-Clipboard -Raw"],
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
        except Exception:
            text = ""
        print(json.dumps({"primary": "", "clipboard": text}))
        return

    if sys.platform == "darwin":
        env = dict(os.environ, LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
        try:
            text = subprocess.check_output(["pbpaste"], text=True, encoding="utf-8", errors="replace", env=env)
        except Exception:
            text = ""
        print(json.dumps({"primary": "", "clipboard": text}))
        return

    os.environ.setdefault("GDK_BACKEND", "x11")
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, Gtk

    out = {}
    for name, sel in (("primary", Gdk.SELECTION_PRIMARY), ("clipboard", Gdk.SELECTION_CLIPBOARD)):
        out[name] = Gtk.Clipboard.get(sel).wait_for_text() or ""
    print(json.dumps(out))


if __name__ == "__main__":
    main()
