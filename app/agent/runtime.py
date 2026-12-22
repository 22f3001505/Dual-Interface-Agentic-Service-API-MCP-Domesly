"""Bounded plan → validate → execute → observe loop shared by both providers."""

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from functools import partial
from time import monotonic
from typing import Protocol
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

import httpx
from mcp.types import Tool

from app.agent.calendar_pages import render_calendar_page, take_calendar_page
from app.agent.client import RemoteTools, ToolUnavailable
from app.agent.contracts import Rejected, validate, verified
from app.agent.demo import DemoProvider
from app.agent.focus import clear_focus, select_focus, selected_version
from app.agent.intent import (
    TIME_TOPICS,
    SlotRequest,
    calendar_request,
    cancel_id,
    cancel_request,
    clarify,
    future_request,
    guest_lookup,
    guest_names,
    inspection_request,
    member_request,
    missing_member,
    move_request,
    negated_request,
    plan_move,
    remember_member,
    remember_move,
    resume_member,
    roster_request,
    schedule_request,
)
from app.agent.policy import planner_tools, resolve_guests, validate_choice
from app.agent.providers import MODEL_TIMEOUT, LiveProvider
from app.agent.replies import ERRORS, preview, render
from app.agent.turn import (
    QUESTIONS,
    Action,
    Data,
    InvalidDecision,
    Provider,
    Turn,
    is_approval,
    is_decline,
)
from app.schemas import INPUTS, MUTATIONS

MAX_STEPS = 8
MAX_CALLS = 10
TOOL_TIMEOUT = 10
Record = Callable[[Data], Awaitable[None]]
RecordCommit = Callable[[Data, Data], Awaitable[None]]
Stage = Callable[[Action], Awaitable[None]]


class Tools(Protocol):
    async def discover(self) -> dict[str, Tool]: ...

    async def call(self, action: Action) -> Data: ...


class UnknownOutcome(Exception):
    """The API must complete the turn as unknown and return its reconciliation ID."""


class Agent:
    def __init__(
        self,
        provider: Provider,
        client: Tools,
        record: Record,
        *,
        stage: Stage | None = None,
        record_commit: RecordCommit | None = None,
    ):
        self.provider = provider
        self.client = client
        self.record = record
        self.stage = stage
        self.record_commit = record_commit
        self.tools: dict[str, Tool] = {}
        self.calls = 0

    async def _log(
        self,
        tool: str,
        status: str,
        summary: str,
        start: float,
        *,
        snapshot: Data | None = None,
        **details: object,
    ) -> None:
        event = {
            "tool": tool,
            "status": status,
            "summary": summary,
            "duration_ms": int(1000 * (monotonic() - start)),
            **details,
        }
        # Only the sanitized event can appear in the public run history.
        if snapshot is not None and self.record_commit:
            await self.record_commit(event, snapshot)
        else:
            await self.record(event)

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
                data = verified(action, await self.client.call(action), actor)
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
            snapshot=data if write else None,
            arguments=arguments,
            result=result,
        )
        return data

    async def _read_validated(self, action: Action) -> Data:
        return await self._attempt(action.name, lambda: self._invoke(action), TOOL_TIMEOUT + 1)

    async def _read(self, action: Action) -> Data:
        return await self._read_validated(validate(action, self.tools))

    async def _commit(self, turn: Turn, action: Action) -> str:
        # Never let a model choose the idempotency key. A tool timeout is not a rollback.
        key = {"operation_id": str(uuid5(turn.turn_id, "mutation"))}
        call = validate(Action(action.name, {**action.arguments, **key}), self.tools)
        if self.calls + 2 > MAX_CALLS:
            raise Rejected("limit")
        if self.stage:
            await self.stage(call)
        try:
            data = await self._invoke(call, turn.actor_id)
        except ToolUnavailable:
            try:
                operation = await self._read(Action("get_operation_status", key))
                if operation["tool"] != call.name:
                    raise ToolUnavailable
                data = verified(call, {"ok": True, "data": operation["result"]}, turn.actor_id)
            except (Rejected, ToolUnavailable) as exc:
                raise UnknownOutcome(key["operation_id"]) from exc
            await self._log(
                action.name,
                "committed",
                "Verified committed operation after retryable failure",
                monotonic(),
                snapshot=data,
                arguments=key,
                result={"id": data["id"], "version": data["version"]},
            )
        select_focus(turn.state, data["id"], data["version"])
        return render(action, data)

    async def _meeting(self, turn: Turn, target: str) -> Data:
        read = Action("get_appointment", {"appointment_id": target})
        for action, data in reversed(turn.observations):
            if action == read:
                return data
        return await self._read(read)

    async def _clarify(self, turn: Turn, topic: str, start: float) -> str:
        # A failed search or incomplete new request must not silently retarget the
        # next short command to a previous meeting.
        target = turn.state.get("last_appointment_id")
        version = turn.state.get("last_appointment_version")
        question = QUESTIONS[topic]
        editing = member_request(turn) or missing_member(turn)
        if topic not in {"member", "member_change"} or not editing:
            clear_focus(turn.state)
        if target and editing and topic == "member":
            remember_member(turn, target)
        elif topic not in TIME_TOPICS and topic != "member":
            turn.clear_draft()
        elif slot := schedule_request(turn):
            turn.clear_draft()
            field = "booking_draft" if slot.title is not None else "availability_draft"
            turn.state[field] = slot.draft
            turn.state["schedule_expires"] = slot.expires
        elif target and (move := move_request(turn)):
            current = await self._meeting(turn, target)
            if version is None:
                # An ID-only reference from an older conversation or history
                # lookup needs a visible snapshot before a short time answer.
                question = render(Action("get_appointment"), current) + "\n" + question
            remember_move(turn, move, current)
        elif "move_draft" not in turn.state:
            turn.clear_draft()
        turn.state["clarification"] = topic
        await self._log("clarify", "pending", "Requesting missing information", start, topic=topic)
        return question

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
        return None if slot["available"] else render(check, slot, names=turn.resolved_users())

    async def _propose(self, turn: Turn, action: Action) -> str:
        args = dict(action.arguments)
        names = turn.resolved_users()
        meeting: Data = {}
        needs_review = False
        if target := args.get("appointment_id"):
            meeting = await self._meeting(turn, target)
            if meeting["organizer_id"] != str(turn.actor_id):
                raise Rejected("forbidden")
            if meeting["status"] != "scheduled":
                raise Rejected("invalid_state")
            seen = selected_version(turn.state, target)
            if seen is not None and seen != meeting["version"]:
                raise Rejected("version_conflict")
            # Legacy selections and history-only references have no visible version.
            needs_review = seen is None
            args["expected_version"] = meeting["version"]
            # A preview identifies its target, but only its confirmation authorizes
            # this version. An unrelated meeting's version must never follow it.
            select_focus(turn.state, target)
        ids = [args["user_id"]] if "user_id" in args else args.get("member_ids", [])
        if any(user not in names for user in ids):
            return await self._clarify(turn, "member", monotonic())
        if action.name == "book_appointment":
            if conflict := await self._check_booking(turn, args, ids):
                return conflict
        proposal = Action(action.name, args)
        if (
            self.provider.confirm_writes
            or needs_review
            or turn.resumed_member
            or action.name == "cancel_appointment"
        ):
            turn.state["pending_action"] = {
                "name": action.name,
                "arguments": args,
                "expires": turn.now.timestamp() + 300,
            }
            await self._log(action.name, "proposed", "Awaiting explicit confirmation", monotonic())
            return preview(proposal, meeting, names)
        return await self._commit(turn, proposal)

    def _booking_after_read(self, turn: Turn, slot: SlotRequest | None) -> Action | None:
        if not self.provider.confirm_writes or not slot or not slot.title:
            return None
        prior, result = turn.observations[-1]
        if prior.name != "check_availability" or not result["available"]:
            return None
        guests = turn.resolved_users().keys() - {str(turn.actor_id)}
        if (
            not slot.matches(prior.arguments)
            or set(prior.arguments.get("member_ids", [])) != guests
        ):
            return None
        return Action("book_appointment", {**prior.arguments, "title": slot.title})

    async def _answer(self, turn: Turn, slot: SlotRequest | None, start: float) -> str:
        action, data = turn.observations[-1]
        if action.name == "list_appointments":
            return render_calendar_page(turn, action, data)
        if action.name == "find_users":
            if slot or member_request(turn):
                return await self._clarify(turn, "member", start)
            clear_focus(turn.state)
        if action.name == "check_availability":
            # Planners may check a subset or another window while planning a
            # booking. Never publish that observation as the requested slot.
            resolved = turn.resolved_users().keys() - {str(turn.actor_id)}
            if set(action.arguments.get("member_ids", [])) != resolved:
                return await self._clarify(turn, "member", start)
            if slot and not slot.matches(action.arguments):
                return await self._clarify(turn, "date_time", start)
        turn.clear_draft()
        return render(action, data, names=turn.resolved_users())

    async def _observe(self, turn: Turn, action: Action, *, moving: bool) -> str | None:
        arguments = action.arguments
        data = await self._read_validated(action)
        turn.observations.append((action, data))
        if action.name == "list_meeting_members" or (
            action.name == "get_appointment" and roster_request(turn)
        ):
            # The roster includes names and roles for everyone. A follow-up
            # directory lookup can only lose information from this answer.
            turn.clear_draft()
            select_focus(turn.state, arguments["appointment_id"])
            return render(Action("list_meeting_members", arguments), data)
        if action.name == "get_appointment":
            if moving or member_request(turn) or cancel_request(turn):
                # A planner's internal refresh is not a new snapshot shown to
                # the user. Preserve the originally selected version for edits.
                seen = selected_version(turn.state, data["id"])
                if (
                    not turn.state.get("move_draft")
                    and seen is not None
                    and seen != data["version"]
                ):
                    raise Rejected("version_conflict")
            else:
                select_focus(turn.state, data["id"], data["version"])
        elif action.name == "appointment_history":
            # History is authorized for the requested appointment, but its
            # result contains events only. Preserve the verified request ID.
            select_focus(turn.state, arguments["appointment_id"])
        elif action.name == "list_appointments":
            meetings = data["appointments"]
            if future := future_request(turn):
                meetings = [m for m in meetings if datetime.fromisoformat(m["start_at"]) > turn.now]
                if future == "next":
                    meetings = meetings[:1]
                    data = {"appointments": meetings}
                else:
                    data = {**data, "appointments": meetings}
            first_page = action.arguments.get("offset", 0) == 0 and not arguments.get("cursor")
            if (
                len(meetings) == 1
                and first_page
                and not data.get("next_cursor")
                and action.arguments.get("limit", 25) > 1
            ):
                select_focus(turn.state, meetings[0]["id"], meetings[0]["version"])
            else:
                clear_focus(turn.state)
            if calendar_request(turn):
                return render_calendar_page(turn, action, data)
        if lookup := inspection_request(turn):
            if action.name == lookup.name:
                turn.clear_draft()
                return render(action, data)
        return None

    async def _prepare_change(self, turn: Turn, action: Action, start: float) -> str | None:
        """Allow a single roster correction before proposal. None requests another step."""
        arguments = action.arguments
        if action.name == "book_appointment" and self.provider.confirm_writes:
            # A model can lose an invitee between lookup, availability and
            # booking. Give it one planning step within the existing budget.
            resolved = turn.resolved_users().keys() - {str(turn.actor_id)}
            if resolved - set(arguments.get("member_ids", [])):
                if turn.roster_correction:
                    return await self._clarify(turn, "member", start)
                turn.roster_correction = tuple(sorted(resolved))
                await self._log(action.name, "retry", "Proposal omitted a resolved guest", start)
                return None
            if not resolved and any(a.name == "find_users" for a, _ in turn.observations):
                return await self._clarify(turn, "member", start)
        turn.clear_draft()
        proposal = Action(action.name, {k: v for k, v in arguments.items() if k != "operation_id"})
        return await self._propose(turn, proposal)

    async def _loop(self, turn: Turn) -> str:
        pending = turn.state.pop("pending_action", None)
        if pending and (target := pending["arguments"].get("appointment_id")):
            # Older saved previews could still point at a different selected meeting.
            select_focus(turn.state, target)
        page = take_calendar_page(turn)
        if isinstance(page, str):
            return page
        yes = is_approval(turn.message, pending)
        negative = negated_request(turn.message)
        if pending and (is_decline(turn.message) or negative):
            turn.clear_draft()
            return "Okay, I won't make that change."
        if negative:
            return await self._clarify(turn, "intent", monotonic())
        if yes and (not pending or pending["expires"] <= turn.now.timestamp()):
            turn.clear_draft()
            return "There is no active confirmation. Please request the change again."

        start = monotonic()
        discovered = await self._attempt("tools/list", self.client.discover, TOOL_TIMEOUT)
        self.tools = {k: v for k, v in discovered.items() if k in INPUTS and v.name == k}
        # Keep recovery receipts and the workspace directory out of planner context.
        offered = {
            k: v
            for k, v in self.tools.items()
            if k not in {"get_operation_status", "get_workspace"}
        }
        await self._log(
            "tools/list", "ok", "Discovered scheduling tools", start, count=len(offered)
        )
        if yes and pending:
            await self._log(
                pending["name"], "confirmed", "User confirmed the saved proposal", start
            )
            return await self._commit(turn, Action(pending["name"], pending["arguments"]))

        if page is not None:
            await self._log(page.name, "selected", "Continuing the requested calendar", monotonic())
            return render_calendar_page(turn, page, await self._read(page))

        return await self._plan(turn, offered)

    async def _plan(self, turn: Turn, offered: dict[str, Tool]) -> str:
        start = monotonic()
        resume_member(turn)
        slot = schedule_request(turn)
        if slot and slot.window == clarify("intent"):
            return await self._clarify(turn, "intent", start)
        roster = roster_request(turn)
        lookup = inspection_request(turn)
        if lookup and lookup.name == "clarify":
            return await self._clarify(turn, "appointment", start)
        cancelling = cancel_request(turn)
        editing = member_request(turn)
        if (
            roster or (cancelling and not cancel_id(turn)) or editing or missing_member(turn)
        ) and not turn.state.get("last_appointment_id"):
            return await self._clarify(turn, "appointment", start)
        if missing_member(turn):
            return await self._clarify(turn, "member", start)
        if editing and len(guest_names(editing[2])) > 1:
            return await self._clarify(turn, "member_change", start)
        for _ in range(MAX_STEPS):
            start = monotonic()
            # Bind recognized moves to the selected meeting before model planning.
            action = plan_move(turn)
            moving = action is not None
            allowed = offered if moving else planner_tools(turn, offered)
            if action is None:
                action = await self._attempt(
                    "model",
                    partial(self.provider.choose, turn, allowed),
                    MODEL_TIMEOUT,
                )
            if lookup and action.name != lookup.name:
                # The model cannot turn a direct inspection into a different action.
                action = lookup
            if (editing or cancelling) and action.name == "list_appointments":
                return await self._clarify(turn, "appointment", start)
            if cancelling and action.name in MUTATIONS and action.name != "cancel_appointment":
                return await self._clarify(turn, "intent", start)
            if roster and action.name not in {"list_meeting_members", "get_appointment"}:
                # A roster request already has an exact meeting. A planner
                # asking which member to look up cannot answer this question.
                action = Action(
                    "list_meeting_members", {"appointment_id": turn.state["last_appointment_id"]}
                )
            if (
                self.provider.confirm_writes
                and action == clarify("member")
                and "find_users" in allowed
            ):
                action = guest_lookup(turn) or action
            if action.name == "clarify":
                topic = action.arguments.get("topic")
                if not isinstance(topic, str) or topic not in QUESTIONS:
                    raise Rejected("invalid")
                return await self._clarify(turn, topic, start)
            if turn.roster_correction and action.name != "book_appointment":
                return await self._clarify(turn, "member", start)
            if action.name == "answer" and turn.observations:
                # Some providers stop at availability. A complete booking
                # request can become a preview, subject to the usual checks.
                preview_action = self._booking_after_read(turn, slot)
                if preview_action is None:
                    return await self._answer(turn, slot, start)
                action = preview_action
            if self.provider.confirm_writes:
                action = await resolve_guests(turn, action, allowed, self._read)
                if action.name == "clarify":
                    return await self._clarify(turn, action.arguments["topic"], start)
            action = validate_choice(
                self.tools, self.provider.confirm_writes, turn, slot, action, allowed
            )
            if action.name == "clarify":
                return await self._clarify(turn, action.arguments["topic"], start)
            await self._log(action.name, "selected", "Selected a discovered scheduling tool", start)
            if action.name in MUTATIONS:
                answer = await self._prepare_change(turn, action, start)
            else:
                answer = await self._observe(turn, action, moving=moving)
            if answer is not None:
                return answer
        raise Rejected("limit")

    async def execute(self, turn: Turn) -> str:
        start = monotonic()
        try:
            return await self._loop(turn)
        except (UnknownOutcome, asyncio.CancelledError):
            clear_focus(turn.state)
            raise
        except (Rejected, InvalidDecision) as exc:
            clear_focus(turn.state)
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
            async with httpx.AsyncClient(timeout=MODEL_TIMEOUT, trust_env=False) as client:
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
    stage: Stage | None = None,
    record_commit: RecordCommit | None = None,
) -> tuple[str, Data]:
    turn = Turn(message, history, state.copy(), datetime.now(ZoneInfo(timezone)), actor_id, turn_id)
    async with (
        _provider() as provider,
        RemoteTools(token, correlation_id, conversation_id) as client,
    ):
        agent = Agent(provider, client, record, stage=stage, record_commit=record_commit)
        return await agent.execute(turn), turn.state
