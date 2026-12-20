# Step 20.3A — Windows installation and desktop launcher

Use 64-bit Windows and a 64-bit CPython 3.12 installation with the Python
launcher and Tcl/Tk components. The branch runs under the designated normal
Windows account. Use its private Local AppData folder or an owner-approved
private location with suitable inherited ACLs. Setup does not edit ACLs,
install services, or require administrator rights.

## Set up Python on a new Windows computer

1. Under the designated Windows account, download the **Windows installer (64-bit)**
   from the official Python 3.12.10 release page. This is the last Python 3.12
   release with a full Windows installer from Python.org. Later 3.12 security
   releases are source-only. Confirm the approved runtime build during the
   production security review. [Python 3.12.10 release and files](https://www.python.org/downloads/release/python-31210/)
2. Run the installer and keep the Python launcher and **Tcl/Tk and IDLE**
   components enabled. Choose installation for the current user. If prompted
   for administrator access, ask the workstation owner to arrange the
   approved installation. [Python Windows installation options](https://docs.python.org/3.12/using/windows.html#installation-steps)
3. Open a new Command Prompt and verify the exact version, architecture and
   GUI support before installing Cheema Store.

```text
py -3.12 -c "import struct, sys, tkinter; print(sys.version.split()[0], struct.calcsize('P') * 8, tkinter.TkVersion)"
```

Expect a version starting with `3.12.`, a bitness of `64`, and a Tk version.
If the launcher command is missing, use the Python installer to add the
launcher. If importing `tkinter` fails, use **Modify** in Windows Apps to
add Tcl/Tk. The verified Cheema ZIP includes the offline application
wheelhouse. A new computer needs the Python runtime installed separately.

## Build and distribute

On the build machine, use the project's audited dependencies and run
`backend\venv\Scripts\python.exe windows\build_release.py --version 20.3.0
--output <release-directory>` on one line. The Windows build uses the
compiled React frontend and a Python wheelhouse. The release lock verifies
wheel hashes during offline installation. Keep the ZIP checksum with the
release and transmit it through an approved channel. The ZIP contains
application code, operational utilities and empty-database setup, with
no branch database, backup, account password, recovery key or device token.
The Python runtime is a prerequisite.

## Install and first owner

Extract the verified ZIP and open a command prompt in the extracted folder.
The installer should run under the Windows account that will operate the
branch. From that folder run:

```text
py -3.12 manage.py install --branch PF --start-menu
py -3.12 manage.py owner --branch PF
```

Choose exactly one branch per installation. Use PF for Police Foundation,
PWD for PWD, and GT for Ghori Town. Each defaults to
`%LOCALAPPDATA%\CheemaStore\<branch>`, with an independent empty database
and immutable local device identity. Use `--root` for an approved alternate
installation path and supply it on all management commands. Use `--port`
when installing multiple branches on the same workstation. The exact
desktop shortcut name is reserved for one installation per Windows profile.
Use `--no-shortcuts` for the others and open their `open_store.py` with
`pythonw.exe`. The `shortcuts` action can add links later.

The authorized owner creates the first account using the local prompt and
enters their own password twice. No default password or financial data is
created. Import approved catalogue or opening data only via existing owner
workflows. This procedure initializes a new branch. Existing store adoption
requires a separate authorized backup and cutover plan. Keep exactly one
authoritative writer active for each branch.

## Start, stop and troubleshoot

Double-click **Cheema Atta Chakki & Store**. The launcher shows English and
Urdu branding, startup progress, and the selected branch. It opens the
default browser only after a database-backed readiness check. Normal
operation uses no terminal and works offline. Use **Stop and exit** to
finish requests and shut down cleanly. Closing the browser alone leaves
the branch running. **Diagnostic logs** opens `data\logs`; messages there
are rotated. An occupied port, missing configuration or duplicate launch
shows a visible error. Close the existing instance or have the owner fix
the configured port. Never terminate another branch application by PID.

Optional startup uses `manage.py startup-on --branch PF` and
`manage.py startup-off --branch PF`. These affect only the current user's
Startup shortcut and require an explicit owner decision. The installer
does not enable startup. Existing backup scheduling remains a separate
owner-controlled operation.

## Branch configuration and security

Persistent settings are in `data\branch.json`. Stop the app before editing.
Change the port or backup directory when needed and keep paths private.
Do not edit the saved branch identity. Backup and Recovery settings may
override the configured default destination. Configure and confirm the
private recovery key in the owner UI before the first protected backup.
Use an approved HTTPS synchronization endpoint when enrolled. Device
enrollment and token provisioning use existing owner-approved tools.
The worker reads `UTILITY_SYNC_DEVICE_TOKEN` from its process environment.
Keep credentials out of configuration, shortcuts, logs and distributable
files. Leaving the endpoint empty keeps synchronization inactive.
The branch listener uses IPv4 loopback and ignores forwarded proxy headers.
Training builds keep their existing indicator. The branch installer creates
an original installation and refuses a training database.

## Update, rollback and uninstall

Sign out, stop the launcher, verify the new release archive, and extract it
to a separate directory. Run the new package's `manage.py update --branch PF`.
Setup stages a new release, checks database schema compatibility, creates
a verified encrypted safety backup with the current release, and then
atomically switches the active version. If staging or backup fails the last
version stays active. Unactivated version directories may be retained for
diagnosis. Retry a staged version through the rollback command below after
resolving the cause. This installer supports same-schema version changes.
A schema-changing release requires its own authorized migration and
synchronization-aware recovery plan.

Run the installed `manage.py rollback --branch PF --version 20.3.0` to
select a compatible retained release after another verified safety backup.
Rollback switches application files and preserves the current database.
For database recovery follow the bundled Step 20.1 guide, including the
synchronization reconciliation gate. Do not restore an older database as
part of a normal application rollback.

Run installed `manage.py uninstall --branch PF` to remove release files
and its shortcuts. Business data, branch configuration, receipts, recovery
state and encrypted backups remain in place. The management files remain
available for reference. A partial first installation requires diagnosis
before retrying in a new empty directory. Preserve any data directory and
avoid deleting or replacing it to resolve a startup problem.

## Before production deployment

Carry forward the branch-wide pre-parse request-body limit, independent
accounting validation, production security checks, and physical scanner,
printer and recovery-media acceptance testing from Step 20.2. Local
application testing does not establish physical hardware compatibility.

## Verification results

- Built and verified the SHA-256 for the 20.3.0 Windows ZIP. The Windows
  production Vite build passed, all 13 frontend unit tests passed, and all
  15 targeted backend regressions passed. A direct check verified the
  legacy API root and the desktop HTML root.
- The packaged smoke test ran under a non-administrator Windows account
  in a disposable directory. It installed with the offline wheelhouse,
  initialized the PF branch, verified distinct PWD and GT identities on
  disposable databases, set up a test owner, and opened the application
  with synchronization unconfigured.
- Edge passed owner login, branded production page loading, inventory, POS
  and client-side route reload. The launcher tests rejected duplicate
  startup, an occupied port and missing configuration. Windows Tk loaded
  the branded icon.
- Graceful stop and restart, verified encrypted pre-change backups,
  same-schema update and rollback, and uninstall passed. SQLite integrity,
  foreign keys, saved branch configuration and database snapshots matched
  across version changes and uninstall.
- Both working database SHA-256 hashes matched their pre-test values.
  Real startup shortcuts, scheduled tasks, device enrollment, physical
  equipment, and production deployment were outside the isolated test.

## Step 20.3C carry-forward

Run the complete backend regression suite on isolated temporary databases
after Step 20.3B, and record the test count and result before approving
Step 20.3C.
