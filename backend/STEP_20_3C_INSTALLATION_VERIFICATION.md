# Step 20.3C — Installation verification and automatic backups

## Install and update

Use the approved 64-bit Windows CPython 3.12 runtime with Tcl/Tk and the
Python launcher. For a computer without Python, follow the prerequisites
and verification command in [Step 20.3A](STEP_20_3A_WINDOWS_INSTALLATION.md).
Verify the release ZIP against its SHA-256 before extracting it. From the
extracted directory, run `py -3.12 manage.py install --branch PF` and then
`py -3.12 manage.py owner --branch PF`. Use PWD or GT for those branches.
Use the designated normal Windows account. Stop the desktop launcher before
updating, rolling back or recovering an installation.

To update, run the new package's `manage.py update --branch PF`. To roll
back, run installed `manage.py rollback --branch PF --version <version>`.
The application switches between schema-compatible releases only after a
verified encrypted safety backup. See Step 20.3A for the full installation
and data-preserving uninstall procedures. Remove or disable the scheduled
task before uninstalling.

## Backup settings and Windows Task Scheduler

1. Sign in as owner and open **Backup and Recovery**. Initialize encryption,
   store the recovery key separately in an approved offline vault and
   confirm it before use. Keep the key out of task arguments and logs.
2. Configure a private local primary destination. For USB, use an existing
   folder on the approved, encrypted external drive as the optional
   secondary destination. Keep the drive letter stable and confirm the
   destination in Windows. A disconnected or unwritable secondary produces
   a warning while preserving the verified primary.
3. Set the interval and daily, weekly and monthly retention in the app.
   Run a manual backup and verify its status, size and destinations.
4. In PowerShell under the same Windows account, preview the installed task.
   Substitute the installed branch path if it differs.

```powershell
$branchRoot = Join-Path $env:LOCALAPPDATA 'CheemaStore\PF'
& (Join-Path $branchRoot 'setup_backup_task.ps1') -InstallationRoot $branchRoot
```

After owner authorization, repeat with `-Apply`, type the displayed
confirmation and authenticate with the normal Windows account. The task
runs at limited privileges, checks every 15 minutes after its first
scheduled start, and runs missed starts when Windows makes them available.
The app's saved interval determines whether a backup is due. The task
works with the browser and desktop launcher closed. Diagnostics are in
`data\logs\scheduled-backup.log`. Preview removal with `-Remove`. Add
`-Apply` to remove the named task after explicit confirmation.

## Replacement computer

Install the correct branch with `--recovery-install` to stage the application
without generating a replacement business database or device identity. Use
the encrypted backup plus its adjacent manifest. Under the normal Windows
account, set `UTILITY_BACKUP_CONTROL_DIR` to the installed branch's
`data\backup-control` for the recovery session. Follow the portable recovery procedure in Step 20.1. Within an installed
branch the script is at
`releases\<version>\backend\backup_manager.py` and Python is at
`releases\<version>\runtime\Scripts\python.exe`. Choose
`data\branch.sqlite3` as the target. Enter passwords and the recovery key
only at the interactive prompts. For an existing corrupt target preserve
its files and follow Step 20.1's explicit corrupt-replacement procedure.
Keep the recovery gate in place until authorized reconciliation checks
central history, device identity, outbox events, and pending transfers.

## Physical hardware acceptance

Complete the Step 20.3B checklist on each actual branch workstation.
Record the device model, driver, Windows/browser versions and tester.
Verify scanner leading zeros, Enter and Tab suffixes, repeated scans,
thermal and A4 print widths and Urdu glyphs, same-invoice reprint, and USB
disconnect/reconnect followed by a verified recovery rehearsal. Follow the
documented limits for the cash drawer and scales.

## Production gates

Physical equipment compatibility, real business acceptance, independent
accounting validation, branch-wide request-body limits, and production
security checks remain required. Scheduled task registration on a working
computer requires separate authorization. No device enrollment or public
deployment is included.

## Verified results

- Reviewed the existing Step 20.1, 20.2, 20.3A and 20.3B guides and the
  hardware implementation. The available workspace had no Git metadata
  for a commit comparison. Existing hardware code was retained. Step
  20.3B software verification passed. Physical acceptance remains open.
- The complete backend regression passed **123 tests** after scheduling
  changes, including **23 backup and recovery tests**, hardware authorization,
  reconciliation, synchronization and pending transfer recovery. Tests cover
  attachment checksums, journals, inventory, customer and supplier balances,
  payroll, expenses, deposits, outbox idempotency and transfer clearing.
- Frontend unit tests passed **14 tests**. Windows production build passed.
  npm audit and the Python advisory scan reported zero known vulnerabilities
  for the audited packages. `pip check` passed.
- PF, PWD and GT each passed a separate normal-user installation smoke test
  with independent database and device identity, production frontend,
  owner and cashier sign-in, POS access, offline startup, restart, encryption,
  manual and scheduled backup behavior, update, rollback and data-preserving
  uninstall. Edge simulated leading-zero scanner input and receipt preview.
  Existing backend tests cover completed checkout and invoice retrieval.
- The installed headless worker created a verified backup with the launcher
  closed, then skipped a repeat invocation before the owner-configured
  interval. The PowerShell task preview passed. A focused overlap check
  verified that scheduled runs defer and an update safety backup fails
  closed when the backup gate is held. Task registration, missed starts
  and Windows batch-logon behavior on branch workstations remain unverified.
- The replacement installation rehearsal exercised unavailable source media,
  missing and corrupt targets, a wrong recovery key and wrong branch
  rejection. Recovered databases remained gated until authorized resume.
- Working database checksums matched before and after. Read-only SQLite
  snapshots had integrity status `ok`, zero foreign-key violations and
  33 matched financial checks across three branches per database.

| Protected file | SHA-256 |
| --- | --- |
| `store.db` | `775e98b89f5cc200e3e3446f8beb8a91d67c59e6001d3c1c695b036107fab3eb` |
| `store_demo.db` | `878d6e42f5ad29f36900bb326f4a69902bb2aac5f2772c91e2a732fefeaba71a` |
| Approved Windows 20.3.0 ZIP | `8b2eece25ac663de9cda372c8d8572dab64be2c24996f208f5148d3f9fc59426` |

The updated release is `CheemaStore-Windows-20.3.2.zip` with a separate
SHA-256 file. The approved 20.3.0 archive and checksum were preserved.
Physical printers, scanners, drawer, scales and USB devices were not used.
No task was installed on the working computer, and no public deployment
or Step 20.4 work began.
