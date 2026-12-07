# Chapter plans

Use `chapters` without `--plan` for one write call over the entire packet; this is the default even for long documents, since each chapter call repeats the fixed agy context (about 11k input tokens) and the shared sections. Split only after a single call fails or times out, or when the output clearly exceeds about 20,000 characters, and keep it to 2–4 chapters. To split, refer to the exact names of the packet's `##` headings:

```json
{
  "title": "設定の更新手順",
  "shared": ["読者と制約"],
  "chapters": [
    {"title": "背景と課題", "sections": ["現状", "課題"]},
    {"title": "変更すること", "sections": ["変更方針"]},
    {"title": "導入と確認", "sections": ["導入", "検証"]}
  ]
}
```

```sh
agent-write-ja chapters --language ja --packet packet.md --plan chapters.json --out draft.md
```

- Every level-two section must appear exactly once in `shared` or a chapter. Unknown, duplicate and unassigned names fail before generation. Headings inside fenced code are ignored.
- The preamble, `shared` sections, `<writing_spec>` (or `--spec`), and `--excerpt` / `--git-diff` code evidence reach every chapter as shared context. Pre-flight validation, the evidence line budget (default 400 lines via `--max-evidence-lines`), and sensitive-path checks run once upfront before any model call. Each chapter selects one or more sections in reading order. Packet structure can influence the prose; headings are material organization, not mandatory output wording.
- Each chapter uses one fresh Gemini writer. There is no separate edit phase. `--jobs` controls concurrent chapters (default 3); assembly preserves plan order. An optional positive `target_chars` is a target, not a truncation limit.
- `--language` selects the output language; without it, follow the packet and default to Japanese. Repair inherits that choice. `--profile path.md` adds request-specific style preferences; no sibling style skill is automatically inserted.

The compact result includes `output`, `run_dir`, elapsed seconds, chapter count, `models_used` and `review_mode: "continue"`. Prompts, responses, chapter drafts and timings remain in the private run directory. A failed chapter or an output changed during generation leaves the destination unchanged; successful sibling drafts remain as evidence.

Compare the entire assembly against the original packet, including cross-chapter relationships. Check concrete additions against original sources such as code or logs. Section coverage does not certify meaning. Use the top-level run for [repair](repair.md), continuing the same caller review conversation. The low-level `draft` command also performs one write call and remains available for compatibility.
