"""Bounded plan → validate → execute → observe loop shared by both providers."""

import asyncio
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from time import monotonic
from typing import Protocol
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from jsonschema import Draft202012Validator
from mcp.types import Tool
from pydantic import ValidationError
from referencing import Registry

from app.agent.client import RemoteTools, ToolUnavailable
from app.agent.demo import DemoProvider
from app.agent.providers import (
    QUESTIONS,
    Action,
    Data,
    InvalidDecision,
    LiveProvider,
    Provider,
    Turn,
)
from app.agent.replies import ERRORS, preview, render
from app.schemas import INPUTS, MUTATIONS, OUTPUTS, Result

MAX_STEPS = 8
MAX_CALLS = 10
TOOL_TIMEOUT = 10
Record = Callable[[Data], Awaitable[None]]


class Tools(Protocol):
    async def discover(self) -> dict[str, Tool]: ...

    async def call(self, action: Action) -> Data: ...


class UnknownOutcome(Exception):
    """The API must complete the turn as unknown and return its reconciliation ID."""


class Rejected(Exception):
    def __init__(self, code: str):
        self.code = code if code in ERRORS else "invalid"


def _validate(action: Action, tools: dict[str, Tool]) -> Action:
    if action.name not in tools:
        raise Rejected("invalid")
    # Never resolve remote schema references. The local contract also applies.
    schema = tools[action.name].inputSchema
    if not Draft202012Validator(schema, registry=Registry()).is_valid(action.arguments):
        raise Rejected("validation")
    try:
        validated = INPUTS[action.name].model_validate(action.arguments)
    except ValidationError as exc:
        raise Rejected("validation") from exc
    return Action(action.name, validated.model_dump(mode="json", exclude_unset=True))


def _matches_change(action: Action, data: Data, actor: UUID | None) -> bool:
    """Check the committed snapshot against the requested transition."""
    args = action.arguments
    status = "cancelled" if action.name == "cancel_appointment" else "scheduled"
    members: dict[str, str] = {m["id"]: m["role"] for m in data["members"]}
    if data["organizer_id"] != str(actor) or members.get(str(actor)) != "organizer":
        return False
    if data["status"] != status:
        return False
    if "expected_version" in args and data["version"] != args["expected_version"] + 1:
        return False
    if "start_at" in args:
        if data["timezone"] != args["timezone"]:
            return False
        for key in ("start_at", "end_at"):
            if datetime.fromisoformat(data[key]) != datetime.fromisoformat(args[key]):
                return False
    if action.name == "book_appointment":
        expected = dict.fromkeys(args.get("member_ids", []), "required")
        expected[str(actor)] = "organizer"
        return data["title"] == args["title"].strip() and members == expected
    if action.name == "remove_meeting_member":
        return args["user_id"] not in members
    if "user_id" in args:
        role: str = args.get("role", "required")
        return members.get(args["user_id"]) == role
    return True


def _verified(action: Action, raw: Data, actor: UUID | None) -> Data:
    try:
        result = Result.model_validate(raw, strict=True)
        if not result.ok:
            if not result.error or result.error.code == "unavailable":
                raise ToolUnavailable
            raise Rejected(result.error.code)
        if result.error:
            raise ToolUnavailable
        data = OUTPUTS[action.name].model_validate(result.data).model_dump(mode="json")
        if "id" in data:
            ZoneInfo(data["timezone"])
            if data["id"] != action.arguments.get("appointment_id", data["id"]):
                raise ToolUnavailable
            if action.name in MUTATIONS and not _matches_change(action, data, actor):
                raise ToolUnavailable
        return data
    except (ValidationError, ZoneInfoNotFoundError, ValueError) as exc:
        raise ToolUnavailable from exc


def _known_target(turn: Turn, target: object) -> bool:
    # An ID in a model's arguments, prior prose or an untrusted title is insufficient.
    return isinstance(target, str) and (
        target == turn.state.get("last_appointment_id")
        or bool(re.search(r"\b" + re.escape(target) + r"\b", turn.message, re.IGNORECASE))
    )


class Agent:
    def __init__(self, provider: Provider, client: Tools, record: Record):
        self.provider = provider
        self.client = client
        self.record = record
        self.tools: dict[str, Tool] = {}
        self.calls = 0

    async def _log(
        self, tool: str, status: str, summary: str, start: float, **details: object
    ) -> None:
        await self.record(
            {
                "tool": tool,
                "status": status,
                "summary": summary,
                "duration_ms": int(1000 * (monotonic() - start)),
                **details,
            }
        )

    async def _attempt[T](self, name: str, task: Callable[[], Awaitable[T]], timeout: int) -> T:
        # Only for idempotent requests. Mutations use explicit reconciliation below.
        for attempt in range(2):
            start = monotonic()
            try:
                async with asyncio.timeout(timeout):
                    return await task()
            except (ToolUnavailable, TimeoutError, httpx.HTTPError) as exc:
                retryable = not isinstance(exc, httpx.HTTPStatusError) or (
                    exc.response.status_code == 429 or exc.response.status_code >= 500
                )
                if attempt or not retryable:
                    raise Rejected("provider" if name == "model" else "unavailable") from exc
                await self._log(name, "retry", "Retrying a transient request failure", start)
                await asyncio.sleep(0.1)
        raise AssertionError("unreachable")

    async def _invoke(self, action: Action, actor: UUID | None = None) -> Data:
        if self.calls >= MAX_CALLS:
            raise Rejected("limit")
        self.calls += 1
        name = action.name
        write = name in MUTATIONS
        start = monotonic()
        arguments = {
            k: v
            for k, v in action.arguments.items()
            if k in {"appointment_id", "operation_id", "expected_version", "role"}
        }
        if write:
            await self._log(
                name, "running", "Submitting authorized change", start, arguments=arguments
            )
        try:
            async with asyncio.timeout(TOOL_TIMEOUT):
                data = _verified(action, await self.client.call(action), actor)
        except Rejected as exc:
            await self._log(
                name,
                "rejected",
                "Scheduling rule rejected request",
                start,
                arguments=arguments,
                error=exc.code,
            )
            raise
        except (TimeoutError, ToolUnavailable) as exc:
            await self._log(
                name,
                "unknown" if write else "failed",
                "No verified result",
                start,
                arguments=arguments,
                error="unavailable",
            )
            raise ToolUnavailable from exc
        result: Data = {k: data[k] for k in ("id", "version", "status", "available") if k in data}
        result.update({k + "_count": len(v) for k, v in data.items() if isinstance(v, list)})
        await self._log(
            name,
            "committed" if write else "ok",
            "Verified MCP result",
            start,
            arguments=arguments,
            result=result,
        )
        return data

    async def _read_validated(self, action: Action) -> Data:
        return await self._attempt(action.name, lambda: self._invoke(action), TOOL_TIMEOUT + 1)

    async def _read(self, action: Action) -> Data:
        return await self._read_validated(_validate(action, self.tools))

    async def _commit(self, turn: Turn, action: Action) -> str:
        # Never let a model choose the idempotency key. A tool timeout is not a rollback.
        key = {"operation_id": str(uuid5(turn.turn_id, "mutation"))}
        call = _validate(Action(action.name, {**action.arguments, **key}), self.tools)
        if self.calls + 2 > MAX_CALLS:
            raise Rejected("limit")
        try:
            data = await self._invoke(call, turn.actor_id)
        except ToolUnavailable:
            try:
                operation = await self._read(Action("get_operation_status", key))
                if operation["tool"] != call.name:
                    raise ToolUnavailable
                data = _verified(call, {"ok": True, "data": operation["result"]}, turn.actor_id)
            except (Rejected, ToolUnavailable) as exc:
                raise UnknownOutcome(key["operation_id"]) from exc
            await self._log(
                action.name,
                "committed",
                "Verified committed operation after retryable failure",
                monotonic(),
                arguments=key,
                result={"id": data["id"], "version": data["version"]},
            )
        turn.state["last_appointment_id"] = data["id"]
        return render(action, data)

    async def _clarify(self, turn: Turn, topic: str, start: float) -> str:
        # A failed search or incomplete new request must not silently retarget the
        # next short command to a previous meeting.
        turn.state.pop("last_appointment_id", None)
        if topic not in {"date_time", "clock_period", "time_zone"}:
            turn.state.pop("booking_draft", None)
            turn.state.pop("move_draft", None)
        turn.state["clarification"] = topic
        await self._log("clarify", "pending", "Requesting missing information", start, topic=topic)
        return QUESTIONS[topic]

    async def _check_booking(self, turn: Turn, args: Data, ids: list[str]) -> str | None:
        """A planner may skip availability or check a different time or guest list."""
        window = {k: args[k] for k in ("start_at", "end_at", "timezone")}
        check = Action("check_availability", {**window, "member_ids": ids})
        for prior, observation in reversed(turn.observations):
            if (
                prior.name == check.name
                and all(prior.arguments[k] == value for k, value in window.items())
                and set(prior.arguments.get("member_ids", [])) == set(ids)
            ):
                slot = observation
                break
        else:
            slot = await self._read(check)
        return None if slot["available"] else render(check, slot)

    async def _propose(self, turn: Turn, action: Action) -> str:
        args = dict(action.arguments)
        names = turn.resolved_users()
        meeting: Data = {}
        if target := args.get("appointment_id"):
            read = Action("get_appointment", {"appointment_id": target})
            meeting = next((data for a, data in turn.observations if a == read), {})
            if not meeting:
                meeting = await self._read(read)
            if meeting["organizer_id"] != str(turn.actor_id):
                raise Rejected("forbidden")
            if meeting["status"] != "scheduled":
                raise Rejected("invalid_state")
            names.update({m["id"]: m["name"] for m in meeting["members"]})
            args["expected_version"] = meeting["version"]
        ids = [args["user_id"]] if "user_id" in args else args.get("member_ids", [])
        if any(user not in names for user in ids):
            return await self._clarify(turn, "member", monotonic())
        if action.name == "book_appointment":
            if conflict := await self._check_booking(turn, args, ids):
                return conflict
        proposal = Action(action.name, args)
        if self.provider.confirm_writes or action.name == "cancel_appointment":
            turn.state["pending_action"] = {
                "name": action.name,
                "arguments": args,
                "expires": turn.now.timestamp() + 300,
            }
            await self._log(action.name, "proposed", "Awaiting explicit confirmation", monotonic())
            return preview(proposal, meeting, names)
        return await self._commit(turn, proposal)

    async def _loop(self, turn: Turn) -> str:
        pending = turn.state.pop("pending_action", None)
        reply = turn.message.lower().strip().removesuffix(".").removesuffix("!")
        yes = reply in {"yes", "confirm", "yes please"} or (
            pending
            and pending["name"] == "cancel_appointment"
            and reply in {"yes cancel it", "yes, cancel it"}
        )
        if pending and reply in {"no", "no thanks", "stop", "never mind", "nevermind"}:
            return "Okay, I won't make that change."
        if yes and (not pending or pending["expires"] < turn.now.timestamp()):
            turn.clear_draft()
            return "There is no active confirmation. Please request the change again."

        start = monotonic()
        discovered = await self._attempt("tools/list", self.client.discover, TOOL_TIMEOUT)
        self.tools = {k: v for k, v in discovered.items() if k in INPUTS and v.name == k}
        offered = {k: v for k, v in self.tools.items() if k != "get_operation_status"}
        await self._log(
            "tools/list", "ok", "Discovered scheduling tools", start, count=len(offered)
        )
        if yes and pending:
            await self._log(
                pending["name"], "confirmed", "User confirmed the saved proposal", start
            )
            return await self._commit(turn, Action(pending["name"], pending["arguments"]))

        for _ in range(MAX_STEPS):
            start = monotonic()
            action = await self._attempt("model", lambda: self.provider.choose(turn, offered), 16)
            if action.name == "clarify":
                topic = action.arguments.get("topic")
                if not isinstance(topic, str) or topic not in QUESTIONS:
                    raise Rejected("invalid")
                return await self._clarify(turn, topic, start)
            if turn.roster_correction and action.name != "book_appointment":
                return await self._clarify(turn, "member", start)
            if action.name == "answer" and turn.observations:
                turn.clear_draft()
                if turn.observations[-1][0].name == "find_users":
                    turn.state.pop("last_appointment_id", None)
                return render(*turn.observations[-1])
            if (
                action.name not in offered
                or {"operation_id", "expected_version"} & action.arguments.keys()
            ):
                raise Rejected("invalid")
            arguments = action.arguments
            if action.name in MUTATIONS:
                arguments = {**arguments, "operation_id": str(uuid5(turn.turn_id, "mutation"))}
            action = _validate(Action(action.name, arguments), self.tools)
            arguments = action.arguments
            if "appointment_id" in arguments and not _known_target(
                turn, arguments["appointment_id"]
            ):
                return await self._clarify(turn, "appointment", start)
            if action.name in {"book_appointment", "check_availability"}:
                turn.state.pop("last_appointment_id", None)
                # "Both of us" may cause the model to include the organizer.
                # They already participate in every availability check and booking.
                if self.provider.confirm_writes and str(turn.actor_id) in arguments.get(
                    "member_ids", []
                ):
                    arguments["member_ids"].remove(str(turn.actor_id))
            await self._log(action.name, "selected", "Selected a discovered scheduling tool", start)
            if action.name == "book_appointment" and self.provider.confirm_writes:
                # A model can lose an invitee between lookup, availability and
                # booking. Give it one planning step within the existing budget.
                resolved = turn.resolved_users().keys() - {str(turn.actor_id)}
                if resolved - set(arguments.get("member_ids", [])):
                    if turn.roster_correction:
                        return await self._clarify(turn, "member", start)
                    turn.roster_correction = tuple(sorted(resolved))
                    await self._log(
                        action.name, "retry", "Proposal omitted a resolved guest", start
                    )
                    continue
                if not resolved and any(a.name == "find_users" for a, _ in turn.observations):
                    return await self._clarify(turn, "member", start)
            if action.name in MUTATIONS:
                turn.clear_draft()
                proposal = Action(
                    action.name, {k: v for k, v in arguments.items() if k != "operation_id"}
                )
                return await self._propose(turn, proposal)
            if action.name == "check_availability":
                if set(action.arguments.get("member_ids", [])) - turn.resolved_users().keys():
                    return await self._clarify(turn, "member", start)
            data = await self._read_validated(action)
            turn.observations.append((action, data))
            if action.name == "list_meeting_members":
                # The roster includes names and roles for everyone. A follow-up
                # directory lookup can only lose information from this answer.
                turn.clear_draft()
                turn.state["last_appointment_id"] = arguments["appointment_id"]
                return render(action, data)
            if action.name == "get_appointment":
                turn.state["last_appointment_id"] = data["id"]
            elif action.name == "list_appointments":
                meetings = data["appointments"]
                first_page = action.arguments.get("offset", 0) == 0
                if len(meetings) == 1 and first_page and action.arguments.get("limit", 25) > 1:
                    turn.state["last_appointment_id"] = meetings[0]["id"]
                else:
                    turn.state.pop("last_appointment_id", None)
        raise Rejected("limit")

    async def execute(self, turn: Turn) -> str:
        start = monotonic()
        try:
            return await self._loop(turn)
        except (UnknownOutcome, asyncio.CancelledError):
            turn.state.pop("last_appointment_id", None)
            raise
        except (Rejected, InvalidDecision) as exc:
            turn.state.pop("last_appointment_id", None)
            turn.clear_draft()
            code = exc.code if isinstance(exc, Rejected) else "provider"
            await self._log(
                "agent", "failed", "Stopped without a verified change", start, error=code
            )
            return ERRORS[code]


@asynccontextmanager
async def _provider() -> AsyncIterator[Provider]:
    match os.getenv("LLM_PROVIDER", "demo"):
        case "demo":
            yield DemoProvider()
        case "live":
            async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
                yield LiveProvider(client)
        case _:
            raise ValueError("LLM_PROVIDER must be demo or live")


async def run(
    *,
    message: str,
    history: list[dict[str, str]],
    state: Data,
    timezone: str,
    actor_id: UUID,
    token: str,
    conversation_id: UUID,
    request_id: UUID,
    correlation_id: UUID,
    turn_id: UUID,
    record: Record,
) -> tuple[str, Data]:
    turn = Turn(message, history, state.copy(), datetime.now(ZoneInfo(timezone)), actor_id, turn_id)
    async with (
        _provider() as provider,
        RemoteTools(token, correlation_id, conversation_id) as client,
    ):
        return await Agent(provider, client, record).execute(turn), turn.state
