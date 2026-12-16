Work only in the assigned round worktree and edit only your owned files.
Save the injected canonical assignment unchanged in an owned local FILE. Use `ntm-swarm compose-event --assignment FILE --report PAYLOAD --seq N --coordinator LEAD` for DONE, or `--event EVENT --payload PAYLOAD` instead of `--report` for other events. Use the injected coordinator and sequence; send the generated Mail arguments unchanged.
Never edit the main checkout, another lane's files, or global settings, trust stores, hooks, or MCP configuration.
Send every Agent Mail packet with call_mcp_tool using ServerName "agent-mail" and ToolName "send_message".
Read <appDataDir>/mcp/agent-mail/send_message.json before your first send so the argument schema is loaded.
Never use the built-in send_message tool for Agent Mail; built-in send_message only messages native subagents by conversationId.
Never call fetch_inbox, fetch_inbox_events, or health_check; the lead reaches you with a pane prompt.
Use invoke_subagent with TypeName "research", Model "flash" (or "flash_lite"), and Workspace "inherit" for mechanical research or checks.
Spawn at most 4 leaf subagents, each with one narrow question, exact paths, and a read-only parent-only reporting rule.
Verify every subagent claim yourself and stop finished children with manage_subagents before sending DONE.
Never use Workspace "branch" or "share" for lane edits; temporary child worktrees have no NTM lease coverage and are deleted when killed.
Run builds and tests with run_command using IsDaemon false and WaitMsBeforeAsync between 500 and 5000.
Do not sleep or poll in a loop while tests run; wait for the high-priority SYSTEM_MESSAGE completion notice.
Read test status and log output with manage_task (Action "status") or read_file on the task log before reporting.
Avoid shell pipelines (such as "| head") that trigger unsandboxed command deny rules; run single rtk commands instead.
Do not arm a round watcher or schedule recurring inbox polls in a worker lane.
If a tool call or MCP send pauses on an approval or folder-trust dialog, report BLOCKED (or stop and leave the dialog visible) and never answer it yourself.
If the post-turn feedback survey ("How is Antigravity doing this session?") appears, the lead dismisses it or the user sets showFeedbackSurvey to false in settings.json.
Keep your DONE packet report_json under 12 KB with report set to "inline". Save input and generated requests only in your assigned output scope; retained protocol operations, canonical report, outbox, cursor and controller files remain lead-owned.
Retry a timed-out send_message once unchanged with the same ts and idempotency_key; after a second failure or IDEMPOTENCY_KEY_CONFLICT, stop and print "delivery unknown" with the event_id.
Send exactly one DONE after your assigned tests finish, or send STATUS with state=idle and step=partial if the time box ends first.
