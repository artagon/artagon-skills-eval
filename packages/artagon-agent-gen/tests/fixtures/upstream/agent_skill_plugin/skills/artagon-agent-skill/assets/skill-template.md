---
name: <kebab-case-name, equal to the directory name>
description: <Third-person capability with the key domain terms, in the first ~200 chars>. Use when <the situations, artifacts, and phrases that should load it>. Do not use for <the nearest adjacent task or skill>.
license: <SPDX id>
compatibility: <Required binaries, MCP servers, network access, and harnesses>
metadata:
  owner: <team>
  version: "0.1.0"
---

# <Title>

Skill marker: `<plugin>/<name>/v1`.

<One or two sentences: what the skill produces and the one rule that matters most.>

## Procedure

1. <Inspect the inputs. State what to do when an input or an MCP server is missing.>
2. <Plan, then check the plan before any change.>
3. <Run `scripts/<tool>` for the fragile or deterministic step. Do not do it by hand.>
4. <Verify the postconditions.>

Read [<topic>](references/<topic>.md) only when <condition>.

## Rules

- <A constraint that the model fails without this skill, with the reason.>

## Harmless invocation

Example: `<name> <read-only request>`.

<A read-only command sequence.> Report `mutations=none`.

## Output contract

Return <the exact items that a caller can check>.
