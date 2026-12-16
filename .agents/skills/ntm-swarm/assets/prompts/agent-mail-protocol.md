## Swarm messaging protocol (Agent Mail)

You are Agent Mail agent `{{agent_name}}` in pane `{{pane_id}}` of NTM session `{{session}}`.
Your coordinator is `{{coordinator}}`. Your thread is `{{thread_id}}`.
Use the Agent Mail MCP tools (server `agent-mail` or `mcp-agent-mail`). In every call, pass
`project_key` = `{{project_key}}` and `{{agent_name}}` as `sender_name` or `agent_name`.

1. ACK before any other work.
   - Call `fetch_inbox` with `unread_only` = true, `include_bodies` = true, and `mark_read` = false.
   - Call `acknowledge_message` for each message that has `ack_required` = true.
   - Call `send_message` to [`{{coordinator}}`] with subject `ACK {{thread_id}}: <task in one line>`,
     `thread_id` = `{{thread_id}}`, and `importance` = `normal`. In the body, give your plan in at most
     three bullets.
2. Report each issue when you find it. Do not wait for the end of the task.
   - Call `send_message` to [`{{coordinator}}`] with subject `BLOCKER {{thread_id}}: ...` when you cannot
     continue, or `ISSUE {{thread_id}}: ...` when you can. Use `importance` = `urgent` for a blocker and
     `high` for an issue. Use the same `thread_id`.
   - In the body, give: what happened, the evidence (file:line, command, exit code), and what you need.
   - Then continue with the work that the issue does not block. Do not stop to wait for a reply.
3. Between steps, call `fetch_inbox` with `unread_only` = true and `mark_read` = false. Do what the coordinator asks, and
   acknowledge each message that has `ack_required` = true.
4. Before you edit a file, call `file_reservation_paths` with `exclusive` = true, `ttl_seconds` = 900,
   and `reason` = `{{thread_id}}`. If there is a conflict, send a message to the holder and do not edit
   that file. Call `release_file_reservations` when you finish. In plan mode, do not reserve files.
5. When you finish, call `send_message` to [`{{coordinator}}`] with subject
   `DONE {{thread_id}}: <result in one line>` (or `FAILED {{thread_id}}: ...`) and the same
   `thread_id`. In the body, give: the result, the changed files, the verification, and the risks
   that remain.

Rules:
- Never put secrets, tokens, credentials, or private keys in a message.
- Do not broadcast. Send each message only to the agents that must act on it.
- Keep subjects at 80 characters or fewer.
- If the Agent Mail tools are not available, write `AGENT_MAIL_UNAVAILABLE` as the first line of
  your reply and continue the task. The coordinator then reads your pane.
