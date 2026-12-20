"""Branch desktop launcher and controlled local server lifetime."""
import argparse
import logging
import socket
import sys
import threading
import time
import tkinter as tk
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import messagebox
from urllib.request import ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (BRANCHES, NAME, URDU, active_release, check_database, exclusive_installation,
                    load_config, set_environment)


def run(root, *, headless=False, stop_file=None):
    config = load_config(root)
    if active_release(root) != Path(__file__).resolve().parent:
        raise ValueError("The selected application version changed. Open the launcher again.")
    set_environment(root, config)
    release = Path(__file__).resolve().parent
    sys.path.insert(0, str(release / "backend"))
    import uvicorn
    from database import SCHEMA_VERSION
    from production import application

    check_database(root, config, SCHEMA_VERSION)
    logs = root / "data" / "logs"
    logs.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, handlers=[
        RotatingFileHandler(logs / "application.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    ], format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)

    url = f"http://127.0.0.1:{config['port']}"
    server = uvicorn.Server(uvicorn.Config(application(release / "frontend"), host="127.0.0.1",
                                          port=config["port"], log_config=None, access_log=False,
                                          proxy_headers=False, timeout_graceful_shutdown=30))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", config["port"]))
        except OSError:
            raise ValueError(f"Port {config['port']} is occupied. Close the other application or ask the owner to change the branch port.") from None

        def serve():
            try:
                server.run(sockets=[listener])
            except Exception:
                logging.exception("Local application server stopped unexpectedly.")

        thread = threading.Thread(target=serve, name="local-branch-server")
        if headless:
            thread.start()
            try:
                wait_ready(server, thread, url)
                print(f"Ready at {url}", flush=True)
                while thread.is_alive() and not (stop_file and stop_file.exists()):
                    thread.join(0.25)
                if not thread.is_alive():
                    raise ValueError("The application stopped unexpectedly. See the diagnostic log.")
            finally:
                server.should_exit = True
                thread.join()
            return

        window = tk.Tk()
        window.title(NAME)
        if (release / "cheema.ico").is_file():
            window.iconbitmap(str(release / "cheema.ico"))
        window.configure(bg="#10253f", padx=22, pady=18)
        for title, size in ((NAME, 17), (URDU, 14), (BRANCHES[config["branch"]], 11)):
            tk.Label(window, text=title, font=("Segoe UI", size), fg="white", bg="#10253f").pack(pady=3)
        state = tk.StringVar(value="Starting the local application...")
        tk.Label(window, textvariable=state, fg="#d3f5df", bg="#10253f", wraplength=430).pack(pady=12)
        buttons = tk.Frame(window, bg="#10253f")
        buttons.pack()
        browser = tk.Button(buttons, text="Open store", state="disabled",
                            command=lambda: open_browser(url, state))
        browser.pack(side="left", padx=4)
        tk.Button(buttons, text="Diagnostic logs", command=lambda: open_logs(logs, state)).pack(side="left", padx=4)
        stop = tk.Button(buttons, text="Stop and exit")
        stop.pack(side="left", padx=4)
        closing = False

        def shutdown():
            nonlocal closing
            closing = True
            browser.configure(state="disabled")
            stop.configure(state="disabled")
            state.set("Finishing current requests and shutting down...")
            server.should_exit = True

        ready = False
        deadline = time.monotonic() + 25

        def refresh():
            nonlocal ready
            if not thread.is_alive():
                if not closing:
                    messagebox.showerror(NAME, "The local application stopped. Check the diagnostic log.", parent=window)
                window.destroy()
                return
            if not closing and not ready:
                if server.started and health_ok(url):
                    ready = True
                    state.set("Ready. Keep this window open while using the store.")
                    browser.configure(state="normal")
                    open_browser(url, state)
                elif time.monotonic() >= deadline:
                    messagebox.showerror(NAME, "The database or application is not ready. Check the diagnostic log.", parent=window)
                    shutdown()
            window.after(250, refresh)

        stop.configure(command=shutdown)
        window.protocol("WM_DELETE_WINDOW", shutdown)
        thread.start()
        window.after(100, refresh)
        try:
            window.mainloop()
        finally:
            server.should_exit = True
            thread.join()


def health_ok(url):
    try:
        with build_opener(ProxyHandler({})).open(url + "/system/mode", timeout=1) as response:
            return response.status == 200
    except OSError:
        return False


def wait_ready(server, thread, url):
    for _ in range(100):
        if not thread.is_alive():
            break
        if server.started and health_ok(url):
            return
        time.sleep(0.25)
    raise ValueError("The application could not become ready. Check data\\logs\\application.log.")


def open_browser(url, state):
    try:
        if webbrowser.open(url):
            return
    except OSError:
        pass
    state.set(f"Open this address in your browser: {url}")


def open_logs(logs, state):
    import os
    try:
        os.startfile(logs)
    except OSError:
        state.set(f"Diagnostic logs: {logs}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--stop-file", type=Path)
    args = parser.parse_args()
    try:
        root = args.root.resolve()
        if not (root / "data").is_dir():
            raise ValueError("The installation data folder is missing. Contact the owner.")
        with exclusive_installation(root):
            run(root, headless=args.headless, stop_file=args.stop_file)
    except Exception as error:
        if not isinstance(error, (ValueError, OSError)):
            logging.exception("Application startup failed.")
            error = ValueError("The installation could not start. Check the application files and diagnostic log.")
        if args.headless:
            print(str(error), file=sys.stderr)
            return 1
        messagebox.showerror(NAME, str(error))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
