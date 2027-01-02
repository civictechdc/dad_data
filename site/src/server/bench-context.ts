/**
 * Federal judicial bench context (`mart_7` optional FJC columns + `federal-voting-judges-summary`)
 * and state election legislation panel (`state-election-legislation`) carved cleanly out of
 * `data-service.ts` and `topic-pages.ts` (`CODE_STYLE.md#7`).
 * Pure extraction + DI-injectable optional Parquet loaders; zero global side effects.
 */
import { cleanNumeric, formatMeasureValue } from './analytics.js';
import { boolVal, is50StateOrDc, str, type CoreStore } from './core-store.js';
import { loadOptionalParquetTable } from './sources.js';
import type { DataPanel } from './types.js';

type Row = Record<string, unknown>;
export type OptionalTableLoader = (tableName: string, columns?: string[]) => Promise<Row[]>;

const MAX_ROWS = 10;
const n = (v: number) => Math.round(v).toLocaleString('en-US');
const pct = (v: number | null) => formatMeasureValue(v, 'percent');
const statePath = (abbr: string) => `/places/${abbr.toLowerCase()}`;
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;

/** Required `mart-7-equity-disability-tribal-litigation` columns present across all catalog releases. */
export const MART7_BASE_COLUMNS = [
  'Year',
  'State_Abbr',
  'county_fips_2022',
  'eavs_turnout_tot',
  'eavs_regist_tot',
  'eavs_prov_rej',
  'pdb_pct_rural_pop_cen_2020',
  'svi_rpl_themes',
  'acs_b18101_adult_disability_rate',
  'state_vra_case_count',
  'acs_adult_18plus_lep_share',
  'acs_no_internet_share',
  'has_aiannh_overlap',
  'aiannh_land_area_share',
  'cps_raked_disability_turnout_rate',
  'cps_raked_nondisability_turnout_rate',
] as const;

/**
 * Optional Wave 2/3 Article III federal district court columns in `mart-7-equity-disability-tribal-litigation`.
 * Passed via `optionalColumns` so pre-cutover catalogs without these columns continue loading cleanly.
 */
export const MART7_FJC_OPTIONAL_COLUMNS = [
  'state_fjc_district_active_judges',
  'state_fjc_district_senior_judges',
  'state_fjc_district_dem_appointed_share',
  'state_fjc_district_rep_appointed_share',
  'state_fjc_district_vacancy_events',
] as const;

export const STATE_LEGISLATION_PANEL_COLUMNS = [
  'Year',
  'jurisdiction_code',
  'State_Abbr',
  'is_federal_congress',
  'legiscan_bill_count',
  'legiscan_enacted_count',
  'ncsl_bill_count',
  'ncsl_enacted_count',
  'source_coverage',
] as const;

export const FEDERAL_JUDGES_PANEL_COLUMNS = [
  'Year',
  'federal_circuit',
  'State_Abbr',
  'fjc_voting_cases_filed_count',
  'purcell_fjc_mentioned_count',
  'has_fjc_district_bench_row',
  'district_active_judge_count',
  'district_senior_judge_count',
  'district_active_dem_appointed_share',
  'district_active_rep_appointed_share',
  'district_vacancy_events_in_year',
] as const;

function countCell(v: number | null) {
  return v !== null ? { text: n(v), sort: v } : { text: 'Not recorded', missing: true as const };
}

function pctCell(v: number | null) {
  return v !== null ? { text: pct(v), sort: v } : { text: 'Not recorded', missing: true as const };
}

/**
 * Builds the optional `/topics/laws` state election legislation panel from `state-election-legislation`.
 * Keeps introduced bills strictly separate from those that passed. NCSL's staff choose their bills, so their list orders the
 * states. Our word search in LegiScan (CC BY 4.0) stands next to it: it also finds bills that only mention an election.
 */
export async function buildStateLegislationPanel(
  store: CoreStore,
  loadOptional: OptionalTableLoader = loadOptionalParquetTable,
): Promise<DataPanel | null> {
  const rows = await loadOptional('state-election-legislation', [...STATE_LEGISLATION_PANEL_COLUMNS]);
  const stateRows = rows.filter(
    (r) => boolVal(r.is_federal_congress) !== true && is50StateOrDc(store, str(r.State_Abbr)),
  );
  if (stateRows.length === 0) return null;

  // Two years together: many legislatures sit for two years, and LegiScan's bills all stand in the first.
  const last = Math.max(
    ...stateRows
      .filter((r) => cleanNumeric(r.ncsl_bill_count) !== null)
      .map((r) => cleanNumeric(r.Year) ?? 0)
      .filter((year) => year > 0 && year % 2 === 0),
  );
  if (!Number.isFinite(last)) return null;
  const years = [last - 1, last];

  const byState = new Map<string, Row[]>();
  for (const r of stateRows) {
    if (!years.includes(cleanNumeric(r.Year) ?? 0)) continue;
    const abbr = str(r.State_Abbr).toUpperCase();
    byState.set(abbr, [...(byState.get(abbr) ?? []), r]);
  }
  const entries = [...byState]
    .map(([abbr, both]) => {
      const sum = (column: string) => {
        const counts = both.map((r) => cleanNumeric(r[column])).filter((v) => v !== null);
        return counts.length > 0 ? counts.reduce((total, v) => total + v, 0) : null;
      };
      return {
        abbr,
        listed: sum('ncsl_bill_count'),
        listedPassed: sum('ncsl_enacted_count'),
        found: sum('legiscan_bill_count'),
        foundPassed: sum('legiscan_enacted_count'),
      };
    })
    .filter((e) => e.listedPassed !== null)
    .sort(
      (a, b) =>
        (b.listedPassed ?? 0) - (a.listedPassed ?? 0) ||
        (b.listed ?? 0) - (a.listed ?? 0) ||
        a.abbr.localeCompare(b.abbr),
    )
    .slice(0, MAX_ROWS);

  if (entries.length === 0) return null;

  return {
    id: 'state-election-legislation',
    eyebrow: `NCSL and LegiScan (CC BY 4.0), ${years.join(' and ')}`,
    heading: 'Which states passed the most election bills?',
    text: `Bills about elections in ${years.join(' and ')}, added up because many legislatures work in two-year sessions. We have two counts. The first is a list kept by the staff of the National Conference of State Legislatures (NCSL). The second is our own search for words such as “election” and “ballot” in LegiScan’s list of all bills.`,
    table: {
      columns: ['State', 'Bills, NCSL', 'Passed, NCSL', 'Bills, word search', 'Passed, word search'],
      rows: entries.map((e) => [
        { text: nameOf(store, e.abbr), to: statePath(e.abbr) },
        countCell(e.listed),
        countCell(e.listedPassed),
        countCell(e.found),
        countCell(e.foundPassed),
      ]),
    },
    note: 'The states are in order of the bills that passed on NCSL’s list. Most of these are now law. Some are resolutions, which usually don’t make law. The word search usually finds more, because it also counts bills that only mention an election, such as a tax break that residents must vote on. LegiScan’s data is under the CC BY 4.0 license.',
    link: { label: 'Open the table on election bills', to: '/data/state-election-legislation' },
  };
}

/**
 * Builds the optional `/topics/laws` federal district bench + voting-rights filings panel from
 * `federal-voting-judges-summary`. Strictly descriptive and non-causal ("where"/"alongside", never "caused").
 */
export async function buildFederalBenchPanel(
  store: CoreStore,
  loadOptional: OptionalTableLoader = loadOptionalParquetTable,
): Promise<DataPanel | null> {
  const rows = await loadOptional('federal-voting-judges-summary', [...FEDERAL_JUDGES_PANEL_COLUMNS]);
  const scoped = rows.filter((r) => is50StateOrDc(store, str(r.State_Abbr)));
  if (scoped.length === 0) return null;

  const yearScores = new Map<number, { filings: number; benchRows: number }>();
  for (const r of scoped) {
    const yr = cleanNumeric(r.Year);
    if (!yr) continue;
    const s = yearScores.get(yr) ?? { filings: 0, benchRows: 0 };
    s.filings += cleanNumeric(r.fjc_voting_cases_filed_count) ?? 0;
    if (boolVal(r.has_fjc_district_bench_row) === true) s.benchRows += 1;
    yearScores.set(yr, s);
  }
  const yearsDesc = [...yearScores.keys()].sort((a, b) => b - a);
  const chosenYear =
    (yearScores.has(store.latestYear) && (yearScores.get(store.latestYear)!.benchRows > 0 || yearScores.get(store.latestYear)!.filings > 0)
      ? store.latestYear
      : undefined) ??
    yearsDesc.find((yr) => (yearScores.get(yr)?.filings ?? 0) > 0 && (yearScores.get(yr)?.benchRows ?? 0) > 0) ??
    yearsDesc[0];
  if (!chosenYear) return null;

  // Roll up per state without double-counting district bench counts when an UNKNOWN-circuit case row also exists.
  const byState = new Map<
    string,
    {
      abbr: string;
      filings: number;
      active: number | null;
      senior: number | null;
      demShare: number | null;
      repShare: number | null;
    }
  >();
  for (const r of scoped) {
    if (cleanNumeric(r.Year) !== chosenYear) continue;
    const abbr = str(r.State_Abbr).toUpperCase();
    const g = byState.get(abbr) ?? {
      abbr,
      filings: 0,
      active: null,
      senior: null,
      demShare: null,
      repShare: null,
    };
    g.filings += cleanNumeric(r.fjc_voting_cases_filed_count) ?? 0;
    if (boolVal(r.has_fjc_district_bench_row) === true && g.active === null) {
      g.active = cleanNumeric(r.district_active_judge_count);
      g.senior = cleanNumeric(r.district_senior_judge_count);
      g.demShare = cleanNumeric(r.district_active_dem_appointed_share, { maxRate: 1 });
      g.repShare = cleanNumeric(r.district_active_rep_appointed_share, { maxRate: 1 });
    }
    byState.set(abbr, g);
  }

  const entries = [...byState.values()]
    .filter((g) => g.filings > 0 || g.active !== null)
    .sort((a, b) => b.filings - a.filings || (b.active ?? -1) - (a.active ?? -1) || a.abbr.localeCompare(b.abbr))
    .slice(0, MAX_ROWS);
  if (entries.length === 0) return null;

  return {
    id: 'federal-voting-judges',
    eyebrow: `Federal Judicial Center, ${chosenYear}`,
    heading: 'Where are voting-rights lawsuits filed, and who appointed the judges there?',
    text: `Voting-rights lawsuits filed in federal trial courts in ${chosenYear}, alongside the state’s federal trial judges and the party of the president who appointed the active ones.`,
    table: {
      columns: ['State', 'Lawsuits filed', 'Active judges', 'Semi-retired judges', 'Share appointed by a Democrat', 'Share appointed by a Republican'],
      rows: entries.map((g) => [
        { text: nameOf(store, g.abbr), to: statePath(g.abbr) },
        countCell(g.filings),
        countCell(g.active),
        countCell(g.senior),
        pctCell(g.demShare),
        pctCell(g.repShare),
      ]),
    },
    note: 'The judges are here as context only. The numbers don’t say why a lawsuit was filed or how a court ruled. Judges of the appeals courts, the Supreme Court and the courts of the territories aren’t counted. From the Federal Judicial Center.',
    link: { label: 'Open the table on lawsuits and judges', to: '/data/federal-voting-judges-summary' },
  };
}

/** Optional Wave 2/3 panels folded into `/topics/laws` when present in the active catalog. */
export async function darkGoldLawsPanels(
  store: CoreStore,
  loadOptional: OptionalTableLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const [legislation, bench] = await Promise.all([
    buildStateLegislationPanel(store, loadOptional),
    buildFederalBenchPanel(store, loadOptional),
  ]);
  return [legislation, bench].filter((p): p is DataPanel => p !== null);
}
