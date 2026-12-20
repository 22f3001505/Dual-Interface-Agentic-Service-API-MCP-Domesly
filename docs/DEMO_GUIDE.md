# Scheduling demo

Start the [local stack](../README.md#start-locally) with `LLM_PROVIDER=demo`. Use a fresh stack or keep tomorrow’s 10 AM and 11 AM slots free for Alice, Rahul and Priya in Asia/Kolkata. Run the following once the services are healthy.

```sh
python3 scripts/demo.py --restart
```

The [script](../scripts/demo.py) signs in as Alice, prints the conversation ID and sends the following messages. Omit `--restart` to skip the restart between messages three and four.

| Message | Expected result |
|---|---|
| Book a meeting with Rahul tomorrow at 10 AM for 30 minutes. | The agent checks availability and returns an appointment ID. |
| Add Priya. | The same meeting now has three members. |
| Move it to 11 AM. | The agent reschedules all three reservations. |
| Who is attending? | After the restart the agent recalls the meeting and retrieves its members. |
| Cancel it. | The agent asks for confirmation. The meeting stays scheduled. |
| Yes. | The script sends the preview ID with the reply and verifies cancellation over REST. |

Look for `REST verified cancelled at version 4` followed by the tool calls and their outcomes. If the demo stops mid-run, inspect the printed appointment ID before booking the same slot again.

## Check both interfaces

Use the [REST and MCP example](INTERFACES.md#try-both-interfaces-on-one-appointment) to edit one booking from two clients. To test retries, invalid requests and history automatically, run the [evaluator](../scripts/evaluate.py) against the local stack.

```sh
uv sync --locked
uv run --frozen python -m scripts.evaluate
```

The evaluator leaves one cancelled booking and its conversation. For a remote run use the [hosted instructions](HOSTED.md#for-reviewers). The [full suite](TEST_REPORT.md) runs outage checks in a separate Compose project.
