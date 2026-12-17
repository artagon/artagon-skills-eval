"""Core Tier-2 domain ADT, collection, evolve(), error algebra, secret, and fake tests."""

from __future__ import annotations

import copy
import json
import os
import pickle
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Literal

import jsonschema
import pytest
from pydantic import (
    AliasChoices,
    BeforeValidator,
    Field,
    SecretStr,
    StrictInt,
    TypeAdapter,
    ValidationError,
    computed_field,
)
from rpds import HashTrieMap, HashTrieSet

from artagon_agent_gen.domain.base import (
    ExactInt,
    FiniteFloat,
    FrozenBase,
    FrozenModel,
    _reject_bool,
)
from artagon_agent_gen.domain.collections import (
    JsonValue,
    PersistentMap,
    PersistentSet,
    SortedUniqueStrTuple,
    pmap_delete,
    pmap_empty,
    pmap_from,
    pmap_merge,
    pmap_set,
    pset_add,
    pset_empty,
    pset_from,
)
from artagon_agent_gen.domain.errors import (
    BatchResult,
    DomainError,
    Err,
    ExitCode,
    FatalInvariantError,
    Ok,
    ReasonCode,
    Result,
)
from artagon_agent_gen.domain.primitives import (
    AgentSlug,
    EnvVarName,
    FileMode,
    KebabSlug,
    LoopbackOrHttpsUrl,
    McpArgStr,
    McpCommandStr,
    McpHeaderName,
    McpServerKey,
    McpToolPattern,
    NonEmptyPrompt,
    NonNegativeInt,
    PathTemplate,
    PositiveInt,
    RawEnvVarName,
    RawSafeRelPath,
    SafeRelPath,
    SafeText,
    Sha256Hex,
    SingleLineDescription,
    SpecSkillName,
)
from artagon_agent_gen.domain.security.secrets import (
    EnvRefValue,
    LiteralSecretValue,
    McpSecretOrRef,
)
from artagon_agent_gen.ports.emitter import (
    ArtifactEmitter,
    ConfigMergeEmitter,
    GeneratedArtifact,
    PermissionView,
    PlannedMergeOp,
)
from artagon_agent_gen.ports.env import EnvPort
from artagon_agent_gen.ports.filesystem import FilesystemPort, WriteEntry
from artagon_agent_gen.ports.git import GitPort
from artagon_agent_gen.ports.templates import TemplatePort

from ._support.fakes.env_git import (
    FrozenEnvFake,
    RecordingArtifactEmitterFake,
    RecordingMergeEmitterFake,
    StaticGitFake,
    StubTemplateAdapter,
)
from ._support.fakes.filesystem import InMemoryFilesystemFake


class _NestedChild(FrozenBase):
    quota: PositiveInt = 1
    display_name: str = Field(default="default", alias="displayName")


class _StrictEnvelope(FrozenModel):
    child: _NestedChild = Field(default_factory=_NestedChild)
    labels: PersistentMap[str, PositiveInt] = Field(default_factory=pmap_empty)
    tags: PersistentSet[str] = Field(default_factory=pset_empty)
    sorted_caps: SortedUniqueStrTuple = ()
    note: str = Field(default="unset", validation_alias=AliasChoices("note", "legacyNote"))
    version: Annotated[Literal[1], BeforeValidator(_reject_bool)] = 1

    @computed_field
    @property
    def label_count(self) -> int:
        return len(self.labels)


class _CollisionModel(FrozenBase):
    legacy_note: str = "old"
    active_note: str = Field(default="new", validation_alias="legacy_note")


class _PrimitivesSample(FrozenBase):
    agent: AgentSlug
    server: McpServerKey
    slug: KebabSlug
    env_var: EnvVarName
    rel_path: SafeRelPath
    digest: Sha256Hex
    pos: PositiveInt
    nonneg: NonNegativeInt
    mode: FileMode
    ratio: FiniteFloat
    desc: SingleLineDescription
    prompt: NonEmptyPrompt
    text: SafeText
    url: LoopbackOrHttpsUrl
    cmd: McpCommandStr
    arg: McpArgStr
    header: McpHeaderName
    tool: McpToolPattern
    tmpl: PathTemplate
    skill: SpecSkillName


def test_frozen_model_evolve_with_hash_trie_defaults_and_fields_set() -> None:
    env = _StrictEnvelope()
    assert env.model_fields_set == set()
    assert isinstance(env.labels, HashTrieMap)
    assert isinstance(env.tags, HashTrieSet)

    evolved = env.evolve(labels=pmap_set(env.labels, "alpha", 3), legacyNote="updated")
    assert evolved.model_fields_set == {"labels", "note"}
    assert evolved.labels["alpha"] == 3
    assert evolved.note == "updated"
    assert evolved.label_count == 1
    assert evolved.model_dump(exclude_unset=True) == {
        "labels": {"alpha": 3},
        "note": "updated",
        "label_count": 1,
    }
    assert env.labels == HashTrieMap()


def test_evolve_rejects_nested_wire_alias_dict_and_accepts_typed_or_canonical() -> None:
    env = _StrictEnvelope()
    # Raw wire-aliased nested dict MUST be rejected because evolve validates by_alias=False [SOL-9]
    with pytest.raises(ValidationError):
        env.evolve(child={"quota": 2, "displayName": "wire"})

    # Typed model instance succeeds
    typed_ok = env.evolve(child=_NestedChild(quota=4, display_name="typed"))
    assert typed_ok.child.quota == 4
    assert typed_ok.child.display_name == "typed"

    # Canonical nested dict also succeeds on FrozenBase child
    canon_ok = env.evolve(child={"quota": 5, "display_name": "canonical"})
    assert canon_ok.child.display_name == "canonical"


def test_evolve_key_collision_and_nested_revalidation() -> None:
    rec = _CollisionModel.model_validate(
        {"legacy_note": "x", "active_note": "y"},
        by_alias=False,
        by_name=True,
    )
    assert rec.evolve().active_note == "y"
    assert rec.evolve(active_note="z").active_note == "z"
    with pytest.raises(ValueError, match="Ambiguous"):
        rec.evolve(legacy_note="ambiguous")

    env = _StrictEnvelope()
    with pytest.raises(ValueError, match="Duplicate"):
        env.evolve(note="a", legacyNote="b")
    with pytest.raises(ValueError, match="Unknown"):
        env.evolve(CANARY_UNKNOWN="x")

    # revalidate_instances="always" rejects model_construct invalid child!
    bad_child = _NestedChild.model_construct(quota=-7, display_name="bad")
    with pytest.raises(ValidationError):
        _StrictEnvelope(child=bad_child)


def test_persistent_map_and_set_parity_hashing_pickle_and_schema() -> None:
    # Preconstructed invalid HashTrieMap / HashTrieSet rejected in Python mode (no bypass!)
    with pytest.raises(ValidationError):
        _StrictEnvelope.model_validate({"labels": HashTrieMap({"a": -1})})
    with pytest.raises(ValidationError):
        _StrictEnvelope.model_validate({"tags": HashTrieSet([123])})

    json_inst = _StrictEnvelope.model_validate_json(
        '{"labels": {"b": 2, "a": 1}, "tags": ["z", "a"], "sorted_caps": ["b", "a", "b"]}'
    )
    py_inst = _StrictEnvelope.model_validate(
        {
            "labels": pmap_from({"a": 1, "b": 2}),
            "tags": pset_from(["a", "z"]),
            "sorted_caps": ("b", "a", "b"),
        }
    )
    assert json_inst == py_inst
    assert json_inst.sorted_caps == ("a", "b")
    assert hash(json_inst) == hash(py_inst)
    assert copy.deepcopy(json_inst) == json_inst
    assert pickle.loads(pickle.dumps(json_inst)) == json_inst  # noqa: S301

    # Helper functional updates preserve immutability
    m0: PersistentMap[str, int] = pmap_empty()
    m1 = pmap_set(m0, "k1", 10)
    m2 = pmap_merge(m1, {"k2": 20})
    m3 = pmap_delete(m2, "k1")
    assert dict(m0) == {}
    assert dict(m2) == {"k1": 10, "k2": 20}
    assert dict(m3) == {"k2": 20}

    s0: PersistentSet[str] = pset_empty()
    s1 = pset_add(s0, "x")
    assert set(s0) == set()
    assert set(s1) == {"x"}

    # Draft 2020-12 JSON Schema parity on BOTH validation & serialization modes
    adapter = TypeAdapter(_StrictEnvelope)
    val_schema = adapter.json_schema(mode="validation")
    ser_schema = adapter.json_schema(mode="serialization")
    jsonschema.Draft202012Validator.check_schema(val_schema)
    jsonschema.Draft202012Validator.check_schema(ser_schema)
    labels_def = ser_schema["$defs"]["PersistentMap_str_PositiveInt_"]
    assert labels_def["additionalProperties"] == {"$ref": "#/$defs/PositiveInt"}
    assert val_schema["$defs"]["PersistentMap_str_PositiveInt_"] == labels_def
    dumped = json.loads(json_inst.model_dump_json(by_alias=True))
    jsonschema.Draft202012Validator(ser_schema).validate(dumped)

    # Runtime immutability on FrozenBase and FrozenModel
    with pytest.raises(ValidationError):
        json_inst.note = "mutated"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        json_inst.child.quota = 99  # type: ignore[misc]


def test_json_value_recursive_and_rejects_non_finite() -> None:
    adapter = TypeAdapter(JsonValue)
    py_val = adapter.validate_python(
        {"flag": True, "num": 1, "flt": 2.5, "nil": None, "seq": (1, "two", {"k": "v"})}
    )
    assert isinstance(py_val, HashTrieMap)
    assert py_val["flag"] is True
    assert type(py_val["num"]) is int

    json_val = adapter.validate_json('{"flag": false, "arr": [1, 2.5, null, {"nested": "ok"}]}')
    assert isinstance(json_val, HashTrieMap)

    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError):
            adapter.validate_python(bad)


def test_pythonhashseed_determinism_across_subprocesses() -> None:
    script = (
        "from artagon_agent_gen.domain.base import FrozenModel\n"
        "from artagon_agent_gen.domain.collections import (\n"
        "    PersistentMap, PersistentSet, SortedUniqueStrTuple, pmap_from, pset_from\n"
        ")\n"
        "class M(FrozenModel):\n"
        "    caps: SortedUniqueStrTuple\n"
        "    kv: PersistentMap[str, int]\n"
        "    tags: PersistentSet[str]\n"
        "m = M(\n"
        "    caps=('zeta', 'alpha', 'mu', 'beta', 'alpha'),\n"
        "    kv=pmap_from({'z': 1, 'a': 2, 'm': 3, 'b': 4}),\n"
        "    tags=pset_from(['delta', 'alpha', 'gamma', 'beta']),\n"
        ")\n"
        "print(m.model_dump_json())\n"
    )
    outputs: list[str] = []
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        outputs.append(proc.stdout)
    assert outputs[0] == outputs[1]


def test_runtime_bool_and_finite_float_rejection() -> None:
    # Runtime bool rejection on StrictInt, ExactInt, PositiveInt, NonNegativeInt, FileMode, Literal[1]
    for tp in (StrictInt, ExactInt, PositiveInt, NonNegativeInt, FileMode, FiniteFloat):
        adapter: TypeAdapter[object] = TypeAdapter(tp)
        with pytest.raises(ValidationError):
            adapter.validate_python(True)
        with pytest.raises(ValidationError):
            adapter.validate_python(False)

    with pytest.raises(ValidationError):
        _StrictEnvelope(version=True)  # type: ignore[arg-type]

    float_adapter = TypeAdapter(FiniteFloat)
    assert float_adapter.validate_python(1.5) == 1.5
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError):
            float_adapter.validate_python(bad)


def test_primitives_valid_and_static_errors() -> None:
    sample = _PrimitivesSample.model_validate(
        {
            "agent": "code-reviewer",
            "server": "github_docs",
            "slug": "my-slug-1",
            "env_var": "OPENAI_API_KEY",
            "rel_path": ".claude/agents/reviewer.md",
            "digest": "a" * 64,
            "pos": 1,
            "nonneg": 0,
            "mode": 0o600,
            "ratio": 0.75,
            "desc": "Short single line",
            "prompt": "Line 1\nLine 2",
            "text": "Clean text",
            "url": "https://api.example.com/mcp",
            "cmd": "uvx",
            "arg": "--verbose",
            "header": "X-Custom-Header",
            "tool": "read_*",
            "tmpl": "~/.claude/settings.json",
            "skill": "code-review",
        }
    )
    assert sample.mode == 0o600

    # Hop-by-hop header rejected with static error
    with pytest.raises(ValidationError):
        TypeAdapter(McpHeaderName).validate_python("Transfer-Encoding")
    # Whitespace-only & invalid skill names rejected with static errors
    with pytest.raises(ValidationError):
        TypeAdapter(NonEmptyPrompt).validate_python("   \n\t  ")
    with pytest.raises(ValidationError):
        TypeAdapter(SingleLineDescription).validate_python("   ")
    with pytest.raises(ValidationError):
        TypeAdapter(McpCommandStr).validate_python("   ")
    with pytest.raises(ValidationError):
        TypeAdapter(SpecSkillName).validate_python("bad--skill")
    with pytest.raises(ValidationError):
        TypeAdapter(SpecSkillName).validate_python("bad_skill")

    # PersistentSet serialization of nested BaseModel/collections stays deterministic
    class _SetRecord(FrozenModel):
        records: PersistentSet[_NestedChild]
        nested_items: PersistentSet[tuple[int, str]]

    rec_set = _SetRecord(
        records=pset_from([_NestedChild(quota=2), _NestedChild(quota=1)]),
        nested_items=pset_from([(2, "b"), (1, "a")]),
    )
    dumped_set = json.loads(rec_set.model_dump_json())
    assert [r["quota"] for r in dumped_set["records"]] == [1, 2]
    assert dumped_set["nested_items"] == [[1, "a"], [2, "b"]]


def test_three_lane_errors_and_exit_codes() -> None:
    ok_res: Result[int, str] = Ok(42)
    err_res: Result[int, str] = Err("bad")
    assert ok_res == Ok(42)
    assert err_res == Err("bad")

    batch = BatchResult[int, str](succeeded=(1, 2), failed=("e1",))
    assert batch.all_succeeded is False
    assert batch.success_count == 2
    assert batch.failure_count == 1

    assert int(ExitCode.OK) == 0
    assert int(ExitCode.VALIDATION) == 2
    assert int(ExitCode.POLICY) == 3
    assert int(ExitCode.PATH_SAFETY) == 4
    assert int(ExitCode.IO_CONFIG) == 5
    assert int(ExitCode.TRUST_DENIED) == 6
    assert int(ExitCode.DRIFT) == 10
    assert int(ExitCode.INTERNAL_ERROR) == 70
    assert int(ExitCode.INTERRUPTED) == 130

    with pytest.raises(ValueError, match=r"ExitCode\.OK"):
        DomainError("invalid", exit_code=ExitCode.OK, reason_code=ReasonCode.INTERNAL_ERROR)

    err = DomainError(
        "Drift found",
        exit_code=ExitCode.DRIFT,
        reason_code=ReasonCode.DRIFT_DETECTED,
        details={"files": ("a.md", "b.md"), "count": 2},
    )
    assert err.details["count"] == 2
    dumped = err.to_dict()
    assert dumped["ok"] is False
    assert dumped["exit_code"] == 10
    assert dumped["reason_code"] == "drift_detected"
    assert json.loads(json.dumps(dumped))["details"] == {"count": 2, "files": ["a.md", "b.md"]}

    # Lane 3: FatalInvariantError bypasses `except Exception:`
    caught_by_exception = False

    def _raise_fatal() -> None:
        raise FatalInvariantError("confinement invariant broken")

    def _invoke_under_except_exception() -> None:
        nonlocal caught_by_exception
        try:
            _raise_fatal()
        except Exception:  # noqa: BLE001
            caught_by_exception = True

    with pytest.raises(FatalInvariantError):
        _invoke_under_except_exception()
    assert caught_by_exception is False


def test_mcp_secret_or_ref_and_untagged_negative_parity() -> None:
    adapter = TypeAdapter(McpSecretOrRef)
    env_ref = adapter.validate_python({"kind": "env_ref", "env_var": "API_TOKEN"})
    assert isinstance(env_ref, EnvRefValue)
    lit = adapter.validate_python({"kind": "literal_secret", "value": "sk-secret-value-123"})
    assert isinstance(lit, LiteralSecretValue)
    assert isinstance(lit.value, SecretStr)
    assert "sk-secret-value-123" not in repr(lit)

    # Untagged payloads MUST fail in BOTH Pydantic and Draft 2020-12 JSON Schema [SOL-7]
    schema = adapter.json_schema(mode="validation")
    validator = jsonschema.Draft202012Validator(schema)
    for untagged in ({"env_var": "API_TOKEN"}, {"value": "sk-secret-value-123"}):
        with pytest.raises(ValidationError):
            adapter.validate_python(untagged)
        assert list(validator.iter_errors(untagged)) != []


def test_in_memory_fakes_satisfy_ports_and_fault_injection() -> None:
    fs: FilesystemPort = InMemoryFilesystemFake()
    assert isinstance(fs, InMemoryFilesystemFake)
    root_path = Path("/virtual/workspace")
    fs.add_file(root_path, "keep.txt", b"hello\n", mode=0o600)
    fs.add_symlink(root_path, "link.txt", "/etc/passwd")
    fs.add_symlink(root_path, "bad_dir", "/tmp")
    fs.add_fifo(root_path, "pipe.fifo")
    fs.add_hardlink(root_path, "hard.txt", b"shared", nlink=2)
    fs.add_dir(root_path, "subdir")

    root = fs.open_root(root_path, writable=True)
    snap = fs.read_regular_snapshot(root, RawSafeRelPath("keep.txt"))
    assert snap.exists is True
    assert snap.content == b"hello\n"
    assert snap.mode == 0o600

    # Symlink leaf, symlink ancestor, FIFO, hardlink, and dir leaf all raise PATH_SAFETY
    for unsafe_path, expected_reason in (
        ("link.txt", ReasonCode.SYMLINK_REJECTED),
        ("bad_dir/nested.txt", ReasonCode.SYMLINK_REJECTED),
        ("pipe.fifo", ReasonCode.SPECIAL_FILE_REJECTED),
        ("hard.txt", ReasonCode.HARDLINK_REJECTED),
        ("subdir", ReasonCode.SPECIAL_FILE_REJECTED),
    ):
        with pytest.raises(DomainError) as exc_info:
            fs.read_regular_snapshot(root, RawSafeRelPath(unsafe_path))
        assert exc_info.value.exit_code is ExitCode.PATH_SAFETY
        assert exc_info.value.reason_code is expected_reason

    # CAS success + conflict
    updated = fs.write_atomic_cas(
        root,
        WriteEntry(
            rel_path=RawSafeRelPath("keep.txt"),
            payload=b"v2\n",
            mode=0o600,
            expected_snapshot=snap,
        ),
    )
    assert updated.content == b"v2\n"
    with pytest.raises(DomainError) as cas_exc:
        fs.write_atomic_cas(
            root,
            WriteEntry(
                rel_path=RawSafeRelPath("keep.txt"),
                payload=b"v3\n",
                mode=0o600,
                expected_snapshot=snap,
            ),
        )
    assert cas_exc.value.reason_code is ReasonCode.CAS_CONFLICT

    # File-#2 fault injection leaves file #1 written and file #2 untouched
    fs2 = InMemoryFilesystemFake()
    fs2.inject_fail_on_write_index(2)
    r2 = fs2.open_root(root_path, writable=True)
    fs2.write_atomic_cas(r2, WriteEntry(rel_path=RawSafeRelPath("first.txt"), payload=b"1"))
    with pytest.raises(DomainError) as fail_exc:
        fs2.write_atomic_cas(r2, WriteEntry(rel_path=RawSafeRelPath("second.txt"), payload=b"2"))
    assert fail_exc.value.exit_code is ExitCode.IO_CONFIG
    assert fs2.read_regular_snapshot(r2, RawSafeRelPath("first.txt")).exists is True
    assert fs2.read_regular_snapshot(r2, RawSafeRelPath("second.txt")).exists is False

    # Short write fault injection preserves existing bytes
    fs2.inject_short_write("first.txt")
    with pytest.raises(DomainError):
        fs2.write_atomic_cas(
            r2, WriteEntry(rel_path=RawSafeRelPath("first.txt"), payload=b"corrupt")
        )
    assert fs2.read_regular_snapshot(r2, RawSafeRelPath("first.txt")).content == b"1"
    fs2.close_root(r2)
    with pytest.raises(DomainError):
        fs2.list_regular_files(r2)

    # Env, Git, Template, and Emitter fakes satisfy Protocol contracts
    env_fake: EnvPort = FrozenEnvFake(values={"HOME": "/virtual/home"}, os_platform="darwin")
    assert env_fake.get(RawEnvVarName("HOME")) == "/virtual/home"
    assert env_fake.platform() == "darwin"

    git_fake: GitPort = StaticGitFake(
        worktree_roots=frozenset({root_path}),
        tracked_by_root={root_path: (RawSafeRelPath("keep.txt"),)},
    )
    assert git_fake.is_git_worktree(root_path) is True
    assert git_fake.list_tracked_files(root_path) == (RawSafeRelPath("keep.txt"),)

    tmpl: TemplatePort = StubTemplateAdapter()
    assert tmpl.render("Hello {{ who }}", {"who": "world"}) == "Hello world"

    art_emitter: ArtifactEmitter[str, int] = RecordingArtifactEmitterFake(
        _harness="claude",
        _surface="agents",
        default_meta=1,
        artifacts=(GeneratedArtifact(rel_path=RawSafeRelPath("a.md"), content=b"x\n"),),
    )
    assert (
        len(art_emitter.emit("spec", art_emitter.extract_meta("spec"), templates=tmpl).artifacts)
        == 1
    )

    merge_emitter: ConfigMergeEmitter[str] = RecordingMergeEmitterFake(
        _harness="codex",
        _surface="mcp",
        ops=(
            PlannedMergeOp(
                rel_path=RawSafeRelPath("config.toml"),
                strategy_kind="owned_toml_tables",
                payload=b"",
            ),
        ),
    )
    assert len(merge_emitter.plan("spec", {}, PermissionView())) == 1
