"""Owner-authorized hardware audit actions without device-specific commands."""
from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator

from auth import activity, authorize


class ManualDrawerOpening(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=200)

    @field_validator("reason", mode="before")
    @classmethod
    def strip_reason(cls, value):
        return value.strip() if isinstance(value, str) else value


def register_hardware_routes(app, inventory_branch, current_employee, require_schema):
    @app.post("/hardware/drawer-openings/manual")
    def record_manual_drawer_opening(data: ManualDrawerOpening,
                                     branch=Depends(inventory_branch),
                                     _actor=Depends(current_employee),
                                     db=Depends(require_schema)):
        actor = authorize(db, "employees")
        activity(db, "CASH_DRAWER_MANUAL_OPEN_RECORDED", branch=branch.id,
                 after={"reason": data.reason, "hardware_command_sent": False})
        db.commit()
        return {"message": "Manual drawer opening recorded. This application did not open the drawer."}
