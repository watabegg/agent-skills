---
name: sync-teams-attendance
description: Synchronize Teams attendance into the configured Google Sheets workbook, interpreting nonstandard attendance notes in context.
---

# Sync Teams Attendance

- `attendance_skill_dir`: Absolute directory containing this `SKILL.md`.
- Configuration: `~/.config/sync-teams-attendance/config.json` (mode `600`; layout shown in `config.example.json`). Never print actual configuration values.

## Execution

Run according to user authorization:

- Inspection/preview: `node "$attendance_skill_dir/scripts/sync_teams_attendance.mjs" --json`
- Authorized sync (default single pass): `node "$attendance_skill_dir/scripts/sync_teams_attendance.mjs" --apply --json`

A single `--apply` run inspects Teams, pairs punches, refreshes the sheet, excludes existing intervals, and verifies writes. Do not run a redundant preview first.

- `--since YYYY-MM-DD` is optional; when omitted, the script derives it from the sheet (latest recorded date minus overlap days).
- When an older correction falls outside the default window, expand `--since` to the affected work date rather than shifting the correction date to fit.
- `--help` and `--self-test` run offline.

## Exit Statuses

- `exit 0` (`completed`): `reason` is `dry_run`, `already_synced`, or `applied`. Report `changed`, date range, and verification. Never describe `dry_run` as a write.
- `exit 2` (`needs_review`): Not user-blocked. Read `reviewPath` privately, follow `references/attendance-review.md`, interpret messages, and continue autonomously with `--decisions`.
- Match original authorization when resuming with `--decisions`: include `--apply` only when sync was authorized; omit it for preview.
- `exit 2` (`needs_input` — `ambiguous_attendance` or `existing_interval_conflict`): Examine evidence first; ask narrowly only if ambiguity or conflict genuinely remains.
- Never invent missing punches. A `trailing_open` punch is nonblocking and is not a completed interval.
- `exit 1` (`failed`): On `write_unverified` (`changed: null`), a partial write may have occurred; inspect the live sheet before retrying.

## Runtime Boundaries

- Authenticate only with the configured Microsoft account; you may request a verification email and read the Gmail verification code.
- Never send Teams messages or emails.
- Never include raw private chat or verification codes in the final response. Summarizing interpreted dates, times, and impact is permitted.

## Workbook Contract (`integrated-attendance-v1`)

- Sheet `勤怠明細`, row 1 headers: `A` `日付`, `B` `出勤`, `C` `退勤`, `D` `労働時間`.
- Routine sync writes missing `A:C` only. The workbook owns `D` formulas, rates, summaries, invoices, and month selection/history.
- Never paste rows or repair the workbook.
- A conflicting existing interval is not missing data: never append a corrected duplicate or silently edit old rows.
- Targeted corrections to existing rows require separate explicit authorization; normal sync does not grant overwrite permission.

## Additional References

- Read [references/maintenance.md](references/maintenance.md) only when modifying or troubleshooting the skill.
- Follow [references/attendance-review.md](references/attendance-review.md) only when resolving `needs_review`.
- Use `prepare-invoice-email` only if invoice, PDF, or Gmail draft work is also requested; attendance sync does not imply authorization for it.
