# Changelog

## 1.5.1 — 2026-12-31

- Describes the checks that softably-assay 1.5 adds: TypeScript (tsc), Go, Rust, SQL and Python type errors (mypy/pyright). No change in the extension's code; it still works with softably-assay 1.4 or newer.

## 1.4.0 — 2026-12-31

- Uses the renamed `assay` Python module; needs softably-assay 1.4.0 or newer. The old `astrix.pythonPath` setting is no longer read; use `assay.pythonPath`.

## 1.3.1 — 2026-12-31

- New Softably Assay icon.

## 1.3.0 — 2026-12-31

Renamed to **Softably Assay** and rebuilt on the Assay language server.

- **Live checks while typing** (after a short pause), not only on save. Results update in place and stale results are never shown.
- C# uses the real Roslyn compiler and the project's `.csproj`, so files see each other's types and NuGet packages.
- Follows the project's `.assay.toml` policy.
- New commands: **Run Tests (show failures)**, **Write Audit Report**, **Restart Language Server**. **Check Workspace** reads the CLI's JSON output instead of parsing text.
- Status bar item shows whether the checker is running.
- Settings moved to `assay.*` (`astrix.pythonPath` is still read). Needs `softably-assay` 1.3.0 or newer (the extension says so and offers the update command) and VS Code 1.82+.
- Removed the experimental snippet completions, the sidebar, and the undo / dependency-graph / license commands.

## 1.1.1 — 2026-12-23

- Commands run the CLI without a shell, so file paths can no longer be interpreted as shell commands.
- Detects a missing `astrix-code` package and offers the install command; new `astrix.pythonPath` and `astrix.checkOnSave` settings.
- Problems are attached to the correct file when a folder is checked.
- No pop-up on every save or on startup.
- Sidebar follows the VS Code theme and is protected by a Content Security Policy; removed the "Pro Licensed" badge.
- License activation command removed (all features are free while sales are closed); license keys are no longer stored in settings.
- Inline snippet completions are experimental and off by default. "Self-heal selection" is marked as coming soon.

## 1.1.0

- Initial Marketplace release.
