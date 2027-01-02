/**
 * Cross-source record checks for `/topics/records`: compares archived election results, ballot records
 * (cast vote records), and federal election survey turnout from `stage-reconciliation-county`.
 * Uses `loadOptionalParquetTable` (zero side effects when injected) and stays static-site safe.
 */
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
  'enr_election_date_count', 'enr_contest_category_count', 'enr_is_single_contest', 'cvr_trust_lane',
  'cvr_is_privacy_masked', 'cvr_top_contest_ballots_evaluated', 'cvr_n_contests',
  'cvr_all_contests_ballot_evaluations', 'cvr_county_total_ballots', 'benchmark_eavs_turnout_tot',
  'statutory_noise_regime', 'enr_vs_cvr_top_ratio', 'enr_vs_eavs_turnout_ratio',
  'enr_vs_cvr_all_contests_ratio', 'stage_reconciliation_status',
] as const;

const [MAX_DISPLAY_ROWS, MAX_GAP_ROWS, MAX_AGREE_ROWS] = [10, 6, 4];
const [CLOSE_PCT, MATCH_PCT, RATIO_TOLERANCE] = [0.01, 0.05, 1e-4];
const NC_NOISE_REGIME = 'nc_gs_163_132_5g_small_precinct_masking';
const LANE_ORDER = ['official', 'civic_reference', 'third_party_mirror'] as const;
const TRUST_LANE_LABELS: Readonly<Record<string, string>> = {
  official: 'official', civic_reference: 'civic or academic reference', third_party_mirror: 'third-party copy',
};
const LEGITIMATE_CAUSES =
  'Small differences can happen for ordinary reasons: provisional ballots resolved after election night, military and overseas ballots arriving later, hand-counted ballots left out of scanner exports, or ballot records covering only part of an election.';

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
const nonNeg = (v: unknown): number | null => cleanNumeric(v, { allowNegative: false });
const isFips = (s: string) => /^\d{5}$/.test(s);
const isNcNoise = (stateAbbr: string, r: Row) => stateAbbr === 'NC' || str(r.statutory_noise_regime) === NC_NOISE_REGIME;
const phrase = (count: number, singular: string, plural: string) => `${n(count)} ${count === 1 ? singular : plural}`;
const countyLink = (store: CoreStore, stateAbbr: string, fips: string | null) =>
  fips && store.countiesByFips.has(fips) ? countyPath(stateAbbr, fips) : is50StateOrDc(store, stateAbbr) ? statePath(stateAbbr) : undefined;
function signedPctDiff(ratio: number, diff: number) {
  if (diff === 0) return '0.0%';
  const pct = (ratio - 1) * 100;
  const abs = Math.abs(pct);
  const sign = pct > 0 ? '+' : '−';
  if (abs < 0.005) return `${sign}<0.01%`;
  if (abs < 0.05) return `${sign}${abs.toFixed(2)}%`;
  if ((abs >= 0.95 && abs <= 1.05) || (abs >= 4.95 && abs <= 5.05)) {
    const d2 = abs.toFixed(2);
    return `${sign}${(d2 === '1.00' && abs !== 1) || (d2 === '5.00' && abs !== 5) ? abs.toFixed(3) : d2}%`;
  }
  return `${sign}${abs.toFixed(1)}%`;
}

function statusFor(ratio: number, diff: number, ncNoise: boolean, leftName: string): string {
  const absGap = Math.abs(ratio - 1);
  if (diff === 0) return 'Checks agree (exact match)';
  if (absGap <= CLOSE_PCT) return 'Checks agree (within 1%)';
  if (absGap <= MATCH_PCT) return 'Within 5% (check difference)';
  return ncNoise ? 'NC privacy rule applies' : ratio > 1 ? `${leftName} higher (over 5%)` : `${leftName} lower (over 5%)`;
}
function countyPlaceLabel(store: CoreStore, stateAbbr: string, fips: string | null, rawLabel: string): string {
  if (rawLabel) return rawLabel;
  const county = fips ? store.countiesByFips.get(fips) : undefined;
  return county ? `${county.name}, ${stateAbbr}` : fips ? `${fips}, ${stateAbbr}` : stateAbbr;
}
function selectDisplayRows(rows: readonly ComparisonRow[]): ComparisonRow[] {
  const byGapDesc = [...rows].sort((a, b) =>
    Number(b.absGapPct > MATCH_PCT && !b.ncNoise) - Number(a.absGapPct > MATCH_PCT && !a.ncNoise)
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
    ? `${parts.join(', ')} and ${ordered.length - 3} more state-year ${ordered.length - 3 === 1 ? 'group' : 'groups'}`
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
  const isMajority = largest.items.length > rows.length / 2;
  return ` In ${state} ${largest.year} (${n(largest.items.length)} counties), ballot records total ${n(left)} against ${n(right)} in the federal survey (${signedCount(left - right)}, ${signedPctDiff(left / right, left - right)}).${isMajority ? ` Because ${state} ${largest.year} makes up most of these checks, this total reflects ${state}, not the nation.` : ''}`;
}

function makeReasonSummary(stats: ScopeStats): string {
  return [
    stats.unknownScope > 0 ? phrase(stats.unknownScope, 'lacks a contest count', 'lack a contest count') : '',
    stats.multiContest > 0 ? phrase(stats.multiContest, 'combines multiple contests', 'combine multiple contests') : '',
    stats.multiDate > 0 ? phrase(stats.multiDate, 'spans multiple dates', 'span multiple dates') : '',
    stats.unknownDate > 0 ? phrase(stats.unknownDate, 'has no election date', 'have no election date') : '',
    stats.noComparable > 0 ? phrase(stats.noComparable, 'has no matching ballot or survey count', 'have no matching ballot or survey count') : '',
    stats.privacyMasked > 0 ? phrase(stats.privacyMasked, 'hides ballot totals for privacy', 'hide ballot totals for privacy') : '',
    stats.otherStatus > 0 ? phrase(stats.otherStatus, 'cannot be compared yet', 'cannot be compared yet') : '',
  ].filter(Boolean).join(', ');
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
  const equalContest = new Map<string, number>();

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
    const cvrContests = nonNeg(r.cvr_n_contests);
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
        leftCount: topVotes, rightCount: right, ratio, diff, absGapPct: Math.abs(ratio - 1), ncNoise,
        statusLabel: statusFor(ratio, diff, ncNoise, 'Results'),
      });
    };
    if (isSingle && category === 'candidate' && topVotes !== null) {
      if (cvrLane === trustLane) pushSingle('enr_cvr_top', 'Results vs. ballot records (single race)', cvrTop, nonNeg(r.enr_vs_cvr_top_ratio));
      pushSingle('enr_eavs', 'Results vs. federal survey (single race)', eavsTurnout, nonNeg(r.enr_vs_eavs_turnout_ratio));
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
            comparisonLabel: 'Ballot records vs. federal survey', leftCount: cvrTotal, rightCount: eavsTurnout,
            ratio, diff, absGapPct: Math.abs(ratio - 1), ncNoise, statusLabel: statusFor(ratio, diff, ncNoise, 'Ballot records'),
          },
        });
      }
    }

    // Track C: equal-contest-count results vs. ballot records (equal counts don't prove identical races).
    const allRatio = nonNeg(r.enr_vs_cvr_all_contests_ratio);
    const cvrAllEvals = nonNeg(r.cvr_all_contests_ballot_evaluations);
    if (allRatio !== null && cvrLane === trustLane && enrContests !== null && enrContests === cvrContests && nonNeg(r.enr_contest_category_count) === 1 && category !== 'ranked_choice' && cvrAllEvals !== null && cvrAllEvals > 0) {
      equalContest.set(`${baseKey}|${category}`, year);
    }
  }

  return {
    stats,
    singleRace: [...singleRace.values()],
    ballotsVsSurvey: [...ballotsVsSurvey.values()].map((x) => x.row),
    conflictCount: ballotConflicts.size,
    equalYears: [...equalContest.values()],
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
        { text: r.electionDate },
        ...(opts.includeCheck ? [{ text: r.comparisonLabel }] : []),
        { text: n(r.leftCount), sort: r.leftCount },
        { text: n(r.rightCount), sort: r.rightCount },
        { text: `${signedCount(r.diff)} (${signedPctDiff(r.ratio, r.diff)})`, sort: r.diff },
        { text: r.statusLabel },
      ]),
    },
    note: opts.note,
    link: { label: 'Open the full comparison table', to: `/data/${TABLE}` },
  };
}

const majorGapSentence = (rows: readonly ComparisonRow[]) => {
  const hasNcMajor = rows.some((r) => r.absGapPct > MATCH_PCT && r.ncNoise);
  const over5 = rows.filter((r) => r.absGapPct > MATCH_PCT && !r.ncNoise).length;
  if (over5 > 0) return `${n(over5)} ${over5 === 1 ? 'shows' : 'show'} a gap above 5%${hasNcMajor ? ' outside North Carolina privacy masking' : ''}.`;
  return hasNcMajor ? 'None exceed 5% outside North Carolina privacy masking.' : 'None exceed 5%.';
};

/** Pure builder converting `stage-reconciliation-county` rows into honest `/topics/records` panel(s). */
export function buildReconciliationPanels(store: CoreStore, rows: readonly Row[]): DataPanel[] {
  if (rows.length === 0) return [];
  const { stats, singleRace, ballotsVsSurvey, conflictCount, equalYears } = collectComparisons(store, rows);
  if (singleRace.length === 0 && ballotsVsSurvey.length === 0) return [];

  const equalNote = equalYears.length > 0
    ? ` We also found ${countOf(equalYears.length, 'county election')} with the same number of contests in archived results and ballot records (${yearSpan(equalYears)}); equal contest counts alone do not prove both files hold the exact same races, so we keep them out of the table above.`
    : '';
  const nonOfficialNote = stats.nonOfficialRows > 0 ? ' Official records, civic references and third-party copies are never pooled together.' : '';
  const privacyNote = stats.privacyMasked > 0 ? ` ${countOf(stats.privacyMasked, 'row')} with hidden ballot totals ${stats.privacyMasked === 1 ? 'is' : 'are'} left out of numeric checks.` : '';
  const conflictNote = conflictCount > 0 ? ` ${countOf(conflictCount, 'county election')} with conflicting duplicate totals ${conflictCount === 1 ? 'is' : 'are'} left out.` : '';
  const ncNote = (items: readonly ComparisonRow[]) => items.some((r) => r.ncNoise)
    ? ' North Carolina adds small random changes to precinct reports to protect voter privacy (NC G.S. § 163-132.5G), so gaps there cannot be read as counting errors.'
    : '';
  const truncNote = (items: readonly ComparisonRow[]) => items.length > MAX_DISPLAY_ROWS
    ? ` Table shows up to ${MAX_GAP_ROWS} largest percentage gaps and ${MAX_AGREE_ROWS} closest matches; open the full table for all ${n(items.length)} comparisons.`
    : '';
  const extraNote = (extra: number) => extra > 0
    ? ` ${n(extra)} separate non-official ${extra === 1 ? 'check is' : 'checks are'} kept apart in the full table.`
    : '';
  const panels: DataPanel[] = [];

  for (const { lane, items } of partitionLanes(singleRace)) {
    const within5 = items.filter((r) => r.absGapPct <= MATCH_PCT).length;
    const extra = lane === 'official' ? singleRace.length - items.length : 0;
    const laneLabel = TRUST_LANE_LABELS[lane] ?? lane;
    panels.push(makePanel(store, {
      id: lane === 'official' ? 'reconciliation-single-race' : `reconciliation-single-race-${lane}`,
      eyebrow: 'Election results, ballot records and federal survey',
      heading: lane === 'official' ? 'Where do single-race results, ballot records and survey counts agree?' : `Where do ${laneLabel} single-race counts agree?`,
      text: `In ${n(within5)} of ${n(items.length)} ${laneLabel} single-race ${items.length === 1 ? 'comparison' : 'comparisons'} across ${countStates([...new Set(items.map((r) => r.stateAbbr))])}, counts agree within 5%. ${majorGapSentence(items)} Coverage is limited to ${summarizeCoverage(items, store)}, not a national sample.`,
      columns: ['County', 'Election date', 'Check', 'Results votes', 'Other count', 'Difference', 'Status'],
      includeCheck: true,
      rows: items,
      note: `${LEGITIMATE_CAUSES} Ballot records may cover a different top race.${ncNote(items)}${equalNote}${privacyNote}${conflictNote}${extraNote(extra)}${nonOfficialNote}${truncNote(items)}`,
    }));
  }

  for (const { lane, items } of partitionLanes(ballotsVsSurvey)) {
    const within5 = items.filter((r) => r.absGapPct <= MATCH_PCT).length;
    const within1 = items.filter((r) => r.absGapPct <= CLOSE_PCT).length;
    const exact = items.filter((r) => r.diff === 0).length;
    const extra = lane === 'official' ? ballotsVsSurvey.length - items.length : 0;
    const laneLabel = TRUST_LANE_LABELS[lane] ?? lane;
    const reason = makeReasonSummary(stats);
    const singleRaceGap = singleRace.length === 0
      ? ` None of the ${n(stats.totalRows)} archived result ${stats.totalRows === 1 ? 'row' : 'rows'} across ${countStates([...stats.states])} (${yearSpan([...stats.years])}) yet pair a single isolated race with a matching ballot-record or federal-survey count${reason ? ` (${reason})` : ''}.`
      : '';
    panels.push(makePanel(store, {
      id: lane === 'official' ? 'record-reconciliation' : `record-reconciliation-${lane}`,
      eyebrow: 'Ballot records and federal survey',
      heading: lane === 'official' ? 'Where do ballot records and federal survey turnout agree?' : `Where do ${laneLabel} ballot records and federal survey turnout agree?`,
      text: `In ${n(within5)} of ${n(items.length)} ${laneLabel} county-election ${items.length === 1 ? 'check' : 'checks'} across ${countStates([...new Set(items.map((r) => r.stateAbbr))])}, ballot records (cast vote records) and federal election survey (EAVS) turnout are within 5%. ${n(within1)} ${within1 === 1 ? 'is' : 'are'} within 1%${exact > 0 ? `, including ${countOf(exact, 'exact match', 'exact matches')}` : ''}. ${majorGapSentence(items)} Coverage is limited to ${summarizeCoverage(items, store)}, not a national sample.`,
      columns: ['County', 'Election date', 'Ballot records', 'Federal survey', 'Difference', 'Status'],
      includeCheck: false,
      rows: items,
      note: `${LEGITIMATE_CAUSES}${pooledLargestStateNote(items, store)}${singleRaceGap}${ncNote(items)}${equalNote}${privacyNote}${conflictNote}${extraNote(extra)}${nonOfficialNote}${truncNote(items)}`,
    }));
  }

  return panels;
}

/** Loads `stage-reconciliation-county` via `loadOptionalParquetTable` (returns `[]` on older releases). */
export async function reconciliationPanels(
  store: CoreStore,
  load: OptionalReconciliationLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  return buildReconciliationPanels(store, await load(TABLE, [...COLUMNS]));
}
