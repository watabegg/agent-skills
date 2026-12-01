---
name: agy-writer
description: Have Gemini write substantial final documents for human readers in the requested language, such as user reports, PR descriptions, design documents, implementation plans and course reports. Excludes agent instructions, Skill bodies, handoffs, intermediate lane reports and machine-processed documents. Short chat replies and progress updates stay with the caller.
---

# Human-facing documents via Gemini

Own the facts and design; let Gemini write the final prose. Use one writing pass, a meaning check by the caller, and targeted repair when needed. Agent instructions, Skill bodies, handoffs, intermediate lane reports and machine-processed documents are outside this skill. Do not prepare a caller-written prose draft or stack writing workflows.

1. Save verified facts in `packet.md`: output language, reader/purpose, decisions and reasons, conditions, unresolved points, evidence and necessary identifiers. Distinguish current behavior, proposals and tests actually run. Reuse investigation notes; packet headings and bullet structure can carry into the output, so avoid imposing an incidental outline. Exclude irrelevant secrets.
2. Run:

   ```sh
   agent-write-ja chapters --language ja --packet packet.md --out draft.md
   ```

   This makes one write call; prefer it even for long documents, because every call pays a fixed agy context cost (about 11k input tokens). Split only when one call fails or times out, or the output clearly exceeds about 20,000 characters, and then into 2–4 chapters with `--plan chapters.json` using [chapter plans](references/chapters.md); each chapter gets one writer, with no separate Gemini editor. `--language` accepts other language names/codes; without it, follow the packet and default to Japanese. `--profile path.md` adds request-specific style instructions. Japanese-explanation is not automatically inserted. Read the returned `output`; `needs_review` does not certify meaning. For missing commands or runtime maintenance, read [setup](references/setup.md).
3. In the current conversation, compare the whole document with the material in both directions: omissions, unsupported additions, changed conditions and stronger certainty, including relationships across chapters. Verify concrete details absent from the material against original sources such as code or logs. Vocabulary and structure belong to Gemini; a missing original term alone is not a finding.
4. For a real mismatch, supply the passage, evidence and difference through [targeted repair](references/repair.md). Gemini writes the replacement. Continue the same review conversation for the changed passage and its context; reuse a delegated reviewer's session. Deliver after the meaning check within the task's existing authorization.

The default is `gemini-4-hydrogen-low`; effort follows the model ID suffix. An explicit `--effort` must match. Quota errors fail without automatic retry and retain evidence and existing output. The default `--timeout 1200` bounds generation; on timeout inspect the saved failure, then increase the budget or split the packet. A `cli_exit_timeout_after_response` warning still requires the normal meaning check.
