# Repair a semantic mismatch

Write a JSON array in `findings.json`. Each entry contains:

- `before`: an exact, unique passage from the saved draft, with enough context to disambiguate it.
- `evidence`: relevant material, quoted or precisely referenced. Verify concrete additions absent from the packet against the original source first.
- `issue`: the added, omitted or changed meaning and conditions to retain. Do not prescribe replacement wording.

```json
[
  {
    "before": "The exact paragraph to replace.",
    "evidence": "The packet says a nullable reference is added; its storage mechanism is undecided.",
    "issue": "This paragraph commits to a foreign-key constraint although that mechanism is undecided."
  }
]
```

```sh
agent-write-ja repair --run <run_dir-from-the-last-result> --findings findings.json
```

The command reads the saved material and draft, asks Gemini once for replacements, and updates only the specified non-overlapping passages. Unrelated bytes stay unchanged. The original output language is inherited unless `--language` overrides it; `--profile` can add request-specific style instructions. `repair` also automatically inherits the parent run's saved `spec.md` (`<writing_spec>`) and `evidence.md` (`<code_evidence>`), preserving both across consecutive repairs. Use the returned `run_dir` for later repairs. If the document changed externally, create a new draft using that document and the original material instead of repairing an obsolete version.

When `--model` is omitted, repair inherits the parent `run.json`'s `model_requested`, never `model_used` (which may record an old Flash fallback). Effort is resolved from that model's `-low`, `-medium`, `-high` or `-xhigh` suffix, ignoring the parent's saved effort. Explicit `--model` overrides inheritance; explicit `--effort` must match the selected model's suffix. A missing/invalid `model_requested`, an unsupported suffix, or a known retired Flash-family model stops repair before generation with exit 1 / `failed`, asking for an explicit supported `--model`. The error is saved in the new run's `run.json` and compact result; existing output is preserved. There is no silent model substitution. For example:

```sh
agent-write-ja repair --run <run_dir> --findings findings.json --model gemini-4-hydrogen-low
```

For `chapters`, use the top-level run containing the full packet and assembly, not a chapter's write subdirectory. Continue the same caller review conversation after each repair, checking `changes` in context. Reuse a delegated reviewer's session. If context is lost, recover the material and prior review before checking.

Exit 0 / `needs_review`: check the replacements in context. Exit 2 / `needs_input`: investigate the missing material. Exit 1 / `failed`: inspect the saved response and logs. Quota errors fail without automatic retry; existing output and evidence remain. These statuses do not certify semantic correctness.
