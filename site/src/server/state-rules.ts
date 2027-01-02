/**
 * A state's voting rules at one election, and what has replaced them since. Pure over the loaded tables of laws, no
 * network. Entry point: rulesOfState.
 */
import { cleanNumeric, formatAuditRule, formatPolicyRuleValue } from './analytics.js';
import { str } from './core-store.js';
import { lawBehind, type LawsByRule } from './law-in-force.js';
import { electionDayOf, formatDay, inEricOn, isIsoDay, wasInEric, type LawEvent } from './law-status.js';
import type { StateRule } from './types.js';

/** The laws behind the rules, and what a rule of an earlier election is now, for a page that shows the old one. */
export interface RuleHistory {
  lawsByRule?: LawsByRule;
  lawEvents: LawEvent[];
  /** Rules that stopped, by event id, as `rulesNoLongerInForce` gives them. */
  endedRules: ReadonlyMap<string, string>;
  lawPanelByStateYear: ReadonlyMap<string, LawEvent>;
  ericTimeline: Array<Record<string, string>>;
}

/**
 * "Changed May 5, 2025: Photo ID asked for" where a rule in force today replaced the one of that election. Undefined where the
 * rule still reads the same. A rule that a court has put on hold, or that hasn't started, replaces nothing.
 */
function changedSince(h: RuleHistory, abbr: string, year: number, policy: string, before: unknown, today: string): string | undefined {
  const day = electionDayOf(year);
  const targetAbbr = abbr.toUpperCase();
  const now = h.lawEvents
    .filter((e) => {
      const eff = str(e.effective_date);
      return (
        str(e.State_Abbr).toUpperCase() === targetAbbr &&
        str(e.policy) === policy &&
        isIsoDay(eff) &&
        eff > day &&
        eff <= today &&
        !h.endedRules.has(str(e.event_id))
      );
    })
    .sort((a, b) => str(b.effective_date).localeCompare(str(a.effective_date)))[0];
  if (!now) return undefined;
  const says = formatPolicyRuleValue(now.value, undefined, policy);
  return says === formatPolicyRuleValue(before, undefined, policy) ? undefined : `Changed ${formatDay(str(now.effective_date))}: ${says}`;
}

/** The same for rules whose day count is only in the table of each election's rules (mail cure and postmark grace). */
function daysChangedSince(
  h: RuleHistory,
  abbr: string,
  year: number,
  law: LawEvent,
  policy: string,
  col: string,
  daysCol: string,
  today: string,
): string | undefined {
  const targetAbbr = abbr.toUpperCase();
  const held = [...h.lawPanelByStateYear.keys()]
    .filter((k) => (k.split(':')[1] ?? '').toUpperCase() === targetAbbr)
    .map((k) => Number(k.split(':')[0]))
    .filter((y) => Number.isFinite(y) && electionDayOf(y) <= today);
  if (held.length === 0) return undefined;
  const newest = Math.max(...held);
  const later = newest > year ? h.lawPanelByStateYear.get(`${newest}:${abbr}`) : undefined;
  if (!later || !str(later[col]) || str(later[col]) !== str(law[col]) || cleanNumeric(later[daysCol]) === null || later[daysCol] === law[daysCol]) return undefined;
  const fromDay = electionDayOf(year);
  const toDay = electionDayOf(newest);
  // Hawaii gives five business days, which is 8 days in one year and 7 in another. Only a new law changes the rule.
  const hasNewLaw = h.lawEvents.some((e) => {
    const eff = str(e.effective_date);
    const end = str(e.end_date);
    return (
      str(e.State_Abbr).toUpperCase() === targetAbbr &&
      str(e.policy) === policy &&
      str(e.value) === str(later[col]) &&
      isIsoDay(eff) &&
      eff > fromDay &&
      eff <= toDay &&
      (!end || (isIsoDay(end) && end > toDay)) &&
      !h.endedRules.has(str(e.event_id))
    );
  });
  if (!hasNewLaw) return undefined;
  const beforeText = formatPolicyRuleValue(law[col], law[daysCol], policy);
  const afterText = formatPolicyRuleValue(later[col], later[daysCol], policy);
  return beforeText === afterText ? undefined : `Changed by the ${newest} election: ${afterText}`;
}

function ericChangedSince(h: RuleHistory, abbr: string, year: number, today: string): string | undefined {
  const now = inEricOn(h.ericTimeline, abbr, today);
  return now === wasInEric(h.ericTimeline, abbr, year) ? undefined : `${now ? 'Joined' : 'Left'} since then`;
}

/** The sources, each with its page in the data library where it has one. */
const STATE_RULES = { source: 'Times, Places and Manner, a list of state voting laws', table: 'law-in-force-elections' };
const ERIC = 'ERIC membership records';

/** The rules of a state at that year's election. None before 2016, when the table has a row for each state and nothing in it. */
export function rulesOfState(h: RuleHistory, abbr: string, year: number, today = new Date().toISOString().slice(0, 10)): StateRule[] {
  const law = h.lawPanelByStateYear.get(`${year}:${abbr}`);
  if (!law) return [];
  const rule = (label: string, policy: string, value: unknown): StateRule => ({
    label,
    value: formatPolicyRuleValue(value, undefined, policy),
    law: h.lawsByRule && lawBehind(h.lawsByRule, abbr, year, policy, value),
    ...STATE_RULES,
    since: changedSince(h, abbr, year, policy, value, today),
  });
  const rules: StateRule[] = [
    rule('Who can vote by mail', 'mail_eligibility', law.tpm_mail_eligibility),
    {
      ...rule('Fixing a mail ballot problem', 'mail_cure', law.tpm_mail_cure),
      value: formatPolicyRuleValue(law.tpm_mail_cure, law.tpm_mail_cure_days, 'mail_cure'),
      since:
        changedSince(h, abbr, year, 'mail_cure', law.tpm_mail_cure, today) ??
        daysChangedSince(h, abbr, year, law, 'mail_cure', 'tpm_mail_cure', 'tpm_mail_cure_days', today),
    },
    {
      ...rule('Mail ballot deadline', 'mail_receipt_deadline', law.tpm_mail_receipt_deadline),
      value: formatPolicyRuleValue(law.tpm_mail_receipt_deadline, law.tpm_mail_receipt_deadline_days, 'mail_receipt_deadline'),
      since:
        changedSince(h, abbr, year, 'mail_receipt_deadline', law.tpm_mail_receipt_deadline, today) ??
        daysChangedSince(h, abbr, year, law, 'mail_receipt_deadline', 'tpm_mail_receipt_deadline', 'tpm_mail_receipt_deadline_days', today),
    },
    // The table's number of days counts different things in different states, so the page leaves it out.
    rule('Early in-person voting', 'early_voting', law.tpm_early_voting),
    rule('Voter ID rule', 'voter_id', law.tpm_voter_identification),
    rule('Same-day registration', 'same_day_registration', law.tpm_same_day_registration),
    rule('Drop boxes', 'drop_boxes', law.tpm_drop_boxes),
    { label: 'Shares voter lists through ERIC', value: wasInEric(h.ericTimeline, abbr, year) ? 'Yes' : 'No', source: ERIC, since: ericChangedSince(h, abbr, year, today) },
    { label: 'Checking results after the election', value: formatAuditRule(law.vv_audit_statute_required_flag, law.vv_rla_authorized_or_required_flag), source: 'Verified Voting', table: 'verified-voting-audit-recount-laws' },
  ];
  return rules.some((r) => r.source !== ERIC && r.value !== 'Not recorded') ? rules : [];
}
