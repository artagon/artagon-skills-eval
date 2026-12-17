{
  description = "Standalone locked offline-verifiable workspace, isolated eval shells, and test closure for artagon-skills-eval";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";

  outputs = { self, nixpkgs }:
    let
      lib = nixpkgs.lib;
      systems = [ "aarch64-darwin" "x86_64-darwin" "x86_64-linux" "aarch64-linux" ];
      forAllSystems = lib.genAttrs systems;
      flakeLock = builtins.fromJSON (builtins.readFile ./flake.lock);
      lockedReceipt = builtins.fromJSON (builtins.readFile ./nix/locked-versions.json);

      # ADR-0006 Layer 2: eval-time forbidden-file guard against dirty path:. checkouts
      # or accidentally git-added secrets/private state directories.
      forbiddenRootNames = [
        ".env"
        ".venv"
        ".beads"
        ".ntm"
        "scratch"
        "logs"
        "candidates"
        "results"
        "holdouts"
        "private"
        "auth"
        "target"
      ];
      rootEntries = builtins.attrNames (builtins.readDir ./.);
      forbiddenHits = builtins.filter (name: builtins.elem name forbiddenRootNames) rootEntries;
      _assertCleanSource =
        assert forbiddenHits == []
          || builtins.throw "ADR-0006 forbidden paths present in flake source: ${builtins.concatStringsSep ", " forbiddenHits}. Use tracked git trees or the O_NOFOLLOW stager.";
        true;

      # Metered API-key / BYOK variables scrubbed when entering isolated eval shells
      # (parity with artagon_eval_core.domain.billing.METERED_BILLING_ENV_VARS).
      meteredEnvVars = [
        "ANTHROPIC_API_KEY"
        "ANTHROPIC_AUTH_TOKEN"
        "ANTHROPIC_BASE_URL"
        "CLAUDE_CODE_USE_BEDROCK"
        "CLAUDE_CODE_USE_VERTEX"
        "CLAUDE_CODE_USE_FOUNDRY"
        "OPENAI_API_KEY"
        "OPENAI_BASE_URL"
        "OPENAI_ORG_ID"
        "CODEX_API_KEY"
        "AZURE_OPENAI_API_KEY"
        "GEMINI_API_KEY"
        "GOOGLE_API_KEY"
        "GOOGLE_GENAI_USE_VERTEXAI"
        "COPILOT_BASE_URL"
        "COPILOT_PROVIDER"
        "COPILOT_WIRE_API"
        "COPILOT_API_KEY"
        "COPILOT_TOKEN"
        "COPILOT_BEARER_TOKEN"
        "COPILOT_PROVIDER_API_KEY"
        "COPILOT_PROVIDER_BASE_URL"
        "COPILOT_PROVIDER_TYPE"
        "COPILOT_PROVIDER_WIRE_API"
        "GITHUB_COPILOT_API_TOKEN"
        "KIMI_API_KEY"
        "MOONSHOT_API_KEY"
        "MOONSHOT_BASE_URL"
        "OPENROUTER_API_KEY"
        "DAYTONA_API_KEY"
        "EVOSKILL_CC_TOKEN_FILE"
      ];

      perSystem = system:
        let
          pkgs = import nixpkgs { inherit system; };
          fs = pkgs.lib.fileset;
          python = pkgs.python312;
          py = pkgs.python312Packages;

          markdownItPy3Pkg = py.markdown-it-py.overridePythonAttrs (old: rec {
            version = "3.0.0";
            src = pkgs.fetchurl {
              url = "https://files.pythonhosted.org/packages/source/m/markdown-it-py/markdown-it-py-${version}.tar.gz";
              hash = "sha256-4/YKlPoGbcUux2Zh43yFHLIy2S+YhrFctWCqraLfj+s=";
            };
            doCheck = false;
            pythonImportsCheck = [ "markdown_it" ];
          });

          richMd3Pkg = (py.rich.override {
            markdown-it-py = markdownItPy3Pkg;
          }).overridePythonAttrs (_: {
            doCheck = false;
          });

          mkTyperPkg = richPkg: py.buildPythonPackage rec {
            pname = "typer";
            version = "0.29.2";
            pyproject = true;
            src = pkgs.fetchurl {
              url = "https://files.pythonhosted.org/packages/source/t/typer/typer-${version}.tar.gz";
              hash = "sha256-sZmNxfLD3tr6FRepUh+pRMxNwfrc6ghdgaOxDryusHU=";
            };
            build-system = [ py.pdm-backend ];
            dependencies = [
              py.annotated-doc
              py.pydantic
              richPkg
              py.shellingham
            ];
            doCheck = false;
            pythonImportsCheck = [ "typer" ];
            meta = {
              description = "Typer, build great CLIs based on Python type hints";
              license = pkgs.lib.licenses.mit;
            };
          };

          typerPkg = mkTyperPkg py.rich;
          typerMd3Pkg = mkTyperPkg richMd3Pkg;

          # ADR-0006 Layer 2: explicit lib.fileset clean-source slices per derivation
          coreSrc = fs.toSource {
            root = ./packages/artagon-eval-core;
            fileset = fs.unions [
              ./packages/artagon-eval-core/pyproject.toml
              ./packages/artagon-eval-core/src
            ];
          };

          skillsSrc = fs.toSource {
            root = ./packages/artagon-eval-skills;
            fileset = fs.unions [
              ./packages/artagon-eval-skills/pyproject.toml
              ./packages/artagon-eval-skills/src
            ];
          };

          umbrellaSrc = fs.toSource {
            root = ./.;
            fileset = fs.unions [
              ./pyproject.toml
              ./README.md
              ./src
            ];
          };

          skilloptAdapterSrc = fs.toSource {
            root = ./packages/artagon-eval-skillopt;
            fileset = fs.unions [
              ./packages/artagon-eval-skillopt/pyproject.toml
              ./packages/artagon-eval-skillopt/src
            ];
          };

          agentGenSrc = fs.toSource {
            root = ./packages/artagon-agent-gen;
            fileset = fs.unions [
              ./packages/artagon-agent-gen/pyproject.toml
              ./packages/artagon-agent-gen/README.md
              ./packages/artagon-agent-gen/scripts/agent-gen.py
              ./packages/artagon-agent-gen/src
            ];
          };

          agentGenHooksRsSrc = fs.toSource {
            root = ./rust/agent-gen-hooks-rs;
            fileset = fs.unions [
              ./rust/agent-gen-hooks-rs/Cargo.toml
              ./rust/agent-gen-hooks-rs/Cargo.lock
              ./rust/agent-gen-hooks-rs/deny.toml
              ./rust/agent-gen-hooks-rs/schemas
              ./rust/agent-gen-hooks-rs/crates
            ];
          };

          offlineTestSrc = fs.toSource {
            root = ./.;
            fileset = fs.unions [
              ./conftest.py
              ./pyproject.toml
              ./README.md
              ./flake.nix
              ./flake.lock
              ./nix/locked-versions.json
              ./examples
              ./scripts
              (fs.fileFilter (file: !(lib.hasInfix "holdout" (lib.toLower file.name))) ./skills)
              ./src
              ./packages/artagon-eval-core/pyproject.toml
              ./packages/artagon-eval-core/src
              ./packages/artagon-eval-core/tests
              ./packages/artagon-eval-skills/pyproject.toml
              ./packages/artagon-eval-skills/src
              ./packages/artagon-eval-skills/tests
              ./packages/artagon-eval-waza/src
              ./packages/artagon-eval-waza/pyproject.toml
              ./packages/artagon-eval-dspy/src
              ./packages/artagon-eval-dspy/pyproject.toml
              ./packages/artagon-eval-skillopt/src
              ./packages/artagon-eval-skillopt/pyproject.toml
              ./packages/artagon-eval-evoskill/src
              ./packages/artagon-eval-evoskill/pyproject.toml
              ./packages/artagon-eval-skillspec/src
              ./packages/artagon-eval-skillspec/pyproject.toml
              ./packages/artagon-eval-observability/src
              ./packages/artagon-eval-observability/pyproject.toml
              ./packages/artagon-agent-gen/pyproject.toml
              ./packages/artagon-agent-gen/README.md
              ./packages/artagon-agent-gen/scripts/agent-gen.py
              ./packages/artagon-agent-gen/src
              ./packages/artagon-agent-gen/tests
              ./rust/agent-gen-hooks-rs/Cargo.toml
              ./rust/agent-gen-hooks-rs/Cargo.lock
              ./rust/agent-gen-hooks-rs/deny.toml
              ./rust/agent-gen-hooks-rs/schemas
              ./rust/agent-gen-hooks-rs/crates
              ./tests
            ];
          };

          # -----------------------------------------------------------------
          # 1. Pure-Python Core Derivations Not Yet in Pinned nixos-26.05
          #    SRI hashes byte-verified via `nix store prefetch-file --json`.
          # -----------------------------------------------------------------

          expressionPkg = py.buildPythonPackage rec {
            pname = "expression";
            version = "6.0.1";
            pyproject = true;
            src = pkgs.fetchurl {
              url = "https://files.pythonhosted.org/packages/source/e/expression/expression-${version}.tar.gz";
              hash = "sha256-iRZJP25jkqQT8TCWryCZ7EP45DMCLxmGJ4j2G3CLFDU=";
            };
            build-system = [ py.hatchling ];
            dependencies = [ py.typing-extensions ];
            optional-dependencies = {
              pydantic = [ py.pydantic ];
            };
            doCheck = false;
            pythonImportsCheck = [ "expression" "expression.collections" ];
            meta = {
              description = "Practical functional programming for Python 3.12+";
              license = pkgs.lib.licenses.mit;
            };
          };

          skillsRefPkg = py.buildPythonPackage rec {
            pname = "skills-ref";
            version = "0.1.1";
            pyproject = true;
            src = pkgs.fetchurl {
              url = "https://files.pythonhosted.org/packages/source/s/skills_ref/skills_ref-${version}.tar.gz";
              hash = "sha256-a0AMpuAEm+YtygFn/5Q7onRf1n77N/u6TQ7jQfzNJpU=";
            };
            build-system = [ py.hatchling ];
            dependencies = [
              py.click
              py.strictyaml
            ];
            doCheck = false;
            pythonImportsCheck = [ "skills_ref" "skills_ref.parser" "skills_ref.validator" ];
            meta = {
              description = "Reference library for the Agent Skills specification (agentskills.io)";
              license = pkgs.lib.licenses.asl20;
            };
          };

          skilloptUpstreamPkg = py.buildPythonPackage rec {
            pname = "skillopt";
            version = "0.2.0";
            pyproject = true;
            src = pkgs.fetchurl {
              url = "https://files.pythonhosted.org/packages/source/s/skillopt/skillopt-${version}.tar.gz";
              hash = "sha256-2fBHM21NE5NvJliWd0Btt330OJf6I915c/ga/3kHxOQ=";
            };
            build-system = [ py.setuptools py.wheel ];
            dependencies = with py; [
              openai
              pyyaml
              numpy
              openpyxl
              azure-identity
              azure-core
              httpx
            ];
            doCheck = false;
            pythonImportsCheck = [ "skillopt_sleep" ];
            meta = {
              description = "Microsoft SkillOpt 0.2.0 (pinned reviewed source tree)";
              license = pkgs.lib.licenses.mit;
            };
          };

          # -----------------------------------------------------------------
          # 2. Core Locked Dependency Sets (nixos-26.05 + thin derivations)
          # -----------------------------------------------------------------
          baseCoreDeps = (with py; [
            click
            detect-secrets
            duckdb
            jinja2
            jmespath
            jsonschema
            msgspec
            opentelemetry-proto
            packaging
            pluggy
            protobuf
            pyarrow
            pydantic
            pydantic-settings
            pyyaml
            rfc8785
            rpds-py
            structlog
            tomlkit
            typing-extensions
          ]) ++ [
            expressionPkg
          ];

          coreRuntimeDeps = baseCoreDeps ++ [ typerPkg ];
          skilloptCoreRuntimeDeps = baseCoreDeps ++ [ typerMd3Pkg ];

          skillsRuntimeDeps = [
            py.strictyaml
            skillsRefPkg
          ];

          allCoreRuntimeDeps = coreRuntimeDeps ++ skillsRuntimeDeps;
          skilloptAllCoreRuntimeDeps = skilloptCoreRuntimeDeps ++ skillsRuntimeDeps;

          agentGenRuntimeDeps = (with py; [
            jinja2
            jsonschema
            markdown-it-py
            pydantic
            pyyaml
            referencing
            rich
            rpds-py
            structlog
            tomlkit
          ]) ++ [
            expressionPkg
            typerPkg
          ];

          # -----------------------------------------------------------------
          # 3. Workspace Member Builds (artagon-eval-core -> skills -> umbrella)
          # -----------------------------------------------------------------
          mkEvalCorePkg = deps: py.buildPythonPackage {
            pname = "artagon-eval-core";
            version = "0.2.0";
            pyproject = true;
            src = coreSrc;
            build-system = [ py.hatchling ];
            pythonRelaxDeps = true;
            dependencies = deps;
            doCheck = false;
            pythonImportsCheck = [
              "artagon_eval_core"
              "artagon_eval_core.domain"
              "artagon_eval_core.ports"
              "artagon_eval_core.runtime"
              "artagon_eval_core.plugins"
              "artagon_eval_core.store"
              "artagon_eval_core.shell"
              "artagon_eval_core.cli.app"
              "artagon_eval_core.shims.wire"
            ];
          };

          mkEvalSkillsPkg = corePkg: py.buildPythonPackage {
            pname = "artagon-eval-skills";
            version = "0.2.0";
            pyproject = true;
            src = skillsSrc;
            build-system = [ py.hatchling ];
            pythonRelaxDeps = true;
            dependencies = [ corePkg ] ++ skillsRuntimeDeps;
            doCheck = false;
            pythonImportsCheck = [
              "artagon_eval_skills"
              "artagon_eval_skills.spec_adapter"
              "artagon_eval_skills.cli.app"
              "artagon_eval_skills.cli.lint"
            ];
          };

          mkUmbrellaPkg = corePkg: sPkg: py.toPythonModule (py.buildPythonApplication {
            pname = "artagon-skills-eval";
            version = "0.2.0";
            pyproject = true;
            src = umbrellaSrc;
            build-system = [ py.hatchling ];
            pythonRelaxDeps = true;
            dependencies = [
              corePkg
              sPkg
            ];
            doCheck = false;
            pythonImportsCheck = [
              "artagon_skills_eval"
              "artagon_eval_core"
              "artagon_eval_skills"
            ];
          });

          evalCorePkg = mkEvalCorePkg coreRuntimeDeps;
          evalSkillsPkg = mkEvalSkillsPkg evalCorePkg;
          umbrellaPkg = mkUmbrellaPkg evalCorePkg evalSkillsPkg;

          skilloptEvalCorePkg = mkEvalCorePkg skilloptCoreRuntimeDeps;
          skilloptEvalSkillsPkg = mkEvalSkillsPkg skilloptEvalCorePkg;
          skilloptUmbrellaPkg = mkUmbrellaPkg skilloptEvalCorePkg skilloptEvalSkillsPkg;

          evalSkilloptPkg = py.buildPythonPackage {
            pname = "artagon-eval-skillopt";
            version = "0.2.0";
            pyproject = true;
            src = skilloptAdapterSrc;
            build-system = [ py.hatchling ];
            pythonRelaxDeps = true;
            dependencies = [
              skilloptEvalCorePkg
              markdownItPy3Pkg
              skilloptUpstreamPkg
            ];
            doCheck = false;
            pythonImportsCheck = [ "artagon_eval_skillopt" ];
          };

          agentGenPkg = py.buildPythonPackage {
            pname = "artagon-agent-gen";
            version = "2.1.0";
            pyproject = true;
            src = agentGenSrc;
            build-system = [ py.hatchling ];
            pythonRelaxDeps = true;
            dependencies = agentGenRuntimeDeps;
            doCheck = false;
            pythonImportsCheck = [
              "artagon_agent_gen"
              "artagon_agent_gen.cli.app"
            ];
          };

          agentGenHooksRsPkg = pkgs.rustPlatform.buildRustPackage {
            pname = "agent-gen-hooks";
            version = "0.1.0";
            src = agentGenHooksRsSrc;
            cargoLock.lockFile = ./rust/agent-gen-hooks-rs/Cargo.lock;
            __darwinAllowLocalNetworking = true;
            doCheck = true;
            meta = {
              description = "Deterministic Rust hook-policy evaluator and IPC/HTTP server for artagon-agent-gen";
              license = pkgs.lib.licenses.mit;
            };
          };

          # -----------------------------------------------------------------
          # 4. Python Environments & System Runtime Toolchains
          # -----------------------------------------------------------------
          evalPythonEnv = python.withPackages (ps: allCoreRuntimeDeps ++ [
            evalCorePkg
            evalSkillsPkg
            umbrellaPkg
            ps.hatchling
            ps.hypothesis
            ps.pytest
          ]);

          agentGenRuntimeEnv = python.withPackages (_: agentGenRuntimeDeps ++ [
            agentGenPkg
          ]);

          agentGenTestEnv = python.withPackages (ps: agentGenRuntimeDeps ++ [
            agentGenPkg
            ps.hatchling
            ps.hypothesis
            ps.packaging
            ps.pytest
          ]);

          workspaceTestEnv = python.withPackages (ps: allCoreRuntimeDeps ++ agentGenRuntimeDeps ++ [
            evalCorePkg
            evalSkillsPkg
            umbrellaPkg
            agentGenPkg
            ps.hatchling
            ps.hypothesis
            ps.packaging
            ps.pytest
          ]);

          devPythonEnv = python.withPackages (ps: allCoreRuntimeDeps ++ agentGenRuntimeDeps ++ [
            evalCorePkg
            evalSkillsPkg
            umbrellaPkg
            agentGenPkg
            ps.hatchling
            ps.hypothesis
            ps.pytest
            ps.pytest-cov
            ps.pytest-xdist
            ps.radon
            ps.types-protobuf
            ps.types-pyyaml
          ]);

          skilloptPythonEnv = python.withPackages (ps: skilloptAllCoreRuntimeDeps ++ [
            skilloptEvalCorePkg
            skilloptEvalSkillsPkg
            skilloptUmbrellaPkg
            evalSkilloptPkg
            skilloptUpstreamPkg
            markdownItPy3Pkg
            ps.setuptools
            ps.wheel
            ps.hypothesis
            ps.pytest
          ]);

          baseSystemTools = [
            pkgs.bash
            pkgs.coreutils
            pkgs.git
            pkgs.jq
            pkgs.ripgrep
            pkgs.tmux
          ];

          runtimeTools = [ evalPythonEnv ] ++ baseSystemTools;

          devTools = [
            devPythonEnv
            pkgs.ast-grep
            pkgs.basedpyright
            pkgs.cargo
            pkgs.cargo-deny
            pkgs.mypy
            pkgs.ruff
            pkgs.rustc
            pkgs.uv
          ] ++ baseSystemTools;

          skilloptRuntimeTools = [ skilloptPythonEnv ] ++ baseSystemTools;

          # -----------------------------------------------------------------
          # 5. Locked-Versions Receipt Parity (packages + tools)
          # -----------------------------------------------------------------
          actualVersionsJson = builtins.toJSON {
            nixpkgs_rev = flakeLock.nodes.nixpkgs.locked.rev;
            nixpkgs_narHash = flakeLock.nodes.nixpkgs.locked.narHash;
            python = python.version;
            packages = {
              click = py.click.version;
              "detect-secrets" = py.detect-secrets.version;
              duckdb = py.duckdb.version;
              expression = expressionPkg.version;
              hatchling = py.hatchling.version;
              hypothesis = py.hypothesis.version;
              jinja2 = py.jinja2.version;
              jmespath = py.jmespath.version;
              jsonschema = py.jsonschema.version;
              msgspec = py.msgspec.version;
              "opentelemetry-proto" = py.opentelemetry-proto.version;
              packaging = py.packaging.version;
              pluggy = py.pluggy.version;
              protobuf = py.protobuf.version;
              pyarrow = py.pyarrow.version;
              pydantic = py.pydantic.version;
              "pydantic-settings" = py.pydantic-settings.version;
              pytest = py.pytest.version;
              pyyaml = py.pyyaml.version;
              referencing = py.referencing.version;
              rfc8785 = py.rfc8785.version;
              "rpds-py" = py.rpds-py.version;
              "skills-ref" = skillsRefPkg.version;
              strictyaml = py.strictyaml.version;
              structlog = py.structlog.version;
              tomlkit = py.tomlkit.version;
              typer = typerPkg.version;
              "typing-extensions" = py.typing-extensions.version;
            };
            tools = {
              "ast-grep" = pkgs.ast-grep.version;
              basedpyright = pkgs.basedpyright.version;
              cargo = pkgs.cargo.version;
              "cargo-deny" = pkgs.cargo-deny.version;
              mypy = pkgs.mypy.version;
              radon = py.radon.version;
              ruff = pkgs.ruff.version;
              rustc = pkgs.rustc.version;
              uv = pkgs.uv.version;
            };
            closures = {
              skillopt = {
                "markdown-it-py" = markdownItPy3Pkg.version;
                mdurl = py.mdurl.version;
                rich = richMd3Pkg.version;
                typer = typerMd3Pkg.version;
              };
              agent_gen = {
                "markdown-it-py" = py.markdown-it-py.version;
                mdurl = py.mdurl.version;
                referencing = py.referencing.version;
                rich = py.rich.version;
                typer = typerPkg.version;
              };
            };
          };

          # -----------------------------------------------------------------
          # 6. Wrapped CLI Binaries (Nix store PATH pinned, runtime HOME inherited)
          # -----------------------------------------------------------------
          mkWrappedBin = binName: binPkg: tools: pkgs.writeTextFile {
            name = binName;
            destination = "/bin/${binName}";
            executable = true;
            text = ''
              #!${pkgs.runtimeShell}
              set -eu
              export PYTHONNOUSERSITE=1
              export PYTHONDONTWRITEBYTECODE=1
              export HARNESS_EVAL_REQUIRE_NIX_DEPS=1
              export PATH="${pkgs.lib.makeBinPath tools}:$PATH"
              exec ${binPkg}/bin/${binName} "$@"
            '';
          };

          harnessEvalApp = mkWrappedBin "harness-eval" umbrellaPkg runtimeTools;
          skillEvalApp = mkWrappedBin "skill-eval" umbrellaPkg runtimeTools;
          skillLintApp = mkWrappedBin "skill-lint" umbrellaPkg runtimeTools;
          nixCheckApp = mkWrappedBin "harness-eval-nix-check" umbrellaPkg runtimeTools;
          agentGenApp = pkgs.writeTextFile {
            name = "agent-gen";
            destination = "/bin/agent-gen";
            executable = true;
            text = ''
              #!${pkgs.runtimeShell}
              set -eu
              export PYTHONNOUSERSITE=1
              export PYTHONDONTWRITEBYTECODE=1
              export PATH="${pkgs.lib.makeBinPath ([ agentGenRuntimeEnv ] ++ baseSystemTools)}:$PATH"
              exec ${agentGenRuntimeEnv}/bin/agent-gen "$@"
            '';
          };
          skilloptRunnerApp = pkgs.writeShellApplication {
            name = "skillopt-runner";
            runtimeInputs = skilloptRuntimeTools;
            text = ''
              exec ${skilloptPythonEnv}/bin/python -m artagon_eval_core.cli.skillopt_proxy "$@"
            '';
          };

          unifiedDefaultPkg = pkgs.symlinkJoin {
            name = "artagon-skills-eval-0.2.0";
            paths = [
              harnessEvalApp
              skillEvalApp
              skillLintApp
              nixCheckApp
            ];
            passthru = {
              pythonModule = umbrellaPkg;
              coreModule = evalCorePkg;
              skillsModule = evalSkillsPkg;
              pythonEnv = evalPythonEnv;
            };
          };

          # -----------------------------------------------------------------
          # 7. Isolated Eval Execution Shell Hook
          # -----------------------------------------------------------------
          scrubMeteredCmd = builtins.concatStringsSep "\n" (
            map (v: "unset ${v}") meteredEnvVars
          );

          evalShellHook = ''
            export PYTHONDONTWRITEBYTECODE=1
            export PYTHONNOUSERSITE=1
            export PYTHONSAFEPATH=1
            export HARNESS_EVAL_REQUIRE_NIX_DEPS=1
            export HARNESS_EVAL_NIX_SHELL=1

            # Scrub ambient metered API keys / BYOK toggles inherited from host RC files
            ${scrubMeteredCmd}
            for _var in $(compgen -e); do
              case "$_var" in
                ANTHROPIC_BEDROCK_*|ANTHROPIC_VERTEX_*|COPILOT_PROVIDER_*)
                  unset "$_var"
                  ;;
              esac
            done
            unset _var

            printf '[artagon-skills-eval nix-shell] python=%s (isolated, metered env scrubbed)\n' \
              "$(python --version 2>&1)" >&2
          '';

          # -----------------------------------------------------------------
          # 8. Pure Offline Verification Check (Zero Network, Empty $HOME)
          # -----------------------------------------------------------------
          offlineCheck =
            assert _assertCleanSource;
            assert lockedReceipt.nixpkgs_rev == flakeLock.nodes.nixpkgs.locked.rev
              || builtins.throw "nix/locked-versions.json nixpkgs_rev does not match flake.lock";
            assert lockedReceipt.nixpkgs_narHash == flakeLock.nodes.nixpkgs.locked.narHash
              || builtins.throw "nix/locked-versions.json nixpkgs_narHash does not match flake.lock";
            pkgs.runCommand "artagon-skills-eval-offline-check" {
              nativeBuildInputs = runtimeTools ++ [ agentGenHooksRsPkg ];
              passAsFile = [ "actualVersionsJson" ];
              inherit actualVersionsJson;
            } ''
              set -euo pipefail
              export PYTHONDONTWRITEBYTECODE=1
              export PYTHONNOUSERSITE=1
              export CI=1
              export HYPOTHESIS_PROFILE=ci
              export HOME="$TMPDIR/home"
              mkdir -p "$HOME"
              cp -R ${offlineTestSrc} source
              chmod -R u+w source
              cd source
              export HARNESS_EVAL_REQUIRE_NIX_DEPS=1

              test -d "${evalCorePkg}/${python.sitePackages}/artagon_eval_core"
              test -d "${evalSkillsPkg}/${python.sitePackages}/artagon_eval_skills"
              test -d "${agentGenPkg}/${python.sitePackages}/artagon_agent_gen"

              # 1. Verify locked-versions receipt and per-closure single markdown-it-py
              env -u PYTHONPATH ${evalPythonEnv}/bin/python - "$actualVersionsJsonPath" nix/locked-versions.json <<'PY'
              import importlib.metadata as meta, importlib.util, json, sys
              actual = json.load(open(sys.argv[1], encoding="utf-8"))
              committed = json.load(open(sys.argv[2], encoding="utf-8"))
              for key in ("nixpkgs_rev", "nixpkgs_narHash", "python", "packages", "tools", "closures"):
                  assert committed[key] == actual[key], (key, committed[key], actual[key])
              md_dists = [d.version for d in meta.distributions() if d.metadata.get("Name", "").lower() == "markdown-it-py"]
              assert md_dists == [committed["closures"]["agent_gen"]["markdown-it-py"]], md_dists
              assert importlib.util.find_spec("artagon_agent_gen") is None, "agent-gen leaked into evalPythonEnv"
              PY

              env -u PYTHONPATH ${skilloptPythonEnv}/bin/python - nix/locked-versions.json <<'PY'
              import importlib.metadata as meta, json, sys
              committed = json.load(open(sys.argv[1], encoding="utf-8"))
              md_dists = [d.version for d in meta.distributions() if d.metadata.get("Name", "").lower() == "markdown-it-py"]
              assert md_dists == [committed["closures"]["skillopt"]["markdown-it-py"]], md_dists
              PY

              # 2. Isolated evalPythonEnv suite (agent-gen absent)
              env -u PYTHONPATH ${evalPythonEnv}/bin/python -m pytest -q -p no:cacheprovider --import-mode=importlib \
                --fail-on-skip \
                packages/artagon-eval-core/tests \
                packages/artagon-eval-skills/tests

              # 3. Isolated agentGenTestEnv suite (eval/duckdb/pyarrow absent, python.withPackages -I worker)
              env -u PYTHONPATH ${agentGenTestEnv}/bin/python - nix/locked-versions.json <<'PY'
              import importlib.metadata as meta, importlib.util, json, sys
              committed = json.load(open(sys.argv[1], encoding="utf-8"))
              for forbidden in ("artagon_eval_core", "artagon_eval_skills", "duckdb", "pyarrow"):
                  assert importlib.util.find_spec(forbidden) is None, f"Forbidden module present: {forbidden}"
              md_dists = [d.version for d in meta.distributions() if d.metadata.get("Name", "").lower() == "markdown-it-py"]
              assert md_dists == [committed["closures"]["agent_gen"]["markdown-it-py"]], md_dists
              PY

              env -u PYTHONPATH ${agentGenTestEnv}/bin/python -m pytest -v -p no:cacheprovider --import-mode=importlib \
                -m "not typing and not rust_e2e" --fail-on-skip \
                packages/artagon-agent-gen/tests | tee "$TMPDIR/agent-gen-pytest.log"

              env -u PYTHONPATH ${agentGenTestEnv}/bin/python - "$TMPDIR/agent-gen-pytest.log" <<'PY'
              import pathlib, sys
              log = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
              required = (
                  "packages/artagon-agent-gen/tests/test_spdx_license_policy.py::test_spdx_boolean_evaluator_precedence_and_denylist[simple-mit] PASSED",
                  "packages/artagon-agent-gen/tests/test_spdx_license_policy.py::test_resolve_distribution_license_accepts_step1_step2_and_step3_permissive PASSED",
                  "packages/artagon-agent-gen/tests/test_spdx_license_policy.py::test_core_dev_manual_overrides_are_forbidden PASSED",
              )
              for node in required:
                  assert node in log, f"Expected SPDX policy node did not execute: {node}"
              PY

              # 4. Offline Rust binaries built & tested (doCheck = true)
              ${agentGenHooksRsPkg}/bin/agent-gen-hooks --version
              ${agentGenHooksRsPkg}/bin/agent-gen-hook-dispatch --version

              # 5. Combined workspaceTestEnv: boundaries, nix self-check, packaging & parity tests
              env -u PYTHONPATH ${workspaceTestEnv}/bin/python -m artagon_eval_core.packaging.boundary_check .
              env -u PYTHONPATH ${workspaceTestEnv}/bin/python -m artagon_eval_core.packaging.nix_check --offline
              env -u PYTHONPATH ${workspaceTestEnv}/bin/python -m pytest -q -p no:cacheprovider --import-mode=importlib \
                --fail-on-skip \
                tests/test_fail_on_skip_plugin.py \
                tests/packaging \
                tests/integration/test_external_repo_targeting.py \
                tests/integration/test_hook_policy_schema_parity.py \
                tests/integration/test_harness_registry_parity.py \
                tests/integration/test_skill_verdict_parity.py

              touch "$out"
            '';
        in {
          devShells = {
            default = pkgs.mkShell {
              name = "artagon-skills-eval-shell";
              packages = runtimeTools ++ [ harnessEvalApp skillEvalApp skillLintApp nixCheckApp ];
              shellHook = evalShellHook;
            };
            dev = pkgs.mkShell {
              name = "artagon-skills-eval-dev-shell";
              packages = devTools ++ [
                harnessEvalApp
                skillEvalApp
                skillLintApp
                nixCheckApp
                agentGenApp
                agentGenHooksRsPkg
              ];
              shellHook = evalShellHook + ''
                printf '[artagon-skills-eval nix-shell:dev] ruff=%s mypy=%s basedpyright=%s uv=%s rustc=%s cargo-deny=%s\n' \
                  "$(ruff --version)" "$(mypy --version)" "$(basedpyright --version)" "$(uv --version)" "$(rustc --version)" "$(cargo-deny --version)" >&2
              '';
            };
            skillopt = pkgs.mkShell {
              name = "artagon-skills-eval-skillopt-shell";
              packages = skilloptRuntimeTools ++ [ harnessEvalApp skillEvalApp skillLintApp skilloptRunnerApp ];
              shellHook = evalShellHook + ''
                printf '[artagon-skills-eval nix-shell:skillopt] skillopt=0.2.0 (pinned)\n' >&2
              '';
            };
          };

          checks = {
            offline = offlineCheck;
          };

          packages = {
            default = unifiedDefaultPkg;
            artagon-skills-eval = umbrellaPkg;
            artagon-eval-core = evalCorePkg;
            artagon-eval-skills = evalSkillsPkg;
            harness-eval = harnessEvalApp;
            skill-eval = skillEvalApp;
            skill-lint = skillLintApp;
            harness-eval-nix-check = nixCheckApp;
            skillopt = evalSkilloptPkg;
            skillopt-runner = skilloptRunnerApp;
            artagon-agent-gen = agentGenPkg;
            agent-gen = agentGenApp;
            agent-gen-hooks = agentGenHooksRsPkg;
          };

          apps = {
            default = { type = "app"; program = "${harnessEvalApp}/bin/harness-eval"; };
            harness-eval = { type = "app"; program = "${harnessEvalApp}/bin/harness-eval"; };
            skill-eval = { type = "app"; program = "${skillEvalApp}/bin/skill-eval"; };
            skill-lint = { type = "app"; program = "${skillLintApp}/bin/skill-lint"; };
            harness-eval-nix-check = { type = "app"; program = "${nixCheckApp}/bin/harness-eval-nix-check"; };
            skillopt-runner = { type = "app"; program = "${skilloptRunnerApp}/bin/skillopt-runner"; };
            agent-gen = { type = "app"; program = "${agentGenApp}/bin/agent-gen"; };
          };
        };
    in
    assert _assertCleanSource; {
      devShells = forAllSystems (system: (perSystem system).devShells);
      checks = forAllSystems (system: (perSystem system).checks);
      packages = forAllSystems (system: (perSystem system).packages);
      apps = forAllSystems (system: (perSystem system).apps);
    };
}
