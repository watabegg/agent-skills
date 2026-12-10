# Launcher and Gemini runtime

Maintain this skill in `~/agent-skills/skills/agy-writer`. Generated documents, conversations, credentials and account settings stay outside this public repository. From `~/agent-skills`, preview or apply this skill and its runtime:

```sh
python3 scripts/sync_installed_skills.py --only agy-writer --writer-runtime
python3 scripts/sync_installed_skills.py --only agy-writer --writer-runtime --apply
```

| Maintained source | Installed use |
|---|---|
| This skill directory | `~/.codex/skills/agy-writer`; Claude links to it |
| `scripts/agy-writer`, `scripts/write_ja.py` | `~/.local/bin/agy-writer`, `agent-write-ja` link to the Codex installation |
| `assets/GEMINI.md`, `assets/WORKFLOW.md` | Copied into `~/agy-writer/` |
| `scripts/document_writer_policy.py`, `scripts/agy-doc-count` | Copied into `~/agy-writer/bin/` |
| Generated workspace hook | `~/agy-writer/.agents/hooks.json` |

`install_runtime.py` only refreshes runtime files and links; it does not sync the maintained skill into Codex. After that skill is installed, runtime-only preview/apply is available:

```sh
python3 ~/.codex/skills/agy-writer/scripts/install_runtime.py
python3 ~/.codex/skills/agy-writer/scripts/install_runtime.py --apply
```

Gemini reads the short meaning-preservation instructions in workspace `GEMINI.md`. The legacy `style-profile.md` path links to it. `--language <name-or-code>` chooses the output language for writing and is inherited by repair; otherwise follow the packet and default to Japanese. `--profile <file>` adds request-specific style instructions. The helper does not load `japanese-explanation` automatically.

New writes and the launcher default to `gemini-4-hydrogen-low`; repair inherits the parent run's `model_requested` (see [repair](repair.md)). Effort is inferred from the model ID's `-low`, `-medium`, `-high` or `-xhigh` suffix; an explicit `--effort` must match, and an ID without a supported suffix fails before invocation. Put launcher `--model` and `--effort` options before `-p` / `--print` or `--`: that marker and everything after it pass literally to `agy`, as do other unrecognized arguments. `AGY_WRITER_DIR` selects another workspace but does not install it. Each helper write or repair uses a fresh Gemini conversation; the caller's meaning-review conversation continues across repairs.

Each chapter has one write phase. Run directories default to `${XDG_STATE_HOME:-~/.local/state}/agy-writer/runs` and automatically fall back to `/tmp/agy-writer-<uid>/runs` (`0700`) when `XDG_STATE_HOME` is unset and `~/.local/state` is read-only. Non-interactive delegated workers (`codex exec`, `codex review`, or `AGY_WRITER_SUBAGENT=1`) are rejected before generation unless `--final-deliverable` is passed (`repair` inherits `final_deliverable` from its parent run). Quota exhaustion, including `Individual quota reached`, fails with an explicit error and no automatic retry. Each call keeps `prompt.md`, `response.json`, `stderr.log` and `run.json` with model, effort, attempt and timing data; when `<writing_spec>` (`--spec`) or `<code_evidence>` (`--excerpt` / `--git-diff`) is supplied, `spec.md` and `evidence.md` are saved in the run directory, automatically inherited by `repair`, and preserved across consecutive repairs. Compact results expose `model_used` for draft/repair or `models_used` for assembled chapters. Failed calls preserve existing output and successful sibling chapter drafts.

The wrapper enforces `--timeout` (default 1200 seconds) and passes `--print-timeout 0` to avoid partial-output success. After terminal JSON arrives, it allows two seconds for normal exit, then cleans up its process group and records `cli_exit_timeout_after_response`. Status and non-empty-body validation still apply. Partial-timeout notices and natural nonzero exits fail while retaining the response. Inspect saved evidence before retrying; increase the timeout or split the packet when necessary.

The installer migrates only the known global `document-writer-policy` hook into the writer workspace and preserves unrelated hooks. An unexpected definition fails for inspection; a legacy hook executable becomes a symlink for running sessions. Permissions and authentication remain separate account settings. The document-only tool policy is not an OS sandbox. Workspace payloads are copies because that policy rejects reads from sensitive configuration directories, including `.codex`; sync replaces managed copies while retaining other workspace files.

For isolated installation checks, sync accepts `--codex-home`, `--claude-home`, `--writer-workspace`, `--writer-bin-dir` and `--agy-config`. Validate offline from the repository:

```sh
python3 -m unittest discover -s skills/agy-writer/scripts -p 'test_*.py'
```
