# Stop and partial recovery

On failure, deadline, stop, uncertain compaction or changed context/workspace:
stop assigning work, retain handles and preserve scoped artifacts/dirty results.
Record completed and incomplete work, failures, checks and any possibly running
children/background commands. Parent exit, lease expiry or a stop request is not
proof of quiescence.

Reconcile every potentially writing child and subprocess before release,
reassignment, cleanup or reuse. Obtain observed termination/completion evidence;
if unknown, report BLOCKED and retain ownership with the lead. Preserve child
work before provider kill/worktree cleanup. No automatic destructive reset.

After restart, use a new attempt/context generation when required by the lead.
Revalidate source, ownership, full required skill set, native route/model,
definitions and tool/index roots. Reject stale results even if their file paths
match. Bounded retries must keep exact identity and follow the lead's retry
policy; do not silently launch duplicate children. Return partial evidence to
the parent, which sends the single worker report through the existing protocol.
