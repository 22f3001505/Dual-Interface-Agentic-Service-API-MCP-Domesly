"""Providers plan one step. Only the runtime can authorize, execute and report it."""

import asyncio
import hashlib
import json
import os
import re
from contextlib import nullcontext
from time import monotonic
from urllib.parse import urlsplit

import httpx
from mcp.types import Tool

from app.agent.intent import (
    calendar_request,
    cancel_id,
    cancel_request,
    direct_booking,
    inspection_request,
    roster_request,
)
from app.agent.prompts import _functions, _messages, checked_guests
from app.agent.turn import Action, Data, InvalidDecision, Turn
from app.agent.windows import explicit_window
from app.json_fields import unique_fields

MAX_PROVIDER_BYTES = 1_048_576
# Two attempts fit inside the overall 60-second turn deadline. A local
# model can spend over 15 seconds reading the prompt before decoding.
MODEL_TIMEOUT = 25
CATALOG_TTL_SECONDS = 60


def _invalid_number(_: str) -> None:
    raise InvalidDecision


async def _provider_json(
    client: httpx.AsyncClient, url: str, key: str, payload: Data | None = None
) -> Data:
    """Bound both model and catalog responses before buffering or parsing them."""
    headers = {"Authorization": f"Bearer {key}", "Accept-Encoding": "identity"}
    method = "POST" if payload is not None else "GET"
    async with client.stream(method, url, headers=headers, json=payload) as response:
        response.raise_for_status()
        # Decline compressed bodies to bound memory before decompression too.
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise InvalidDecision
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=65_536):
            if len(body) + len(chunk) > MAX_PROVIDER_BYTES:
                raise InvalidDecision
            body.extend(chunk)
    try:
        data = json.loads(body, object_pairs_hook=unique_fields, parse_constant=_invalid_number)
    except (ValueError, RecursionError) as exc:
        raise InvalidDecision from exc
    if not isinstance(data, dict):
        raise InvalidDecision
    return data


class LiveProvider:
    """OpenAI-compatible Chat Completions with client-side schema and policy checks."""

    confirm_writes = True

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.client = client
        self.base = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        self.model = os.getenv("LLM_MODEL", "").strip()
        self.key = os.getenv("LLM_API_KEY", "").strip()
        self.reasoning_effort = os.getenv("LLM_REASONING_EFFORT")
        self.completion_limit = os.getenv("LLM_MAX_COMPLETION_TOKENS")

    def settings(self) -> Data:
        if not self.model or not self.key:
            raise InvalidDecision("Missing model configuration")
        try:
            url = urlsplit(self.base)
            if (
                url.scheme not in {"http", "https"}
                or not url.hostname
                or url.username is not None
                or url.query
                or url.fragment
            ):
                raise ValueError
            _ = url.port
        except ValueError as exc:
            raise InvalidDecision("Invalid model endpoint") from exc
        options: Data = {}
        if self.reasoning_effort:
            options["reasoning_effort"] = self.reasoning_effort
        if self.completion_limit:
            if not re.fullmatch(r"[0-9]{1,4}", self.completion_limit):
                raise InvalidDecision("Invalid model output budget")
            limit = int(self.completion_limit)
            if not 1 <= limit <= 8192:
                raise InvalidDecision("Invalid model output budget")
            options["max_completion_tokens"] = limit
        return options

    async def choose(self, turn: Turn, tools: dict[str, Tool]) -> Action:
        # Exact references still require MCP verification and write approval.
        if not turn.observations:
            if cancel_request(turn) and "cancel_appointment" in tools:
                if target := cancel_id(turn) or turn.state.get("last_appointment_id"):
                    return Action("cancel_appointment", {"appointment_id": target})
            if (
                roster_request(turn)
                and "list_meeting_members" in tools
                and turn.state.get("last_appointment_id")
            ):
                return Action(
                    "list_meeting_members", {"appointment_id": turn.state["last_appointment_id"]}
                )
            if (lookup := inspection_request(turn)) and lookup.name in tools:
                return lookup
            if (listing := calendar_request(turn)) and listing.name in tools:
                return listing
        guests = tuple(sorted(turn.resolved_users().keys() - {str(turn.actor_id)}))
        checked = checked_guests(turn, guests) if "book_appointment" in tools else None
        window = explicit_window(turn.message, turn.now) if checked is None else None
        booking = bool(
            window
            and not turn.observations
            and {"book_appointment", "find_users", "check_availability"} <= tools.keys()
            and direct_booking(turn.message)
        )
        messages = _messages(
            turn,
            guests,
            checked=checked is not None,
            fixed_window=window is not None,
            booking=booking,
        )
        functions = _functions(
            tools,
            guests,
            checked=checked is not None,
            fixed_window=window is not None,
            booking=booking,
        )
        payload: Data = {
            "model": self.model,
            "messages": messages,
            "tools": functions,
            "tool_choice": "required",
            "parallel_tool_calls": False,
            **self.settings(),
        }
        # The runtime owns one pool for all planning steps in a turn. A standalone
        # call without an injected pool owns and closes its own client.
        session = (
            nullcontext(self.client)
            if self.client
            else httpx.AsyncClient(timeout=MODEL_TIMEOUT, trust_env=False)
        )
        async with session as client:
            response = await _provider_json(
                client, f"{self.base}/chat/completions", self.key, payload
            )
        try:
            choices = response["choices"]
            if not isinstance(choices, list) or len(choices) != 1:
                raise InvalidDecision
            choice = choices[0]
            message = choice["message"]
            if not isinstance(message, dict) or message.get("function_call") is not None:
                raise InvalidDecision
            calls = message.get("tool_calls")
            if choice["finish_reason"] == "stop" and turn.observations:
                # Some compatible models finish with text after a tool result.
                # Render the verified result locally and discard the model's text.
                if calls not in (None, []):
                    raise InvalidDecision
                return Action("answer")
            if choice["finish_reason"] != "tool_calls" or not isinstance(calls, list):
                raise InvalidDecision
            (call,) = calls
            if not isinstance(call, dict) or call.get("type", "function") != "function":
                raise InvalidDecision
            fn = call["function"]
            args = json.loads(
                fn["arguments"], object_pairs_hook=unique_fields, parse_constant=_invalid_number
            )
            if not isinstance(fn["name"], str) or not isinstance(args, dict):
                raise InvalidDecision
            if booking and fn["name"] != "clarify":
                if fn["name"] != "book_appointment" or args.keys() != {"title", "guest_names"}:
                    raise InvalidDecision
            if checked is not None:
                if fn["name"] == "book_appointment" and args.keys() == {"title"}:
                    args = {**checked, **args}
                elif fn["name"] not in {"answer", "clarify"}:
                    raise InvalidDecision
            if window and fn["name"] in {"check_availability", "book_appointment"}:
                args = {**args, **window}
            return Action(fn["name"], args)
        except (KeyError, IndexError, TypeError, ValueError, RecursionError) as exc:
            raise InvalidDecision from exc


class _CatalogProbe:
    """Share one in-flight catalog check and reuse only a verified model match."""

    def __init__(self, signature: bytes, provider: LiveProvider) -> None:
        self.signature = signature
        self.waiters = 0
        self.valid_until = 0.0
        self.task = asyncio.create_task(self._check(provider))

    async def _check(self, provider: LiveProvider) -> bool:
        try:
            async with asyncio.timeout(2), httpx.AsyncClient(trust_env=False) as client:
                response = await _provider_json(client, f"{provider.base}/models", provider.key)
            models = response.get("data")
            if isinstance(models, list) and any(
                isinstance(item, dict) and item.get("id") == provider.model for item in models
            ):
                self.valid_until = monotonic() + CATALOG_TTL_SECONDS
                return True
        except (InvalidDecision, TimeoutError, httpx.HTTPError, TypeError, ValueError):
            pass
        return False

    async def wait(self) -> bool:
        self.waiters += 1
        try:
            return await asyncio.shield(self.task)
        finally:
            self.waiters -= 1
            # A disconnected caller cannot cancel a check still needed by another probe.
            if not self.waiters and not self.task.done():
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)


_catalog: _CatalogProbe | None = None


async def provider_ready() -> bool:
    global _catalog
    mode = os.getenv("LLM_PROVIDER", "demo")
    if mode != "live":
        _catalog = None
        return mode == "demo"
    provider = LiveProvider()
    try:
        settings = provider.settings()
    except InvalidDecision:
        _catalog = None
        return False

    # One slot per process. Avoid retaining the raw credential in the cache key.
    config = json.dumps([provider.base, provider.model, provider.key, settings], sort_keys=True)
    signature = hashlib.sha256(config.encode()).digest()
    probe = _catalog
    if (
        probe is None
        or probe.signature != signature
        or probe.task.get_loop() is not asyncio.get_running_loop()
        or probe.task.cancelling()
        or (probe.task.done() and probe.valid_until <= monotonic())
    ):
        probe = _CatalogProbe(signature, provider)
        _catalog = probe
    return await probe.wait()
