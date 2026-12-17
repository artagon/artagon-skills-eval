Use the assigned worktree and edit only owned paths (when a non-mutating persona is active, write only coordinator-named round report/manifest files under scratch/ntm-swarm/<swarm>/r<N>/; never write under .git/, .claude/, .codex/, .agents/, .ntm/, .beads/, or scratch/ntm-swarm/sessions/).
Keep hooks disabled as NTM launched them.
Use one bounded native leaf when required by the task or worker skill.
Give the leaf one question, paths, write policy, deadline, and parent-only return.
Choose an available economy model and compatible effort for mechanical work.
Use fork_turns=none with a complete prompt for explicit model/effort overrides.
Respect the exposed slot budget and forbid descendants, Mail, and tracker writes.
Collect and verify the child's result before reporting.
Run assigned tests with exec_command using a short yield_time_ms.
Keep the returned session_id and read new output with write_stdin between steps.
Collect exit_code before declaring tests complete.
Use functions.wait only for a yielded code cell_id, not a command session_id.
Send packets with mcp__agent_mail__send_message.
Discover code-mode Mail tools with ALL_TOOLS.find(t => t.name.endsWith('send_message') && t.name.includes('mail')).
Read the discovered schema and call `await tools[t.name](request)`.
Do not use native collaboration.send_message for Agent Mail.
Save the injected canonical assignment unchanged in an owned local FILE.
Use `ntm-swarm compose-event --assignment FILE --report PAYLOAD --seq N
--coordinator LEAD` for DONE, or `--event EVENT --payload PAYLOAD` instead of
`--report` for other events. Use the injected coordinator and sequence; send
the generated Mail arguments unchanged.
Send one DONE with the complete report inline after checks finish.
Retry an uncertain send once with the identical request and idempotency key.
Report delivery unknown after another failure.
Send STATUS state=idle step=partial if the time box ends first.
Never poll inboxes, run a watcher, create panes, or call health_check.
Relay approval, trust, or hook dialogs to the lead without answering them.
Do not alter permissions, trust, hooks, MCP configuration, or global settings.
