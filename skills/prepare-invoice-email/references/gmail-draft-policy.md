# Gmail invoice draft policy

## Source message

Search the most recent sent email matching `has:attachment filename:pdf 請求書`. Use it only as the organization-specific template for recipient addresses, subject, and body style. Replace the billing period with the requested `YYYY-MM` and keep a generic fallback only when the prior subject or body is empty.

Do not print extracted addresses or body text. Script output reports counts and status only.

## Recipient plan

The private shared configuration may contain `invoice.recipientRules`, an array of `{fromBillingMonth: "YYYY-MM", to: "billing@example.com", cc: ["reviewer@example.com"], salutation: "Accounts payable", signature: "Sender name"}`. `to` is one address; `cc` is an explicit complete list. Salutation and signature are optional. Never store real addresses in this repository or print the configuration.

Select the rule with the latest `fromBillingMonth` not later than the requested invoice billing month. Both draft creation and recipient normalization use the same rule. Before the first rule, or without rules, infer recipients from the prior sent invoice as below. A scheduled rule supplies the complete To/CC plan and keeps BCC empty; it does not combine obsolete recipients from old mail. With a rule, build the body from the target-period invoice text plus its configured salutation/signature, avoiding a departed contact's greeting or an acknowledgment reply from the old thread. The prior invoice still supplies subject style.

Read the expanded message-detail rows, not arbitrary addresses visible in the thread body.

- `To`: keep the first external prior To recipient as the sole primary recipient.
- `CC`: combine additional prior To recipients with prior CC recipients, preserving order and removing duplicates.
- `BCC`: require none. Stop if a prior invoice contains BCC instead of silently dropping or exposing it.
- Exclude the configured Google account and no-reply addresses from inferred external recipients.

When correcting an existing draft, treat recipient chips and active recipient inputs as recipients. Do not classify addresses quoted in the message body as recipient chips.

## Draft-only invariant

The scripts may open Compose, populate fields, attach a local PDF, wait for upload, use `Save & close`, search `in:drafts`, and inspect recipient chips. They must not locate or activate Send, schedule delivery, or use a sending API.

Successful output must end with both draft verification and `sent=false`.
