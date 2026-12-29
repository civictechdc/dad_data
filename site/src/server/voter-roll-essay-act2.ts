/**
 * The voter rolls topic's section on address-check notices in states that left ERIC. Pure, no I/O.
 * Impossible counts are found in the filed numbers, listed, and left out of totals.
 */
export const ACT2_COPY = {
  heading: 'Did address-check notices rise in states that left ERIC?',
  hideOhioToggle: 'Leave out Ohio',
  anomalyNote:
    'These offices reported more unreturned notices than notices sent, which can’t be right. We show what they filed and leave their unreturned notices out of totals.',
  /** A voter must miss two federal general elections after the notice, so notices sent before one election count from the next. */
  federalTwoCycleNote: (year: number) =>
    `This doesn't show why. Under federal law, people who don't answer a notice and then don't vote in two federal general elections can be taken off the list. For notices sent before the ${year} election, that means after the ${year + 2} election.`,
} as const;

/** Montgomery County, Ohio, 2024: the impossible count that the tests plant. */
export const OH_MONTGOMERY_VIOLATION = {
  countyFips: '39113',
  countyName: 'Montgomery County',
  stateAbbr: 'OH',
  year: 2024,
  filedUnreturned: 219_845,
  filedTotalSent: 114_322,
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
  readonly movedRemovals: number | null;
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
  readonly noticeRate2020: number | null;
  readonly noticeRate2024: number | null;
  readonly deltaPp: number | null;
  readonly unreturnedShare2020: number | null;
  readonly unreturnedShare2024: number | null;
  readonly unreturnedDeltaPp: number | null;
  readonly totalNotices2024: number;
}

export interface EricExitStateSparkline {
  readonly stateAbbr: string;
  readonly stateName: string;
  readonly noticeRate2020: number | null;
  readonly noticeRate2024: number | null;
  readonly deltaPp: number | null;
  readonly movedRemovalChangePct: number | null;
  readonly hasImpossibleFiling: boolean;
}

export interface Act2VoterRollInput {
  readonly rows: readonly EricNoticeStateRow[];
  readonly hideOhio?: boolean;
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
  readonly replicatesWithoutOhio: boolean;
  readonly anomalies: readonly NoticeAccountingAnomaly[];
}

const filedLine = (place: string, year: number, unreturned: number, sent: number) =>
  `${place}, ${year}: ${unreturned.toLocaleString('en-US')} unreturned, ${sent.toLocaleString('en-US')} sent`;

const ERIC_GROUP_LABELS: Readonly<Record<EricGroup, string>> = {
  eric_exit: 'States that left ERIC',
  eric_stayed: 'States that stayed in ERIC',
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

const per100 = (rate: number) => (rate * 100).toFixed(1);

function summarizeRates(pairs: ReadonlyArray<{ r20?: EricNoticeStateRow; r24?: EricNoticeStateRow }>) {
  const rate = (rows: Array<EricNoticeStateRow | undefined>) => {
    const ok = rows.filter((r): r is EricNoticeStateRow => r !== undefined && isFiniteNonNeg(r.confnotcTot) && r.registeredVoters > 0);
    const voters = ok.reduce((sum, r) => sum + r.registeredVoters, 0);
    return voters > 0 ? ok.reduce((sum, r) => sum + r.confnotcTot!, 0) / voters : null;
  };
  return { before: rate(pairs.map((p) => p.r20)), after: rate(pairs.map((p) => p.r24)) };
}

/** Answers the heading, and gives the figure without Ohio, whose jump is the largest. */
function noticesSentence(
  left: EricSlopeGroupSummary,
  stayed: EricSlopeGroupSummary,
  withoutOhio: { before: number | null; after: number | null } | null,
  hideOhio: boolean,
): string {
  if (left.noticeRate2020 === null || left.noticeRate2024 === null) return 'Too few of those states gave usable numbers for both years.';
  const answer = left.noticeRate2024 > left.noticeRate2020 ? 'Yes.' : 'No.';
  const others =
    withoutOhio && withoutOhio.before !== null && withoutOhio.after !== null
      ? ` Without Ohio, it went from ${per100(withoutOhio.before)} to ${per100(withoutOhio.after)}.`
      : '';
  const stayedPart =
    stayed.noticeRate2020 !== null && stayed.noticeRate2024 !== null
      ? ` In the ${stayed.stateCount} states that stayed, it went from ${per100(stayed.noticeRate2020)} to ${per100(stayed.noticeRate2024)}.`
      : '';
  return (
    `${answer} In the ${left.stateCount}${hideOhio ? ' other' : ''} states that left and gave usable numbers for both elections, offices sent ${per100(left.noticeRate2020)} notices for every 100 registered voters before the 2020 election, and ${per100(left.noticeRate2024)} before 2024.` +
    others +
    stayedPart
  );
}

/**
 * Builds the Act 2 (Voter Rolls / ERIC-Exit Address-Check Notice Surge) view model.
 * Enforces EAVS 3-rule integrity: impossible filings are detected strictly from observed data,
 * displayed in `anomalies`, excluded from unreturned-share numerators, and Ohio can be hidden cleanly.
 */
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
        plainExplanation: filedLine(row.stateName, row.year, row.confnotcUnret, row.confnotcTot),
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
        plainExplanation: filedLine(`${c.countyName}, ${row.stateAbbr}`, row.year, c.filedUnreturned, c.filedTotalSent),
      });
    }
  }

  const activeRows = hideOhio ? input.rows.filter((r) => r.stateAbbr !== 'OH') : input.rows;

  const summarizeGroup = (group: EricGroup): EricSlopeGroupSummary => {
    const groupRows = activeRows.filter((r) => r.ericGroup === group);
    const states = new Set(groupRows.map((r) => r.stateAbbr));
    const calcYear = (yr: 2020 | 2024) => {
      let noticeSum = 0;
      let regSum = 0;
      let unretNum = 0;
      let unretDen = 0;
      for (const r of groupRows) {
        if (r.year !== yr) continue;
        if (isFiniteNonNeg(r.confnotcTot) && isFiniteNonNeg(r.registeredVoters) && r.registeredVoters > 0) {
          noticeSum += r.confnotcTot;
          regSum += r.registeredVoters;
        }
        if (
          !rowHasImpossibleNoticeFiling(r) &&
          isFiniteNonNeg(r.confnotcUnret) &&
          isFiniteNonNeg(r.confnotcTot) &&
          r.confnotcTot > 0
        ) {
          unretNum += r.confnotcUnret;
          unretDen += r.confnotcTot;
        }
      }
      return {
        noticeRate: regSum > 0 ? noticeSum / regSum : null,
        unreturnedShare: unretDen > 0 ? unretNum / unretDen : null,
        totalNotices: noticeSum,
      };
    };

    const y20 = calcYear(2020);
    const y24 = calcYear(2024);
    return {
      group,
      label: ERIC_GROUP_LABELS[group],
      stateCount: states.size,
      noticeRate2020: y20.noticeRate,
      noticeRate2024: y24.noticeRate,
      deltaPp:
        y20.noticeRate !== null && y24.noticeRate !== null
          ? (y24.noticeRate - y20.noticeRate) * 100
          : null,
      unreturnedShare2020: y20.unreturnedShare,
      unreturnedShare2024: y24.unreturnedShare,
      unreturnedDeltaPp:
        y20.unreturnedShare !== null && y24.unreturnedShare !== null
          ? (y24.unreturnedShare - y20.unreturnedShare) * 100
          : null,
      totalNotices2024: y24.totalNotices,
    };
  };

  const slopeGroups: EricSlopeGroupSummary[] = [
    summarizeGroup('eric_exit'),
    summarizeGroup('eric_stayed'),
    summarizeGroup('never_eric'),
  ];

  const exitByState = new Map<string, { r20?: EricNoticeStateRow; r24?: EricNoticeStateRow }>();
  for (const r of activeRows) {
    if (r.ericGroup !== 'eric_exit') continue;
    const entry = exitByState.get(r.stateAbbr) ?? {};
    if (r.year === 2020) entry.r20 = r;
    if (r.year === 2024) entry.r24 = r;
    exitByState.set(r.stateAbbr, entry);
  }

  const exitStateSparklines: EricExitStateSparkline[] = [...exitByState.entries()]
    .map(([stateAbbr, pair]) => {
      const r20 = pair.r20;
      const r24 = pair.r24;
      const rate20 =
        r20 && isFiniteNonNeg(r20.confnotcTot) && isFiniteNonNeg(r20.registeredVoters) && r20.registeredVoters > 0
          ? r20.confnotcTot / r20.registeredVoters
          : null;
      const rate24 =
        r24 && isFiniteNonNeg(r24.confnotcTot) && isFiniteNonNeg(r24.registeredVoters) && r24.registeredVoters > 0
          ? r24.confnotcTot / r24.registeredVoters
          : null;
      const movedChange =
        r20 &&
        r24 &&
        isFiniteNonNeg(r20.movedRemovals) &&
        r20.movedRemovals > 0 &&
        isFiniteNonNeg(r24.movedRemovals)
          ? ((r24.movedRemovals - r20.movedRemovals) / r20.movedRemovals) * 100
          : null;
      const hasImpossible =
        (r20 ? rowHasImpossibleNoticeFiling(r20) : false) ||
        (r24 ? rowHasImpossibleNoticeFiling(r24) : false);
      return {
        stateAbbr,
        stateName: r24?.stateName ?? r20?.stateName ?? stateAbbr,
        noticeRate2020: rate20,
        noticeRate2024: rate24,
        deltaPp: rate20 !== null && rate24 !== null ? (rate24 - rate20) * 100 : null,
        movedRemovalChangePct: movedChange,
        hasImpossibleFiling: hasImpossible,
      };
    })
    .sort((a, b) => (b.noticeRate2024 ?? -1) - (a.noticeRate2024 ?? -1) || a.stateAbbr.localeCompare(b.stateAbbr));

  const nonOhExits = [...input.rows]
    .filter((r) => r.ericGroup === 'eric_exit' && r.stateAbbr !== 'OH')
    .reduce((map, r) => {
      const entry = map.get(r.stateAbbr) ?? {};
      if (r.year === 2020) entry.r20 = r;
      if (r.year === 2024) entry.r24 = r;
      map.set(r.stateAbbr, entry);
      return map;
    }, new Map<string, { r20?: EricNoticeStateRow; r24?: EricNoticeStateRow }>());

  const replicatesWithoutOhio =
    nonOhExits.size > 0 &&
    [...nonOhExits.values()].every(({ r20, r24 }) => {
      if (!r20 || !r24 || !isFiniteNonNeg(r20.confnotcTot) || !isFiniteNonNeg(r24.confnotcTot)) {
        return false;
      }
      if (!isFiniteNonNeg(r20.registeredVoters) || r20.registeredVoters <= 0) return false;
      if (!isFiniteNonNeg(r24.registeredVoters) || r24.registeredVoters <= 0) return false;
      return r24.confnotcTot / r24.registeredVoters > r20.confnotcTot / r20.registeredVoters;
    });

  const withoutOhio = nonOhExits.size > 0 && !hideOhio && input.rows.some((r) => r.ericGroup === 'eric_exit' && r.stateAbbr === 'OH');
  const leadInsight = noticesSentence(
    slopeGroups[0]!,
    slopeGroups[1]!,
    withoutOhio ? summarizeRates([...nonOhExits.values()]) : null,
    hideOhio,
  );

  return {
    heading: ACT2_COPY.heading,
    hideOhio,
    toggleLabel: ACT2_COPY.hideOhioToggle,
    leadInsight,
    federalTwoCycleNote: ACT2_COPY.federalTwoCycleNote(Math.max(...input.rows.map((r) => r.year), 2024)),
    slopeGroups,
    exitStateSparklines,
    includedExitStates: exitStateSparklines.map((s) => s.stateAbbr),
    replicatesWithoutOhio,
    anomalies,
  };
}
