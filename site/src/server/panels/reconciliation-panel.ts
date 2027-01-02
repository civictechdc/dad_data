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
  'county_fips_2022', 'geo_grain', 'canonical_geo_label', 'enr_total_votes', 'enr_n_contests',
  'enr_top_contest_votes', 'enr_election_date_count', 'enr_contest_category_count', 'enr_is_single_contest',
  'cvr_trust_lane', 'cvr_is_privacy_masked', 'cvr_top_contest_ballots_evaluated', 'cvr_n_contests',
  'cvr_all_contests_ballot_evaluations', 'cvr_county_total_ballots', 'benchmark_eavs_turnout_tot',
  'statutory_noise_regime', 'enr_vs_cvr_top_ratio', 'enr_vs_eavs_turnout_ratio',
  'enr_vs_cvr_all_contests_ratio', 'stage_reconciliation_status',
] as const;

const MAX_DISPLAY_ROWS = 10;
const MAX_GAP_ROWS = 6;
const MAX_AGREE_ROWS = 4;
const CLOSE_PCT = 0.01;
const MATCH_PCT = 0.05;
const NC_NOISE_REGIME = 'nc_gs_163_132_5g_small_precinct_masking';
const TRUST_LANE_LABELS: Readonly<Record<string, string>> = {
  official: 'official',
  civic_reference: 'civic or academic reference',
  third_party_mirror: 'third-party copy',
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
  unknownScope: number; multiContest: number; multiDate: number; unknownDate: number; nonOfficialRows: number;
};

const n = (v: number) => Math.round(v).toLocaleString('en-US');
const signedCount = (v: number) => (v === 0 ? '0' : `${v > 0 ? '+' : '−'}${n(Math.abs(v))}`);
const signedPctDiff = (ratio: number) => {
  const pct = (ratio - 1) * 100;
  const abs = Math.abs(pct);
  if (abs < 0.05) return '0.0%';
  // Avoid rounding a <=1.0% check to "1.0%" right beside "within 1%".
  const decimals = abs >= 0.95 && abs <= 1 ? 2 : 1;
  return `${pct > 0 ? '+' : '−'}${abs.toFixed(decimals)}%`;
};
const nonNeg = (v: unknown): number | null => cleanNumeric(v, { allowNegative: false });
const isFips = (s: string) => /^\d{5}$/.test(s);
const isNcNoise = (stateAbbr: string, r: Row) =>
  stateAbbr === 'NC' || str(r.statutory_noise_regime) === NC_NOISE_REGIME;

function statusFor(ratio: number, diff: number, ncNoise: boolean, leftName: string): string {
  const absGap = Math.abs(ratio - 1);
  if (diff === 0) return 'Checks agree (exact match)';
  if (absGap <= CLOSE_PCT) return 'Checks agree (within 1%)';
  if (absGap <= MATCH_PCT) return 'Within 5% (check difference)';
  if (ncNoise) return 'NC privacy rule applies';
  return ratio > 1 ? `${leftName} higher (over 5%)` : `${leftName} lower (over 5%)`;
}

function countyPlaceLabel(store: CoreStore, stateAbbr: string, fips: string | null, rawLabel: string): string {
  if (rawLabel) return rawLabel;
  const county = fips ? store.countiesByFips.get(fips) : undefined;
  return county ? `${county.name}, ${stateAbbr}` : fips ? `${fips}, ${stateAbbr}` : stateAbbr;
}

function countyLink(store: CoreStore, stateAbbr: string, fips: string | null): string | undefined {
  if (fips && store.countiesByFips.has(fips)) return countyPath(stateAbbr, fips);
  return is50StateOrDc(store, stateAbbr) ? statePath(stateAbbr) : undefined;
}

/** Pick up to 6 largest gaps (non-NC >5% gaps first, then largest % gap) plus up to 4 closest matches. */
function selectDisplayRows(rows: readonly ComparisonRow[]): ComparisonRow[] {
  const byGapDesc = [...rows].sort((a, b) =>
    Number(b.absGapPct > MATCH_PCT && !b.ncNoise) - Number(a.absGapPct > MATCH_PCT && !a.ncNoise)
    || b.absGapPct - a.absGapPct
    || Math.abs(b.diff) - Math.abs(a.diff)
    || a.label.localeCompare(b.label)
    || b.year - a.year,
  );
  if (rows.length <= MAX_DISPLAY_ROWS) return byGapDesc;
  const byCloseAsc = [...rows].sort((a, b) =>
    a.absGapPct - b.absGapPct || Math.abs(a.diff) - Math.abs(b.diff) || a.label.localeCompare(b.label) || b.year - a.year,
  );
  const picked: ComparisonRow[] = [];
  const seen = new Set<string>();
  const push = (r: ComparisonRow) => {
    if (seen.has(r.key) || picked.length >= MAX_DISPLAY_ROWS) return;
    seen.add(r.key);
    picked.push(r);
  };
  for (const r of byGapDesc.slice(0, MAX_GAP_ROWS)) push(r);
  for (const r of byCloseAsc.slice(0, MAX_AGREE_ROWS)) push(r);
  for (const r of byGapDesc) push(r);
  return picked;
}

function summarizeCoverage(rows: readonly ComparisonRow[], store: CoreStore): string {
  const byStateYear = new Map<string, { stateAbbr: string; year: number; counties: Set<string> }>();
  for (const r of rows) {
    const id = `${r.stateAbbr}:${r.year}:${r.trustLane}`;
    const g = byStateYear.get(id) ?? { stateAbbr: r.stateAbbr, year: r.year, counties: new Set<string>() };
    g.counties.add(r.fips ?? r.label);
    byStateYear.set(id, g);
  }
  const ordered = [...byStateYear.values()].sort((a, b) => b.counties.size - a.counties.size || b.year - a.year);
  const parts = ordered.slice(0, 3).map((g) => `${store.statesByAbbr.get(g.stateAbbr)?.name ?? g.stateAbbr} ${g.year} (${countOf(g.counties.size, 'county', 'counties')})`);
  const rest = ordered.length > 3 ? ` and ${ordered.length - 3} more state-year ${ordered.length - 3 === 1 ? 'group' : 'groups'}` : '';
  return `${joinWords(parts)}${rest}`;
}

function pooledLargestStateNote(rows: readonly ComparisonRow[], store: CoreStore): string {
  const official = rows.filter((r) => r.trustLane === 'official');
  const groups = new Map<string, { stateAbbr: string; year: number; items: ComparisonRow[] }>();
  for (const r of official) {
    const id = `${r.stateAbbr}:${r.year}`;
    const g = groups.get(id) ?? { stateAbbr: r.stateAbbr, year: r.year, items: [] };
    g.items.push(r);
    groups.set(id, g);
  }
  const largest = [...groups.values()].sort((a, b) => b.items.length - a.items.length)[0];
  if (!largest || largest.items.length < 10) return '';
  const left = largest.items.reduce((s, r) => s + r.leftCount, 0);
  const right = largest.items.reduce((s, r) => s + r.rightCount, 0);
  if (right <= 0) return '';
  const state = store.statesByAbbr.get(largest.stateAbbr)?.name ?? largest.stateAbbr;
  const isMajority = largest.items.length > official.length / 2;
  return ` In ${state} ${largest.year} (${n(largest.items.length)} counties), ballot records total ${n(left)} against ${n(right)} in the federal survey (${signedCount(left - right)}, ${signedPctDiff(left / right)}).${isMajority ? ` Because ${state} ${largest.year} makes up most of these checks, this total reflects ${state}, not the nation.` : ''}`;
}

const phrase = (count: number, singular: string, plural: string) => `${n(count)} ${count === 1 ? singular : plural}`;

function makeReasonSummary(stats: ScopeStats): string {
  return [
    stats.unknownScope > 0 ? phrase(stats.unknownScope, 'lacks a contest count', 'lack a contest count') : '',
    stats.multiContest > 0 ? phrase(stats.multiContest, 'combines multiple contests', 'combine multiple contests') : '',
    stats.multiDate > 0 ? phrase(stats.multiDate, 'spans multiple dates', 'span multiple dates') : '',
    stats.unknownDate > 0 ? phrase(stats.unknownDate, 'has no election date', 'have no election date') : '',
    stats.privacyMasked > 0 ? phrase(stats.privacyMasked, 'hides ballot totals for privacy', 'hide ballot totals for privacy') : '',
  ].filter(Boolean).join(', ');
}

function collectComparisons(store: CoreStore, rows: readonly Row[]) {
  const stats: ScopeStats = {
    totalRows: 0, states: new Set(), years: new Set(), privacyMasked: 0,
    unknownScope: 0, multiContest: 0, multiDate: 0, unknownDate: 0, nonOfficialRows: 0,
  };
  const singleRace = new Map<string, ComparisonRow>();
  const ballotsVsSurvey = new Map<string, { candidate: boolean; row: ComparisonRow }>();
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
    if (status === 'enr_multi_contest_unguarded') stats.multiContest += 1;
    if (status === 'enr_multi_date_ambiguous') stats.multiDate += 1;
    if (status === 'enr_date_unknown') stats.unknownDate += 1;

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

    // Track A: single-contest verified ratios only (no multi-contest unguarded sums).
    const pushSingle = (suffix: string, comparisonLabel: string, right: number | null, ratio: number | null) => {
      if (ratio === null || right === null || right <= 0 || topVotes === null) return;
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

    // Track B: countywide ballot total vs. federal survey turnout (deduplicated per county-election & trust lane).
    if (cvrLane === trustLane && cvrTotal !== null && eavsTurnout !== null && eavsTurnout > 0) {
      const existing = ballotsVsSurvey.get(baseKey);
      if (!existing || (!existing.candidate && category === 'candidate')) {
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
    equalYears: [...equalContest.values()],
  };
}

function makePanel(
  store: CoreStore,
  opts: { id: string; heading: string; text: string; columns: string[]; rows: ComparisonRow[]; years: number[]; note: string },
): DataPanel {
  const showLane = new Set(opts.rows.map((r) => r.trustLane)).size > 1 || opts.rows.some((r) => r.trustLane !== 'official');
  return {
    id: opts.id,
    eyebrow: `Election results, ballot records and federal survey, ${yearSpan(opts.years)}`,
    heading: opts.heading,
    text: opts.text,
    table: {
      columns: opts.columns,
      rows: selectDisplayRows(opts.rows).map((r) => [
        { text: showLane ? `${r.label} (${TRUST_LANE_LABELS[r.trustLane] ?? r.trustLane})` : r.label, to: countyLink(store, r.stateAbbr, r.fips) },
        { text: r.electionDate, sort: r.year },
        { text: r.comparisonLabel },
        { text: n(r.leftCount), sort: r.leftCount },
        { text: n(r.rightCount), sort: r.rightCount },
        { text: `${signedCount(r.diff)} (${signedPctDiff(r.ratio)})`, sort: r.diff },
        { text: r.statusLabel },
      ]),
    },
    note: opts.note,
    link: { label: 'Open the full comparison table', to: `/data/${TABLE}` },
  };
}

/** Pure builder converting `stage-reconciliation-county` rows into honest `/topics/records` panel(s). */
export function buildReconciliationPanels(store: CoreStore, rows: readonly Row[]): DataPanel[] {
  if (rows.length === 0) return [];
  const { stats, singleRace, ballotsVsSurvey, equalYears } = collectComparisons(store, rows);
  if (singleRace.length === 0 && ballotsVsSurvey.length === 0) return [];

  const equalNote = equalYears.length > 0
    ? ` We also found ${countOf(equalYears.length, 'county election')} with the same number of contests in archived results and ballot records (${yearSpan(equalYears)}); equal contest counts alone do not prove both files hold the exact same races, so we keep them out of the table above.`
    : '';
  const ncNote = singleRace.some((r) => r.ncNoise) || ballotsVsSurvey.some((r) => r.ncNoise)
    ? ' North Carolina adds small random changes to precinct reports to protect voter privacy (NC G.S. § 163-132.5G), so gaps there cannot be read as counting errors.'
    : '';
  const nonOfficialNote = stats.nonOfficialRows > 0 ? ' Official records, civic references and third-party copies are never pooled together.' : '';
  const privacyNote = stats.privacyMasked > 0 ? ` ${countOf(stats.privacyMasked, 'row')} with hidden ballot totals are left out of numeric checks.` : '';
  const panels: DataPanel[] = [];

  if (singleRace.length > 0) {
    const official = singleRace.filter((r) => r.trustLane === 'official');
    const summaryRows = official.length > 0 ? official : singleRace;
    const within5 = summaryRows.filter((r) => r.absGapPct <= MATCH_PCT).length;
    const over5 = summaryRows.filter((r) => r.absGapPct > MATCH_PCT && !r.ncNoise).length;
    const extra = singleRace.length - summaryRows.length;
    panels.push(makePanel(store, {
      id: 'reconciliation-single-race',
      heading: 'Where do single-race results, ballot records and survey counts agree?',
      text: `In ${n(within5)} of ${n(summaryRows.length)} ${official.length > 0 ? 'official ' : ''}single-race comparisons across ${countStates([...new Set(summaryRows.map((r) => r.stateAbbr))])}, counts agree within 5%. ${over5 > 0 ? `${n(over5)} ${over5 === 1 ? 'shows' : 'show'} a gap above 5% outside North Carolina privacy masking.` : 'None show a gap above 5% outside North Carolina privacy masking.'} Shows the largest gaps alongside the closest matches.`,
      columns: ['County', 'Election date', 'Check', 'Results votes', 'Other count', 'Difference', 'Status'],
      rows: singleRace,
      years: singleRace.map((r) => r.year),
      note: `${LEGITIMATE_CAUSES}${ncNote}${equalNote}${privacyNote}${extra > 0 ? ` ${n(extra)} separate non-official ${extra === 1 ? 'check is' : 'checks are'} kept apart.` : ''}${nonOfficialNote}`,
    }));
  }

  if (ballotsVsSurvey.length > 0) {
    const official = ballotsVsSurvey.filter((r) => r.trustLane === 'official');
    const summaryRows = official.length > 0 ? official : ballotsVsSurvey;
    const within5 = summaryRows.filter((r) => r.absGapPct <= MATCH_PCT).length;
    const within1 = summaryRows.filter((r) => r.absGapPct <= CLOSE_PCT).length;
    const exact = summaryRows.filter((r) => r.diff === 0).length;
    const over5 = summaryRows.filter((r) => r.absGapPct > MATCH_PCT && !r.ncNoise).length;
    const extra = ballotsVsSurvey.length - summaryRows.length;
    const singleRaceGap = singleRace.length === 0
      ? ` None of the ${n(stats.totalRows)} archived result rows across ${countStates([...stats.states])} (${yearSpan([...stats.years])}) yet isolate one race for a single-race results check (${makeReasonSummary(stats)}).`
      : '';
    panels.push(makePanel(store, {
      id: 'record-reconciliation',
      heading: 'Where do ballot records and federal survey turnout agree?',
      text: `In ${n(within5)} of ${n(summaryRows.length)} ${official.length > 0 ? 'official ' : ''}county-election checks across ${countStates([...new Set(summaryRows.map((r) => r.stateAbbr))])}, ballot records (cast vote records) and federal election survey (EAVS) turnout are within 5%. ${n(within1)} are within 1%, including ${countOf(exact, 'exact match', 'exact matches')}.${over5 > 0 ? ` ${n(over5)} ${over5 === 1 ? 'shows' : 'show'} a gap above 5% outside North Carolina privacy masking.` : summaryRows.some((r) => r.absGapPct > MATCH_PCT && r.ncNoise) ? ' None exceed 5% outside North Carolina privacy masking.' : ' None exceed 5%.'} Coverage is limited to ${summarizeCoverage(summaryRows, store)}, not a national sample.`,
      columns: ['County', 'Election date', 'Check', 'Ballot records', 'Federal survey', 'Difference', 'Status'],
      rows: ballotsVsSurvey,
      years: ballotsVsSurvey.map((r) => r.year),
      note: `${LEGITIMATE_CAUSES}${pooledLargestStateNote(ballotsVsSurvey, store)}${singleRaceGap}${ncNote}${equalNote}${privacyNote}${extra > 0 ? ` ${n(extra)} separate non-official ${extra === 1 ? 'check is' : 'checks are'} kept apart.` : ''}${nonOfficialNote} Table shows up to ${MAX_GAP_ROWS} largest percentage gaps and ${MAX_AGREE_ROWS} closest matches; open the full table for all ${n(ballotsVsSurvey.length)} comparisons.`,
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
