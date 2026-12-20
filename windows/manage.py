"""Install, update or roll back a per-user Cheema branch release."""
import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from common import BRANCHES, NAME, active_release, atomic_text, exclusive_installation, load_config

HERE = Path(__file__).resolve().parent
SHORTCUT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$folder = [Environment]::GetFolderPath($env:CHEEMA_LINK_FOLDER)
$linkPath = Join-Path $folder ($env:CHEEMA_LINK_NAME + '.lnk')
if (Test-Path -LiteralPath $linkPath) {
    $old = $shell.CreateShortcut($linkPath)
    if ($old.Arguments -ne $env:CHEEMA_LINK_ARGS) { throw 'An existing shortcut belongs to another installation.' }
    if ($env:CHEEMA_LINK_REMOVE -eq '1') { Remove-Item -LiteralPath $linkPath; exit }
}
if ($env:CHEEMA_LINK_REMOVE -eq '1') { exit }
$link = $shell.CreateShortcut($linkPath)
$link.TargetPath = $env:CHEEMA_LINK_TARGET
$link.Arguments = $env:CHEEMA_LINK_ARGS
$link.WorkingDirectory = $env:CHEEMA_LINK_ROOT
$link.IconLocation = $env:CHEEMA_LINK_ICON + ',0'
$link.Description = 'Cheema Atta Chakki & Store'
$link.Save()
"""


def shortcut(root, folder, name, remove=False):
    env = dict(os.environ, CHEEMA_LINK_FOLDER=folder, CHEEMA_LINK_NAME=name,
               CHEEMA_LINK_ARGS=f'-I -B "{root / "open_store.py"}"',
               CHEEMA_LINK_TARGET=str(Path(sys._base_executable).with_name("pythonw.exe")),
               CHEEMA_LINK_ROOT=str(root), CHEEMA_LINK_ICON=str(root / "cheema.ico"),
               CHEEMA_LINK_REMOVE=str(int(remove)))
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SHORTCUT_SCRIPT],
                   env=env, check=True)


def run_release(release, action, root):
    subprocess.run([str(release / "runtime" / "Scripts" / "python.exe"), "-I", "-B",
                    str(release / "provision.py"), action, str(root)], check=True)


def stage(package, root):
    import re
    version = (package / "VERSION").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid release version.")
    release = root / "releases" / version
    if release.exists():
        raise ValueError("This version already exists. Use rollback to select a retained version.")
    source = package / "release"
    if not (source / "frontend" / "index.html").is_file():
        raise ValueError("The package is incomplete. Extract the full Windows release.")
    root.joinpath("releases").mkdir(exist_ok=True)
    shutil.copytree(source, release)
    # A virtual environment is created at its final path so generated scripts remain valid.
    subprocess.run([sys.executable, "-I", "-m", "venv", "--without-pip", str(release / "runtime")], check=True)
    runtime = release / "runtime" / "Scripts" / "python.exe"
    wheels = package / "wheels"
    bootstrap = wheels / "pip-26.3.1-py3-none-any.whl"
    lock = package / "requirements.lock"
    with bootstrap.open("rb") as wheel:
        digest = hashlib.file_digest(wheel, "sha256").hexdigest()
    if f"pip==26.3.1 --hash=sha256:{digest}" not in lock.read_text(encoding="ascii").splitlines():
        raise ValueError("The installer wheel does not match the release lock.")
    # Run the reviewed installer directly from its wheel. It verifies every
    # package against the release lock and installs without internet access.
    subprocess.run([str(runtime), "-I", "-c",
                    "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('pip',run_name='__main__')",
                    str(bootstrap), "--isolated", "--disable-pip-version-check", "install",
                    "--no-index", "--ignore-installed", "--find-links", str(wheels), "--require-hashes",
                    "-r", str(lock)], check=True)
    subprocess.run([str(runtime), "-I", "-m", "pip", "check"], check=True)
    return release


def activate(root, release):
    atomic_text(root / "active-version", release.name + "\n")


def main():
    parser = argparse.ArgumentParser(description="Cheema Windows branch installation")
    parser.add_argument("action", choices=("install", "owner", "update", "rollback", "startup-on", "startup-off", "shortcuts", "uninstall"))
    parser.add_argument("--root", type=Path)
    parser.add_argument("--package", type=Path, default=HERE)
    parser.add_argument("--branch", choices=BRANCHES)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--backup-directory", type=Path)
    parser.add_argument("--sync-url", default="")
    parser.add_argument("--version")
    parser.add_argument("--recovery-install", action="store_true")
    parser.add_argument("--no-shortcuts", action="store_true")
    parser.add_argument("--start-menu", action="store_true")
    args = parser.parse_args()
    if os.name != "nt" or sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        parser.error("Use the 64-bit Windows Python 3.12 runtime.")
    if args.root is None and args.branch is None:
        parser.error("Select --branch or provide an explicit --root.")
    root = (args.root or Path(os.environ["LOCALAPPDATA"]) / "CheemaStore" / args.branch).resolve()
    config_path = root / "data" / "branch.json"
    if args.action == "install":
        if args.branch is None:
            parser.error("Select --branch PF, PWD or GT.")
        if root.exists() and any(root.iterdir()):
            parser.error("Choose a new empty per-user installation folder.")
    elif not config_path.is_file():
        parser.error("This folder has no installed branch configuration.")
    with exclusive_installation(root):
        if args.action == "install":
            import json
            if config_path.exists():
                raise ValueError("This installation already has a branch configuration.")
            config = {"branch": args.branch, "port": args.port,
                      "backup_directory": str((args.backup_directory or root / "data" / "backups").resolve()),
                      "sync_url": args.sync_url}
            atomic_text(config_path, json.dumps(config, indent=2))
            load_config(root)
            release = stage(args.package.resolve(), root)
            if not args.recovery_install:
                run_release(release, "initialize", root)
            for name in ("manage.py", "common.py", "open_store.py", "cheema.ico", "scheduled_backup.py", "setup_backup_task.ps1"):
                shutil.copyfile(args.package.resolve() / name, root / name)
            activate(root, release)
            if not args.no_shortcuts:
                shortcut(root, "DesktopDirectory", NAME)
                if args.start_menu:
                    shortcut(root, "Programs", NAME)
            if args.recovery_install:
                print("Installed for recovery. Follow the portable recovery instructions before launch.")
            else:
                print("Installed. Run the owner command before signing in.")
        elif args.action == "owner":
            run_release(active_release(root), "owner", root)
        elif args.action in {"update", "rollback"}:
            current = active_release(root)
            if args.action == "update":
                candidate = stage(args.package.resolve(), root)
            else:
                import re
                if not args.version or not re.fullmatch(r"\d+\.\d+\.\d+", args.version):
                    parser.error("Provide a retained release with --version.")
                candidate = root / "releases" / args.version
            if not (candidate / "frontend" / "index.html").is_file():
                raise ValueError("The selected release is incomplete or missing.")
            if candidate == current:
                parser.error("Choose a different release.")
            run_release(candidate, "verify", root)
            run_release(current, "backup", root)
            if args.action == "update":
                for name in ("scheduled_backup.py", "setup_backup_task.ps1"):
                    source = args.package.resolve() / name
                    if source.is_file():
                        atomic_text(root / name, source.read_text(encoding="utf-8-sig"))
            activate(root, candidate)
            print("Active version:", candidate.name)
        elif args.action in {"startup-on", "startup-off"}:
            branch = load_config(root)["branch"]
            shortcut(root, "Startup", f"{NAME} ({branch})", remove=args.action == "startup-off")
        elif args.action == "shortcuts":
            shortcut(root, "DesktopDirectory", NAME)
            if args.start_menu:
                shortcut(root, "Programs", NAME)
        else:
            branch = load_config(root)["branch"]
            if not args.no_shortcuts:
                for folder, name in (("DesktopDirectory", NAME), ("Programs", NAME), ("Startup", f"{NAME} ({branch})")):
                    shortcut(root, folder, name, remove=True)
            (root / "active-version").unlink(missing_ok=True)
            releases = root / "releases"
            if releases.is_dir() and releases.resolve().parent == root:
                shutil.rmtree(releases)
            print("Application releases removed. Business data and configuration were preserved.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
