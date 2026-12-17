"""Unit, security-hygiene, parity, and Hypothesis tests for domain/mcp."""

from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest
from hypothesis import given, strategies as st
from pydantic import SecretStr, TypeAdapter, ValidationError

from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.config import ProjectScope, UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses import HARNESS_REGISTRY, HarnessId, McpTargetId
from artagon_agent_gen.domain.mcp import (
    McpAccessMode,
    McpBundleSpec,
    McpPermissionsSpec,
    McpPolicyPreset,
    McpPolicySpec,
    McpProviderPolicyOverride,
    McpServerPolicy,
    McpServerSpec,
    McpTimeouts,
    McpToolFilter,
    McpToolGroupEntry,
    McpToolGroupsCatalog,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
    expand_server_aliases,
    project_tool_filter_for_harness,
    resolve_mcp_permissions,
)
from artagon_agent_gen.domain.primitives import (
    RawEnvVarName,
    RawMcpArgStr,
    RawMcpCommandStr,
    RawMcpHeaderName,
    RawMcpServerKey,
    RawMcpToolPattern,
)
from artagon_agent_gen.domain.security import EnvRefValue, LiteralSecretValue
from artagon_agent_gen.domain.validation_errors import public_validation_errors

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
BUNDLED_CATALOG_PATH = (
    PACKAGE_ROOT / "src" / "artagon_agent_gen" / "shell" / "mcp" / "data" / "mcp-tool-groups.json"
)


def _load_v2_catalog() -> McpToolGroupsCatalog:
    return McpToolGroupsCatalog.model_validate_json(
        BUNDLED_CATALOG_PATH.read_text(encoding="utf-8")
    )


@pytest.mark.parametrize(
    ("transport_tag", "cls"),
    [
        pytest.param("http", StreamableHttpMcpServer, id="streamable-http"),
        pytest.param("sse", SseMcpServer, id="sse"),
    ],
)
def test_remote_mcp_base_shared_header_and_bearer_validators(
    transport_tag: str,
    cls: type[StreamableHttpMcpServer] | type[SseMcpServer],
) -> None:
    """BOTH StreamableHttpMcpServer and SseMcpServer enforce identical auth/header checks [SOL-2]."""
    valid = TypeAdapter(McpServerSpec).validate_python(
        {
            "transport": transport_tag,
            "url": "https://mcp.example.com/v1",
            "bearerTokenEnvVar": "MCP_TOKEN",
            "headers": {"X-Trace": {"kind": "env_ref", "env_var": "TRACE_ID"}},
        }
    )
    assert isinstance(valid, cls)
    assert valid.bearer_token_env_var == RawEnvVarName("MCP_TOKEN")

    # Duplicate header differing only by case rejected on BOTH HTTP and SSE
    with pytest.raises(ValidationError):
        TypeAdapter(McpServerSpec).validate_python(
            {
                "transport": transport_tag,
                "url": "https://mcp.example.com/v1",
                "headers": {
                    "X-Api-Key": {"kind": "env_ref", "env_var": "KEY_A"},
                    "x-api-key": {"kind": "env_ref", "env_var": "KEY_B"},
                },
            }
        )

    # bearer_token_env_var + Authorization header conflict rejected on BOTH HTTP and SSE
    for auth_header in ("Authorization", "authorization", "AUTHORIZATION"):
        with pytest.raises(ValidationError):
            TypeAdapter(McpServerSpec).validate_python(
                {
                    "transport": transport_tag,
                    "url": "https://mcp.example.com/v1",
                    "bearer_token_env_var": "MCP_TOKEN",
                    "headers": {auth_header: {"kind": "env_ref", "env_var": "OTHER_TOKEN"}},
                }
            )

    # Hop-by-hop header and non-loopback plain HTTP rejected
    with pytest.raises(ValidationError):
        TypeAdapter(McpServerSpec).validate_python(
            {
                "transport": transport_tag,
                "url": "https://mcp.example.com/v1",
                "headers": {"Connection": {"kind": "env_ref", "env_var": "X"}},
            }
        )
    with pytest.raises(ValidationError):
        TypeAdapter(McpServerSpec).validate_python(
            {"transport": transport_tag, "url": "http://example.com/mcp"}
        )

    # Loopback HTTP accepted
    loopback = TypeAdapter(McpServerSpec).validate_python(
        {"transport": transport_tag, "url": "http://127.0.0.1:8765/mcp"}
    )
    assert isinstance(loopback, cls)


def test_mcp_tool_filter_codex_allow_deny_and_antigravity_projection() -> None:
    """Codex allows allowlist+narrower denylist; Antigravity refuses lossy widening [SOL-8]."""
    codex_profile = HARNESS_REGISTRY[HarnessId.CODEX]
    agy_profile = HARNESS_REGISTRY[HarnessId.ANTIGRAVITY]

    # Codex allowlist + narrower denylist accepted and preserved unchanged
    wildcard_narrow = McpToolFilter(
        enabled_tools=(RawMcpToolPattern("read_*"),),
        disabled_tools=(RawMcpToolPattern("read_secret"),),
    )
    assert project_tool_filter_for_harness(wildcard_narrow, codex_profile) == wildcard_narrow

    # Exact overlap rejected on canonical McpToolFilter
    with pytest.raises(ValidationError):
        McpToolFilter(
            enabled_tools=(RawMcpToolPattern("search"),),
            disabled_tools=(RawMcpToolPattern("search"),),
        )

    # Antigravity refuses lossy widening when wildcard allowlist has narrower denylist
    with pytest.raises(DomainError) as widen_err:
        project_tool_filter_for_harness(wildcard_narrow, agy_profile)
    assert widen_err.value.exit_code is ExitCode.POLICY
    assert widen_err.value.reason_code is ReasonCode.LOSSY_TOOL_FILTER

    # Antigravity also refuses when wildcard denylist matches a literal enabled tool
    wildcard_deny = McpToolFilter(
        enabled_tools=(RawMcpToolPattern("read_file"), RawMcpToolPattern("write_file")),
        disabled_tools=(RawMcpToolPattern("write_*"),),
    )
    with pytest.raises(DomainError) as deny_match_err:
        project_tool_filter_for_harness(wildcard_deny, agy_profile)
    assert deny_match_err.value.exit_code is ExitCode.POLICY
    assert deny_match_err.value.reason_code is ReasonCode.LOSSY_TOOL_FILTER

    # Disjoint exact literals project losslessly onto Antigravity allowlist
    disjoint_exact = McpToolFilter(
        enabled_tools=(RawMcpToolPattern("search"),),
        disabled_tools=(RawMcpToolPattern("delete"),),
    )
    projected = project_tool_filter_for_harness(disjoint_exact, agy_profile)
    assert projected == McpToolFilter(
        enabled_tools=(RawMcpToolPattern("search"),), disabled_tools=()
    )

    # Empty allowlist projects losslessly onto Antigravity empty allowlist
    empty_allow = McpToolFilter(enabled_tools=(), disabled_tools=(RawMcpToolPattern("delete"),))
    assert project_tool_filter_for_harness(empty_allow, agy_profile) == McpToolFilter(
        enabled_tools=(), disabled_tools=()
    )

    # Already mutually exclusive filters pass through untouched
    deny_only = McpToolFilter(enabled_tools=None, disabled_tools=(RawMcpToolPattern("delete"),))
    assert project_tool_filter_for_harness(deny_only, agy_profile) == deny_only


@pytest.mark.parametrize(
    "untagged_payload",
    [
        pytest.param({"command": "uvx", "args": ["qmd"]}, id="stdio-missing-transport"),
        pytest.param({"url": "https://mcp.example.com/v1"}, id="http-missing-transport"),
        pytest.param(
            {"url": "https://mcp.example.com/sse", "bearerTokenEnvVar": "TOK"},
            id="sse-missing-transport",
        ),
    ],
)
def test_untagged_mcp_server_rejected_by_pydantic_and_json_schema(
    untagged_payload: dict[str, object],
) -> None:
    """Missing transport tag rejected by BOTH Pydantic and Draft 2020-12 Schema [SOL-7]."""
    adapter: TypeAdapter[McpServerSpec] = TypeAdapter(McpServerSpec)
    with pytest.raises(ValidationError):
        adapter.validate_python(untagged_payload)
    schema = adapter.json_schema(mode="validation")
    jsonschema.Draft202012Validator.check_schema(schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(schema).validate(untagged_payload)


def test_numeric_literal_and_timeout_bool_guards() -> None:
    """Boolean values MUST fail numeric Literal[1] and StrictInt timeout fields [SOL-14]."""
    with pytest.raises(ValidationError):
        McpBundleSpec.model_validate({"schema_version": True})
    assert McpBundleSpec.model_validate({"schema_version": 1}).schema_version == 1
    assert McpBundleSpec.model_validate({"schema_version": "mcp-sync/v1"}).schema_version == (
        "mcp-sync/v1"
    )

    with pytest.raises(ValidationError):
        McpToolGroupsCatalog.model_validate(
            {
                "schema_version": True,
                "presets": {"strict": {"default": "ask"}},
                "servers": {},
            }
        )
    with pytest.raises(ValidationError):
        McpTimeouts.model_validate({"startup_timeout_sec": True})
    with pytest.raises(ValidationError):
        McpTimeouts.model_validate({"toolTimeoutMs": False})


def test_project_scope_rejects_literal_secrets_secret_args_and_secret_urls() -> None:
    """ProjectScope forbids LiteralSecretValue, secret CLI args, and secret URL queries [OPUS-8]."""
    # 1. LiteralSecretValue in stdio env rejected even if allow_literal_secrets=True
    with pytest.raises(ValidationError):
        McpBundleSpec(
            scope=ProjectScope(kind="project"),
            allow_literal_secrets=True,
            servers=pmap_from(
                {
                    RawMcpServerKey("qmd"): StdioMcpServer(
                        transport="stdio",
                        command=RawMcpCommandStr("qmd"),
                        env=pmap_from(
                            {
                                RawEnvVarName("API_TOKEN"): LiteralSecretValue(
                                    kind="literal_secret",
                                    value=SecretStr("super-secret"),
                                )
                            }
                        ),
                    )
                }
            ),
        )

    # 2. LiteralSecretValue in HTTP and SSE headers rejected
    for transport_tag in ("http", "sse"):
        with pytest.raises(ValidationError):
            McpBundleSpec.model_validate(
                {
                    "scope": {"kind": "project"},
                    "servers": {
                        "context7": {
                            "transport": transport_tag,
                            "url": "https://mcp.example.com/v1",
                            "headers": {
                                "X-Api-Key": {
                                    "kind": "literal_secret",
                                    "value": "inline-secret-value",
                                }
                            },
                        }
                    },
                }
            )

    # 3. Secret-like CLI args rejected in ProjectScope
    bad_arg_cases = (
        ("--token=abc123",),
        ("--api-key", "secret-val"),
        ("--token",),
        ("sk-proj-1234567890abcdef",),
        ("https://api.example.com/v1?token=leak",),
    )
    for bad_args in bad_arg_cases:
        with pytest.raises(ValidationError):
            McpBundleSpec(
                scope=ProjectScope(kind="project"),
                servers=pmap_from(
                    {
                        RawMcpServerKey("qmd"): StdioMcpServer(
                            transport="stdio",
                            command=RawMcpCommandStr("qmd"),
                            args=tuple(RawMcpArgStr(a) for a in bad_args),
                        )
                    }
                ),
            )

    # 4. Secret-like URL query params rejected on HTTP and SSE in ProjectScope
    for bad_url in (
        "https://mcp.example.com/v1?api_key=abc123",
        "https://mcp.example.com/v1?token=xyz",
        "https://mcp.example.com/v1?key=secret",
        "https://mcp.example.com/v1?q=ghp_1234567890abcdef12",
    ):
        with pytest.raises(ValidationError):
            McpBundleSpec.model_validate(
                {
                    "scope": {"kind": "project"},
                    "servers": {"context7": {"transport": "http", "url": bad_url}},
                }
            )

    # 5. Clean ProjectScope with EnvRefValue, harmless args/query, and project-only server succeeds
    clean = McpBundleSpec(
        scope=ProjectScope(kind="project"),
        servers=pmap_from(
            {
                RawMcpServerKey("serena"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("serena"),
                    args=(RawMcpArgStr("--project"), RawMcpArgStr(".")),
                    env=pmap_from(
                        {
                            RawEnvVarName("SERENA_ENV"): EnvRefValue(
                                kind="env_ref",
                                env_var=RawEnvVarName("SERENA_ENV"),
                            )
                        }
                    ),
                ),
                RawMcpServerKey("context7"): StreamableHttpMcpServer(
                    transport="http",
                    url="https://mcp.example.com/v1?mode=readonly",
                    headers=pmap_from(
                        {
                            RawMcpHeaderName("X-Api-Key"): EnvRefValue(
                                kind="env_ref",
                                env_var=RawEnvVarName("CONTEXT7_API_KEY"),
                            )
                        }
                    ),
                ),
            }
        ),
    )
    assert clean.has_stdio_servers() is True


def test_user_scope_rules_disabled_servers_and_effective_filtering() -> None:
    # UserScope rejects LiteralSecretValue unless allow_literal_secrets=True
    literal_payload = {
        "scope": {"kind": "user"},
        "servers": {
            "context7": {
                "transport": "http",
                "url": "https://mcp.example.com/v1",
                "headers": {"X-Api-Key": {"kind": "literal_secret", "value": "tok-123"}},
            }
        },
    }
    with pytest.raises(ValidationError):
        McpBundleSpec.model_validate(literal_payload)

    allowed = McpBundleSpec.model_validate({**literal_payload, "allow_literal_secrets": True})
    assert allowed.scope == UserScope(kind="user")
    assert allowed.has_stdio_servers() is False

    # UserScope rejects project-only servers in servers, policy.include, and policy.permissions
    with pytest.raises(ValidationError):
        McpBundleSpec.model_validate(
            {
                "scope": {"kind": "user"},
                "servers": {"serena": {"transport": "stdio", "command": "serena"}},
            }
        )
    with pytest.raises(ValidationError):
        McpBundleSpec.model_validate({"scope": {"kind": "user"}, "policy": {"include": ["idea"]}})
    with pytest.raises(ValidationError):
        McpBundleSpec.model_validate(
            {
                "scope": {"kind": "user"},
                "policy": {"permissions": {"servers": {"ast-grep": "read-only"}}},
            }
        )

    # Disabled research servers rejected in active slots but permitted in policy.exclude
    with pytest.raises(ValidationError):
        McpBundleSpec.model_validate(
            {"servers": {"gemini-search": {"transport": "stdio", "command": "gemini-search"}}}
        )
    bundle = McpBundleSpec.model_validate(
        {
            "providers": ["claude", "agy", "grok-build"],
            "servers": {
                "claude-code-docs": {"transport": "http", "url": "https://docs.example.com/c"},
                "openai-docs": {"transport": "http", "url": "https://docs.example.com/o"},
                "github-docs": {"transport": "http", "url": "https://docs.example.com/g"},
                "tavily": {"transport": "http", "url": "https://tavily.example.com/mcp"},
            },
            "policy": {
                "include": ["cli-docs", "tavily"],
                "exclude": ["openai-docs", "gemini-search"],
                "agents": ["agy", "claude"],
            },
        }
    )
    assert bundle.providers == (HarnessId.CLAUDE, HarnessId.ANTIGRAVITY, HarnessId.GROK)
    assert bundle.effective_providers() == (HarnessId.ANTIGRAVITY, HarnessId.CLAUDE)
    assert bundle.effective_providers((HarnessId.CODEX,)) == (HarnessId.CODEX,)
    assert tuple(str(k) for k in bundle.effective_server_names()) == (
        "claude-code-docs",
        "github-docs",
        "tavily",
    )
    assert set(str(k) for k in bundle.effective_servers()) == {
        "claude-code-docs",
        "github-docs",
        "tavily",
    }
    assert bundle.policy.has_permissions_config() is False
    assert McpBundleSpec(providers=(HarnessId.CLAUDE,)).effective_providers() == (HarnessId.CLAUDE,)

    # Empty providers, duplicate providers, and duplicate provider overrides rejected
    with pytest.raises(ValidationError):
        McpBundleSpec.model_validate({"providers": []})
    with pytest.raises(ValidationError):
        McpBundleSpec.model_validate({"providers": ["antigravity", "agy"]})
    with pytest.raises(ValidationError):
        McpPermissionsSpec.model_validate(
            {"providers": {"agy": {"default": "ask"}, "antigravity": {"default": "deny"}}}
        )
    with pytest.raises(ValidationError):
        McpToolGroupsCatalog.model_validate({"presets": {}, "servers": {}})

    assert expand_server_aliases(("cli-docs", "github-docs")) == (
        "claude-code-docs",
        "openai-docs",
        "github-docs",
    )


def test_catalog_invariants_and_public_validation_error_zero_leak() -> None:
    catalog = _load_v2_catalog()
    assert len(catalog.presets) == 5
    found_alias, entry = catalog.lookup_server("deep-research-custom")
    assert found_alias is True
    assert RawMcpToolPattern("deep_research") in entry.write
    found_missing, empty_entry = catalog.lookup_server("totally-unknown-mcp")
    assert found_missing is False
    assert empty_entry == McpToolGroupEntry()

    # Duplicate or overlapping tools in McpToolGroupEntry rejected
    with pytest.raises(ValidationError):
        McpToolGroupEntry(read=(RawMcpToolPattern("a"), RawMcpToolPattern("a")))
    with pytest.raises(ValidationError):
        McpToolGroupEntry(read=(RawMcpToolPattern("a"),), never=(RawMcpToolPattern("a"),))

    # ValidationError projection masks map keys & bad union tags (zero secret canary leak [OPUS-7])
    canary = "SECRET_TAG_CANARY_98765"
    with pytest.raises(ValidationError) as exc_info:
        McpBundleSpec.model_validate(
            {
                "servers": {
                    "context7": {"transport": canary, "url": "https://mcp.example.com/v1"},
                }
            }
        )
    projected = public_validation_errors(exc_info.value, McpBundleSpec)
    assert canary not in str(projected)
    assert projected[0]["loc"] == ["servers", "<key>"]


@pytest.mark.parametrize(
    "v2_preset",
    [
        pytest.param(McpPolicyPreset.STRICT, id="strict"),
        pytest.param(McpPolicyPreset.READ_ONLY, id="read-only"),
        pytest.param(McpPolicyPreset.DEVELOPER, id="developer"),
        pytest.param(McpPolicyPreset.RESEARCH, id="research"),
        pytest.param(McpPolicyPreset.AUTONOMOUS, id="autonomous"),
    ],
)
@pytest.mark.parametrize("trusted", [True, False], ids=["trusted", "untrusted"])
def test_resolve_mcp_permissions_invariants_across_all_presets_and_providers(
    v2_preset: McpPolicyPreset,
    trusted: bool,
) -> None:
    """Verify v2 domain/mcp/permissions invariants across all 5 presets x 6 providers x trust."""
    v2_catalog = _load_v2_catalog()
    servers = (
        "agent-mail",
        "github",
        "serena",
        "playwright",
        "deep-research-custom",
        "unknown-custom-server",
    )

    v2_policy = McpPolicySpec(
        preset=v2_preset,
        permissions=McpPermissionsSpec(
            servers=pmap_from(
                {
                    RawMcpServerKey("github"): McpServerPolicy(
                        allow=(RawMcpToolPattern("delete_file"), RawMcpToolPattern("create_issue")),
                        ask=(RawMcpToolPattern("list_issues"),),
                    ),
                    RawMcpServerKey("unknown-custom-server"): McpAccessMode.DENY,
                }
            ),
            providers=pmap_from(
                {
                    HarnessId.ANTIGRAVITY: McpProviderPolicyOverride(
                        servers=pmap_from({RawMcpServerKey("playwright"): McpAccessMode.ASK})
                    )
                }
            ),
        ),
    )

    providers: tuple[McpTargetId, ...] = (
        HarnessId.CLAUDE,
        HarnessId.CODEX,
        HarnessId.COPILOT,
        HarnessId.ANTIGRAVITY,
        HarnessId.KIMI,
        HarnessId.GROK,
    )
    for v2_prov in providers:
        v2_res = resolve_mcp_permissions(
            v2_policy, servers, v2_catalog, trusted=trusted, provider=v2_prov
        )
        # Verify never-allow warning, unknown-server warning, and wildcard deny on unknown DENY
        assert any("never-allow tool 'delete_file'" in w for w in v2_res.warnings)
        assert any("unknown-custom-server" in w for w in v2_res.warnings)
        assert v2_res.servers["unknown-custom-server"].deny == ("*",)
        assert "delete_file" in v2_res.servers["github"].deny
        assert "delete_file" not in v2_res.servers["github"].allow
        assert "list_issues" in v2_res.servers["github"].ask
        if v2_prov is HarnessId.ANTIGRAVITY:
            assert v2_res.servers["playwright"].allow == ()
        if not trusted:
            for srv_perm in v2_res.servers.values():
                assert srv_perm.allow == ()
        else:
            assert "create_issue" in v2_res.servers["github"].allow


@st.composite
def _policy_case_st(draw: st.DrawFn) -> tuple[McpPolicySpec, tuple[str, ...], bool]:
    preset = draw(st.one_of(st.none(), st.sampled_from(tuple(McpPolicyPreset))))
    default_mode = draw(st.one_of(st.none(), st.sampled_from(tuple(McpAccessMode))))
    servers = tuple(
        draw(
            st.lists(
                st.sampled_from(("agent-mail", "github", "serena", "qmd", "custom-mcp")),
                min_size=1,
                max_size=4,
                unique=True,
            )
        )
    )
    tool_pool = st.sampled_from(
        ("delete_file", "search_code", "create_issue", "execute_shell_command", "query")
    )
    gh_rule = McpServerPolicy(
        mode=draw(st.one_of(st.none(), st.sampled_from(tuple(McpAccessMode)))),
        allow=tuple(
            RawMcpToolPattern(t) for t in draw(st.lists(tool_pool, max_size=3, unique=True))
        ),
        ask=tuple(RawMcpToolPattern(t) for t in draw(st.lists(tool_pool, max_size=2, unique=True))),
        deny=tuple(
            RawMcpToolPattern(t) for t in draw(st.lists(tool_pool, max_size=2, unique=True))
        ),
    )
    policy = McpPolicySpec(
        preset=preset,
        permissions=McpPermissionsSpec(
            default=default_mode,
            servers=pmap_from({RawMcpServerKey("github"): gh_rule}),
        ),
    )
    return policy, servers, draw(st.booleans())


@given(case=_policy_case_st())
def test_property_v2_permissions_disjoint_trust_and_never_allow(
    case: tuple[McpPolicySpec, tuple[str, ...], bool],
) -> None:
    policy, servers, trusted = case
    catalog = _load_v2_catalog()
    resolved = resolve_mcp_permissions(
        policy, servers, catalog, trusted=trusted, provider=HarnessId.CLAUDE
    )
    for srv, entry in resolved.servers.items():
        allow_s, ask_s, deny_s = set(entry.allow), set(entry.ask), set(entry.deny)
        assert not (allow_s & ask_s)
        assert not (allow_s & deny_s)
        assert not (ask_s & deny_s)
        assert entry.allow == tuple(sorted(allow_s))
        assert entry.ask == tuple(sorted(ask_s))
        assert entry.deny == tuple(sorted(deny_s))
        if not trusted:
            assert entry.allow == ()
        found, cat = catalog.lookup_server(srv)
        if found:
            for never_tool in cat.never:
                assert str(never_tool) in deny_s
                assert str(never_tool) not in allow_s
                assert str(never_tool) not in ask_s
