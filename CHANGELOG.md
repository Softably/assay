# Changelog

## 1.6.0 — 2027-01-01

### Added
- `assay doctor [path]`: lists the languages in a project, the checker each one gets (for example Roslyn or the pattern fallback, mypy or syntax only) and the command to install what is missing. `--all` shows every language, `--json` prints the report. Exits 1 when a language in the project runs a weaker check than it could.
- `assay synthesize --test-project DIR [--test-filter F]`: runs the project's own tests on every candidate that compiles and sends the failing tests back to the model. The target file is restored if no candidate passes.
- `assay check --fail-on error|warning|never` overrides the policy's `fail_on`.
- GitHub Action: writes SARIF by default and uploads it to code scanning (`upload-sarif`, non-fatal when the repository has no code scanning), new `fail-on` and `python-version` inputs, `passed` and `sarif` outputs, and runs `assay doctor` first. The job fails after the upload, so findings are visible even when the check fails.

### Changed
- CLI messages are English only; the license messages no longer appear while licensing is switched off.
- Leftover old-brand names are gone: performance rule codes are now `ASSAY-PERF-001`, `ASSAY-ASYNC-001`, `ASSAY-DB-002`, `ASSAY-SEC-003` (update any policy rules that named the `ASTRIX-*` codes).
- `server.json` uses the MCP Registry schema `2025-12-11`.

## 1.5.1 — 2026-12-31

### Fixed
- MCP Registry: the server name is now `io.github.Softably/assay`, matching the GitHub organization's spelling, so the registry can verify the PyPI package. The registry description lists every supported language.

## 1.5.0 — 2026-12-31

### Added
- Python: type errors from mypy or pyright in projects that configure one; MCP `verify_code` without a path uses mypy (else pyright) when installed. Unsaved buffers are checked with mypy `--shadow-file`.
- TypeScript/JavaScript: real compiler errors from tsc (project `tsconfig.json`/`jsconfig.json`, or strict defaults for a single file).
- Rust: `cargo check` for the crate, or `rustc` for a single file.
- Go: `go build` (every compile error) then `go vet`, for the module or a single file.
- Unsaved code inside a tsconfig, Cargo or Go module project (an MCP call for a file not written yet, an editor buffer) is compiled on its own, with a note; the full project check runs on save.
- Tools are found in the project first (`node_modules/.bin`, `.venv`), then on PATH; without them the built-in checks run as before. Settings: `ASSAY_PYTHON_TYPECHECK`, `ASSAY_TS_TYPECHECK`, `ASSAY_RUST_CHECK`, `ASSAY_GO_CHECK`, `ASSAY_TOOL_TIMEOUT`.
- `assay check` runs each tool once per project, not once per file.
- Reports name the engine each file was checked with.

### Changed
- SQL engine rewritten: checks run per statement and ignore strings and comments (a `'('` inside a string, `JOIN ... USING`, or an ON on the next line no longer give false errors; a DELETE without WHERE is no longer hidden by a WHERE in another statement). New SQL005 for a comma before FROM/WHERE.
- Sandbox: container start-up time is no longer charged to the code's time limit (a cold first container could time out clean code).
- The live SQL Server check is opt-in (`ASSAY_SQL_CONNECTION`). Before, it connected to `.\SQLEXPRESS` / `AstrixDB` on its own whenever pyodbc was installed.

## 1.4.0 — 2026-12-31

### Changed (breaking)
The old Astrix names are gone; everything is called Assay now. Nothing keeps the old names working.
- Python package `astrix` is now `assay` (`import assay`, `python -m assay.cli.main`). Classes are `Assay*` (`AssayConfig`, `AssayLicenseManager`, ...).
- Commands: only the `assay*` commands remain (`assay`, `assay-check`, `assay-ci`, `assay-pr-bot`, `assay-lsp`, `assay-mcp`, `softably-assay`); `astrix`, `astrix-code`, `astrix-check`, `astrix-ci`, `astrix-pr-bot` and `astrix-lsp` are removed.
- Environment variables: only `ASSAY_*` is read (`ASTRIX_*` is ignored).
- Diagnostic codes `ASTRIX_ROSLYN_*` and `ASTRIX_REFERENCE_NOT_FOUND` are now `ASSAY_*`; update `.assay.toml` rules that name them.
- Files: the Roslyn host builds into `~/.assay/roslyn` as `Assay.Roslyn.dll` (run `assay roslyn build` once after upgrading); license at `~/.assay/license.json` (activate again); snapshots in `.assay/snapshots/`; dataset `assay_dataset.jsonl`; inline exemption `# assay-ignore`.
- A git pre-commit hook installed by an older version calls `python -m astrix.cli.main` and stops working: run `assay install-hooks` again.
- NeMo Guardrails actions are `assay_verify_code`, `assay_security_sentry`, `assay_deterministic_guardrail_pipeline`.
- The VS Code extension needs softably-assay 1.4.0 or newer.

## 1.3.1 — 2026-12-31

### Fixed
- SQL injection rule (SEC501) no longer flags ordinary text that starts with a SQL verb (`Update it with ${cmd}`); 1.3.0 on PyPI was built before this fix.
- The PR bot and CI guard compile C# with its project (NuGet packages, other files) and follow `.assay.toml`; PR comments use Softably Assay branding without made-up scores.
- Project links point to github.com/softably/assay; MCP registry name is `io.github.softably/assay`.

## 1.3.0 — 2026-12-31

### Added
- **Team policy:** `.assay.toml` (or `[tool.assay]` in `pyproject.toml`) sets `fail_on`, `max_warnings`, `ignore` and per-rule levels (`off` / `warning` / `error`, globs allowed). Followed by `assay check`, the hook, the Action and the MCP tools. `--policy FILE` picks a file explicitly.
- **Reports:** `assay check --format json|sarif [-o FILE]` (SARIF 2.1.0 for GitHub code scanning) and `--audit FILE` (tool version, git commit, policy hash, engine per file, SHA-256 per file, findings, content hash; `.md` for Markdown).
- GitHub Action inputs `sarif` and `audit`.
- **Language server rewritten:** diagnostics while typing (debounced, newest text only), byte-correct message framing, replies to every request, stray output can no longer corrupt the protocol, follows `.assay.toml`, clears diagnostics on close. Options: `debounceMs`, `scanSecrets`, `liveChecks`.
- **VS Code extension 1.2.0** (Softably Assay) on the language server, with Check Workspace, Run Tests and Write Audit Report commands.

### Fixed
- SQL injection rule (SEC501) no longer flags ordinary text that starts with a SQL verb, such as `Update it with ${cmd}` or `Delete ${n} files?`; the text must look like a statement (`SELECT … FROM`, `UPDATE x SET`, `DELETE FROM`, `INSERT INTO`, ...).
- Python undefined-name diagnostics now use 1-based columns like every other check (they were one column early in SARIF and editors).

## 1.2.0 — 2026-12-31

First release as **Softably Assay** (`pip install softably-assay`). The old `astrix*` commands and `ASTRIX_*` variables still work.

### Added
- **MCP server** (`assay-mcp`, or `uvx softably-assay`): `verify_code`, `check_path` and `run_tests` tools for Claude Code, Cursor and other MCP clients.
- **Test-feedback loop:** `assay run-tests [path]` and the `run_tests` MCP tool run the project's own tests (pytest, or unittest when pytest is missing; `dotnet test`; `npm test`) and return only the failing tests with file, line, message and a short trace. A C# test project that does not build reports its compiler errors instead.
- **C# project mode:** inside a project, Roslyn reads the nearest `.csproj` (target framework, implicit usings, NuGet packages from `obj/project.assets.json`, project references) and compiles the file with the other project sources, so types from other files and packages are no longer reported as missing.
- `assay check --staged` and `.assayignore`; the pre-commit hook only checks staged files.

### Changed
- Python 3.9+ is required.
- The GitHub Action installs Assay from its own checkout.

## 1.1.1 — 2026-12-23

### Security
- **Sandbox:** generated Python and Node.js code now runs only inside a locked-down Docker container (no network, read-only filesystem, dropped capabilities, CPU/memory/PID limits). 1.1.0 ran it directly on the host. Without a running Docker daemon execution is refused with a clear message; `ASTRIX_ALLOW_HOST_EXECUTION=1` restores host execution for development only.
- **Licensing:** replaced the HMAC scheme (whose secret was embedded in 1.1.0) with Ed25519 signatures, and rotated the signing key. Licenses issued for 1.1.0 are not accepted.
- Gemini API keys are sent in a header instead of the URL; OpenAI-compatible providers no longer fall back to a dummy key.
- **API keys stay with their provider:** OpenAI-compatible endpoints only pick up the matching key (`OPENAI_API_KEY` for api.openai.com, `DEEPSEEK_API_KEY` for api.deepseek.com, ...). Any other `--base-url` / `OPENAI_BASE_URL` endpoint only receives an explicit key or `ASTRIX_LLM_API_KEY`, and remote endpoints must use https (plain http only for localhost).
- Snapshot/undo refuses paths outside the workspace.
- Secrets are scrubbed from fine-tuning dataset samples.

### Changed
- All features (C# and SQL checks, Security Sentry, LSP, PR bot, git hook) are available without a license while sales are closed.
- Python checks use the interpreter's full builtin list (no more false positives for `NotImplementedError`, `OSError`, `__spec__`, ...).
- `astrix serve` reports that it is not included instead of crashing.
- Packaging is defined only in `pyproject.toml`; the Docker image now runs the CLI (`astrix check /workspace`) as a non-root user.

### Fixed
- Dataset collection was silently failing because of an invalid regular expression.
