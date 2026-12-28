"""Resolve Tapwright's Python without importing its optional packages in the runner."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path


def tapwright_python(executable: Path) -> Path | None:
    # Resolve the entry point, never the venv's Python symlink.
    try:
        entry = executable.resolve()
        with entry.open("rb") as stream:
            header = stream.readline(4096).decode("utf-8", errors="replace").strip()
            second = stream.readline(4096).decode("utf-8", errors="replace").strip()
    except (OSError, RuntimeError):
        return None
    # pip uses a shell trampoline when the path contains spaces. Do not guess
    # a global Python beside an unrelated launcher.
    if header == "#!/bin/sh" and second.startswith("'''exec' "):
        try:
            interpreter = Path(shlex.split(second)[1])
        except (IndexError, ValueError):
            return None
    elif header.startswith("#!/"):
        interpreter = Path(header[2:])
    else:
        return None
    if (interpreter.is_absolute() and re.fullmatch(r"python(?:3(?:\.\d+)?)?", interpreter.name)
            and interpreter.is_file() and os.access(interpreter, os.X_OK)):
        return interpreter
    return None


_PROBE = """
import io
import json
import sys

# Health checks must not fetch models or contact a device.
def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise OSError("offline OCR check")

sys.addaudithook(offline)
installed = available = False
try:
    from tapwright import ocr
    installed = ocr.installed()
    if installed:
        from PIL import Image
        picture = io.BytesIO()
        Image.new("RGB", (160, 64), "white").save(picture, "PNG")
        # Exercise model loading and inference, not just package discovery.
        ocr.read(picture.getvalue(), (160, 64))
        available = True
except Exception:
    pass
print(json.dumps([installed, available]))
"""


def ocr_health(executable: Path) -> dict:
    """Local CPU fallback only. The iPhone may independently support Vision."""
    python = tapwright_python(executable)
    installed = available = False
    if python:
        try:
            result = subprocess.run([str(python), "-I", "-c", _PROBE], capture_output=True,
                                    text=True, timeout=15, check=True)
            installed, available = json.loads(result.stdout.strip().splitlines()[-1])
        except (OSError, ValueError, IndexError, TypeError, subprocess.SubprocessError):
            pass
    return {"ocr_installed": installed is True, "ocr_available": available is True,
            "ocr_engine": "RapidOCR" if installed is True else None}


if __name__ == "__main__":
    interpreter = tapwright_python(Path(sys.argv[1]))
    if interpreter:
        print(interpreter)
