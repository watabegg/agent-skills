// Private recipient schedules live in the shared config, never in this skill.
export function invoiceRecipientOverride(config, month) {
  const validMonth = value => /^\d{4}-(0[1-9]|1[0-2])$/.test(value || '');
  if (!validMonth(month)) throw new Error('Invalid invoice billing month');
  const rules = config.invoice?.recipientRules ?? [];
  if (!Array.isArray(rules)) throw new Error('invoice.recipientRules must be an array');
  const seenMonths = new Set();
  let selected;
  for (const rule of rules) {
    if (!rule || !validMonth(rule.fromBillingMonth) || seenMonths.has(rule.fromBillingMonth)) {
      throw new Error('Recipient rules need unique valid fromBillingMonth values');
    }
    seenMonths.add(rule.fromBillingMonth);
    const validEmail = value => typeof value === 'string' && /^[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+$/.test(value);
    if (!validEmail(rule.to) || !Array.isArray(rule.cc) || !rule.cc.every(validEmail)) {
      throw new Error('Recipient rules require one To and an array of CC addresses');
    }
    if (['salutation', 'signature'].some(key => rule[key] !== undefined && (typeof rule[key] !== 'string' || !rule[key].trim()))) {
      throw new Error('Recipient salutation and signature must be nonempty text');
    }
    if (rule.fromBillingMonth <= month && (!selected || rule.fromBillingMonth > selected.fromBillingMonth)) selected = rule;
  }
  if (!selected) return null;
  const own = String(config.accounts?.googleEmail || '').toLowerCase();
  const addresses = [selected.to, ...selected.cc];
  if (addresses.some(email => email.toLowerCase() === own || /^(?:no[._-]?reply|do[._-]?not[._-]?reply)@/i.test(email))) {
    throw new Error('Recipient rules cannot address the sender or no-reply accounts');
  }
  const seen = new Set([selected.to.toLowerCase()]);
  return {
    primary: selected.to,
    cc: selected.cc.filter(email => {
      const key = email.toLowerCase();
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    }),
    salutation: selected.salutation,
    signature: selected.signature,
  };
}

export function scheduledInvoiceBody(rule, invoiceBody) {
  return [rule.salutation, invoiceBody, rule.signature].filter(Boolean).join('\n\n');
}
