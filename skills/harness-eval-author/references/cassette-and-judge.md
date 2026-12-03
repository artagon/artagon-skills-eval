# MCP replay and blind judging

Use `"mcp_servers": {"docs": {"name": "docs", "transport": "cassette_replay", "cassette_path": "fixtures/docs.json"}}` in an arm. The map key must equal the server name. Keep the path relative to the target repository.

## Cassette fixture

The standalone cassette code in `artagon_eval_core.shell.cassette_io` hashes the canonical request using RFC 8785. For normalized matching it replaces workspace and trial-root prefixes with `${WS}` and `${TRIAL_ROOT}`. An interaction can also match declared keys. Repeated requests consume responses in order, then use the optional default response. Inspect `mcp_calls.cassette_miss` when a request has no match.

```json
{
  "schema_version": "harness-eval-cassette/v1",
  "server_name": "docs",
  "protocol_version": "2026-07-28",
  "server_version": "1.0.0",
  "tools": [
    {
      "name": "lookup_doc",
      "description": "Look up fixture documentation by topic.",
      "inputSchema": {
        "type": "object",
        "properties": {"topic": {"type": "string"}},
        "required": ["topic"]
      }
    }
  ],
  "interactions": [
    {
      "method": "tools/call",
      "tool_name": "lookup_doc",
      "match_keys": {"topic": "retry"},
      "responses": [
        {
          "result": {
            "content": [{"type": "text", "text": "Use exponential backoff with jitter."}],
            "isError": false
          }
        }
      ]
    }
  ]
}
```

Cassette execution requires a configured replay command. Preflight alone does not demonstrate that a fixture replays.

## Judge selection

Use `judge.member` for one enabled judge, or `judge.panel` for a panel of at least three members. Each member specifies its harness and can specify a model, effort, and auth. Resolve the actual model vendor for routed harnesses before checking independence. Choose judges whose harness and model vendor families are disjoint from the evaluated arms. If no disjoint judge is available, retain the deterministic verifier.

Keep identifying metadata and credentials out of judge inputs. Record a judge score only when the campaign provides evidence that judging ran.
