/**
 * Cross-source record checks for `/topics/records`: compares archived election results, ballot records
 * (cast vote records), and federal election survey turnout from `stage-reconciliation-county`.
 * Uses `loadOptionalParquetTable` (zero side effects when injected) and stays static-site safe.
 */
import { longDate } from '../../check-test.js';
import { countyPath, statePath } from '../../places.js';
import { cleanNumeric } from '../analytics.js';
import { boolVal, is50StateOrDc, str, type CoreStore } from '../core-store.js';
import { countOf, countStates, joinWords, yearSpan } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel } from '../types.js';

type Row = Record<string, unknown>;
export type OptionalReconciliationLoader = (tableName: string, columns?: string[]) => Promise<Row[]>;

const TABLE = 'stage-reconciliation-county';
const COLUMNS = [
  'Year', 'State_Abbr', 'geo_code', 'election_date', 'election_type', 'trust_lane', 'contest_category',
  'county_fips_2022', 'geo_grain', 'canonical_geo_label', 'enr_n_contests', 'enr_top_contest_votes',
  'enr_election_date_count', 'enr_is_single_contest', 'cvr_trust_lane',
  'cvr_is_privacy_masked', 'cvr_top_contest_ballots_evaluated',
  'cvr_county_total_ballots', 'benchmark_eavs_turnout_tot',
  'statutory_noise_regime', 'enr_vs_cvr_top_ratio', 'enr_vs_eavs_turnout_ratio',
  'stage_reconciliation_status',
] as const;

const [MAX_DISPLAY_ROWS, MAX_GAP_ROWS, MAX_AGREE_ROWS] = [10, 6, 4];
const RATIO_TOLERANCE = 1e-4;
const NC_NOISE_REGIME = 'nc_gs_163_132_5g_small_precinct_masking';
const LANE_ORDER = ['official', 'civic_reference', 'third_party_mirror'] as const;
/** Ends the heading of a panel whose files don't come from the election offices. */
const TRUST_LANE_LABELS: Readonly<Record<string, string>> = {
  official: '', civic_reference: ', in files from nonprofits and universities', third_party_mirror: ', in copies kept by others',
};
const LEGITIMATE_CAUSES =
  'Small differences can have ordinary reasons. Some ballots are counted by hand, so no scanner has a record of them. Others are added later, such as provisional ballots and ballots from overseas.';

type ComparisonRow = {
  readonly key: string; readonly year: number; readonly stateAbbr: string; readonly fips: string | null;
  readonly label: string; readonly electionDate: string; readonly trustLane: string;
  readonly comparisonLabel: string; readonly leftCount: number; readonly rightCount: number;
  readonly ratio: number; readonly diff: number; readonly absGapPct: number;
  readonly ncNoise: boolean; readonly statusLabel: string;
};

type ScopeStats = {
  totalRows: number; states: Set<string>; years: Set<number>; privacyMasked: number;
  unknownScope: number; multiContest: number; multiDate: number; unknownDate: number;
  noComparable: number; otherStatus: number; nonOfficialRows: number;
};

const n = (v: number) => Math.round(v).toLocaleString('en-US');
const signedCount = (v: number) => (v === 0 ? '0' : `${v > 0 ? '+' : '−'}${n(Math.abs(v))}`);
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const electionDay = (day: string) => (ISO_DATE_RE.test(day) ? longDate(day) : day);
const nonNeg = (v: unknown): number | null => cleanNumeric(v, { allowNegative: false });
const isFips = (s: string) => /^\d{5}$/.test(s);
const isNcNoise = (stateAbbr: string, r: Row) => stateAbbr === 'NC' || str(r.statutory_noise_regime) === NC_NOISE_REGIME;
const phrase = (count: number, singular: string, plural: string) => `${n(count)} ${count === 1 ? singular : plural}`;
const countyLink = (store: CoreStore, stateAbbr: string, fips: string | null) =>
  fips && store.countiesByFips.has(fips) ? countyPath(stateAbbr, fips) : is50StateOrDc(store, stateAbbr) ? statePath(stateAbbr) : undefined;
const isWithin1 = (diff: number, right: number) => Math.abs(diff) * 100 <= right;
const isWithin5 = (diff: number, right: number) => Math.abs(diff) * 20 <= right;
const isOver5 = (diff: number, right: number) => Math.abs(diff) * 20 > right;
const isNcMajor = (r: ComparisonRow) => isOver5(r.diff, r.rightCount) && r.ncNoise;
const isNonNcMajor = (r: ComparisonRow) => isOver5(r.diff, r.rightCount) && !r.ncNoise;
function signedPctDiff(diff: number, right: number) {
  if (diff === 0) return '0.0%';
  const absDiff = Math.abs(diff);
  const abs = (absDiff / right) * 100;
  const sign = diff > 0 ? '+' : '−';
  if (abs < 0.005) return `${sign}<0.01%`;
  if (abs < 0.05) return `${sign}${abs.toFixed(2)}%`;
  if (absDiff * 100 === right) return `${sign}1.00%`;
  if (absDiff * 20 === right) return `${sign}5.00%`;
  if ((abs >= 0.95 && abs <= 1.05) || (abs >= 4.95 && abs <= 5.05)) {
    for (let d = 2; d <= 6; d += 1) {
      const s = abs.toFixed(d);
      if (s !== (1).toFixed(d) && s !== (5).toFixed(d)) return `${sign}${s}%`;
    }
    return `${sign}${Math.abs(abs - 1) < Math.abs(abs - 5) ? (abs > 1 ? '>1' : '<1') : (abs > 5 ? '>5' : '<5')}%`;
  }
  return `${sign}${abs.toFixed(1)}%`;
}

function statusFor(diff: number, right: number, ncNoise: boolean, leftName: string): string {
  if (diff === 0) return 'The same';
  if (isWithin1(diff, right)) return 'Within 1%';
  if (isWithin5(diff, right)) return 'Within 5%';
  return ncNoise ? 'Changed for privacy' : `${leftName} ${diff > 0 ? 'higher' : 'lower'} by more than 5%`;
}
function countyPlaceLabel(store: CoreStore, stateAbbr: string, fips: string | null, rawLabel: string): string {
  if (rawLabel) return rawLabel;
  const county = fips ? store.countiesByFips.get(fips) : undefined;
  return county ? `${county.name}, ${stateAbbr}` : fips ? `${fips}, ${stateAbbr}` : stateAbbr;
}
function selectDisplayRows(rows: readonly ComparisonRow[]): ComparisonRow[] {
  const byGapDesc = [...rows].sort((a, b) =>
    Number(isNonNcMajor(b)) - Number(isNonNcMajor(a))
    || b.absGapPct - a.absGapPct || Math.abs(b.diff) - Math.abs(a.diff)
    || a.stateAbbr.localeCompare(b.stateAbbr) || a.label.localeCompare(b.label) || b.year - a.year,
  );
  if (rows.length <= MAX_DISPLAY_ROWS) return byGapDesc;
  const byCloseAsc = [...rows].sort((a, b) =>
    a.absGapPct - b.absGapPct || Math.abs(a.diff) - Math.abs(b.diff)
    || a.stateAbbr.localeCompare(b.stateAbbr) || a.label.localeCompare(b.label) || b.year - a.year,
  );
  const picked: ComparisonRow[] = [];
  const seen = new Set<string>();
  for (const r of [...byGapDesc.slice(0, MAX_GAP_ROWS), ...byCloseAsc.slice(0, MAX_AGREE_ROWS), ...byGapDesc]) {
    if (!seen.has(r.key) && picked.length < MAX_DISPLAY_ROWS) { seen.add(r.key); picked.push(r); }
  }
  return picked;
}

function summarizeCoverage(rows: readonly ComparisonRow[], store: CoreStore): string {
  const byStateYear = new Map<string, { stateAbbr: string; year: number; counties: Set<string> }>();
  for (const r of rows) {
    const id = `${r.stateAbbr}:${r.year}`;
    const g = byStateYear.get(id) ?? { stateAbbr: r.stateAbbr, year: r.year, counties: new Set<string>() };
    g.counties.add(r.fips ?? r.label);
    byStateYear.set(id, g);
  }
  const ordered = [...byStateYear.values()].sort(
    (a, b) => b.counties.size - a.counties.size || b.year - a.year || a.stateAbbr.localeCompare(b.stateAbbr),
  );
  const parts = ordered.slice(0, 3).map((g) => `${store.statesByAbbr.get(g.stateAbbr)?.name ?? g.stateAbbr} ${g.year} (${countOf(g.counties.size, 'county', 'counties')})`);
  return ordered.length > 3
    ? `${parts.join(', ')} and ${countOf(ordered.length - 3, 'more election', 'more elections')}`
    : joinWords(parts);
}

function pooledLargestStateNote(rows: readonly ComparisonRow[], store: CoreStore): string {
  if (rows.some((r) => r.trustLane !== 'official')) return '';
  const groups = new Map<string, { stateAbbr: string; year: number; items: ComparisonRow[] }>();
  for (const r of rows) {
    const id = `${r.stateAbbr}:${r.year}`;
    const g = groups.get(id) ?? { stateAbbr: r.stateAbbr, year: r.year, items: [] };
    g.items.push(r);
    groups.set(id, g);
  }
  const largest = [...groups.values()].sort((a, b) => b.items.length - a.items.length || b.year - a.year)[0];
  if (!largest || largest.items.length < 10) return '';
  const left = largest.items.reduce((s, r) => s + r.leftCount, 0);
  const right = largest.items.reduce((s, r) => s + r.rightCount, 0);
  if (right <= 0) return '';
  const state = store.statesByAbbr.get(largest.stateAbbr)?.name ?? largest.stateAbbr;
  return ` In ${state} in ${largest.year}, the ballot records of ${n(largest.items.length)} counties hold ${n(left)} ballots, and the survey has ${n(right)} voters there (${signedPctDiff(left - right, right)}).`;
}

/** Why the result rows can't be compared race by race, the most common reasons first. */
function makeReasonSummary(stats: ScopeStats): string {
  const reasons: Array<[number, string, string]> = [
    [stats.unknownScope, 'doesn’t say how many races it adds up', 'don’t say how many races they add up'],
    [stats.multiContest, 'adds up several races', 'add up several races'],
    [stats.multiDate, 'mixes several election days', 'mix several election days'],
    [stats.unknownDate, 'has no election day', 'have no election day'],
    [stats.noComparable, 'has no other count to compare with', 'have no other count to compare with'],
    [stats.privacyMasked, 'hides its ballots for privacy', 'hide their ballots for privacy'],
    [stats.otherStatus, 'can’t be compared for another reason', 'can’t be compared for another reason'],
  ];
  return joinWords(reasons.filter(([count]) => count > 0).sort(([a], [b]) => b - a).map(([count, one, many]) => phrase(count, one, many)));
}

function collectComparisons(store: CoreStore, rows: readonly Row[]) {
  const stats: ScopeStats = {
    totalRows: 0, states: new Set(), years: new Set(), privacyMasked: 0,
    unknownScope: 0, multiContest: 0, multiDate: 0, unknownDate: 0,
    noComparable: 0, otherStatus: 0, nonOfficialRows: 0,
  };
  const singleRace = new Map<string, ComparisonRow>();
  const ballotsVsSurvey = new Map<string, { candidate: boolean; row: ComparisonRow }>();
  const ballotConflicts = new Set<string>();

  for (const r of rows) {
    const stateAbbr = str(r.State_Abbr).toUpperCase();
    const year = nonNeg(r.Year);
    if (!is50StateOrDc(store, stateAbbr) || year === null) continue;
    stats.totalRows += 1;
    stats.states.add(stateAbbr);
    stats.years.add(year);

    const trustLane = str(r.trust_lane);
    if (trustLane !== 'official') stats.nonOfficialRows += 1;
    const cvrLane = str(r.cvr_trust_lane);
    const status = str(r.stage_reconciliation_status);
    if (boolVal(r.cvr_is_privacy_masked) === true || status === 'masked_for_privacy') {
      stats.privacyMasked += 1;
      continue;
    }
    if (status === 'enr_contest_scope_unknown') stats.unknownScope += 1;
    else if (status === 'enr_multi_contest_unguarded') stats.multiContest += 1;
    else if (status === 'enr_multi_date_ambiguous') stats.multiDate += 1;
    else if (status === 'enr_date_unknown') stats.unknownDate += 1;
    else if (status === 'no_comparable_counts') stats.noComparable += 1;
    else stats.otherStatus += 1;

    const rawFips = str(r.county_fips_2022);
    const fips = str(r.geo_grain) === 'county' && isFips(rawFips) ? rawFips : null;
    const electionDate = str(r.election_date);
    if (!fips || str(r.election_type) !== 'general' || nonNeg(r.enr_election_date_count) !== 1 || !electionDate || electionDate === 'unknown') continue;

    const category = str(r.contest_category);
    const geoCode = str(r.geo_code) || fips;
    const ncNoise = isNcNoise(stateAbbr, r);
    const label = countyPlaceLabel(store, stateAbbr, fips, str(r.canonical_geo_label));
    const baseKey = `${year}|${stateAbbr}|${geoCode}|${electionDate}|general|${trustLane}`;
    const enrContests = nonNeg(r.enr_n_contests);
    const isSingle = boolVal(r.enr_is_single_contest) === true && enrContests === 1;
    const topVotes = nonNeg(r.enr_top_contest_votes);
    const cvrTop = nonNeg(r.cvr_top_contest_ballots_evaluated);
    const eavsTurnout = nonNeg(r.benchmark_eavs_turnout_tot);
    const cvrTotal = nonNeg(r.cvr_county_total_ballots);

    // Track A: single-contest verified ratios only, cross-checked against raw numerator/denominator.
    const pushSingle = (suffix: string, comparisonLabel: string, right: number | null, ratio: number | null) => {
      if (ratio === null || right === null || right <= 0 || topVotes === null) return;
      if (Math.abs(ratio - topVotes / right) > RATIO_TOLERANCE) return;
      const diff = topVotes - right;
      singleRace.set(`${baseKey}|${suffix}`, {
        key: `${baseKey}|${suffix}`, year, stateAbbr, fips, label, electionDate, trustLane, comparisonLabel,
        leftCount: topVotes, rightCount: right, ratio, diff, absGapPct: Math.abs(diff) / right, ncNoise,
        statusLabel: statusFor(diff, right, ncNoise, 'Votes'),
      });
    };
    if (isSingle && category === 'candidate' && topVotes !== null) {
      if (cvrLane === trustLane) pushSingle('enr_cvr_top', 'Votes in one race and ballot records', cvrTop, nonNeg(r.enr_vs_cvr_top_ratio));
      pushSingle('enr_eavs', 'Votes in one race and the federal survey', eavsTurnout, nonNeg(r.enr_vs_eavs_turnout_ratio));
    }

    // Track B: countywide ballot total vs. federal survey turnout (fail closed on conflicting duplicates).
    if (cvrLane === trustLane && cvrTotal !== null && eavsTurnout !== null && eavsTurnout > 0 && !ballotConflicts.has(baseKey)) {
      const existing = ballotsVsSurvey.get(baseKey);
      if (existing && (existing.row.leftCount !== cvrTotal || existing.row.rightCount !== eavsTurnout)) {
        ballotsVsSurvey.delete(baseKey);
        ballotConflicts.add(baseKey);
      } else if (!existing || (!existing.candidate && category === 'candidate')) {
        const ratio = cvrTotal / eavsTurnout;
        const diff = cvrTotal - eavsTurnout;
        ballotsVsSurvey.set(baseKey, {
          candidate: category === 'candidate',
          row: {
            key: `${baseKey}|cvr_eavs`, year, stateAbbr, fips, label, electionDate, trustLane,
            comparisonLabel: 'Ballot records and the federal survey', leftCount: cvrTotal, rightCount: eavsTurnout,
            ratio, diff, absGapPct: Math.abs(diff) / eavsTurnout, ncNoise, statusLabel: statusFor(diff, eavsTurnout, ncNoise, 'Ballot records'),
          },
        });
      }
    }
  }

  return {
    stats,
    singleRace: [...singleRace.values()],
    ballotsVsSurvey: [...ballotsVsSurvey.values()].map((x) => x.row),
    conflictCount: ballotConflicts.size,
  };
}

function partitionLanes(rows: readonly ComparisonRow[]): Array<{ lane: string; items: ComparisonRow[] }> {
  const byLane = new Map<string, ComparisonRow[]>();
  for (const r of rows) {
    const list = byLane.get(r.trustLane) ?? [];
    list.push(r);
    byLane.set(r.trustLane, list);
  }
  const official = byLane.get('official');
  if (official && official.length > 0) return [{ lane: 'official', items: official }];
  const rank = (lane: string) => { const idx = LANE_ORDER.indexOf(lane as (typeof LANE_ORDER)[number]); return idx === -1 ? LANE_ORDER.length : idx; };
  return [...byLane.entries()].sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b)).map(([lane, items]) => ({ lane, items }));
}

function makePanel(
  store: CoreStore,
  opts: { id: string; eyebrow: string; heading: string; text: string; columns: string[]; includeCheck: boolean; rows: ComparisonRow[]; note: string },
): DataPanel {
  return {
    id: opts.id,
    eyebrow: `${opts.eyebrow}, ${yearSpan(opts.rows.map((r) => r.year))}`,
    heading: opts.heading,
    text: opts.text,
    table: {
      columns: opts.columns,
      rows: selectDisplayRows(opts.rows).map((r) => [
        { text: r.label, to: countyLink(store, r.stateAbbr, r.fips) },
        { text: electionDay(r.electionDate), ...(ISO_DATE_RE.test(r.electionDate) ? { sort: Number(r.electionDate.replaceAll('-', '')) } : {}) },
        ...(opts.includeCheck ? [{ text: r.comparisonLabel }] : []),
        { text: n(r.leftCount), sort: r.leftCount },
        { text: n(r.rightCount), sort: r.rightCount },
        { text: `${signedCount(r.diff)} (${signedPctDiff(r.diff, r.rightCount)})`, sort: r.diff },
        { text: r.statusLabel },
      ]),
    },
    note: opts.note,
    link: { label: 'Open the full comparison table', to: `/data/${TABLE}` },
  };
}

/** "In all 162 cases, the difference is 5% or less. In 159 it’s 1% or less, and in 4 the numbers are the same." */
function howClose(rows: readonly ComparisonRow[]): string {
  if (rows.length === 1) {
    const r = rows[0]!;
    const detail = r.diff === 0 ? 'the numbers are the same'
      : isWithin1(r.diff, r.rightCount) ? 'the difference is 1% or less'
      : isWithin5(r.diff, r.rightCount) ? 'the difference is 5% or less'
      : isNcMajor(r) ? 'the difference is more than 5%, in North Carolina, which changes its counts for privacy'
      : 'the difference is more than 5%';
    return `In the one case, ${detail}. This says nothing about other places.`;
  }
  const count = (test: (r: ComparisonRow) => boolean) => rows.filter(test).length;
  const [within5, within1, same, over5] = [count((r) => isWithin5(r.diff, r.rightCount)), count((r) => isWithin1(r.diff, r.rightCount)), count((r) => r.diff === 0), count(isNonNcMajor)];
  const cases = within5 < rows.length ? `${n(within5)} of ${countOf(rows.length, 'case')}` : `all ${n(rows.length)} cases`;
  const closer = within1 > 0 ? ` In ${n(within1)} it’s 1% or less${same > 0 ? `, and in ${n(same)} the numbers are the same` : ''}.` : '';
  const further = within5 === rows.length ? '' : rows.some(isNcMajor)
    ? ` Apart from North Carolina, which changes its counts for privacy, ${over5 === 0 ? 'none is more than 5%' : `it’s more than 5% in ${n(over5)}`}.`
    : ` It’s more than 5% in ${n(over5)}.`;
  return `In ${cases}, the difference is 5% or less.${closer}${further} This says nothing about other places.`;
}

/** Pure builder converting `stage-reconciliation-county` rows into honest `/topics/records` panel(s). */
export function buildReconciliationPanels(store: CoreStore, rows: readonly Row[]): DataPanel[] {
  if (rows.length === 0) return [];
  const { stats, singleRace, ballotsVsSurvey, conflictCount } = collectComparisons(store, rows);
  if (singleRace.length === 0 && ballotsVsSurvey.length === 0) return [];

  const nonOfficialNote = stats.nonOfficialRows > 0 ? ' We never mix files from election offices with files from others.' : '';
  const privacyNote = stats.privacyMasked > 0 ? ` We left out ${countOf(stats.privacyMasked, 'row')} where the number of ballots is hidden for privacy.` : '';
  const conflictNote = conflictCount > 0 ? ` We left out ${countOf(conflictCount, 'county')} with two different counts for the same election.` : '';
  const ncNote = (items: readonly ComparisonRow[]) => items.some((r) => r.ncNoise)
    ? ' North Carolina makes small random changes to its precinct counts to protect voters’ privacy (G.S. § 163-132.5G), so a difference there can’t be read as a counting error.'
    : '';
  const truncNote = (items: readonly ComparisonRow[]) => items.length > MAX_DISPLAY_ROWS
    ? ` The table shows the ${MAX_GAP_ROWS} largest differences and ${MAX_AGREE_ROWS} of the smallest. The full table has all ${n(items.length)}.`
    : '';
  const extraNote = (extra: number) => extra > 0
    ? ` The full table also has ${countOf(extra, 'comparison')} with files from others.`
    : '';
  const panels: DataPanel[] = [];

  for (const { lane, items } of partitionLanes(singleRace)) {
    panels.push(makePanel(store, {
      id: lane === 'official' ? 'reconciliation-single-race' : `reconciliation-single-race-${lane}`,
      eyebrow: 'Election results, ballot records and federal survey',
      heading: `Do the votes in one race fit the number of ballots${TRUST_LANE_LABELS[lane] ?? ''}?`,
      text: `Not every voter marks every race, so a race usually has somewhat fewer votes than there are ballots. We can compare the two in ${summarizeCoverage(items, store)}. ${howClose(items)}`,
      columns: ['County', 'Election day', 'What we compare', 'Votes in the race', 'Other count', 'Difference', 'How close'],
      includeCheck: true,
      rows: items,
      note: `${LEGITIMATE_CAUSES} The ballot records may be about a different race.${ncNote(items)}${privacyNote}${conflictNote}${extraNote(lane === 'official' ? singleRace.length - items.length : 0)}${nonOfficialNote}${truncNote(items)}`,
    }));
  }

  for (const { lane, items } of partitionLanes(ballotsVsSurvey)) {
    const reason = makeReasonSummary(stats);
    const singleRaceGap = singleRace.length === 0
      ? ` We can’t compare the votes in a single race yet. Our files of election results for ${yearSpan([...stats.years])} have ${countOf(stats.totalRows, 'row')} from ${countStates([...stats.states])}${reason ? `: ${reason}` : ''}.`
      : '';
    panels.push(makePanel(store, {
      id: lane === 'official' ? 'record-reconciliation' : `record-reconciliation-${lane}`,
      eyebrow: 'Ballot records and federal survey',
      heading: `Do the ballot records fit the federal survey${TRUST_LANE_LABELS[lane] ?? ''}?`,
      text: `When a scanner reads a ballot, it keeps a record of it without the voter’s name, called a cast vote record. There should be about as many records as voters in the federal survey. We can compare the two in ${summarizeCoverage(items, store)}. ${howClose(items)}`,
      columns: ['County', 'Election day', 'Ballots in the records', 'Voters in the survey', 'Difference', 'How close'],
      includeCheck: false,
      rows: items,
      note: `${LEGITIMATE_CAUSES}${pooledLargestStateNote(items, store)}${singleRaceGap}${ncNote(items)}${privacyNote}${conflictNote}${extraNote(lane === 'official' ? ballotsVsSurvey.length - items.length : 0)}${nonOfficialNote}${truncNote(items)}`,
    }));
  }

  return panels;
}

/** Loads `stage-reconciliation-county` via `loadOptionalParquetTable` (returns `[]` on older releases). */
export async function reconciliationPanels(
  store: CoreStore,
  load: OptionalReconciliationLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  if (load === loadOptionalParquetTable && !store.catalog?.tableMap.has(TABLE)) return [];
  return buildReconciliationPanels(store, await load(TABLE, [...COLUMNS]));
}
