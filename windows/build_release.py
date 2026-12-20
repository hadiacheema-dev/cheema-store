"""Build a distributable Windows ZIP from the repository and a reviewed wheel set."""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def build(version, output):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Choose a version in x.y.z format.")
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"CheemaStore-Windows-{version}"
    if Path(str(archive) + ".zip").exists():
        raise ValueError("A package with this version already exists.")
    env = dict(os.environ)
    for key in tuple(env):
        if key.startswith("VITE_"):
            env.pop(key)
    # Windows Vite mode resolves the branch API to the loopback page origin.
    subprocess.run(["npm.cmd", "run", "build", "--", "--mode", "windows"],
                   cwd=SOURCE / "frontend", env=env, check=True)
    with tempfile.TemporaryDirectory(prefix="cheema-release-", dir=output) as temporary:
        package = Path(temporary)
        release = package / "release"
        backend = release / "backend"
        backend.mkdir(parents=True)
        for item in (SOURCE / "backend").iterdir():
            if item.suffix == ".py" and not item.name.startswith("test_"):
                shutil.copyfile(item, backend / item.name)
        for name in ("setup_backup_task.ps1", "catalogue_template.csv", "STEP_20_1_BACKUP_RECOVERY.md",
                     "STEP_20_3A_WINDOWS_INSTALLATION.md", "STEP_20_3B_HARDWARE_COMPATIBILITY.md",
                     "STEP_20_3C_INSTALLATION_VERIFICATION.md"):
            shutil.copyfile(SOURCE / "backend" / name, backend / name)
        frontend = SOURCE / "frontend" / "dist"
        shutil.copytree(frontend / "assets", release / "frontend" / "assets")
        forms = release / "frontend" / "onboarding"
        forms.mkdir()
        for name in ("accounts.csv", "balances.csv", "branch.csv", "business.csv", "catalogue.csv",
                     "chakki.csv", "customers.csv", "employees.csv", "inventory.csv", "suppliers.csv",
                     "Business-setup.xlsx", "migration-checklist.md", "owner-checklist.md"):
            shutil.copyfile(frontend / "onboarding" / name, forms / name)
        for name in ("index.html", "favicon.svg"):
            shutil.copyfile(frontend / name, release / "frontend" / name)
        for name in ("common.py", "desktop.py", "production.py", "provision.py", "cheema.ico"):
            shutil.copyfile(HERE / name, release / name)
        for name in ("common.py", "manage.py", "open_store.py", "cheema.ico", "branch.example.json", "scheduled_backup.py"):
            shutil.copyfile(HERE / name, package / name)
        shutil.copyfile(SOURCE / "PILOT_INSTALLATION.md", package / "README.md")
        for name in ("STEP_20_4A_DEPLOYMENT_PREPARATION.md", "STEP_20_4B_BRANCH_CONNECTIVITY.md",
                     "STEP_20_5A_BUSINESS_ONBOARDING.md"):
            shutil.copyfile(SOURCE / "backend" / name, package / name)
        shutil.copyfile(SOURCE / "backend" / "STEP_20_3A_WINDOWS_INSTALLATION.md",
                        package / "STEP_20_3A_WINDOWS_INSTALLATION.md")
        shutil.copyfile(SOURCE / "backend" / "STEP_20_3B_HARDWARE_COMPATIBILITY.md",
                        package / "STEP_20_3B_HARDWARE_COMPATIBILITY.md")
        shutil.copyfile(SOURCE / "backend" / "STEP_20_3C_INSTALLATION_VERIFICATION.md",
                        package / "STEP_20_3C_INSTALLATION_VERIFICATION.md")
        shutil.copyfile(SOURCE / "backend" / "setup_backup_task.ps1", package / "setup_backup_task.ps1")
        (package / "VERSION").write_text(version + "\n", encoding="ascii")
        wheels = package / "wheels"
        wheels.mkdir()
        subprocess.run([sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
                        "download", "--no-deps", "--only-binary=:all:", "--index-url",
                        "https://pypi.org/simple", "-r", str(HERE / "wheel-requirements.txt"),
                        "--dest", str(wheels)], check=True)
        locks = []
        for wheel in sorted(wheels.glob("*.whl")):
            name, version, *_ = wheel.name.split("-")
            locks.append(f"{name.replace('_', '-')}=={version} --hash=sha256:{digest(wheel)}")
        (package / "requirements.lock").write_text("\n".join(locks) + "\n", encoding="ascii")
        zipped = Path(shutil.make_archive(str(archive), "zip", package))
        zipped.with_suffix(".sha256").write_text(f"{digest(zipped)}  {zipped.name}\n", encoding="ascii")
        return zipped


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default="20.3.0")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        parser.error("Build on 64-bit Windows with Python 3.12.")
    print(build(args.version, args.output.resolve()))
