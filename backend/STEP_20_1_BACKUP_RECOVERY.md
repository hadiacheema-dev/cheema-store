# Step 20.1 — Production Backup Management and Disaster Recovery

## Status and scope

This step adds owner-only backup management, verified SQLite online backups,
AES-256-GCM encrypted backup files, retention, recovery rehearsal, and guarded
restore/reconciliation workflows, including a portable recovery path for a
missing or corrupt target. It does not deploy the application, change either
working database, install a scheduled task, or configure a physical backup
destination.

The original and demonstration databases were not migrated, restored, or
written during implementation. Step 20.2 has not started.

## Architecture

- `backup_manager.py` uses SQLite's online backup API to take a consistent
  snapshot while normal database activity may continue. It does not copy an
  active database file as a backup.
- Each verified backup has a unique timestamped filename, an identity manifest
  (database kind, branch/environment identity, schema version and timestamp),
  and SHA-256 checksum. Manifests do not contain plaintext passwords or private
  credentials.
- New database snapshots use the maintained `cryptography` package and
  authenticated AES-256-GCM encryption. The random 256-bit key is protected for
  the current Windows user with Windows DPAPI in the backup-control directory.
  A random offline recovery key is shown once, then must be re-entered before
  backups are enabled. The recovery key is never written to a manifest or
  ordinary log. Existing v1 verified plaintext backups remain readable with an
  explicit legacy-restore confirmation.
- Encrypted manifests authenticate the backup identity and policy and include
  SHA-256 hashes for receipt and closing-statement attachment BLOBs. The
  application stores these attachments inside SQLite; no external upload or
  receipt directory is part of the current application.
- Verification reopens the snapshot and checks its checksum, database
  identity, supported schema, SQLite integrity, foreign keys, and applicable
  financial reconciliation. Failed/incomplete backups are not reported as
  successful, and an earlier valid backup is retained.
- Branch and central control metadata is kept outside business databases.
  Windows defaults are under
  `%LOCALAPPDATA%\CheemaAttaChakki\BackupControl`; the default backup folder is
  under `%LOCALAPPDATA%\CheemaAttaChakki\Backups\<database-identity>`.
  The database identity in the directory name prevents original/demo and
  branch backups from sharing a default destination.
- The control database holds backup settings, history, and recovery audit
  records. DPAPI-protected key files are separate from backup files. Preserve
  the control directory as protected operational metadata when available; the
  offline recovery key remains the way to decrypt backups after Windows or
  computer replacement. A portable restore writes a new recovery audit record
  in the replacement control store.
- Configure destinations through the owner-only Backup and Recovery page or
  `UTILITY_BACKUP_DIRECTORY`, `UTILITY_CENTRAL_BACKUP_DIRECTORY`, and
  `UTILITY_BACKUP_SECONDARY_DIRECTORY`. The owner page configures the interval
  and retention policy. `UTILITY_BACKUP_CONTROL_DIR` may be set to place
  control metadata in a protected, backed-up user-data location.
- Defaults retain daily backups for 30 days, weekly backups for 12 weeks, and
  monthly backups for 12 months. A backup is verified before cleanup.
  Migration-safety and manually protected backups are excluded from automatic
  deletion; cleanup never deletes the only known-good backup. A missing
  secondary destination warns but does not remove a verified primary backup.
- The owner-only Backup and Recovery page displays backup history, status,
  destination, available space, retention, failures, next scheduled time, and
  the last successful recovery rehearsal. The navigation item and all backend
  operations are owner-restricted. It includes a manual Create Backup action.
- The existing Owner Attention Center can surface backup health and overdue,
  failed, corrupted, low-space, secondary-destination, and recovery-rehearsal
  warnings.

Central databases do not have the branch `user_version` schema. Their backup
identity is tracked in the external control store and in the backup snapshot;
creating a backup does not add tables to the live central database.

## Windows scheduling and manual operation

The scheduler is an application command, not a browser timer. The
`setup_backup_task.ps1` script previews by default and changes no tasks unless
the owner explicitly passes `-Apply`. Configure a distinct task per branch
database and for the central database. It runs under the current normal
Windows account, uses the project's Python interpreter, ignores overlapping
runs, and requests missed runs when the computer becomes available. The task
uses the same user profile and backup-control settings as the application.
Do not run it permanently as Administrator. Task Scheduler stores the
password-authenticated task credential for unattended runs; protect the Windows
account and task using existing operating-system controls.

Preview first from PowerShell (no task is installed):

```powershell
.\setup_backup_task.ps1 -Database "C:\path\to\store.db" -IntervalMinutes 1440
```

Only after reviewing the preview, install explicitly with `-Apply`. To remove
one task, use `-Remove -Apply` and type the exact task name confirmation. Task
removal does not delete database or backup files. Test the `scheduled` command
against an isolated database and destination before configuring a business
task. A task preview is not proof that a task was installed or ran.

The command is idempotent with respect to the configured interval: it creates a
backup when due and reports that it is not due otherwise. If the computer is
off at the scheduled time, Task Scheduler should be configured to run the task
as soon as possible after a missed start. Until that occurs, the last backup
remains the latest recoverable point; the UI/attention warning must be treated
as an overdue backup.

Manual creation:

1. Sign in as an owner and open **Backup and Recovery**.
2. Confirm database identity, branch, destination, storage availability, and
   last verified backup.
3. Select **Create Backup** and wait for the verification result.
4. Do not treat a file's presence alone as success. Confirm the result reports
   verified integrity and checksum.
5. If the secondary destination is unavailable, restore it before relying on
   that copy; the verified local primary is retained.

Do not expose backup directories through static web routes or copy them to
unprotected shared folders.

## Retention, destinations, and data protection

The local destination is required. An owner may configure an external-drive
destination and optional secondary destination. If an external or secondary
destination is disconnected, the local verified backup remains intact and a
warning is shown. Avoid storing both copies on the same physical disk when
protecting against disk failure.

The AES-256-GCM encryption key is generated with the operating-system
cryptographic random source. Local key material is wrapped with DPAPI for the
authorized Windows user and is not portable by itself. Keep the one-time
recovery key in the owner's approved password vault or other approved offline
secure storage, separate from the computer and backup drive. Do not store it in
email, ordinary notes, or alongside the encrypted files. If the recovery key
is lost and the DPAPI key store is unavailable, the encrypted backups cannot be
decrypted.

On a new Windows installation, install the same application and Python
requirements, authenticate as the owner in the selected backup, and use the
portable recovery command below. It validates the recovery key and restores a
DPAPI-protected copy for the current Windows user. Backups and keys are still
sensitive data: use BitLocker or equivalent approved full-disk encryption for
computers/removable drives and protect backup folders and Task Scheduler
credentials with existing Windows controls. This software does not change file
ownership or permissions. Owner/device credentials, environment secrets,
sync tokens, and encryption recovery keys are handled separately and are never
stored in ordinary manifests.

## Restore and synchronization recovery

Restore is owner-authorized and requires reauthentication plus explicit
confirmation. The procedure checks the checksum, schema compatibility,
database/branch/environment identity, creates and verifies a pre-restore safety
backup, stages the candidate, and checks integrity, foreign keys and financial
reconciliation before controlled replacement. Failed replacement attempts roll
back to the pre-restore database. The recovery operation is recorded in the
durable backup control/audit store.

An accepted older branch snapshot must not silently overwrite newer central
history. Before normal work resumes, recovery reconciliation compares branch
identity, device identity, acknowledged event identifiers and digests, pending
outbox events, transfer state, and central watermarks. Conflicts are not
resolved with last-write-wins. A restored branch is held in recovery-required
mode until an authorized reconciliation and resume operation succeeds.

Current safe restore procedure for an existing, readable target:

1. Stop the affected branch API and synchronization worker. For central
   recovery, stop central API and synchronization processing.
2. Preserve the affected machine and any suspect database; do not overwrite
   it. Sign in using the normal authorized Windows account.
3. Rehearse the selected backup and review its identity, timestamp, and
   financial checks. Confirm the backup belongs to the exact target database
   and branch.
4. Use the owner-only restore flow, reauthenticate, review the data-loss
   window, and provide its exact confirmation. The workflow creates the
   pre-restore safety backup before replacement.
5. Keep normal writes and synchronization stopped. Run the authorized
   synchronization reconciliation/resume procedure; investigate any pending
   event or transfer discrepancy rather than forcing it through.
6. Confirm the recovery marker is cleared only after reconciliation; then
   restart services and verify owner login, inventory, accounting and
   transfers.

### Replacement computer or missing/corrupt target

The portable CLI can recover an encrypted backup without reading the original
database. First install the application and its pinned Python requirements on
the replacement computer, provision its required non-secret branch/central
configuration, and locate the matching encrypted file and adjacent manifest.
Use the identity, branch, environment, schema version, and backup timestamp
shown in that manifest; do not infer them from the new computer's path.

```powershell
Set-Location 'C:\path\to\UtilityStoreSystem\backend'
.\venv\Scripts\python.exe -B backup_manager.py recover `
  --backup 'E:\CheemaBackups\matching-file.db.enc' `
  --target 'C:\CheemaData\store-recovered.db' `
  --database-identity '<exact manifest identity>' --branch PF --environment original
```

The command prompts for the owner credentials stored in that backup and the
offline recovery key without echoing either. It verifies the checksum,
authenticated encryption, attachment hashes, schema, identity, foreign keys,
financial reconciliation, and owner authentication before writing a staged
target. The exact confirmation phrase is required. A demo/original or
cross-branch mismatch is rejected. It will not replace a valid database.

For a corrupt existing target, stop the branch/central API and synchronization
worker, preserve the computer and database/WAL/SHM files, and use
`--replace-corrupt --services-stopped` only after verifying the exact identity.
The corrupt target is renamed to a timestamped quarantine file and preserved;
the flag is an explicit operator assertion that services are stopped. If the
target is absent, do not provide those flags. Legacy v1 plaintext backups
require the explicit `--allow-legacy-plaintext` flag and should be treated as
sensitive.

Portable restore ends in `RESTORED_RECOVERY_REQUIRED`. Startup, normal writes,
and synchronization remain blocked. Configure the matching central database
and other branch databases, then run `authorize-resume` as owner to reconcile
event identifiers/digests, device/branch ownership, acknowledged watermarks,
pending outbox events, and transfers. A reconciliation conflict is a stop
condition; never force it through or choose a financial history by timestamp.
For central recovery, reconcile all branch databases before resuming the
central receiver. After an approved resume, verify balances and in-transit
transfers before reopening operations.

The backup includes database-resident records, including catalogue, inventory
and stock movements, employees, sales, payment verification, suppliers,
purchases, journals, expenses, payroll, closings, Chakki production, customer
grinding/Udhaar, transfers, device enrollment, and synchronization outbox and
acknowledgement state. Receipt and closing attachments are SQLite BLOBs and
their SHA-256 checksums are verified on backup and restore. No application
upload directory or external document store is currently used.

The application has no file-based business settings store. Database identity,
branch, environment, and backup retention policy are recorded in the encrypted
backup manifest. Backup destination paths, Windows Task Scheduler credentials,
owner/device credentials, URLs, sync tokens, and other environment secrets
must be re-provisioned separately in the approved secure configuration store;
they are not included in ordinary manifests. Reconfigure and verify the local
and external destinations and install a new task after replacement. The
separate BackupControl database holds prior backup history and rehearsal/audit
metadata; keep it protected when available. It is not required to decrypt a
backup, and the portable restore records a new recovery audit entry.

The POS retains an unsubmitted/retryable operation in the originating
browser's `localStorage` until the server confirms the operation. This is not a
committed sale and is not included in a SQLite backup. If that browser device
is damaged, preserve its browser profile and have the owner reconcile the
pending operation against invoices and the branch database before clearing
browser data. Do not copy unrelated personal files or share browser profiles.

### Branch computer failure

Stop the affected branch API and synchronization worker. Preserve the branch
database, its `-wal`/`-shm` companions, device configuration, attachments, and
any available external backup media. Do not enroll a replacement device as a
new branch or generate a new identity to bypass recovery. If the branch
database is readable, restore only to the same identity after rehearsal and
pre-restore backup, then compare its outbox and acknowledged event digests,
transfers in transit, and central watermarks before resuming. For a missing or
corrupt target, use the portable procedure above and leave the recovery gate in
place until reconciliation succeeds. If the key, identity manifest, owner
credentials, or required central history is unavailable, stop and escalate to
the authorized owner/operator; do not create a new branch identity.

### Central service failure

Stop the central API and event receiver; branch-local operations may continue
under their existing authoritative-writer design. Do not reset device leases,
replace the central database with an empty database, or re-enroll branches to
make the portal appear healthy. Preserve the central control store, central
database, and configuration. If the central database remains readable, rehearse
and restore only a backup with the exact central identity, then reconcile
received event IDs/digests, all branch watermarks, pending uploads, and
transfers before accepting new synchronization. If it is missing or
unreadable, use the portable procedure and require all configured branches for
reconciliation. Reinitialize/re-enroll is not a safe substitute.

## Startup and branch setup

Use the existing normal-user startup procedures documented in the project
README and Step 19.4. No new central service, public endpoint, or remote
financial-write operation is introduced here.

For each branch and the central service:

1. Set the database path and branch/central identity using the existing
   application configuration.
2. Before creating backups, use the owner-only Backup and Recovery page to
   initialize encryption. Re-enter the one-time recovery key and confirm it is
   stored outside the computer. For command-line setup use
   `backup_manager.py key-init --database "<database path>"`; on a legacy
   database without an owner account, use `--bootstrap-legacy` and type the
   displayed identity phrase. Existing databases with an owner require owner
   reauthentication. Do not run migration commands until their required
   verified encrypted pre-migration backup is available.
3. Set the backup destination and retention environment values above, if
   defaults are not appropriate.
4. Configure and run the Windows Task Scheduler task as the normal authorized
   user.
5. Create a manual backup and verify checksum, integrity, identity, encrypted
   status, and secondary-destination result in the owner-only page.
6. Perform periodic recovery rehearsals only against isolated test databases.

Do not publish development servers, configure router port forwarding, or share
SQLite files over the network.

## Verification results

### Automated tests

| Check | Result |
|---|---|
| Complete backend regression suite | 117 passed, 0 failures |
| Dedicated backup/recovery suite | 22 passed, 0 failures |
| Frontend unit tests | 12 passed (8 existing plus 4 backup-interface cases) |
| Frontend production build | Passed; 2,922 modules transformed |
| Frontend lint | Exited successfully with existing project warnings |
| Backup browser regression | Passed in isolated Playwright session; details below |
| Browser regression script syntax | Passed with `node --check` |
| PowerShell scheduler script | Parsed and previewed; no task installed |

All automated backend scenarios used disposable databases and control/data
directories. Coverage includes AES-GCM encryption/decryption, wrong-key and
tamper rejection, interrupted encryption/restore, legacy DPAPI key-file
compatibility, long Windows key-store paths, portable recovery of missing and
corrupt targets, wrong branch and demo/original rejection, owner-only access,
attachments, integrity/foreign-key checks, financial reconciliation, pending
outbox and lost acknowledgements, restore gates, duplicate-safe synchronization,
retention, and rollback.

External destination failures were simulated for an absent destination,
read-only destination, destination unavailable during a backup, insufficient
storage, interrupted copy, and corrupted secondary copy. In each tested
failure case the verified local primary remained available and the secondary
failure was reported distinctly. No physical USB drive was disconnected or
damaged for this test.

The headless `scheduled` CLI was executed by the dedicated suite against an
isolated database and destination; it created and verified a backup without a
browser. The PowerShell Task Scheduler script passed parsing and a preview
against an isolated database. The preview confirmed normal-user execution,
overlap prevention, missed-run handling, and no task installation. A real
scheduled task was deliberately not installed.

The replacement-recovery integration test used a separate temporary target
and verified nonzero customer receivable and deposit balances, supplier
payables, payroll liabilities, inventory quantity and carrying value,
journals, stock/funds in transit, pending outbox deliveries, both pending
transfer histories, device identity, and a receipt attachment. The complete
ledger/inventory state and attachment bytes matched before and after recovery;
financial reconciliation passed and the restored target remained
`RECOVERY_REQUIRED`. This was a simulated replacement-directory rehearsal,
not a physical replacement computer.

### Browser and responsive checks

An isolated demo database was used in the integrated Playwright browser. The
owner signed in, initialized and confirmed the offline recovery key, created an
encrypted backup, saw the verified-success response and backup-history row,
and completed a recovery rehearsal. The rehearsal reported **656 ms** on the
approximately 1.1 MB fixture. At a 390 px viewport the page had no horizontal
overflow. These are fixture measurements, not production recovery-time
guarantees. The standalone CDP browser script was syntax-checked; the
interactive browser regression was run through the integrated Playwright
session.

No live business database was used for browser testing. No physical
multi-computer recovery or external-drive failure test was performed.

### Working-database preservation

Both working databases were checked read-only:

| Database | Environment | Schema | Tables | Integrity | Foreign keys | Financial reconciliation |
|---|---|---:|---:|---|---:|---|
| `store.db` | Original | 23 | 91 | `ok` | 0 | Match; 3 branches, 33 checks |
| `store_demo.db` | Demo | 23 | 91 | `ok` | 0 | Match; 3 branches, 33 checks |

The check also confirmed each file's size and modification timestamp were
unchanged. No migration, restore, business-data write, or fictional
transaction was applied to either database. Existing backups were not deleted
or overwritten. No new backup of either working database was created for this
verification; all backup/restore executions used isolated fixtures. Previously
verified working-database backup details remain documented in
[STEP_19_3_BRANCH_TRANSFERS.md](./STEP_19_3_BRANCH_TRANSFERS.md) and were not
reverified here.

### Rehearsal limitations

The 656 ms UI rehearsal used a small isolated fixture. The separate
portfolio-recovery test exercised the listed nonzero balances and pending
state, but both tests used isolated databases, not a full production database
or physical replacement computer. No production recovery time or guaranteed
recovery point has been measured.

The effective recovery point is the timestamp of the last verified backup.
The default schedule is daily, but until an owner configures a destination,
installs and verifies the scheduled task, and confirms successful runs, there
is no guaranteed production data-loss window. Offline writes and unsynchronized
outbox events must be reconciled separately; pending POS retry state in browser
`localStorage` is not part of the SQLite backup.

## Manual owner testing guide

1. On an isolated demo database only, configure a destination and confirmed
   offline recovery key, then create a backup during normal database activity.
2. Confirm the owner page shows the verified checksum, identity, branch,
   timestamp, size, destination, integrity and foreign-key status.
3. Configure an optional secondary drive and, in a planned manual test,
   disconnect it during a backup. Confirm the verified primary remains intact
   and the secondary warning is visible.
4. Rehearse a matching backup on an isolated target; verify attachment hashes,
   inventory/carrying values, journals, customer receivables, supplier
   payables, payroll liabilities, customer deposits, inter-branch clearing,
   pending synchronization events, transfer state, and the recovery gate.
5. Test missing/corrupt target recovery with an isolated replacement directory.
   Do not resume writes or synchronization until the authorized reconciliation
   succeeds.
6. Attempt wrong-branch and demo/original restores on isolated fixtures and
   confirm each is rejected.
7. Confirm a cashier account cannot view backup status or invoke owner-only
   backup/recovery routes.
8. Never test restore, corruption handling, or retention deletion on either
   working database.

## Emergency recovery checklist

- Stop affected application and synchronization services; do not continue
  writes to a suspected damaged database.
- Preserve the failed computer, database files, WAL/SHM companions, and
  external media. Do not delete, rename, or overwrite them.
- Contact the authorized owner/operator and record the affected branch,
  incident time, last confirmed sync, and pending transfer state.
- Identify the latest **verified** backup with matching database identity;
  confirm the separate destination and required configuration/attachments.
- For an intact target, use the authorized staged restore and create the
  pre-restore safety backup. For a missing or unreadable target, follow the
  portable recovery procedure on a replacement target with the exact identity;
  do not manually copy over a working database.
- Reconcile pending/acknowledged synchronization events and transfers before
  enabling writes. Do not resolve financial conflicts by choosing the newest
  timestamp.
- Verify integrity, foreign keys, inventory and financial reconciliation,
  owner login, and transfer status. Record the outcome and only then resume
  services.

## Remaining limitations

- Production backup operation is **not configured or verified**: no owner has
  selected/validated real destinations, confirmed recovery keys for each
  production database, or installed and verified scheduled jobs.
- The Task Scheduler installer was preview-tested only. Actual task
  registration, unattended execution, and missed-run recovery remain an
  owner-operated manual step; no task was installed without approval.
- External-drive tests were simulated. Physical USB media, disconnection under
  load, and physical replacement-computer recovery still require manual
  testing.
- The replacement workflow has been rehearsed only with isolated databases.
  Recovery time for the full business dataset, full cross-device reconciliation,
  and a guaranteed recovery-point objective are not established.
- Database attachments are BLOBs and are included. No separate application
  upload/document directory was found. Browser-local POS retry data and
  credentials/device secrets are handled separately and are not in the backup.
- Windows DPAPI protects local keys for the current Windows user. The offline
  recovery key must be securely retained by the owner; loss of both key paths
  makes encrypted backups unrecoverable.
- The frontend test runner had not been removed: previous documentation used
  Node's built-in runner directly, and two test files supplied the earlier
  eight tests. `npm test` is now configured and runs those plus four backup
  interface tests.
- Public deployment and physical multi-device testing remain out of scope.
  Passing automated tests does not establish production readiness.
