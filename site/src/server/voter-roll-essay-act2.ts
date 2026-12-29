/** Compare address-check notices for the same states in both elections. */
import { sumPairedRatio } from './analytics.js';

export const ACT2_COPY = {
  heading: 'How did address checks change after states left ERIC?',
  hideOhioToggle: 'Exclude Ohio',
  federalTwoCycleNote:
    'In most states, an unanswered notice alone does not take someone off the voter list. Federal law also requires waiting through two federal general elections without voting. These counts cannot tell us who will be taken off in 2026 or 2028.',
  competingExplanation:
    'A pause in address checks in 2020, National Change of Address updates and schedules set by state law could also explain the difference.',
} as const;

export type EricGroup = 'eric_exit' | 'eric_stayed' | 'never_eric';

export interface ImpossibleCountyNoticeFiling {
  readonly countyFips: string;
  readonly countyName: string;
  readonly filedUnreturned: number;
  readonly filedTotalSent: number;
}

export interface EricNoticeStateRow {
  readonly year: 2020 | 2024;
  readonly stateAbbr: string;
  readonly stateName: string;
  readonly ericGroup: EricGroup;
  readonly registeredVoters: number;
  readonly confnotcTot: number | null;
  readonly confnotcUnret: number | null;
  /** Only offices with both counts contribute to this pair. Missing metadata cannot establish a denominator. */
  readonly pairedUnretNum?: number | null;
  readonly pairedUnretDen?: number | null;
  readonly movedRemovals: number | null;
  readonly movedMatchedCountyCount?: number;
  readonly movedTotalCountyCount?: number;
  readonly impossibleCounties?: readonly ImpossibleCountyNoticeFiling[];
}

export interface NoticeAccountingAnomaly {
  readonly stateAbbr: string;
  readonly countyFips: string;
  readonly countyName: string;
  readonly year: number;
  readonly filedUnreturned: number;
  readonly filedTotalSent: number;
  readonly plainExplanation: string;
}

export interface EricSlopeGroupSummary {
  readonly group: EricGroup;
  readonly label: string;
  readonly stateCount: number;
  readonly unreturnedStateCount: number;
  readonly noticeRate2020: number | null;
  readonly noticeRate2024: number | null;
  readonly deltaPp: number | null;
  readonly unreturnedShare2020: number | null;
  readonly unreturnedShare2024: number | null;
  readonly unreturnedDeltaPp: number | null;
  readonly totalNotices2020: number;
  readonly totalNotices2024: number;
  readonly pairedSent2020: number | null;
  readonly pairedSent2024: number | null;
  readonly pairedUnreturned2020: number | null;
  readonly pairedUnreturned2024: number | null;
}

export interface EricExitStateSparkline {
  readonly stateAbbr: string;
  readonly stateName: string;
  readonly noticeRate2020: number;
  readonly noticeRate2024: number;
  readonly deltaPp: number | null;
  readonly movedRemovalChangePct: number | null;
  readonly movedMatchedCountyCount: number;
  readonly movedTotalCountyCount: number;
  readonly before: EricNoticeStateRow;
  readonly after: EricNoticeStateRow;
  readonly hasImpossibleFiling: boolean;
}

export interface Act2VoterRollInput {
  readonly rows: readonly EricNoticeStateRow[];
  readonly hideOhio?: boolean;
  readonly excludedExitStates?: readonly string[];
}

export interface Act2VoterRollModel {
  readonly heading: string;
  readonly hideOhio: boolean;
  readonly toggleLabel: string;
  readonly leadInsight: string;
  readonly federalTwoCycleNote: string;
  readonly slopeGroups: readonly EricSlopeGroupSummary[];
  readonly exitStateSparklines: readonly EricExitStateSparkline[];
  readonly includedExitStates: readonly string[];
  readonly excludedExitStates: readonly string[];
  readonly replicatesWithoutOhio: boolean;
  readonly anomalies: readonly NoticeAccountingAnomaly[];
}

const ERIC_GROUP_LABELS: Readonly<Record<EricGroup, string>> = {
  eric_exit: 'States that left ERIC',
  eric_stayed: 'States in ERIC in 2024',
  never_eric: 'States that never joined ERIC',
};

function isFiniteNonNeg(v: number | null | undefined): v is number {
  return typeof v === 'number' && Number.isFinite(v) && v >= 0;
}

/** True when unreturned notices exceed total sent, or either non-null count is negative/non-finite. */
export function isImpossibleNoticeFiling(row: {
  readonly confnotcUnret: number | null;
  readonly confnotcTot: number | null;
}): boolean {
  if (row.confnotcTot !== null && (!Number.isFinite(row.confnotcTot) || row.confnotcTot < 0)) {
    return true;
  }
  if (row.confnotcUnret !== null && (!Number.isFinite(row.confnotcUnret) || row.confnotcUnret < 0)) {
    return true;
  }
  if (row.confnotcUnret === null || row.confnotcTot === null) return false;
  return row.confnotcUnret > row.confnotcTot;
}

function isImpossibleCountyEntry(c: ImpossibleCountyNoticeFiling): boolean {
  return (
    Number.isFinite(c.filedUnreturned) &&
    Number.isFinite(c.filedTotalSent) &&
    (c.filedUnreturned < 0 || c.filedTotalSent < 0 || c.filedUnreturned > c.filedTotalSent)
  );
}

function rowHasImpossibleNoticeFiling(row: EricNoticeStateRow): boolean {
  return (
    isImpossibleNoticeFiling(row) ||
    (row.impossibleCounties ?? []).some(isImpossibleCountyEntry)
  );
}

type NoticeRateRow = EricNoticeStateRow & { confnotcTot: number };

function hasNoticeRate(r: EricNoticeStateRow): r is NoticeRateRow {
  return isFiniteNonNeg(r.confnotcTot) && isFiniteNonNeg(r.registeredVoters) && r.registeredVoters > 0;
}

function unansweredCounts(r: NoticeRateRow) {
  // An impossible county is already outside this pair. Keep its clean siblings.
  const { pairedUnretNum: n, pairedUnretDen: d } = r;
  if (isImpossibleNoticeFiling(r) || !isFiniteNonNeg(n) || !isFiniteNonNeg(d) ||
    d === 0 || n > d || d > r.confnotcTot || n !== r.confnotcUnret) return null;
  return { unanswered: n, sent: d };
}

export function buildAct2VoterRollEssay(input: Act2VoterRollInput): Act2VoterRollModel {
  const hideOhio = input.hideOhio === true;

  const anomalies: NoticeAccountingAnomaly[] = [];
  const anomalyKeys = new Set<string>();
  const addAnomaly = (a: NoticeAccountingAnomaly) => {
    const key = `${a.stateAbbr}|${a.countyFips}|${a.year}`;
    if (anomalyKeys.has(key)) return;
    anomalyKeys.add(key);
    anomalies.push(a);
  };

  for (const row of input.rows) {
    if (
      isImpossibleNoticeFiling(row) &&
      row.confnotcUnret !== null &&
      row.confnotcTot !== null &&
      Number.isFinite(row.confnotcUnret) &&
      Number.isFinite(row.confnotcTot)
    ) {
      addAnomaly({
        stateAbbr: row.stateAbbr,
        countyFips: `${row.stateAbbr}_STATE`,
        countyName: `${row.stateName} (statewide filing)`,
        year: row.year,
        filedUnreturned: row.confnotcUnret,
        filedTotalSent: row.confnotcTot,
        plainExplanation: `${row.stateName} reported ${row.confnotcUnret.toLocaleString('en-US')} unreturned notices out of ${row.confnotcTot.toLocaleString('en-US')} notices sent in ${row.year}. We keep the filed count visible and exclude it from unreturned-share totals.`,
      });
    }
    for (const c of row.impossibleCounties ?? []) {
      if (!isImpossibleCountyEntry(c)) continue;
      addAnomaly({
        stateAbbr: row.stateAbbr,
        countyFips: c.countyFips,
        countyName: c.countyName,
        year: row.year,
        filedUnreturned: c.filedUnreturned,
        filedTotalSent: c.filedTotalSent,
        plainExplanation: `${c.countyName}, ${row.stateName} reported ${c.filedUnreturned.toLocaleString('en-US')} unanswered notices out of ${c.filedTotalSent.toLocaleString('en-US')} sent in ${row.year}. We leave both counts out of the unanswered share.`,
      });
    }
  }

  const excluded = new Set(input.excludedExitStates);
  const records = new Map(input.rows.map((r) => [`${r.year}:${r.stateAbbr}`, r]));
  const paired = [];
  for (const state of new Set(input.rows.map((r) => r.stateAbbr))) {
    const before = records.get(`2020:${state}`);
    const after = records.get(`2024:${state}`);
    if (!before || !after || !hasNoticeRate(before) || !hasNoticeRate(after)) {
      const single = after ?? before;
      if (single?.ericGroup === 'eric_exit') excluded.add(single.stateName);
      continue;
    }
    paired.push({ before, after });
  }
  const active = paired.filter(({ after }) => !hideOhio || after.stateAbbr !== 'OH');
  const difference = (a: number | null, b: number | null) => a === null || b === null ? null : (b - a) * 100;
  function summarizeGroup(group: EricGroup): EricSlopeGroupSummary {
    const states = active.filter(({ after }) => after.ericGroup === group);
    // The notice rate needs only sent and registered counts. The unanswered share
    // also needs a valid office-level pair in the same state in both elections.
    const matched = states.flatMap(({ before, after }) => {
      const first = unansweredCounts(before);
      const last = unansweredCounts(after);
      return first && last ? [{ before: first, after: last }] : [];
    });
    function totals(side: 'before' | 'after') {
      const sent = states.reduce((sum, state) => sum + state[side].confnotcTot, 0);
      const registered = states.reduce((sum, state) => sum + state[side].registeredVoters, 0);
      const { numerator: unreturned, denominator: pairedSent, rate: unreturnedShare } =
        sumPairedRatio(matched, state => state[side].unanswered, state => state[side].sent);
      return { sent, rate: registered ? sent / registered : null, unreturned, pairedSent, unreturnedShare };
    }
    const a = totals('before');
    const b = totals('after');
    return {
      group, label: ERIC_GROUP_LABELS[group], stateCount: states.length, unreturnedStateCount: matched.length,
      noticeRate2020: a.rate, noticeRate2024: b.rate, deltaPp: difference(a.rate, b.rate),
      unreturnedShare2020: a.unreturnedShare, unreturnedShare2024: b.unreturnedShare,
      unreturnedDeltaPp: difference(a.unreturnedShare, b.unreturnedShare),
      totalNotices2020: a.sent, totalNotices2024: b.sent,
      pairedSent2020: a.pairedSent, pairedSent2024: b.pairedSent,
      pairedUnreturned2020: a.unreturned, pairedUnreturned2024: b.unreturned,
    };
  }
  const slopeGroups = [summarizeGroup('eric_exit'), summarizeGroup('eric_stayed'), summarizeGroup('never_eric')];
  const exitStateSparklines = active.filter(({ after }) => after.ericGroup === 'eric_exit')
    .map(({ before, after }) => {
      const rate20 = before.confnotcTot / before.registeredVoters;
      const rate24 = after.confnotcTot / after.registeredVoters;
      const matched = after.movedMatchedCountyCount ?? 0;
      const total = after.movedTotalCountyCount ?? 0;
      const consistent = matched > 0 && matched <= total && before.movedMatchedCountyCount === matched &&
        before.movedTotalCountyCount === total;
      const change = consistent && isFiniteNonNeg(before.movedRemovals) && before.movedRemovals > 0 &&
        isFiniteNonNeg(after.movedRemovals)
        ? 100 * (after.movedRemovals - before.movedRemovals) / before.movedRemovals : null;
      return {
        before, after, stateAbbr: after.stateAbbr, stateName: after.stateName,
        noticeRate2020: rate20, noticeRate2024: rate24, deltaPp: difference(rate20, rate24),
        movedRemovalChangePct: change, movedMatchedCountyCount: matched, movedTotalCountyCount: total,
        hasImpossibleFiling: rowHasImpossibleNoticeFiling(before) || rowHasImpossibleNoticeFiling(after),
      };
    }).sort((a, b) => b.noticeRate2024 - a.noticeRate2024 || a.stateAbbr.localeCompare(b.stateAbbr));

  const others = exitStateSparklines.filter((s) => s.stateAbbr !== 'OH');
  const replicatesWithoutOhio = others.length > 0 && others.every((s) => s.noticeRate2024 > s.noticeRate2020);
  const summary = slopeGroups[0]!;
  const leadInsight = summary.noticeRate2020 === null || summary.noticeRate2024 === null
    ? 'No states that left ERIC have comparable address checks in this selection.'
    : `In the ${summary.stateCount} states shown that left ERIC${hideOhio ? ' (Ohio excluded)' : ''}, offices sent ` +
      `${(summary.noticeRate2020 * 100).toFixed(2)} address checks per 100 registered voters in 2020 and ` +
      `${(summary.noticeRate2024 * 100).toFixed(2)} in 2024. They sent ${summary.totalNotices2024.toLocaleString('en-US')} notices in 2024.`;

  return {
    heading: ACT2_COPY.heading,
    hideOhio,
    toggleLabel: ACT2_COPY.hideOhioToggle,
    leadInsight,
    federalTwoCycleNote: ACT2_COPY.federalTwoCycleNote,
    slopeGroups,
    exitStateSparklines,
    includedExitStates: exitStateSparklines.map((s) => s.stateAbbr),
    excludedExitStates: [...excluded].sort(),
    replicatesWithoutOhio,
    anomalies,
  };
}
