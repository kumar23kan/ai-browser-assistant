"""Native OS folder picker. The one and only way a folder becomes
readable in this app — there is deliberately no endpoint that accepts
a path string from the extension and turns it into a grant. Per the
brief: "A path typed into chat must not grant filesystem access."
"""
from __future__ import annotations

import os
import tkinter
from tkinter import filedialog
from typing import Optional


def pick_folder() -> Optional[str]:
    """Blocks until the user picks a folder or cancels. Returns the
    resolved absolute path (symlinks included — grants are checked
    against the resolved path, not whatever the OS dialog displays, so
    a symlinked folder can't be used to point a grant somewhere the
    user didn't actually pick) or None if cancelled."""
    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)  # otherwise the dialog can open behind the browser
    try:
        chosen = filedialog.askdirectory(title="Select a folder to allow the AI Browser Assistant to read")
    finally:
        root.destroy()
    if not chosen:
        return None
    return os.path.realpath(chosen)
