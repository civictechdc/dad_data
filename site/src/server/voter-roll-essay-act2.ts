/** Compare address-check notices for the same states in both elections. */
import { sumPairedRatio } from './analytics.js';
import type { StateComment } from './types.js';

export const ACT2_COPY = {
  heading: 'How did address checks change after states left ERIC?',
  hideOhioToggle: 'Exclude Ohio',
  federalTwoCycleNote:
    'In most states, an unanswered notice alone does not take someone off the voter list. Federal law also requires waiting through two federal general elections without voting. For a notice sent in the two years before the 2024 election, that wait ended with the 2026 election. These counts can’t tell us who was taken off after that.',
  questionChanged: {
    heading: 'The survey asked about more kinds of notices in 2024.',
    text:
      'In 2020 it asked for notices sent because a voter may have moved or hadn’t voted. In 2024 it asked for notices sent for any reason, such as mailings to every voter. So a number can be higher in 2024 because of the question alone. ' +
      'Offices could also give their reasons that year, so we show how many notices were for the two reasons of 2020. That number is a minimum, because some offices gave no reason or wrote their own.',
    sources: [
      { label: 'The question in 2020', href: 'https://www.eac.gov/sites/default/files/Research/2020EAVS.pdf#page=11' },
      { label: 'The question in 2024', href: 'https://www.eac.gov/sites/default/files/2024-04/2024_EAVS_FINAL_508c.pdf#page=15' },
    ],
  },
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
  /** Of those, at least this many went to voters who may have moved or hadn't voted. Null when no office gave reasons. */
  readonly movedOrNotVotedNotices?: number | null;
  /** Share of state registered voters covered by offices that reported confirmation notices (M9 coverage floor >= 0.80). */
  readonly noticeCoverageShare?: number | null;
  /** Notices nobody replied to or the post office sent back. */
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

interface NoticeCounts {
  readonly unanswered: number;
  readonly sent: number;
}

interface MatchedNoticeState {
  readonly stateAbbr: string;
  readonly stateName: string;
  readonly before: NoticeCounts;
  readonly after: NoticeCounts;
}

interface NoticeSensitivity {
  readonly pooledShare2020: number;
  readonly pooledShare2024: number;
  readonly states: readonly MatchedNoticeState[];
  readonly drivers: readonly (MatchedNoticeState & {
    readonly reversesDirection: boolean;
    readonly withoutShare2020: number;
    readonly withoutShare2024: number;
    readonly sentShare2020: number;
    readonly sentShare2024: number;
    readonly unansweredShare2020: number | null;
    readonly unansweredShare2024: number | null;
  })[];
}

/** A state a reader should know about before comparing how many notices its group sent. */
export interface NoticeRateState {
  readonly stateAbbr: string;
  readonly stateName: string;
  /** The group's rates without this state, if its change then turns around or shrinks to less than half. */
  readonly without: { readonly rate2020: number; readonly rate2024: number } | null;
  /** The years in which its offices sent more notices than they had registered voters. */
  readonly aboveRegistered: readonly { readonly year: number; readonly sent: number; readonly registered: number }[];
  /** What the state wrote about these notices in the two surveys. */
  readonly comments: readonly StateComment[];
}

export interface EricSlopeGroupSummary {
  readonly group: EricGroup;
  readonly label: string;
  readonly stateCount: number;
  readonly unreturnedStateCount: number;
  readonly noticeRate2020: number | null;
  readonly noticeRate2024: number | null;
  /** The least that 2024's rate can be when only the reasons count that the 2020 survey asked about. */
  readonly likeForLikeRate2024: number | null;
  readonly deltaPp: number | null;
  readonly rateStates: readonly NoticeRateState[];
  readonly unreturnedShare2020: number | null;
  readonly unreturnedShare2024: number | null;
  readonly unreturnedDeltaPp: number | null;
  readonly unreturnedSensitivity: NoticeSensitivity | null;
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
  readonly likeForLikeRate2024: number | null;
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
  /** What the states in `rateStates` wrote about their notices, by state. */
  readonly stateComments?: Readonly<Record<string, readonly StateComment[]>>;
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
  /** How many of the states shown that left ERIC sent more per voter in 2024 even by the reasons of 2020 alone. */
  readonly roseLikeForLike: number;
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

const MIN_NOTICE_COVERAGE = 0.8;

/** Notices for the two reasons that the 2020 survey asked about, per registered voter. States without reasons add none. */
function likeForLikeRate(rows: readonly NoticeRateRow[]): number | null {
  const notices = rows.reduce((sum, r) => sum + (r.movedOrNotVotedNotices ?? 0), 0);
  return notices > 0 ? notices / rows.reduce((sum, r) => sum + r.registeredVoters, 0) : null;
}

function hasNoticeRate(r: EricNoticeStateRow): r is NoticeRateRow {
  if (r.noticeCoverageShare != null && (!Number.isFinite(r.noticeCoverageShare) || r.noticeCoverageShare < MIN_NOTICE_COVERAGE)) {
    return false;
  }
  return isFiniteNonNeg(r.confnotcTot) && isFiniteNonNeg(r.registeredVoters) && r.registeredVoters > 0;
}

function unansweredCounts(r: NoticeRateRow): NoticeCounts | null {
  // An impossible county is already outside this pair. Keep its clean siblings.
  const { pairedUnretNum: n, pairedUnretDen: d } = r;
  if (isImpossibleNoticeFiling(r) || !isFiniteNonNeg(n) || !isFiniteNonNeg(d) ||
    !Number.isSafeInteger(n) || !Number.isSafeInteger(d) ||
    d === 0 || n > d || d > r.confnotcTot || n !== r.confnotcUnret) return null;
  return { unanswered: n, sent: d };
}

type Ratio = readonly [part: number, whole: number];

// Compare fractions exactly. A floating-point subtraction can push an exact half over the threshold.
function change(before: Ratio, after: Ratio) {
  const a = BigInt(before[1]), b = BigInt(after[1]);
  return { numerator: BigInt(after[0]) * a - BigInt(before[0]) * b, denominator: a * b };
}

/** A group's ratios without one state, if less than half of the group's change is left then, or it turns around. */
function withoutState(before: Ratio, after: Ratio, stateBefore: Ratio, stateAfter: Ratio) {
  if (![...before, ...after, ...stateBefore, ...stateAfter].every(Number.isSafeInteger)) return null;
  const pooled = change(before, after);
  const first: Ratio = [before[0] - stateBefore[0], before[1] - stateBefore[1]];
  const last: Ratio = [after[0] - stateAfter[0], after[1] - stateAfter[1]];
  if (pooled.numerator === 0n || first[1] <= 0 || last[1] <= 0) return null;
  const rest = change(first, last);
  const twiceRemaining = 2n * rest.numerator * pooled.denominator;
  const original = pooled.numerator * rest.denominator;
  if (original > 0n ? twiceRemaining >= original : twiceRemaining <= original) return null;
  return { before: first[0] / first[1], after: last[0] / last[1], reverses: rest.numerator * pooled.numerator < 0n };
}

function noticeSensitivity(states: readonly MatchedNoticeState[], before: NoticeCounts, after: NoticeCounts): NoticeSensitivity | null {
  const ratio = (c: NoticeCounts): Ratio => [c.unanswered, c.sent];
  const drivers = states.flatMap(state => {
    const rest = withoutState(ratio(before), ratio(after), ratio(state.before), ratio(state.after));
    return rest ? [{
      ...state,
      reversesDirection: rest.reverses, withoutShare2020: rest.before, withoutShare2024: rest.after,
      sentShare2020: state.before.sent / before.sent, sentShare2024: state.after.sent / after.sent,
      unansweredShare2020: before.unanswered ? state.before.unanswered / before.unanswered : null,
      unansweredShare2024: after.unanswered ? state.after.unanswered / after.unanswered : null,
    }] : [];
  });
  return drivers.length ? {
    pooledShare2020: before.unanswered / before.sent, pooledShare2024: after.unanswered / after.sent,
    states, drivers,
  } : null;
}

function noticeRateStates(
  states: readonly { readonly before: NoticeRateRow; readonly after: NoticeRateRow }[], comments: Act2VoterRollInput['stateComments'],
): NoticeRateState[] {
  const ratio = (r: NoticeRateRow): Ratio => [r.confnotcTot, r.registeredVoters];
  const total = (side: 'before' | 'after') =>
    states.map((s) => ratio(s[side])).reduce<Ratio>((sum, r) => [sum[0] + r[0], sum[1] + r[1]], [0, 0]);
  const before = total('before'), after = total('after');
  return states.flatMap((s) => {
    const rest = withoutState(before, after, ratio(s.before), ratio(s.after));
    const aboveRegistered = [s.before, s.after].filter((r) => r.confnotcTot > r.registeredVoters)
      .map((r) => ({ year: r.year, sent: r.confnotcTot, registered: r.registeredVoters }));
    if (!rest && !aboveRegistered.length) return [];
    const { stateAbbr, stateName } = s.after;
    const without = rest && { rate2020: rest.before, rate2024: rest.after };
    return [{ stateAbbr, stateName, without, aboveRegistered, comments: comments?.[stateAbbr] ?? [] }];
  }).sort((a, b) => a.stateName.localeCompare(b.stateName));
}

/** The states whose own words belong next to their group's number of notices, with and without Ohio. */
export function statesToExplain(input: Act2VoterRollInput): string[] {
  const states = [false, true].flatMap((hideOhio) =>
    buildAct2VoterRollEssay({ ...input, hideOhio }).slopeGroups.flatMap((g) => g.rateStates.map((s) => s.stateAbbr)));
  return [...new Set(states)].sort();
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
        plainExplanation: `${row.stateName} reported ${row.confnotcUnret.toLocaleString('en-US')} unreturned notices out of ${row.confnotcTot.toLocaleString('en-US')} notices sent in ${row.year}.`,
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
        plainExplanation: `${c.countyName}, ${row.stateName} reported ${c.filedUnreturned.toLocaleString('en-US')} unanswered notices out of ${c.filedTotalSent.toLocaleString('en-US')} sent in ${row.year}.`,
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
      return first && last ? [{
        stateAbbr: after.stateAbbr, stateName: after.stateName, before: first, after: last,
      }] : [];
    }).sort((a, b) => a.stateAbbr.localeCompare(b.stateAbbr));
    function totals(side: 'before' | 'after') {
      const sent = states.reduce((sum, state) => sum + state[side].confnotcTot, 0);
      const registered = states.reduce((sum, state) => sum + state[side].registeredVoters, 0);
      const { numerator: unreturned, denominator: pairedSent, rate: unreturnedShare } =
        sumPairedRatio(matched, state => state[side].unanswered, state => state[side].sent);
      const counts = unreturned === null || pairedSent === null ? null : { unanswered: unreturned, sent: pairedSent };
      return { sent, rate: registered ? sent / registered : null, counts, unreturnedShare };
    }
    const a = totals('before');
    const b = totals('after');
    return {
      group, label: ERIC_GROUP_LABELS[group], stateCount: states.length, unreturnedStateCount: matched.length,
      noticeRate2020: a.rate, noticeRate2024: b.rate, deltaPp: difference(a.rate, b.rate),
      likeForLikeRate2024: likeForLikeRate(states.map(({ after }) => after)),
      rateStates: noticeRateStates(states, input.stateComments),
      unreturnedShare2020: a.unreturnedShare, unreturnedShare2024: b.unreturnedShare,
      unreturnedDeltaPp: difference(a.unreturnedShare, b.unreturnedShare),
      unreturnedSensitivity: a.counts && b.counts ? noticeSensitivity(matched, a.counts, b.counts) : null,
      totalNotices2020: a.sent, totalNotices2024: b.sent,
      pairedSent2020: a.counts?.sent ?? null, pairedSent2024: b.counts?.sent ?? null,
      pairedUnreturned2020: a.counts?.unanswered ?? null, pairedUnreturned2024: b.counts?.unanswered ?? null,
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
        likeForLikeRate2024: likeForLikeRate([after]),
        movedRemovalChangePct: change, movedMatchedCountyCount: matched, movedTotalCountyCount: total,
        hasImpossibleFiling: rowHasImpossibleNoticeFiling(before) || rowHasImpossibleNoticeFiling(after),
      };
    }).sort((a, b) => b.noticeRate2024 - a.noticeRate2024 || a.stateAbbr.localeCompare(b.stateAbbr));

  const roseLikeForLike = exitStateSparklines.filter((s) => (s.likeForLikeRate2024 ?? 0) > s.noticeRate2020).length;
  const summary = slopeGroups[0]!;
  const leadInsight = summary.noticeRate2020 === null || summary.noticeRate2024 === null
    ? 'No states that left ERIC have comparable address checks in this selection.'
    : `In the ${summary.stateCount} states shown that left ERIC${hideOhio ? ' (Ohio excluded)' : ''}, offices sent ` +
      `${(summary.noticeRate2020 * 100).toFixed(2)} address checks per 100 registered voters in 2020 and ` +
      `${(summary.noticeRate2024 * 100).toFixed(2)} in 2024, when the survey asked about more kinds of them.` +
      (summary.likeForLikeRate2024 === null ? '' : ` At least ${(summary.likeForLikeRate2024 * 100).toFixed(2)} of those in 2024 were the kinds that the 2020 survey asked about.`);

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
    roseLikeForLike,
    anomalies,
  };
}
