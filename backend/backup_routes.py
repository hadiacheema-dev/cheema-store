from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse

from api_errors import ApiError
from backup_manager import BackupError, BackupManager


class BackupSettingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    primary_directory: str = Field(min_length=1, max_length=1024)
    secondary_directory: str | None = Field(default=None, max_length=1024)
    interval_minutes: int = Field(default=1440, ge=60, le=10080)
    daily_days: int = Field(default=30, ge=1, le=3650)
    weekly_weeks: int = Field(default=12, ge=1, le=520)
    monthly_months: int = Field(default=12, ge=1, le=120)


class EncryptionSetupInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class RecoveryKeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recovery_key: str = Field(min_length=64, max_length=64)


class RecoveryKeyImportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backup_id: str = Field(min_length=32, max_length=32)
    recovery_key: str = Field(min_length=64, max_length=64)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


def _owner(actor):
    if actor.get("role") != "OWNER" or not actor.get("active", True):
        raise HTTPException(403, "OWNER_PERMISSION_REQUIRED")


def _translate(error):
    raise ApiError(503, "Backup operation failed", error.code,
                   "The backup or recovery operation could not be completed. Contact the owner.")


def register_backup_routes(app, require_schema, current_employee, database_path):
    def manager():
        return BackupManager(database_path)

    @app.get("/owner/backups")
    def backup_status(actor=Depends(current_employee), _db=Depends(require_schema)):
        _owner(actor)
        try:
            return manager().status(verify_files=True)
        except BackupError as error:
            _translate(error)

    @app.put("/owner/backups/settings")
    def save_backup_settings(settings: BackupSettingsInput, actor=Depends(current_employee),
                             _db=Depends(require_schema)):
        _owner(actor)
        try:
            return manager().update_settings(**settings.model_dump())
        except BackupError as error:
            _translate(error)

    @app.post("/owner/backups")
    def create_owner_backup(actor=Depends(current_employee), _db=Depends(require_schema)):
        _owner(actor)
        try:
            return manager().create_backup()
        except BackupError as error:
            _translate(error)

    @app.post("/owner/backups/encryption/setup")
    def setup_backup_encryption(credentials: EncryptionSetupInput, actor=Depends(current_employee),
                                _db=Depends(require_schema)):
        _owner(actor)
        try:
            result = manager().setup_encryption(username=credentials.username, password=credentials.password)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except BackupError as error:
            _translate(error)

    @app.post("/owner/backups/encryption/confirm")
    def confirm_backup_encryption(key: RecoveryKeyInput, actor=Depends(current_employee),
                                  _db=Depends(require_schema)):
        _owner(actor)
        try:
            result = manager().confirm_recovery_key(key.recovery_key)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except BackupError as error:
            _translate(error)

    @app.post("/owner/backups/encryption/reset")
    def reset_backup_encryption(credentials: EncryptionSetupInput, actor=Depends(current_employee),
                                _db=Depends(require_schema)):
        _owner(actor)
        try:
            return manager().reset_pending_encryption(
                username=credentials.username, password=credentials.password)
        except BackupError as error:
            _translate(error)

    @app.post("/owner/backups/encryption/import")
    def import_backup_encryption_key(key: RecoveryKeyImportInput, actor=Depends(current_employee),
                                     _db=Depends(require_schema)):
        _owner(actor)
        try:
            result = manager().import_recovery_key(
                key.backup_id, key.recovery_key, username=key.username, password=key.password)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except BackupError as error:
            _translate(error)

    @app.post("/owner/backups/{backup_id}/rehearse")
    def rehearse_owner_restore(backup_id: str, actor=Depends(current_employee),
                               _db=Depends(require_schema)):
        _owner(actor)
        if len(backup_id) != 32 or any(char not in "0123456789abcdef" for char in backup_id):
            raise HTTPException(404, "BACKUP_NOT_FOUND")
        try:
            return manager().rehearse_restore(backup_id)
        except BackupError as error:
            _translate(error)
