# Agent- and workflow-optimized Makefile for artagon-skills-eval.
# Portable across macOS GNU Make 3.81 and Linux/Homebrew GNU Make 4.x
# (no .SHELLFLAGS, .ONESHELL, !=, or $(file ...) extensions).
# Target descriptions and skill-style usage cards live externally in make/targets.yaml
# (`make help`, `make help-<target>`, `make help TARGET=<target> FORMAT=json`).

SHELL := bash
STRICT := set -euo pipefail;
.DELETE_ON_ERROR:
.DEFAULT_GOAL := help

# Plain "=" ignores ambient environment variables while allowing explicit CLI overrides
# (e.g. `make test-fast FILES=packages/artagon-eval-core/tests`).
UV_RUN = uv run --frozen
FILES =
PYTEST_ARGS =
BASE =
TARGET =
FORMAT = text
REQUIRE_CODEX ?= 0
HYPOTHESIS_PROFILE ?= ci
export NO_COLOR ?= 1
export HYPOTHESIS_PROFILE

# Export literal caller values without Make re-expansion or shell interpolation,
# and unexport original recursive inputs + clear MAKEOVERRIDES so neither parent
# recipes nor submakes expand raw caller values.
export MAKE_FILES := $(value FILES)
export MAKE_PYTEST_ARGS := $(value PYTEST_ARGS)
export MAKE_BASE := $(value BASE)
export MAKE_TARGET := $(value TARGET)
export MAKE_FORMAT := $(value FORMAT)
ifneq ($(origin REQUIRE_CODEX),file)
export MAKE_REQUIRE_CODEX := $(value REQUIRE_CODEX)
else ifeq ($(origin MAKE_REQUIRE_CODEX),environment)
export MAKE_REQUIRE_CODEX := $(value MAKE_REQUIRE_CODEX)
else
export MAKE_REQUIRE_CODEX := 0
endif
unexport FILES PYTEST_ARGS BASE TARGET FORMAT REQUIRE_CODEX
MAKEOVERRIDES =

RADON_TARGETS := src packages/*/src scripts/check_*.py scripts/make_help.py

ALL_TARGETS := help doctor sync fmt fmt-check fix lint typecheck ast-test ast-scan ast \
	complexity loc-check imports codex-rules-check rules-check arch openspec-check \
	skills-check nix-check check-fast check-diff check test-prop test-hotpath test-fast \
	test gate
HELP_TARGETS := $(addprefix help-,$(ALL_TARGETS))

.PHONY: $(ALL_TARGETS) $(HELP_TARGETS)

help:
	@$(STRICT) $(UV_RUN) python scripts/make_help.py

$(HELP_TARGETS):
	@$(STRICT) $(UV_RUN) python scripts/make_help.py --target '$@'

doctor:
	@$(STRICT) missing=0; \
	for tool in uv ast-grep openspec codex nix; do \
		if command -v "$$tool" >/dev/null 2>&1; then \
			printf '  OK      %-10s %s\n' "$$tool" "$$(command -v "$$tool")"; \
		else \
			printf '  MISSING %-10s\n' "$$tool"; \
			missing=1; \
		fi; \
	done; \
	exit "$$missing"

sync:
	@$(STRICT) uv sync --frozen --group dev

fmt:
	@$(STRICT) $(UV_RUN) python scripts/check_diff.py --tool ruff-fmt

fmt-check:
	@$(STRICT) $(UV_RUN) python scripts/check_diff.py --tool ruff-fmt-check

fix:
	@$(STRICT) $(UV_RUN) python scripts/check_diff.py --tool ruff-fix

lint:
	@$(STRICT) $(UV_RUN) python scripts/check_diff.py --tool ruff-check

typecheck:
	@$(STRICT) $(UV_RUN) mypy && $(UV_RUN) basedpyright

ast-test:
	@$(STRICT) ast-grep test --config sgconfig.yml

ast-scan:
	@$(STRICT) ast-grep scan --config sgconfig.yml

ast: ast-test ast-scan

complexity:
	@$(STRICT) out="$$($(UV_RUN) radon cc -n C $(RADON_TARGETS))"; \
	if [ -n "$$out" ]; then \
		printf 'Functions exceeding CC <= 10 (grade C or worse):\n%s\n' "$$out" >&2; \
		exit 1; \
	fi

loc-check:
	@$(STRICT) $(UV_RUN) python scripts/check_repo_rules.py --check loc

imports:
	@$(STRICT) $(UV_RUN) lint-imports && $(UV_RUN) python -m artagon_eval_core.packaging.boundary_check .

codex-rules-check:
	@$(STRICT) if [ "$${MAKE_REQUIRE_CODEX}" = "1" ]; then \
		$(UV_RUN) python scripts/check_codex_rules.py --codex-engine --require-codex; \
	else \
		$(UV_RUN) python scripts/check_codex_rules.py --codex-engine; \
	fi

rules-check:
	@$(STRICT) $(UV_RUN) python scripts/check_repo_rules.py --check rules
	@$(STRICT) $(UV_RUN) python scripts/check_doc_links.py
	@$(STRICT) $(UV_RUN) python scripts/check_ast_rules.py
	@$(STRICT) $(UV_RUN) python scripts/check_make_catalog.py
	@$(STRICT) if [ "$${MAKE_REQUIRE_CODEX}" = "1" ]; then \
		$(UV_RUN) python scripts/check_codex_rules.py --codex-engine --require-codex; \
	else \
		$(UV_RUN) python scripts/check_codex_rules.py --codex-engine; \
	fi

arch: imports complexity loc-check ast

openspec-check:
	@$(STRICT) $(UV_RUN) python -c 'import json, pathlib, subprocess, sys; \
	pinned = json.loads(pathlib.Path(".github/ci/openspec/package.json").read_text(encoding="utf-8"))["dependencies"]["@fission-ai/openspec"]; \
	actual = subprocess.check_output(["openspec", "--version"], text=True).strip(); \
	actual == pinned or sys.exit("FAIL openspec-check: openspec " + repr(actual) + " != pinned " + repr(pinned)); \
	proc = subprocess.run(["openspec", "validate", "--all", "--strict", "--json"], text=True, capture_output=True, check=False); \
	payload = json.loads(proc.stdout) if proc.stdout.strip() else {}; \
	bad = [str(it.get("id")) + ": " + str(iss.get("level")) + " " + str(iss.get("message")) for it in payload.get("items", []) for iss in it.get("issues", []) if iss.get("level") in {"ERROR", "WARNING"} or "Archive would refuse" in str(iss.get("message", ""))]; \
	totals = payload.get("summary", {}).get("totals", {}); \
	(proc.returncode == 0 and totals.get("failed", 1) == 0 and not bad) or sys.exit("FAIL openspec-check: " + ("; ".join(bad) or proc.stderr.strip() or proc.stdout.strip())); \
	print("OK openspec-check:", actual, "(" + str(totals.get("passed", 0)) + " passed, 0 failed, 0 warnings)")'

skills-check:
	@$(STRICT) $(UV_RUN) skill-lint --skills-dir skills && \
	$(UV_RUN) skill-lint --plugin-dir . && \
	$(UV_RUN) skill-eval generate --check --repo-root .

nix-check:
	@$(STRICT) nix-instantiate --parse flake.nix >/dev/null && \
	$(UV_RUN) harness-eval-nix-check --offline

check-fast: lint fmt-check complexity loc-check ast rules-check

check-diff:
	@$(STRICT) $(UV_RUN) python scripts/check_diff.py

check: check-fast typecheck imports openspec-check skills-check nix-check

test-prop:
	@$(STRICT) $(UV_RUN) python scripts/check_diff.py --tool pytest-prop

test-hotpath:
	@$(STRICT) $(UV_RUN) python scripts/check_diff.py --tool pytest-hotpath

test-fast:
	@$(STRICT) $(UV_RUN) python scripts/check_diff.py --tool pytest-fast

test:
	@$(STRICT) $(UV_RUN) python scripts/check_diff.py --tool pytest-all

gate:
	@$(STRICT) if [ -n "$${MAKE_FILES}" ] || [ -n "$${MAKE_PYTEST_ARGS}" ]; then \
		printf 'FAIL gate: FILES and PYTEST_ARGS must be empty for full gate runs\n' >&2; \
		exit 2; \
	fi
	@$(MAKE) check
	@$(STRICT) env -u PYTEST_ADDOPTS HYPOTHESIS_PROFILE=ci $(UV_RUN) pytest -m hotpath --fail-on-skip -q
	@$(STRICT) env -u PYTEST_ADDOPTS HYPOTHESIS_PROFILE=ci $(UV_RUN) pytest --cov --fail-on-skip -q
