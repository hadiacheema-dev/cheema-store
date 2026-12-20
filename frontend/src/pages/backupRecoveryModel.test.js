import assert from "node:assert/strict";
import test from "node:test";
import { backupCreatedMessage, canCreateBackup, backupNeedsAttention } from "./backupRecoveryModel.js";

test("each backup failure stays visible, including a failed recovery rehearsal alone", () => {
  const good={primary_available:true,corrupted_backups:[]};
  assert.equal(backupNeedsAttention(good),false);
  for(const issue of [{overdue:true},{last_failed_backup:{}},{primary_available:false},{corrupted_backups:[{}]},
    {secondary_backup_problem:true},{insufficient_storage:true},{latest_recovery_rehearsal:{status:"FAILED"}}]){
    assert.equal(backupNeedsAttention({...good,...issue}),true);
  }
});

test("backup creation remains disabled until encryption key recovery is confirmed", () => {
  assert.equal(canCreateBackup({ encryption: { ready: false } }), false);
  assert.equal(canCreateBackup({ encryption: { ready: true } }), true);
});

test("backup feedback requires verified encryption, integrity, and foreign keys", () => {
  assert.match(backupCreatedMessage({ integrity_check: "ok", foreign_key_violations: 0 }), /incomplete/i);
});

test("secondary destination failure is reported as partial success", () => {
  const message = backupCreatedMessage({
    encrypted: true, integrity_check: "ok", foreign_key_violations: 0,
    secondary_status: "UNAVAILABLE",
  });
  assert.match(message, /primary backup verified/i);
  assert.match(message, /secondary copy failed/i);
});

test("successful verified secondary copy is reported", () => {
  const message = backupCreatedMessage({
    encrypted: true, integrity_check: "ok", foreign_key_violations: 0,
    secondary_status: "SUCCESS",
  });
  assert.match(message, /primary and secondary backups verified/i);
});
