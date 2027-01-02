/**
 * A state's voting rules at one election, and what has replaced them since. Pure over the loaded tables of laws, no
 * network. Entry point: rulesOfState.
 */
import { formatAuditRule, formatPolicyRuleValue } from './analytics.js';
import { str } from './core-store.js';
import { electionDayOf, formatDay, inEricOn, wasInEric, type LawEvent } from './law-status.js';
import type { StateRule } from './types.js';

/** What a rule of an earlier election is now, for a page that shows the old one. */
export interface RuleHistory {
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
  const now = h.lawEvents
    .filter((e) => str(e.State_Abbr) === abbr && str(e.policy) === policy && str(e.effective_date) > day && str(e.effective_date) <= today && !h.endedRules.has(str(e.event_id)))
    .sort((a, b) => str(b.effective_date).localeCompare(str(a.effective_date)))[0];
  if (!now) return undefined;
  const says = formatPolicyRuleValue(now.value, undefined, policy);
  return says === formatPolicyRuleValue(before, undefined, policy) ? undefined : `Changed ${formatDay(str(now.effective_date))}: ${says}`;
}

/** The same for the days to fix a mail ballot, which only the table of each election's rules has. */
function daysChangedSince(h: RuleHistory, abbr: string, year: number, law: LawEvent, today: string): string | undefined {
  const years = [...h.lawPanelByStateYear.keys()].filter((k) => k.endsWith(`:${abbr}`)).map((k) => Number(k.split(':')[0]));
  const newest = Math.max(...years.filter((y) => electionDayOf(y) <= today));
  const later = newest > year ? h.lawPanelByStateYear.get(`${newest}:${abbr}`) : undefined;
  // Hawaii gives five business days, which is 8 days in one year and 7 in another. Only a new law changes the rule.
  const hasNewLaw = h.lawEvents.some((e) => str(e.State_Abbr) === abbr && str(e.policy) === 'mail_cure' && str(e.effective_date) > electionDayOf(year) && str(e.effective_date) <= electionDayOf(newest));
  if (!later || !hasNewLaw || later.tpm_mail_cure !== law.tpm_mail_cure || !later.tpm_mail_cure_days || later.tpm_mail_cure_days === law.tpm_mail_cure_days) return undefined;
  return `Changed by the ${newest} election: ${formatPolicyRuleValue(later.tpm_mail_cure, later.tpm_mail_cure_days, 'mail_cure')}`;
}

function ericChangedSince(h: RuleHistory, abbr: string, year: number, today: string): string | undefined {
  const now = inEricOn(h.ericTimeline, abbr, today);
  return now === wasInEric(h.ericTimeline, abbr, year) ? undefined : `${now ? 'Joined' : 'Left'} since then`;
}

const STATE_RULES = 'State voting rules';
const ERIC = 'ERIC membership records';

/** The rules of a state at that year's election. None before 2016, when the table has a row for each state and nothing in it. */
export function rulesOfState(h: RuleHistory, abbr: string, year: number, today = new Date().toISOString().slice(0, 10)): StateRule[] {
  const law = h.lawPanelByStateYear.get(`${year}:${abbr}`);
  if (!law) return [];
  const rule = (label: string, policy: string, value: unknown): StateRule => ({
    label,
    value: formatPolicyRuleValue(value, undefined, policy),
    source: STATE_RULES,
    since: changedSince(h, abbr, year, policy, value, today),
  });
  const rules: StateRule[] = [
    rule('Who can vote by mail', 'mail_eligibility', law.tpm_mail_eligibility),
    {
      ...rule('Fixing a mail ballot problem', 'mail_cure', law.tpm_mail_cure),
      value: formatPolicyRuleValue(law.tpm_mail_cure, law.tpm_mail_cure_days, 'mail_cure'),
      since: changedSince(h, abbr, year, 'mail_cure', law.tpm_mail_cure, today) ?? daysChangedSince(h, abbr, year, law, today),
    },
    {
      ...rule('Mail ballot deadline', 'mail_receipt_deadline', law.tpm_mail_receipt_deadline),
      value: formatPolicyRuleValue(law.tpm_mail_receipt_deadline, law.tpm_mail_receipt_deadline_days, 'mail_receipt_deadline'),
    },
    // The table's number of days counts different things in different states, so the page leaves it out.
    rule('Early in-person voting', 'early_voting', law.tpm_early_voting),
    rule('Voter ID rule', 'voter_id', law.tpm_voter_identification),
    rule('Same-day registration', 'same_day_registration', law.tpm_same_day_registration),
    rule('Drop boxes', 'drop_boxes', law.tpm_drop_boxes),
    { label: 'Shares voter lists through ERIC', value: wasInEric(h.ericTimeline, abbr, year) ? 'Yes' : 'No', source: ERIC, since: ericChangedSince(h, abbr, year, today) },
    { label: 'Checking results after the election', value: formatAuditRule(law.vv_audit_statute_required_flag, law.vv_rla_authorized_or_required_flag), source: 'Verified Voting' },
  ];
  return rules.some((r) => r.source !== ERIC && r.value !== 'Not recorded') ? rules : [];
}
