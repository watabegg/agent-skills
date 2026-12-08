import test from 'node:test';
import assert from 'node:assert/strict';
import { invoiceRecipientOverride, scheduledInvoiceBody } from '../scripts/invoice_recipient_rules.mjs';

const rule = {
  fromBillingMonth: '2026-12',
  to: 'billing@example.com',
  cc: ['reviewer@example.com', 'finance@example.com'],
  salutation: '経理ご担当者様',
  signature: '差出人',
};
const config = { accounts: { googleEmail: 'owner@example.com' }, invoice: { recipientRules: [rule] } };

test('the December invoice sent in January switches recipients; November does not', () => {
  assert.equal(invoiceRecipientOverride(config, '2026-11'), null);
  const next = invoiceRecipientOverride(config, '2026-12');
  assert.equal(next.primary, 'billing@example.com');
  assert.deepEqual(next.cc, ['reviewer@example.com', 'finance@example.com']);
  assert.deepEqual(invoiceRecipientOverride(config, '2027-01'), next);
  assert.equal(invoiceRecipientOverride({}, '2026-12'), null);
});

test('the most recent effective rule wins regardless of array order', () => {
  const later = {...rule, fromBillingMonth: '2027-03', to: 'new-billing@example.com'};
  const scheduled = {...config, invoice: {recipientRules: [later, rule]}};
  assert.equal(invoiceRecipientOverride(scheduled, '2027-02').primary, rule.to);
  assert.equal(invoiceRecipientOverride(scheduled, '2027-03').primary, later.to);
});

test('To and CC are deduplicated while preserving CC order', () => {
  const duplicates = {...config, invoice: {recipientRules: [{...rule, cc: [rule.to.toUpperCase(), 'reviewer@example.com', 'REVIEWER@example.com', 'finance@example.com']}]}};
  assert.deepEqual(invoiceRecipientOverride(duplicates, '2026-12').cc, rule.cc);
});

test('invalid schedules fail before a draft can be created', () => {
  for (const bad of [
    {...rule, fromBillingMonth: '2026-13'},
    {...rule, to: 'a@example.com,b@example.com'},
    {...rule, to: 'owner@example.com'},
    {...rule, cc: ['no-reply@example.com']},
  ]) {
    assert.throws(() => invoiceRecipientOverride({...config, invoice: {recipientRules: [bad]}}, '2026-12'));
  }
  assert.throws(() => invoiceRecipientOverride({...config, invoice: {recipientRules: [rule, rule]}}, '2026-12'));
});

test('scheduled body uses the invoice period text and the new greeting', () => {
  const body = scheduledInvoiceBody(rule, '2026年12月分の請求書を添付いたします。');
  assert.equal(body, '経理ご担当者様\n\n2026年12月分の請求書を添付いたします。\n\n差出人');
});
