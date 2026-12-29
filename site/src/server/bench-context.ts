/**
 * Federal judicial bench context (`mart_7` optional FJC columns + `federal-voting-judges-summary`)
 * and state election legislation panel (`state-election-legislation`) carved cleanly out of
 * `data-service.ts` and `topic-pages.ts` (`CODE_STYLE.md#7`).
 * Pure extraction + DI-injectable optional Parquet loaders; zero global side effects.
 */
import { cleanNumeric, formatMeasureValue } from './analytics.js';
import { boolVal, is50StateOrDc, str, type CoreStore } from './core-store.js';
import { loadOptionalParquetTable } from './sources.js';
import type { DataPanel, StateBenchSnapshot } from './types.js';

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

/** Extracts optional state-level FJC district bench columns from a `mart_7` row; returns null when absent. */
export function extractStateBenchFromRow(
  row: Row,
  year: number,
  stateAbbr: string,
): StateBenchSnapshot | null {
  const activeJudges = cleanNumeric(row.state_fjc_district_active_judges);
  const seniorJudges = cleanNumeric(row.state_fjc_district_senior_judges);
  const demAppointedShare = cleanNumeric(row.state_fjc_district_dem_appointed_share, { maxRate: 1 });
  const repAppointedShare = cleanNumeric(row.state_fjc_district_rep_appointed_share, { maxRate: 1 });
  const vacancyEvents = cleanNumeric(row.state_fjc_district_vacancy_events);
  if (
    activeJudges === null &&
    seniorJudges === null &&
    demAppointedShare === null &&
    repAppointedShare === null &&
    vacancyEvents === null
  ) {
    return null;
  }
  return {
    year,
    stateAbbr,
    activeJudges,
    seniorJudges,
    demAppointedShare,
    repAppointedShare,
    vacancyEvents,
  };
}

/**
 * Indexes state-level Article III federal district court counts from `mart_7` rows.
 * State bench columns repeat on every county row in a state-year, so each `(year, state)` is stored once.
 */
export function indexStateBenchFromMart7(rows: readonly Row[]): Map<string, StateBenchSnapshot> {
  const byStateYear = new Map<string, StateBenchSnapshot>();
  for (const r of rows) {
    const yr = cleanNumeric(r.Year);
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!yr || !abbr) continue;
    const key = `${yr}:${abbr}`;
    if (byStateYear.has(key)) continue;
    const snap = extractStateBenchFromRow(r, yr, abbr);
    if (snap) byStateYear.set(key, snap);
  }
  return byStateYear;
}

function countCell(v: number | null) {
  return v !== null ? { text: n(v), sort: v } : { text: 'Not recorded', missing: true as const };
}

function pctCell(v: number | null) {
  return v !== null ? { text: pct(v), sort: v } : { text: 'Not recorded', missing: true as const };
}

/**
 * Builds the optional `/topics/laws` state election legislation panel from `state-election-legislation`.
 * Keeps proposed bills strictly separate from enacted laws and attributes LegiScan (CC BY 4.0) vs NCSL side by side.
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

  const yearStats = new Map<number, { total: number; both: number }>();
  for (const r of stateRows) {
    const yr = cleanNumeric(r.Year);
    if (!yr) continue;
    const st = yearStats.get(yr) ?? { total: 0, both: 0 };
    st.total += 1;
    if (str(r.source_coverage) === 'both') st.both += 1;
    yearStats.set(yr, st);
  }
  const yearsDesc = [...yearStats.keys()].sort((a, b) => b - a);
  const chosenYear =
    yearsDesc.find((yr) => (yearStats.get(yr)?.both ?? 0) >= 10) ??
    yearsDesc.find((yr) => (yearStats.get(yr)?.both ?? 0) > 0) ??
    yearsDesc[0];
  if (!chosenYear) return null;

  const entries = stateRows
    .filter((r) => cleanNumeric(r.Year) === chosenYear)
    .map((r) => ({
      abbr: str(r.State_Abbr).toUpperCase(),
      lsProposed: cleanNumeric(r.legiscan_bill_count),
      lsEnacted: cleanNumeric(r.legiscan_enacted_count),
      ncslProposed: cleanNumeric(r.ncsl_bill_count),
      ncslEnacted: cleanNumeric(r.ncsl_enacted_count),
    }))
    .filter((e) => e.lsProposed !== null || e.lsEnacted !== null || e.ncslProposed !== null || e.ncslEnacted !== null)
    .sort((a, b) => {
      const enactedDiff = (b.lsEnacted ?? b.ncslEnacted ?? -1) - (a.lsEnacted ?? a.ncslEnacted ?? -1);
      if (enactedDiff !== 0) return enactedDiff;
      return (b.lsProposed ?? b.ncslProposed ?? -1) - (a.lsProposed ?? a.ncslProposed ?? -1) || a.abbr.localeCompare(b.abbr);
    })
    .slice(0, MAX_ROWS);

  if (entries.length === 0) return null;

  return {
    id: 'state-election-legislation',
    eyebrow: `LegiScan (CC BY 4.0) and NCSL, ${chosenYear}`,
    heading: 'Election bills proposed and enacted by state',
    text: `Proposed bills and enacted laws appear in separate columns, with LegiScan (CC BY 4.0) and the National Conference of State Legislatures (NCSL) shown side by side for ${chosenYear}.`,
    table: {
      columns: ['State', 'LegiScan proposed', 'LegiScan enacted', 'NCSL proposed', 'NCSL enacted'],
      rows: entries.map((e) => [
        { text: nameOf(store, e.abbr), to: statePath(e.abbr) },
        countCell(e.lsProposed),
        countCell(e.lsEnacted),
        countCell(e.ncslProposed),
        countCell(e.ncslEnacted),
      ]),
    },
    note: 'An introduced or proposed bill is not enacted law. LegiScan (CC BY 4.0) and NCSL choose election bills with different rules, so both counts appear side by side. Empty cells mean a source has no count for that year, not zero bills; federal Congress rows appear separately under US in the full table.',
    link: { label: 'Open state election legislation table', to: '/data/state-election-legislation' },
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
    heading: 'Federal trial-court bench alongside voting-rights filings',
    text: `Article III active and senior district judge counts and appointing-president party shares shown alongside federal voting-rights filings (FJC NOS 441) in ${chosenYear}, where filings appeared.`,
    table: {
      columns: ['State', 'Voting-rights filings', 'Active judges', 'Senior judges', 'Dem-appointed share', 'Rep-appointed share'],
      rows: entries.map((g) => [
        { text: nameOf(store, g.abbr), to: statePath(g.abbr) },
        countCell(g.filings),
        countCell(g.active),
        countCell(g.senior),
        pctCell(g.demShare),
        pctCell(g.repShare),
      ]),
    },
    note: 'Covers Article III U.S. District Courts from the Federal Judicial Center (public domain). Bench counts appear alongside filings as court context only, never as an explanation for why cases were filed or how courts ruled. Territorial courts (AS, GU, MP, VI) and Supreme Court Database records are excluded, and multi-state appeals circuit counts are never summed across states.',
    link: { label: 'Open federal judges and voting filings table', to: '/data/federal-voting-judges-summary' },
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
