# Dual Interface Agentic Service (API & MCP, (Domesly)) — Scheduling agent

The [runtime](../app/agent/runtime.py) drives a conversation through the same authenticated MCP tools an independent client can call. Both providers use real discovery and scheduling. The agent's own database credentials allow access to private conversation tables and the migration revision.

## Try the offline provider

Set `LLM_PROVIDER=demo` for the [limited English grammar](../app/agent/demo.py). It needs no model credentials. Run the [scheduling demo](DEMO_GUIDE.md) to book, add a member, reschedule, restart the agent, inspect the roster and confirm cancellation. For manual testing, [connect the browser to the backend](../README.md#run-the-frontend-locally) with a synthetic account. The standalone browser demo uses local sample data.

Send one instruction per message in the same conversation. A complete demo request can change the calendar immediately. Use free slots and review any preview before approving it.

| Try | Expected behavior |
| --- | --- |
| “Book a meeting with Rahul” → “Tomorrow” → “10 AM” | The agent fills in missing details over three turns. The default title is “Meeting” and duration is 30 minutes. |
| “Book a meeting with Rahul and Priya tomorrow at 2 PM for 45 minutes” | The agent checks both guests and the organizer. Use up to two first names joined by “and” or a comma. Correcting one unknown guest repeats both lookups. |
| “Is Rahul free at 3 PM?” → “Tomorrow” | The agent checks your calendar and Rahul’s without booking. |
| “What’s my next meeting?” or “Show my upcoming meetings” | Find the first future start or list future starts across dates. Both skip ongoing meetings. |
| “What meetings do I have next week?” → “Next page” | The week starts Monday. Pages show up to ten meetings. “Show more” also works immediately after a list. Another instruction clears the cursor. |
| “Show it” or `Show <appointment UUID>` | Read one meeting and refresh its version. Select explicitly after a conflicting edit or on any continuation page. |
| “Show history” | Retrieve the latest changes. Use [REST or MCP pagination](INTERFACES.md#page-through-appointment-history) for older changes. |

With a meeting selected, try these follow-ups.

- **Move** — “Move it to tomorrow at 11 AM” uses the conversation timezone. “Move it to 11 AM” keeps the meeting’s local date and timezone. Both preserve duration. “Move it” → “tomorrow” → “11 AM” also works. An expired draft or concurrent edit requires a new selection.
- **Members** — Add one guest per turn. “Add” → “Priya” previews the invitation. A corrected name after “Remove Pri” also requires review. Send the name in the immediately following message. Once Priya is a member, try “Make Priya optional” or “Remove Priya”.
- **Decisions** — Type “Yes please” or “Decline” in the connected browser while a preview is active. API clients must include its `proposal_id` as described [below](#how-a-turn-works).

Use today, tomorrow or `YYYY-MM-DD` with AM/PM or a 24-hour clock. “3:30” needs AM or PM, while “03:30” means early morning. The default timezone is `Asia/Kolkata`. At daylight saving gaps or repeated hours, choose another time or use [explicit offsets](INTERFACES.md). Double-quote titles containing punctuation, guest names or scheduling words. Unsupported phrasing may trigger a clarification. Recognized negative instructions stop before a change.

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

The [live adapter](../app/agent/providers.py) uses the [Chat Completions function-calling format](https://developers.openai.com/api/docs/guides/function-calling?api-mode=chat). A model requiring the Responses API needs a different adapter. Provider fees and data policies apply. Live requests include the user message, selected history, actor and appointment IDs, local time, tool schemas and relevant tool results, which can include names and meeting details. Use synthetic records for demonstrations. The scheduling bearer token goes only to MCP. No provider request occurs in demo mode.

**Readiness freshness.** In live mode, concurrent readiness requests share one [model catalog check](https://developers.openai.com/api/reference/resources/models/methods/list). Each agent process reuses a successful match for 60 seconds. During that window, readiness can still report a model that has just gone offline. A change to the provider configuration clears the saved result. Failed checks retry on the next probe. Database and MCP checks still run on every probe. The separate smoke run verifies inference.

## How a turn works

1. **Reserve the turn.** The runtime checks the authenticated actor and message key. Retrying an identical message and proposal ID with the original key returns the saved reply. Different input with that key returns a conflict. Booking, availability and move drafts expire five minutes after the initial request. Partial answers never extend the deadline. A legacy draft without a deadline cannot authorize a booking.
2. **Discover tools.** The [MCP SDK client](https://github.com/modelcontextprotocol/python-sdk/blob/v1.x/src/mcp/client/streamable_http.py) reuses one session per actor and turn, reopening it after a transport failure. Before the agent has a verified meeting it can search users, check availability, list meetings or request a booking. It narrows the available tools as the request becomes clearer.
3. **Select the meeting.** An explicit UUID overrides remembered context. Only a unique first-page result can establish a selection from a list. A page limited to one cannot prove uniqueness. Ambiguity, failed operations and new availability checks clear stale selections. A preview for another meeting discards the old version even if declined.
4. **Plan one action.** A direct inspection, roster request or single-target cancellation can use verified MCP reads without model inference. Recognized moves use the verified meeting. Calendar continuations reuse filters and cursor. For other requests, the provider chooses an action, asks for clarification or requests a reply from the last result. The runtime validates tool arguments against the discovered JSON Schema and local Pydantic contract. Each verified read informs the next step.
5. **Check the booking.** The live planner can supply up to four names in one decision. The runtime resolves them through `find_users`. A write needs an exact, unique case-insensitive match for each guest. Only UUIDs reach scheduling. The organizer is implicit. If the planner asks for a name already supplied after “with” or “invite”, the runtime can try one lookup, ignoring quoted titles. A missing resolved guest gets one correction, then a clarification.
6. **Review the change.** The runtime requires approval for every live write, every cancellation, a member change resumed with a name and edits to selections lacking a version. The preview binds the exact arguments and verified meeting version. The scheduler rechecks access and version at execution.
7. **Report the result.** The runtime verifies structured output, including organizer, status and relevant changes to version, time or member role. The [reply renderer](../app/agent/replies.py) uses verified facts. A successful roster lookup ends the turn. The terminal event, reply, state and lease release commit together. The log records tool names, status, sanitized arguments, counts, IDs, elapsed time and decision summaries. Raw messages stay in private history. The log excludes model deliberation and raw provider responses.

For a direct booking with one explicit interval, the [prompt builder](../app/agent/prompts.py) offers `book_appointment` and `clarify`. The adapter binds validated ISO timestamps with offsets. The model supplies title and guest names. Conditional requests and alternatives keep the broader catalog. The [policy](../app/agent/policy.py) preserves quoted titles and checks availability for the exact interval and guests. A complete booking request can reuse that result for a preview. A plain availability question cannot create one.

To approve or decline, send `{"message":"yes","proposal_id":"<preview UUID>"}` or `{"message":"no","proposal_id":"<preview UUID>"}` within five minutes of the preview. Use a fresh UUID idempotency key for each decision. A missing, unrelated or stale ID returns HTTP 409 `stale_proposal` and leaves the current proposal intact. An unrelated instruction supersedes the preview.

## Bounds and recovery

| Control | Limit |
| --- | --- |
| User message | 4,000 characters |
| Model HTTP responses | Up to 1 MiB each for the catalog and completion. The client requests identity encoding and rejects compressed responses. Live planning reuses one client per turn. |
| Live context | 24,000 serialized message characters, excluding function schemas. A single tool payload above 6,000 characters becomes a notice. |
| Execution | Up to 8 planning steps and 10 MCP tool invocations including retries and reconciliation, with at most one mutation per turn |
| Time | 60 seconds per turn, 10 seconds per tool, 25 seconds per provider attempt within the same overall deadline |
| Retries | One retry for transient discovery, read or model failures. Writes never retry automatically. |
| Concurrency | One active turn per conversation, with a 15-second lease renewed every five seconds during work |

The agent reserves a turn with an empty private checkpoint. Before sending a mutation it records the validated change. A verified result goes into a private receipt in the same transaction as the sanitized commit event. Finalization clears both private fields and stores the reply and terminal event together.

A maintenance worker checks expired leases every five seconds, in batches of eight per actor. An empty checkpoint with no receipt proves the worker submitted no change. A valid receipt restores the reply and the selected meeting without another message. A timeout while closing MCP also checks for a saved receipt. Invalid receipts leave valid staged changes for an authenticated lookup. These paths never reissue writes.

For a staged change without a usable receipt, the next authenticated message takes a new lease and checks the operation via MCP within ten seconds. A verified commit restores the result. A failed verification or a legacy running turn without a checkpoint closes as `unknown`.

A concurrent message receives HTTP 409 `busy` and a five-second `Retry-After` hint. Each renewal locks the conversation and verifies its current turn and previous deadline against the database clock. A long pause can cause ownership to expire. The maintenance worker or the next authenticated request reconciles the private checkpoint. A retained operation key whose snapshot has expired produces an explicit unknown result with instructions to check the calendar.

After a lost write response, the runtime asks `get_operation_status` for the server-generated operation ID and checks the saved result against the original request. If a write could have escaped verification, the API reports an unknown outcome and provides the operation ID. Check that ID with the same actor before submitting any fresh change.

If the turn deadline expires before the write checkpoint, the agent knows no change was submitted. It saves a timeout reply with `planning_timeout` in the terminal event. Retry with a new message key. Reusing the old key returns the saved reply. A completed turn means the reply was saved and can include a clarification, timeout or rejected action.

Run `uv run --frozen pytest -q -m 'not integration' tests/test_runtime*.py tests/test_explicit_window.py tests/test_turn_failures.py` for the isolated policy, provider and recovery tests. The live provider tests simulate HTTP responses. They do not spend API credits or validate a particular hosted model.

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

The release check used a local Ollama process configured with `OLLAMA_CONTEXT_LENGTH=8192` and `OLLAMA_NUM_PARALLEL=1`. That is enough for the short synthetic conversations in the smoke test. Larger histories and tool payloads can require more context. On a slower machine, a request may hit the 25-second provider limit or the 60-second turn deadline. Inspect the step log and check the operation ID before repeating a change.

Run `python -m scripts.live_smoke --extended` with the regular REST, MCP and agent services running on their configured ports. The script checks model-driven participant lookup and availability, confirms the proposed write, verifies the date and participants through REST, checks conversation context, and cancels its test appointments. The extended run adds a second natural-language booking and explicitly verifies agent-confirmed cancellation. Export `API_PORT` and `AGENT_PORT` in the calling shell if the stack uses other ports. [Ollama Chat Completions compatibility](https://docs.ollama.com/api/openai-compatibility).

For concurrent live reads, export the same `LLM_*` values in the shell, then run `scripts/check.sh --benchmark-live`. The script uses an isolated database, two concurrent users and real model inference. The default two-second launch window admits a full batch and waits for its completion. Use a trusted provider and synthetic data. Model charges may apply. The default verification and benchmark commands use demo mode.
