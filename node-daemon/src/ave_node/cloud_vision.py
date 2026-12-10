"""Preview an exact reconstruction from known desktop text fields."""
import asyncio
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import sys
from uuid import uuid4

from ave_shared.vision_release import Release, release_digest, render, scrub_lines
from .desktop_ui import foreground


def detector(path):
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    model = Path(path).resolve(strict=True)
    if not (model / "config.cfg").is_file():
        raise ValueError("Local Presidio model unavailable")
    engine = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": str(model)}],
    }).create_engine()
    analyzer = AnalyzerEngine(nlp_engine=engine, supported_languages=["en"])
    return lambda value: analyzer.analyze(text=value, language="en", score_threshold=.35)


def preview_source(surface, fields, detect):
    from pywinauto import Desktop

    hwnd, pid, _ = foreground(surface)
    window = Desktop(backend="uia").window(handle=hwnd).wrapper_object()
    nodes = window.descendants(depth=8)
    if len(nodes) > 128 or any(node.element_info.element.CurrentIsPassword for node in nodes):
        raise ValueError("Unrecognized or sensitive window")
    lines = []
    for field in fields:
        matches = [node for node in nodes if node.element_info.automation_id == field]
        if len(matches) != 1:
            raise ValueError("Unknown approved field")
        node = matches[0]
        if not node.is_visible() or node.element_info.control_type != "Text":
            raise ValueError("Only known, non-editable text fields can be shared")
        lines.append(node.window_text())
    if foreground(surface)[:2] != (hwnd, pid):
        raise ValueError("Window changed")
    return scrub_lines(lines, detect)


def approve_preview(lines):
    from PIL import Image, ImageTk
    import tkinter as tk
    from tkinter import ttk

    accepted = False
    root = tk.Tk()
    root.title("AVE cloud vision release")
    try:
        with Image.open(BytesIO(render(lines))) as image:
            photo = ImageTk.PhotoImage(image, master=root)
        ttk.Label(root, text="Release this reconstructed image to the configured provider?").pack(padx=12, pady=8)
        ttk.Label(root, image=photo).pack(padx=12)

        def release():
            nonlocal accepted
            accepted = True
            root.destroy()

        ttk.Button(root, text="Release once", command=release).pack(side=tk.LEFT, padx=12, pady=12)
        ttk.Button(root, text="Cancel", command=root.destroy).pack(side=tk.RIGHT, padx=12, pady=12)
        root.mainloop()
        return accepted
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass


async def consent(surface, fields, nlp_dir, provider, target):
    if sys.platform != "win32" or not sys.stdin.isatty() or not 1 <= len(fields) <= 8:
        raise ValueError("A local interactive source and known layout are required")
    detect = await asyncio.to_thread(detector, nlp_dir)
    answer = await asyncio.to_thread(input, f"Prepare a cloud preview for {surface.alias}? Type preview: ")
    if answer != "preview":
        return None
    print("Bring the allowed application to the foreground within five seconds.", flush=True)
    await asyncio.sleep(5)
    lines = await asyncio.to_thread(preview_source, surface, fields, detect)
    if not await asyncio.to_thread(approve_preview, lines):
        return None
    turn = uuid4()
    token = Release(turn, target, provider, lines, datetime.now(timezone.utc))
    digest = release_digest(turn, target, provider, render(lines))
    print(f"Cloud vision turn {turn} and release {digest} expire in 60 seconds.", flush=True)
    return token
