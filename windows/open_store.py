"""Start the selected version without opening a console."""
import subprocess
import sys
from pathlib import Path
from tkinter import messagebox

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import NAME, active_release


def main():
    root = Path(__file__).resolve().parent
    try:
        release = active_release(root)
        subprocess.Popen([str(release / "runtime" / "Scripts" / "pythonw.exe"),
                          "-I", "-B", str(release / "desktop.py"), str(root)],
                         cwd=release, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, ValueError) as error:
        messagebox.showerror(NAME, str(error))


if __name__ == "__main__":
    main()

