"""Messages staff send to the owner from the voice helper. The helper has no other power on the server."""
import json
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from api_errors import ApiError
from auth import account_branches, activity, authorize

SENT, SEEN = "VOICE_MESSAGE", "VOICE_MESSAGE_DONE"


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=300)] = Field()


def owner_only(db):
    actor = authorize(db, "browse")
    if actor["role"] != "OWNER":
        raise ApiError(403, "Permission denied", "permission_denied", "You do not have permission for this action.")
    return actor


def register_voice(app, inventory_branch, require_schema, current_employee):
    @app.post("/voice/messages", status_code=201)
    def send(body: Message, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor, connection, key = authorize(db, "browse"), db.connection(), str(body.operation_id)
        if connection.exec_driver_sql("SELECT 1 FROM employee_activity WHERE operation_id=? AND employee_id=? AND action=?",
                                      (key, actor["id"], SENT)).first():
            return {"message": "Sent"}
        recent = connection.exec_driver_sql("""SELECT count(*) FROM employee_activity WHERE employee_id=? AND action=?
            AND created_at>datetime('now','-1 hour')""", (actor["id"], SENT)).scalar_one()
        if recent >= 20:
            raise ApiError(429, "Too many messages", "too_many_messages", "Too many messages. Please try again later.")
        activity(db, SENT, branch=branch.id, after={"message": body.message}, operation=key)
        db.commit()
        return {"message": "Sent"}

    @app.get("/voice/messages")
    def waiting(_actor=Depends(current_employee), db=Depends(require_schema)):
        actor, connection = owner_only(db), db.connection()
        ids = [branch["id"] for branch in account_branches(connection, actor["id"])]
        rows = connection.exec_driver_sql(f"""SELECT a.id,a.after_values,a.created_at,e.full_name,b.name branch
            FROM employee_activity a JOIN employees e ON e.id=a.employee_id JOIN branches b ON b.id=a.branch_id
            WHERE a.action=? AND a.branch_id IN ({','.join('?' for _ in ids) or 'NULL'}) AND NOT EXISTS (
                SELECT 1 FROM employee_activity d WHERE d.action=? AND d.branch_id=a.branch_id AND d.record=CAST(a.id AS TEXT))
            ORDER BY a.id DESC LIMIT 20""", (SENT, *ids, SEEN)).mappings()
        return [{"id": r["id"], "message": json.loads(r["after_values"])["message"], "from": r["full_name"],
                 "branch": r["branch"], "created_at": r["created_at"].replace(" ", "T") + "Z"} for r in rows]

    @app.post("/voice/messages/{message_id}/done")
    def done(message_id: int, _actor=Depends(current_employee), db=Depends(require_schema)):
        actor, connection = owner_only(db), db.connection()
        ids = {branch["id"] for branch in account_branches(connection, actor["id"])}
        found = connection.exec_driver_sql("SELECT branch_id FROM employee_activity WHERE id=? AND action=?", (message_id, SENT)).first()
        if found is None or found[0] not in ids:
            raise ApiError(404, "Message not found", "message_not_found", "This message was not found.")
        if not connection.exec_driver_sql("SELECT 1 FROM employee_activity WHERE action=? AND branch_id=? AND record=?",
                                          (SEEN, found[0], str(message_id))).first():
            activity(db, SEEN, message_id, found[0])
            db.commit()
        return {"message": "Done"}
