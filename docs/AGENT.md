# Dual Interface Agentic Service (API & MCP, (Domesly)) — Scheduling agent

The [runtime](../app/agent/runtime.py) drives a conversation through the same authenticated MCP tools an independent client can call. Both providers use real discovery and scheduling. The agent's own database credentials allow access to private conversation tables and the migration revision.

## Try the offline provider

Leave `LLM_PROVIDER=demo` in `.env`. Start a conversation and send each line as a separate message in the same conversation. Use a free time on the seeded calendars.

| Message | Expected behavior |
| --- | --- |
| Book a meeting with Rahul tomorrow at 10 AM for 30 minutes. | Resolve Rahul, check both calendars, then book if available. |
| Add Priya. | Find Priya and check the meeting and organizer before inviting her. |
| Make Priya optional. | Update her role on the same meeting. |
| Move it to tomorrow at 5 PM. | Move the selected meeting to the next local date at 17:00 and preserve its duration. |
| Move it to 11 AM. | Keep the date, duration, timezone and members. |
| Who is attending? | Fetch the current roster. This also works after an agent restart. |
| Remove Priya. | Remove her and release her reservation. |
| Cancel that meeting. | Preview the specific meeting and ask for confirmation. |
| Yes. | Include the preview’s `proposal_id` in the JSON body. Submit the cancellation against the saved version. |

“What’s my next meeting?” selects the first scheduled meeting starting after the current instant, skipping an ongoing one. “Show my upcoming meetings” lists future starts across dates. Both support follow-up queries. You can type “Yes please” or “Decline” in the browser to respond to the current preview.

“Show my schedule today” and “What’s on my calendar today?” request a read-only calendar listing. For a title containing conditions or other command words, use double quotes. Recognized negative instructions stop before dispatching a change.

The [demo provider](../app/agent/demo.py) uses a limited English grammar. It runs locally without an LLM key. Try these additional requests.

- **Incomplete booking** — Send “Book a meeting with Rahul.”, then “Tomorrow”, then “10 AM”. The pending booking is saved with conversation state. The default duration is 30 minutes and the title is “Meeting”.
- **Common phrasings** — “Schedule a 30-minute call with Rahul tomorrow at 10 AM” and “Book a meeting titled Roadmap with Rahul tomorrow at 10 AM” both work offline. Use double quotes around titles that contain words such as “with” or “on”. “Can you pencil in half an hour with Rahul tomorrow at ten?” asks AM or PM and keeps the pending time and guest.
- **Two guests** — “Book a meeting with Rahul and Priya tomorrow at 2 PM for 45 minutes.” Use up to two first names joined by “and” or a comma. Use double quotes around titles with punctuation, names from the directory or scheduling instructions. If just one guest is unknown, reply with the correct name. The agent looks up both guests again. Add other members one per turn. “Add Rahul and Priya” keeps the selected meeting and asks for separate changes.
- **Timezones** — “Move it to tomorrow at 11 AM” means 11 AM in the conversation timezone. “Move it to 11 AM” keeps the meeting’s local date and uses its timezone. Both preserve elapsed duration. A move started on 1.4.0 may ask for the full date and time again after upgrading.
- **Details and history** — Say “Show it”, “Show history” or “Show the history of <appointment UUID>”. A direct inspection can only read the requested meeting. A detail read refreshes its version. “Show history” returns the most recent page. To retrieve older changes, use [history pagination through REST or MCP](INTERFACES.md#page-through-appointment-history). If another client changes it before an automatic edit, select the updated meeting again with “Show <appointment UUID>”.
- **Incomplete move** — After selecting a meeting, try “Move it to eleven”, then “AM”. You can also send “Move it”, “tomorrow” and “11 AM” separately. The agent keeps the date, meeting ID and version for five minutes. A repeated verb such as “Move it to 11 AM” after “Move it tomorrow” retains the requested date without extending the deadline. A conflicting edit or an expired draft requires a new selection.
- **Member correction** — After selecting a meeting, send “Add”, then “Priya”. The agent shows a preview. Review the meeting, guest and role before confirming. A corrected name after “Remove Pri” also triggers a preview. The name must follow immediately and the draft lasts five minutes.
- **Availability** — “Is Rahul free tomorrow at 3 PM?” This checks both Rahul and the caller. “Is Rahul free at 3 PM?” followed by “Tomorrow” retains the guest, clock and duration. “Book a meeting with Rahul tomorrow at 10 AM for one hour” also works.
- **Browse** — “What meetings do I have next week?” or “List my meetings tomorrow.” The next week starts on Monday. Each reply shows up to ten meetings. Say “Next page” or “Show more” immediately after the list to keep the original dates and filters. Another instruction clears the saved page. Even a single meeting on a continuation page needs explicit selection. Use `show <appointment UUID>` to select one explicitly.
- **Time** — Use today, tomorrow, or `YYYY-MM-DD` with an AM/PM clock or 24-hour `HH:MM`. Both “tomorrow at 10 AM” and “at 10 AM tomorrow” work for bookings. A one-digit hour such as `3:30` needs AM or PM. A two-digit `03:30` uses the 24-hour clock. The conversation timezone defaults to `Asia/Kolkata`. The demo asks for clarification at daylight saving gaps or folds. Choose another local time or use the [typed interfaces](INTERFACES.md) with explicit offsets.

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

The [live adapter](../app/agent/providers.py) uses the [Chat Completions function-calling format](https://developers.openai.com/api/docs/guides/function-calling?api-mode=chat). A model requiring the Responses API needs a different adapter. Provider fees and data policies apply. Live requests include the user message, selected history, actor and appointment IDs, local time, tool schemas and relevant tool results, which can include names and meeting details. Use synthetic records for demonstrations. The scheduling bearer token goes only to MCP. No provider request occurs in demo mode.

**Readiness freshness.** In live mode, concurrent readiness requests share one [model catalog check](https://developers.openai.com/api/reference/resources/models/methods/list). Each agent process reuses a successful match for 60 seconds. During that window, readiness can still report a model that has just gone offline. A change to the provider configuration clears the saved result. Failed checks retry on the next probe. Database and MCP checks still run on every probe. The separate smoke run verifies inference.

## How a turn works

Booking and availability drafts expire five minutes after the initial request. Completing part of a draft leaves the original deadline in place. Legacy drafts without a deadline cannot authorize a booking. Ask again with the complete request. A direct cancellation can reference a UUID, for example `Cancel meeting <uuid>`, and always needs a preview.

The live provider can select a booking or availability tool using up to four guest names in one decision. These are private planner arguments. The runtime resolves each name through the discovered `find_users` tool. Only exact, unique directory IDs reach scheduling, and the public MCP schemas still use UUIDs. The planner can also do separate directory searches. For a clear pair of offset-bearing ISO timestamps the adapter binds the validated interval. After a successful complete group check it can request a title alone and reuse the checked guest IDs and times. A direct inspection or roster question about a known meeting needs only the verified MCP read. A direct cancellation with one target also skips model inference. It still requires a fresh MCP read, an exact version and the user's confirmation.

For a direct booking with one explicit interval, the [prompt builder](../app/agent/prompts.py) offers the model `book_appointment` and `clarify`. It asks only for the title and guest names. Conditional language and alternatives retain the broader catalog. The [shared policy](../app/agent/policy.py) preserves explicit quoted titles even after a directory lookup. An omitted name in a recognized invitation clause requires clarification. Always check the preview, especially with free-form wording.


1. Reserve the conversation for the authenticated actor. Retry an identical message and proposal ID with its original key to retrieve the saved result. A superseded, consumed or expired preview cannot be replayed. A key used with different input returns a conflict.
2. Discover tools through the [official Python SDK's Streamable HTTP client](https://github.com/modelcontextprotocol/python-sdk/blob/v1.x/src/mcp/client/streamable_http.py). Reuse that session for the actor’s turn and reopen it after transport failure. Offer only known scheduling tools. Without a verified meeting, the planner can look up users, check availability, list meetings or request a booking. Selecting a single meeting makes appointment-specific tools available on the next step. A recognized calendar, roster or cancellation request further narrows the model’s choices. Keep operation reconciliation, replay IDs and version checks under application control.
3. For a recognized move, derive the new time from the request and the verified appointment. A calendar continuation reuses the stored filters and cursor. Otherwise ask the provider for one action. Validate proposed tool arguments against the discovered JSON Schema and local Pydantic contract, which canonicalizes UUIDs and timestamps. Each successful read becomes a structured observation for the next decision. The live model can also select a clarification topic or request an answer from the last result.
4. Resolve references from the conversation's verified meeting ID, an explicit ID in the current message, or a unique first-page result. A one-item page requested with a limit of one cannot establish uniqueness. Ambiguous results, failed operations and new availability checks clear stale focus. An explicit meeting UUID overrides remembered focus. When a preview switches to another meeting, the agent forgets the old version. Declining or replacing that preview cannot silently redirect the next edit to the previous meeting. Directory search supports partial names, but a mutation requires one exact case-insensitive match. A partial “Ali” never authorizes inviting Alice. When the live model asks for a guest name before searching, a single explicit first name after “with” or “invite” can trigger one directory lookup. The planner receives the result and may still ask for clarification. A single name correction can resume a recognized booking.
5. Verify availability for the proposed time and actual guests before offering a booking. In live mode the planner sees resolved IDs as the guest choices. If the planner asks for a guest name before its first lookup, the agent can try one MCP directory search for a single explicitly named guest. The search excludes double-quoted titles. Only a verified result can supply a guest ID. The organizer is implicit. If a resolved guest disappears, allow one correction inside the planning budget. A repeated omission or unresolved ID leads to clarification. If the provider stops at a successful availability check, a complete recognized booking with the same time and all verified attendees can still generate a preview. A plain availability question cannot generate a preview.
6. Require a preview and user approval for **every live write**, **every cancellation** and **member changes resumed with a name**. An edit to an old selection without a stored version also needs review. Within five minutes of saving the preview, send `{"message":"yes","proposal_id":"<preview UUID>"}` to approve the saved arguments or `{"message":"no","proposal_id":"<preview UUID>"}` to decline. Both messages need a new UUID idempotency key. Missing, unrelated and stale preview IDs return 409 `stale_proposal` without changing the current proposal. A new unrelated instruction supersedes the preview. Existing-meeting changes carry the verified version, so a concurrent edit invalidates approval. The scheduling service enforces authorization again at execution.
7. Validate structured results. For writes, verify organizer, status and applicable transition details such as version, time or member role. The [reply renderer](../app/agent/replies.py) reports verified facts. A successful meeting member list is a complete attendance answer and ends the turn immediately. Unverified model prose cannot claim a successful operation.
8. Save the terminal event, reply, state and lease release together. The run log records tool names, status, sanitized arguments, result counts, identifiers, elapsed time and decision summaries. Raw messages belong to private conversation history. The run log excludes model deliberation and raw provider responses.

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
