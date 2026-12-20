export function canCreateBackup(status) {
  return status?.encryption?.ready === true;
}
export function backupNeedsAttention(status) {
  return Boolean(status && (status.overdue || status.last_failed_backup || !status.primary_available
    || status.corrupted_backups?.length || status.secondary_backup_problem || status.insufficient_storage
    || status.latest_recovery_rehearsal?.status === "FAILED"));
}

export function backupCreatedMessage(result) {
  if (result?.encrypted !== true || result?.integrity_check !== "ok"
      || result?.foreign_key_violations !== 0) {
    return "Backup verification is incomplete. Do not rely on this backup.";
  }
  if (result.secondary_status === "SUCCESS") {
    return "Encrypted primary and secondary backups verified. / دونوں بیک اپ کی تصدیق ہو گئی۔";
  }
  if (["UNAVAILABLE", "FAILED", "CORRUPTED"].includes(result.secondary_status)) {
    return "Encrypted primary backup verified; secondary copy failed. The primary is preserved.";
  }
  return "Encrypted backup verified. / خفیہ بیک اپ کی تصدیق ہو گئی۔";
}
