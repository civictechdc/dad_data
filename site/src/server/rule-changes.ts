/**
 * The states' voting rules at the newest federal election, and what changed since the one before. The tables of laws are ahead
 * of the federal survey, so this doesn't go by the survey's year. Pure over the loaded tables, no network.
 * Entry points: rulesElection, rulesChangedBetween, ruleChangesPanel.
 */
import { formatAuditRule, formatPolicyName, formatPolicyRuleValue } from './analytics.js';
import { boolVal, str } from './core-store.js';
import { electionDayOf, formatDay, isIsoDay, type LawEvent } from './law-status.js';
import { countOf } from './narrative.js';
import type { DataPanel } from './types.js';

type Row = Record<string, unknown>;

/** The rules by the name the list of changes uses, with their columns in the table of each election's rules. */
const RULES: ReadonlyArray<{ policy: string; column: string; days?: string }> = [
  { policy: 'mail_eligibility', column: 'tpm_mail_eligibility' },
  { policy: 'mail_automatic', column: 'tpm_mail_automatic' },
  { policy: 'permanent_mail_list', column: 'tpm_permanent_mail_list' },
  { policy: 'mail_cure', column: 'tpm_mail_cure', days: 'tpm_mail_cure_days' },
  { policy: 'mail_receipt_deadline', column: 'tpm_mail_receipt_deadline', days: 'tpm_mail_receipt_deadline_days' },
  { policy: 'no_witness', column: 'tpm_no_witness' },
  { policy: 'ballot_return_assistance', column: 'tpm_ballot_return_assistance' },
  { policy: 'drop_boxes', column: 'tpm_drop_boxes' },
  // The table's number of days counts different things in different states, so the page leaves it out.
  { policy: 'early_voting', column: 'tpm_early_voting' },
  { policy: 'voter_id', column: 'tpm_voter_identification' },
  { policy: 'student_id', column: 'tpm_student_id' },
  { policy: 'same_day_registration', column: 'tpm_same_day_registration' },
  { policy: 'automatic_registration', column: 'tpm_automatic_registration' },
  { policy: 'online_registration', column: 'tpm_online_registration' },
  { policy: 'no_dpoc', column: 'tpm_no_dpoc' },
  { policy: 'felony_restoration', column: 'tpm_felony_restoration' },
];
const AUDIT = ['vv_audit_statute_required_flag', 'vv_rla_authorized_or_required_flag'] as const;

/** What the comparison reads from the table of each election's rules. */
export const RULE_COLUMNS: readonly string[] = ['State_Abbr', 'Year', ...RULES.flatMap((r) => [r.column, ...(r.days ? [r.days] : [])]), ...AUDIT];

/** The newest federal election that has been held and that the table of rules covers. */
export function rulesElection(years: Iterable<number>, today: string | undefined, fallback: number): number;
export function rulesElection(years: Iterable<number>, today?: string): number | null;
export function rulesElection(
  years: Iterable<number>,
  today = new Date().toISOString().slice(0, 10),
  fallback?: number,
): number | null {
  const finite = [...years].filter((y) => Number.isFinite(y));
  const held = finite.filter((y) => electionDayOf(y) <= today);
  if (held.length > 0) return Math.max(...held);
  if (fallback !== undefined && Number.isFinite(fallback)) return fallback;
  return finite.length > 0 ? Math.min(...finite) : null;
}

/** What a law, order or ruling did, in its publisher's words. Older releases have only the notes, for a tenth of them. */
export const whatLawDid = (e: LawEvent): string => [str(e.source_summary), str(e.notes)].filter(Boolean).join(' ');

export interface RuleChange {
  abbr: string;
  rule: string;
  before: string;
  after: string;
  /** The day the newer rule took effect, where the list of changes has it. */
  since: string | null;
  isTemporary: boolean;
  /** What the newer law did, in its publisher's words. */
  what: string;
}

/** Each rule that read differently on two election days. A law that leaves the rule as it was isn't one. */
export function rulesChangedBetween(rows: readonly Row[], events: readonly LawEvent[], from: number, to: number): RuleChange[] {
  const at = (year: number) =>
    new Map(
      rows
        .filter((r) => Number(r.Year) === year && str(r.State_Abbr))
        .map((r) => [str(r.State_Abbr).toUpperCase(), r]),
    );
  const [older, newer] = [at(from), at(to)];
  const [fromDay, toDay] = [electionDayOf(from), electionDayOf(to)];
  const changes: RuleChange[] = [];
  for (const [abbr, after] of [...newer].sort(([a], [b]) => a.localeCompare(b))) {
    const before = older.get(abbr);
    if (!before) continue;
    for (const { policy, column, days } of RULES) {
      const says = (r: Row) => formatPolicyRuleValue(r[column], days && r[days], policy);
      if (!str(before[column]) || !str(after[column]) || says(before) === says(after)) continue;
      const started = events
        .filter((e) => {
          const eff = str(e.effective_date);
          const end = str(e.end_date);
          return (
            str(e.State_Abbr).toUpperCase() === abbr &&
            str(e.policy) === policy &&
            str(e.value) === str(after[column]) &&
            isIsoDay(eff) &&
            eff > fromDay &&
            eff <= toDay &&
            (!end || (isIsoDay(end) && end > toDay))
          );
        })
        .sort((a, b) => str(b.effective_date).localeCompare(str(a.effective_date)))[0];
      // Hawaii gives five business days, which is 8 days in one year and 7 in another. Nothing changed there.
      if (!started && str(before[column]) === str(after[column])) continue;
      changes.push({
        abbr,
        rule: formatPolicyName(policy),
        before: says(before),
        after: says(after),
        since: started ? str(started.effective_date) : null,
        isTemporary: boolVal(started?.is_temporary) === true,
        what: str(started?.source_summary),
      });
    }
    const audit = (r: Row) => formatAuditRule(r[AUDIT[0]], r[AUDIT[1]]);
    if (audit(before) !== audit(after) && ![audit(before), audit(after)].includes('Not recorded')) {
      changes.push({ abbr, rule: 'Checking results after the election', before: audit(before), after: audit(after), since: null, isTemporary: false, what: '' });
    }
  }
  return changes;
}

/** The changes as a table, one row for each state and rule. */
export function ruleChangesPanel(changes: readonly RuleChange[], from: number, to: number, state: (abbr: string) => { name: string; to: string }): DataPanel {
  const sinceCell = (c: RuleChange) => {
    if (!c.since) return { text: 'No date on our list', missing: true as const };
    const ts = Date.parse(c.since);
    return {
      text: `${formatDay(c.since)}${c.isTemporary ? ', for a limited time' : ''}`,
      ...(Number.isFinite(ts) ? { sort: ts } : {}),
    };
  };
  // Releases before 2027 don't have the publisher's sentences.
  const hasWords = changes.some((c) => c.what);
  return {
    id: 'rule-changes',
    eyebrow: `Times, Places and Manner and Verified Voting, ${from} and ${to}`,
    heading: `Which rules were different in ${to}?`,
    text: `We compared the rules of each state and D.C. on Election Day ${from} with those on Election Day ${to}. ${countOf(changes.length, 'rule')} had changed.`,
    table: {
      columns: ['State', 'Rule', `In ${from}`, `In ${to}`, 'Since', ...(hasWords ? ['What changed'] : [])],
      rows: [...changes].sort((a, b) => state(a.abbr).name.localeCompare(state(b.abbr).name)).map((c) => [
        { text: state(c.abbr).name, to: state(c.abbr).to },
        { text: c.rule },
        { text: c.before },
        { text: c.after },
        sinceCell(c),
        ...(hasWords ? [c.what ? { text: c.what } : { text: 'Not on our list', missing: true as const }] : []),
      ]),
    },
    note: "Many laws change only the details of a rule, or write a rule that already applied into law. Those aren't here. This isn't legal advice, so check with your election office before you vote." +
      (hasWords ? ' “What changed” is in the words of Times, Places and Manner, whose authors researched their list with the help of AI tools.' : ''),
    source: { label: 'Times, Places and Manner, which cites the law for each change', href: 'https://timesplacesandmanner.org/changes' },
  };
}
