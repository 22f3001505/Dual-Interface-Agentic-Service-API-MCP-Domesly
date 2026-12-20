# Domesly scheduling agent

The [runtime](../app/agent/runtime.py) drives a conversation through the same authenticated MCP tools an independent client can call. Both providers use real discovery and scheduling. The agent's own database credentials only grant access to conversation tables.

## Try the offline provider

Leave `LLM_PROVIDER=demo` in `.env`. Start a conversation and send each line as a separate message in the same conversation. Use a free time on the seeded calendars.

| Message | Expected behavior |
| --- | --- |
| Book a meeting with Rahul tomorrow at 10 AM for 30 minutes. | Resolve Rahul, check both calendars, then book if available. |
| Add Priya. | Find Priya and check the meeting and organizer before inviting her. |
| Make Priya optional. | Update her role on the same meeting. |
| Move it to 11 AM. | Keep the date, duration, timezone and members. |
| Who is attending? | Fetch the current roster. This also works after an agent restart. |
| Remove Priya. | Remove her and release her reservation. |
| Cancel that meeting. | Preview the specific meeting and ask for confirmation. |
| Yes. | Submit a cancellation against the version saved with the preview. |

The [demo provider](../app/agent/demo.py) uses a limited English grammar. It runs locally without an LLM key. Try these additional requests.

- **Incomplete booking** — Send “Book a meeting with Rahul.”, then “Tomorrow”, then “10 AM”. The pending booking is saved with conversation state. The default duration is 30 minutes and the title is “Meeting”.
- **Common phrasings** — “Schedule a 30-minute call with Rahul tomorrow at 10 AM” and “Book a meeting titled Roadmap with Rahul tomorrow at 10 AM” both work offline. Use double quotes around titles that contain words such as “with” or “on”. “Can you pencil in half an hour with Rahul tomorrow at ten?” asks AM or PM and keeps the pending time and guest.
- **Two guests** — “Book a meeting with Rahul and Priya tomorrow at 2 PM for 45 minutes.” Use up to two first names joined by “and” or a comma. Quote titles that contain scheduling words. An unsupported guest list after the title cannot be absorbed into an unquoted title to make a solo booking. Add other members in later turns.
- **Incomplete move** — After selecting a meeting, try “Move it to eleven”, then “AM”. The agent keeps the date, meeting ID and version for five minutes. A conflicting edit or an expired draft requires a new selection.
- **Availability** — “Is Rahul free tomorrow at 3 PM?” This checks both Rahul and the caller. Include a date.
- **Browse** — “What meetings do I have next week?” or “List my meetings tomorrow.” The next week starts on Monday. The reply shows at most ten meetings. Use `show <appointment UUID>` to select one explicitly.
- **Time** — Use today, tomorrow, or `YYYY-MM-DD` with an AM/PM clock or 24-hour `HH:MM`. The conversation timezone defaults to `Asia/Kolkata`. The demo asks for clarification at daylight saving gaps or folds. Choose another local time or use the [typed interfaces](INTERFACES.md) with explicit offsets.

Use one instruction per message. Unsupported phrases can trigger a clarification. Rephrase using the examples or switch to the live provider for broader language support.

## Configure a live model

Set the following values in a local, untracked `.env`. Then run `docker compose up -d agent` to recreate the service with the new environment.

| Variable | Setting |
| --- | --- |
| `LLM_PROVIDER` | `live` for model-driven planning or `demo` for the offline grammar |
| `LLM_BASE_URL` | Trusted API root, default `https://api.openai.com/v1`. The adapter calls `/chat/completions`. Live readiness calls the authenticated `/models` catalog and requires an exact model ID match. |
| `LLM_MODEL` | A provider model ID supporting Chat Completions function calls, required tool choice and disabled parallel calls |
| `LLM_API_KEY` | Provider key, required in live mode. Store it outside source control. Local Ollama accepts the placeholder `ollama`. |
| `LLM_REASONING_EFFORT` | Optional setting for compatible models. Example value `none` for Qwen 3.5 on Ollama. |
| `LLM_MAX_COMPLETION_TOKENS` | Optional output budget from 1 to 8,192 tokens. |
| `CONTEXT_MESSAGES` | Most recent messages loaded from completed turns, default 20, bounded to 2–40 and rounded down to whole turns |
| `CONVERSATION_TTL_DAYS` | Conversation inactivity window, default 30 days, bounded to 1–365 |
| `MCP_URL` | Internal MCP endpoint set by Compose to `http://mcp:8080/mcp`. The default for a standalone agent is `http://localhost:8001/mcp`. |

The [live adapter](../app/agent/providers.py) uses the [Chat Completions function-calling format](https://developers.openai.com/api/docs/guides/function-calling?api-mode=chat). A model requiring the Responses API needs a different adapter. Provider fees and data policies apply. Live requests include the user message, selected history, actor and appointment IDs, local time, tool schemas and relevant tool results, which can include names and meeting details. Use synthetic records for demonstrations. The scheduling bearer token goes only to MCP. No provider request occurs in demo mode. Live readiness requires catalog access and proves that the provider lists the model. The separate smoke run verifies inference. [OpenAI model catalog contract](https://developers.openai.com/api/reference/resources/models/methods/list).

## How a turn works

1. Reserve the conversation for the authenticated actor. Replaying a message with the same idempotency key returns the stored reply. Reusing that key with a different message fails.
2. Discover tools through the [official Python SDK's Streamable HTTP client](https://github.com/modelcontextprotocol/python-sdk/blob/v1.x/src/mcp/client/streamable_http.py). Reuse that session for the actor’s turn and reopen it after transport failure. Offer only known scheduling tools. Keep operation reconciliation, replay IDs and version checks under application control.
3. Ask the provider for one action. Validate proposed tool arguments against the discovered JSON Schema and local Pydantic contract, which canonicalizes UUIDs and timestamps. Each successful read becomes a structured observation for the next decision. The live model can also select a clarification topic or request an answer from the last result.
4. Resolve references from the conversation's verified meeting ID, an explicit ID in the current message, or a unique first-page result. A one-item page requested with a limit of one cannot establish uniqueness. Ambiguous results, failed operations and new availability checks clear stale focus. Find participants from a unique directory result or the verified meeting roster.
5. Verify availability for the proposed time and actual guests before offering a booking. In live mode the planner sees resolved IDs as the guest choices. The organizer is implicit. If a resolved guest disappears, allow one correction inside the planning budget. A repeated omission or unresolved ID leads to clarification.
6. Require a preview and user approval for **every live write** and **every demo cancellation**. Reply “yes” within five minutes to approve exactly the saved arguments. A different reply clears that proposal. Existing-meeting changes carry the verified version, so a concurrent edit invalidates approval. The scheduling service enforces authorization again at execution.
7. Validate structured results. For writes, verify organizer, status and applicable transition details such as version, time or member role. The [reply renderer](../app/agent/replies.py) reports verified facts. A successful meeting member list is a complete attendance answer and ends the turn immediately. Unverified model prose cannot claim a successful operation.
8. Save the reply and conversation state. The run log records tool names, status, sanitized arguments, result counts, identifiers, elapsed time and decision summaries. Raw messages belong to private conversation history. The run log excludes model deliberation and raw provider responses.

## Bounds and recovery

| Control | Limit |
| --- | --- |
| User message | 4,000 characters |
| Model HTTP responses | Up to 1 MiB each for the catalog and completion. The client requests identity encoding and rejects compressed responses. Live planning reuses one client per turn. |
| Live context | 24,000 serialized message characters, excluding function schemas. A single tool payload above 6,000 characters becomes a notice. |
| Execution | Up to 8 planning steps and 10 MCP tool invocations including retries and reconciliation, with at most one mutation per turn |
| Time | 60 seconds per turn, 10 seconds per tool, 16 seconds per provider attempt |
| Retries | One retry for transient discovery, read or model failures. Writes never retry automatically. |
| Concurrency | One active turn per conversation, with a 90-second recovery lease |

After a lost write response, the runtime asks `get_operation_status` for the server-generated operation ID and checks the saved result against the original request. If verification fails or a turn is interrupted, the API reports an unknown outcome and provides the operation ID. Check that ID with the same actor before submitting any fresh change. A completed turn can also contain a request for clarification or a rejected action.

Run `uv run --frozen pytest -q tests/test_runtime.py` for the isolated policy, provider and recovery tests. The live provider tests simulate HTTP responses. They do not spend API credits or validate a particular hosted model.

## Verify with Ollama

On Docker Desktop, use a running local Ollama server with `qwen3.5:4b` installed and warm. Set these values in `.env`, then recreate the agent with `docker compose up -d agent`.

```dotenv
LLM_PROVIDER=live
LLM_BASE_URL=http://host.docker.internal:11434/v1
LLM_MODEL=qwen3.5:4b
LLM_API_KEY=ollama
LLM_REASONING_EFFORT=none
LLM_MAX_COMPLETION_TOKENS=256
```

Run `python -m scripts.live_smoke --extended` with the regular REST, MCP and agent services running on their configured ports. The script checks model-driven participant lookup and availability, confirms the proposed write, verifies the date and participants through REST, checks conversation context, and cancels its test appointments. The extended run adds a second natural-language booking and explicitly verifies agent-confirmed cancellation. Export `API_PORT` and `AGENT_PORT` in the calling shell if the stack uses other ports. [Ollama Chat Completions compatibility](https://docs.ollama.com/api/openai-compatibility).
