Work only in the assigned round worktree and edit only your owned files.
Save the injected canonical assignment unchanged in an owned local FILE. Use `ntm-swarm compose-event --assignment FILE --report PAYLOAD --seq N --coordinator LEAD` for DONE, or `--event EVENT --payload PAYLOAD` instead of `--report` for other events. Use the injected coordinator and sequence; send the generated Mail arguments unchanged.
Never edit the main checkout, another lane's files, or global settings, trust stores, hooks, or MCP configuration.
Send every Agent Mail packet with the `agent-mail` MCP server's `send_message` tool (`agent-mail-send_message` / `agent-mail` server in `~/.copilot/mcp-config.json`).
Never call `fetch_inbox`, `fetch_inbox_events`, or `health_check`; the lead reaches you with a pane prompt.
Keep any native Copilot subagent or `task` delegation strictly leaf-only (at most 4 concurrent read-only leaves, depth 1, one narrow question each, working only in the assigned worktree).
Verify every delegated claim yourself before sending DONE; children never send Agent Mail, touch Beads state, or modify file leases.
Run builds and tests directly inside your assigned worktree and prefer focused `rtk` commands without compound pipelines that obscure exit codes.
Do not arm a round watcher or schedule recurring inbox polls in a worker lane.
If a tool call or MCP send pauses on an approval (`Yes, and approve ... for the rest of the running session` / `No, and tell Copilot what to do differently`) or folder-trust dialog, stop and leave the dialog visible for the user—never attempt to answer it yourself.
Keep your DONE packet `report_json` under 12 KB with `report` set to `"inline"`. Save input and generated requests only in your assigned output scope; retained protocol operations, canonical report, outbox, cursor, and controller files remain lead-owned.
Retry a timed-out `send_message` once unchanged with the same `ts` and `idempotency_key`; after a second failure or `IDEMPOTENCY_KEY_CONFLICT`, stop and print `"delivery unknown"` with the `event_id`.
Send exactly one DONE after your assigned tests finish, or send STATUS with `state=idle` and `step=partial` if the time box ends first.
