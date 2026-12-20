"""Shared meeting data, tool responses and offline doubles for agent runtime tests."""

from datetime import datetime
from unittest.mock import AsyncMock
from uuid import uuid4
from zoneinfo import ZoneInfo

from mcp.types import Tool

from app.agent.demo import DemoProvider
from app.agent.runtime import Agent
from app.agent.turn import Turn
from app.schemas import INPUTS

ACTOR = uuid4()
ZONE = "Asia/Kolkata"
NOW = datetime(2030, 5, 6, 9, tzinfo=ZoneInfo(ZONE))
RAHUL = {"id": str(uuid4()), "name": "Rahul", "timezone": ZONE}
MEETING = {
    "id": str(uuid4()),
    "organizer_id": str(ACTOR),
    "title": "Meeting",
    "status": "scheduled",
    "version": 4,
    "timezone": ZONE,
    "start_at": "2030-05-07T10:00:00+05:30",
    "end_at": "2030-05-07T10:30:00+05:30",
    "members": [
        {"id": str(ACTOR), "name": "Alice", "role": "organizer"},
        {"id": RAHUL["id"], "name": RAHUL["name"], "role": "required"},
    ],
}
PERSONAL = {**MEETING, "members": MEETING["members"][:1]}
REFERENCE = {"last_appointment_id": MEETING["id"], "last_appointment_version": MEETING["version"]}
BOOK = "Book a meeting tomorrow at 10 AM."
CATALOG = {
    name: Tool(name=name, inputSchema=model.model_json_schema()) for name, model in INPUTS.items()
}


def ok(data):
    return {"ok": True, "data": data, "error": None}


def error(code):
    return {"ok": False, "error": {"code": code, "message": "secret server message"}}


def turn(message, state=None):
    return Turn(message, [], dict(state or {}), NOW, ACTOR, uuid4())


class Stub:
    def __init__(self, *results):
        self.discover = AsyncMock(return_value=CATALOG.copy())
        self.call = AsyncMock(side_effect=results)
        self.record = AsyncMock()

    def agent(self, provider=None):
        return Agent(provider or DemoProvider(), self, self.record)

    @property
    def calls(self):
        return [c.args[0] for c in self.call.await_args_list]

    @property
    def events(self):
        return [c.args[0] for c in self.record.await_args_list]


class Script:
    confirm_writes = True

    def __init__(self, *actions):
        self.choose = AsyncMock(side_effect=actions)
