/**
 * A state's voting rules at one election, and what has replaced them since. Rule resolution is pure over the loaded tables of
 * laws. Entry points: indexLawHistory, indexLaws, loadLastDaysToFix, readLastDaysToFix, rulesOfState.
 */
import { cleanNumeric, formatAuditRule, formatPolicyRuleValue } from './analytics.js';
import { str } from './core-store.js';
import { indexLawHistory, indexLaws, lawBehind, type LawsByRule } from './law-in-force.js';
import { electionDayOf, formatDay, inEricOn, isIsoDay, wasInEric, type LawEvent } from './law-status.js';
import { loadOptionalParquetTable } from './sources.js';

export { indexLawHistory, indexLaws };

/** A state's rule at one election. `since` says what replaced it, where something has. */
export interface StateRule {
  label: string;
  value: string;
  law?: { name: string; url: string };
  source: string;
  table?: string;
  since?: string;
}

/** The laws behind the rules, and what a rule of an earlier election is now, for a page that shows the old one. */
export interface RuleHistory {
  lawsByRule?: LawsByRule;
  lawEvents: LawEvent[];
  /** Rules that stopped, by event id, as `rulesNoLongerInForce` gives them. */
  endedRules: ReadonlyMap<string, string>;
  lawPanelByStateYear: ReadonlyMap<string, LawEvent>;
  ericTimeline: Array<Record<string, string>>;
  lastDaysToFix?: ReadonlyMap<string, string>;
  catalog?: { tableMap?: ReadonlyMap<string, unknown> };
  hasTable?: (alias: string) => boolean;
}

/** Loads the optional `policy-survey` columns used by `readLastDaysToFix`. */
export const loadLastDaysToFix = (): Promise<Array<Record<string, unknown>>> =>
  loadOptionalParquetTable('policy-survey', ['State_Abbr', 'Year', 'cure_use', 'cure_deadline']);

/**
 * The last day to fix a mail ballot, as each state told the Election Assistance Commission, by "2024:AZ". The Commission
 * has asked since 2022. Without a day, the state says that voters can't fix one.
 */
export function readLastDaysToFix(rows: ReadonlyArray<Record<string, unknown>>): Map<string, string> {
  const days = new Map<string, string>();
  for (const r of rows) {
    const surveyYear = cleanNumeric(r.Year);
    const abbr = str(r.State_Abbr).trim().toUpperCase();
    if (surveyYear === null || !abbr) continue;
    const [, month, day, year] = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(str(r.cure_deadline)) ?? [];
    const iso = `${year}-${month}-${day}`;
    if (cleanNumeric(r.cure_use) === 1 && isIsoDay(iso)) days.set(`${surveyYear}:${abbr}`, iso);
  }
  return days;
}

/**
 * The days after Election Day to fix a mail ballot. The table of laws gives the days that every voter can count on. So its 0
 * can also mean that only some problems have to be fixed by Election Day (Arizona: a missing signature, but not one that
 * doesn't match). Only accept a state's survey answer from a year where the law table ALSO recorded 0 days, so statutory
 * expansions or later tightenings never suppress a genuine Election Day deadline.
 */
function daysToFix(h: RuleHistory, abbr: string, year: number, days: unknown): unknown {
  if (cleanNumeric(days) !== 0) return days;
  const target = abbr.toUpperCase();
  const answers = [...(h.lastDaysToFix ?? [])]
    .filter(([key]) => (key.split(':')[1] ?? '').toUpperCase() === target)
    .map(([key, day]) => ({ asked: Number(key.split(':')[0]), day }))
    .filter(({ asked }) => cleanNumeric(h.lawPanelByStateYear.get(`${asked}:${target}`)?.tpm_mail_cure_days) === 0);
  const nearest = answers.sort((a, b) => Math.abs(a.asked - year) - Math.abs(b.asked - year) || b.asked - a.asked)[0];
  return nearest && nearest.day > electionDayOf(nearest.asked) ? undefined : days;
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
  const later = newest > year ? h.lawPanelByStateYear.get(`${newest}:${targetAbbr}`) : undefined;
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
  const beforeDays = policy === 'mail_cure' ? daysToFix(h, targetAbbr, year, law[daysCol]) : law[daysCol];
  const afterDays = policy === 'mail_cure' ? daysToFix(h, targetAbbr, newest, later[daysCol]) : later[daysCol];
  const beforeText = formatPolicyRuleValue(law[col], beforeDays, policy);
  const afterText = formatPolicyRuleValue(later[col], afterDays, policy);
  return beforeText === afterText ? undefined : `Changed by the ${newest} election: ${afterText}`;
}

function ericChangedSince(h: RuleHistory, abbr: string, year: number, today: string): string | undefined {
  const now = inEricOn(h.ericTimeline, abbr, today);
  return now === wasInEric(h.ericTimeline, abbr, year) ? undefined : `${now ? 'Joined' : 'Left'} since then`;
}

const STATE_RULES = 'Times, Places and Manner, a list of state voting laws';
const ERIC = 'ERIC membership records';
const STATE_ANSWERS = 'State answers to the Election Assistance Commission';

/** The rules of a state at that year's election. None before 2016, when the table has a row for each state and nothing in it. */
export function rulesOfState(h: RuleHistory, abbr: string, year: number, today = new Date().toISOString().slice(0, 10)): StateRule[] {
  const target = abbr.toUpperCase();
  const law = h.lawPanelByStateYear.get(`${year}:${target}`);
  if (!law) return [];
  const hasTable = (alias: string) => h.hasTable?.(alias) ?? h.catalog?.tableMap?.has(alias) ?? false;
  const sourceOf = (source: string, alias?: string): Pick<StateRule, 'source' | 'table'> =>
    alias && hasTable(alias) ? { source, table: alias } : { source };
  const stateRules = sourceOf(STATE_RULES, 'law-in-force-elections');
  const stateAnswers = sourceOf(STATE_ANSWERS, 'policy-survey');
  const verifiedVoting = sourceOf('Verified Voting', 'verified-voting-audit-recount-laws');
  const rule = (label: string, policy: string, value: unknown): StateRule => {
    const found = h.lawsByRule && lawBehind(h.lawsByRule, target, year, policy, value);
    return {
      label,
      value: formatPolicyRuleValue(value, undefined, policy),
      ...(found ? { law: found } : {}),
      ...stateRules,
      since: changedSince(h, target, year, policy, value, today),
    };
  };
  const lastDay = h.lastDaysToFix?.get(`${year}:${target}`);
  const rules: StateRule[] = [
    rule('Who can vote by mail', 'mail_eligibility', law.tpm_mail_eligibility),
    {
      ...rule('Fixing a mail ballot problem', 'mail_cure', law.tpm_mail_cure),
      value: formatPolicyRuleValue(law.tpm_mail_cure, daysToFix(h, target, year, law.tpm_mail_cure_days), 'mail_cure'),
      since:
        changedSince(h, target, year, 'mail_cure', law.tpm_mail_cure, today) ??
        daysChangedSince(h, target, year, law, 'mail_cure', 'tpm_mail_cure', 'tpm_mail_cure_days', today),
    },
    ...(lastDay ? [{ label: 'Last day to fix a mail ballot', value: `The state says ${formatDay(lastDay)}`, ...stateAnswers }] : []),
    {
      ...rule('Mail ballot deadline', 'mail_receipt_deadline', law.tpm_mail_receipt_deadline),
      value: formatPolicyRuleValue(law.tpm_mail_receipt_deadline, law.tpm_mail_receipt_deadline_days, 'mail_receipt_deadline'),
      since:
        changedSince(h, target, year, 'mail_receipt_deadline', law.tpm_mail_receipt_deadline, today) ??
        daysChangedSince(h, target, year, law, 'mail_receipt_deadline', 'tpm_mail_receipt_deadline', 'tpm_mail_receipt_deadline_days', today),
    },
    // The table's number of days counts different things in different states, so the page leaves it out.
    rule('Early in-person voting', 'early_voting', law.tpm_early_voting),
    rule('Voter ID rule', 'voter_id', law.tpm_voter_identification),
    rule('Same-day registration', 'same_day_registration', law.tpm_same_day_registration),
    rule('Drop boxes', 'drop_boxes', law.tpm_drop_boxes),
    { label: 'Shares voter lists through ERIC', value: wasInEric(h.ericTimeline, target, year) ? 'Yes' : 'No', source: ERIC, since: ericChangedSince(h, target, year, today) },
    { label: 'Checking results after the election', value: formatAuditRule(law.vv_audit_statute_required_flag, law.vv_rla_authorized_or_required_flag), ...verifiedVoting },
  ];
  return rules.some((r) => r.source !== ERIC && r.value !== 'Not recorded') ? rules : [];
}
