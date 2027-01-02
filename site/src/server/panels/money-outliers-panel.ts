/**
 * Peer-calibrated county election spending panel for `/topics/money`.
 * Compares four-year dedicated election spending per active voter against same-state,
 * same-size counties while separating operating vs. capital spend and grant context.
 */
import { UNUSUAL } from '../../inconsistent.js';
import { countyPath } from '../../places.js';
import { classifyVsPeers, cleanNumeric, formatMeasureValue, minGapFor, toTitleCaseCounty } from '../analytics.js';
import { boolVal, is50StateOrDc, str, type CoreStore } from '../core-store.js';
import { countOf, joinWords } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel, PeerComparison } from '../types.js';

type Row = Record<string, unknown>;
type PanelCell = NonNullable<DataPanel['table']>['rows'][number][number];
export type MoneyOutliersLoader = (tableName: string, columns?: string[]) => Promise<Row[]>;

export const MONEY_OUTLIERS_PANEL_ID = 'money-outliers';
const BUDGET_TABLE = 'county-election-budgets-harmonized';
const MART6_TABLE = 'mart-6-governance-finance-shocks';
const MAX_DISPLAY_ROWS = 10;
const MAX_CAPITAL_FLIPS = 2;

const BUDGET_COLUMNS = [
  'Year', 'State_Abbr', 'county_fips_2022', 'county_name',
  'coa_scope_grade', 'authority_coverage_tier', 'spend_basis', 'cost_class',
  'election_spend_total_usd', 'eavs_active_voters', 'cycle4_window_start_year',
  'cycle4_capital_spend_usd', 'cycle4_total_spend_usd',
  'cycle4_operating_spend_per_active_voter', 'cycle4_total_spend_per_active_voter',
  'is_headline_comparable', 'is_preferred_source',
  'eavs_denominator_anomaly_flag', 'data_quality_flag',
];
const MART6_COLUMNS = [
  'Year', 'State_Abbr', 'county_fips_2022',
  'irs990_election_grants_usd', 'ctcl_grant_amount_usd', 'hava_state_total_award_amount',
];
const SIZE_BANDS = [
  { key: 'under_25k', label: 'Under 25,000 voters', below: 25_000 },
  { key: '25k_to_100k', label: '25,000–99,999 voters', below: 100_000 },
  { key: '100k_plus', label: '100,000+ voters', below: Infinity },
] as const;

interface AdmittedRow {
  readonly windowStart: number; readonly year: number; readonly stateAbbr: string; readonly fips: string;
  readonly countyName: string; readonly costClass: string; readonly authorityTier: string;
  readonly sizeBand: { readonly key: string; readonly label: string };
  readonly totalPerVoter: number; readonly opPerVoter: number | null;
  readonly c4CapitalUsd: number | null; readonly c4TotalUsd: number | null;
}
interface EvaluatedRow extends AdmittedRow {
  readonly totalCmp: PeerComparison; readonly opCmp: PeerComparison | null; readonly capitalShift: boolean;
}
interface ExclusionStats {
  generalAdminProxy: number; otherNonElectionScope: number; contractCeilings: number;
  nonComparableOrPartial: number; badDenominatorOrAmount: number; duplicateFips: number;
}
interface GrantContext {
  readonly grant2020Usd: number | null; readonly grant2020IsRolled: boolean;
  readonly budget2020Usd: number | null; readonly grantTargetUsd: number | null; readonly hasMart6Row: boolean;
}

const fmtInt = (v: number) => Math.round(v).toLocaleString('en-US');
const fmtDollars = (v: number) => formatMeasureValue(v, 'dollars');
const fmtCompactUsd = (v: number) =>
  v >= 999_500 ? `$${(v / 1_000_000).toFixed(1)}M` : v >= 1_000 ? `$${Math.round(v / 1_000)}k` : `$${fmtInt(v)}`;
const fmtSharePct = (part: number, whole: number) => {
  const pct = (part / whole) * 100;
  return pct > 0 && pct < 0.5 ? '<1%' : `${Math.round(pct)}%`;
};
const sizeBandFor = (voters: number) => SIZE_BANDS.find((b) => voters < b.below) ?? SIZE_BANDS[2]!;
const validFips = (raw: unknown) => (/^\d{5}$/.test(str(raw).trim()) ? str(raw).trim() : null);
const positiveNum = (raw: unknown) => {
  const val = cleanNumeric(raw, { allowNegative: true });
  return val !== null && val > 0 ? val : null;
};
const formatCountyLabel = (store: CoreStore, fips: string, fallback: string) =>
  toTitleCaseCounty(store.countiesByFips.get(fips)?.name || fallback || fips);
const hasDisallowedBasis = (r: Row) => {
  if (str(r.spend_basis).toLowerCase() === 'contract_ceiling_award') return true;
  const basis = str(r.award_or_paid_basis).toLowerCase();
  return Boolean(basis) && (basis === 'contract_ceiling_award' || (basis !== 'cash_disbursement' && basis !== 'actual_expenditure'));
};

function isPreferredElectionYearRow(store: CoreStore, r: Row, targetYear: number): boolean {
  return cleanNumeric(r.Year) === targetYear && is50StateOrDc(store, str(r.State_Abbr).toUpperCase()) &&
    validFips(r.county_fips_2022) !== null && !hasDisallowedBasis(r) && boolVal(r.is_preferred_source) === true &&
    str(r.coa_scope_grade) === 'election_only' && str(r.spend_basis) === 'actual_expenditure' && str(r.data_quality_flag) === '';
}
function pickTargetYear(store: CoreStore, budgets: readonly Row[]): number | null {
  const hasCandidate = (yr: number) => budgets.some((r) =>
    isPreferredElectionYearRow(store, r, yr) && boolVal(r.is_headline_comparable) === true &&
    positiveNum(r.eavs_active_voters) !== null && positiveNum(r.cycle4_total_spend_per_active_voter) !== null);
  if (hasCandidate(store.latestYear)) return store.latestYear;
  const years = [...new Set(budgets.map((r) => cleanNumeric(r.Year)).filter((y): y is number => y !== null && y > 0))].sort((a, b) => b - a);
  return years.find((y) => y % 2 === 0 && y <= store.latestYear && hasCandidate(y)) ?? years.find(hasCandidate) ?? null;
}

function admitYearRows(store: CoreStore, budgets: readonly Row[], targetYear: number) {
  const exclusions: ExclusionStats = {
    generalAdminProxy: 0, otherNonElectionScope: 0, contractCeilings: 0,
    nonComparableOrPartial: 0, badDenominatorOrAmount: 0, duplicateFips: 0,
  };
  const byFips = new Map<string, AdmittedRow>();
  const collided = new Set<string>();

  for (const r of budgets) {
    if (cleanNumeric(r.Year) !== targetYear) continue;
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;
    if (hasDisallowedBasis(r)) { exclusions.contractCeilings += 1; continue; }
    const scope = str(r.coa_scope_grade);
    if (scope === 'general_admin_proxy') { exclusions.generalAdminProxy += 1; continue; }
    if (scope !== 'election_only') { exclusions.otherNonElectionScope += 1; continue; }
    if (
      boolVal(r.is_preferred_source) !== true || boolVal(r.is_headline_comparable) !== true ||
      str(r.spend_basis) !== 'actual_expenditure' || boolVal(r.eavs_denominator_anomaly_flag) === true ||
      str(r.data_quality_flag) !== ''
    ) { exclusions.nonComparableOrPartial += 1; continue; }

    const fips = validFips(r.county_fips_2022);
    const activeVoters = positiveNum(r.eavs_active_voters);
    const totalPerVoter = positiveNum(r.cycle4_total_spend_per_active_voter);
    const c4TotalRaw = cleanNumeric(r.cycle4_total_spend_usd, { allowNegative: true });
    const annualTotalRaw = cleanNumeric(r.election_spend_total_usd, { allowNegative: true });
    if (!fips || activeVoters === null || totalPerVoter === null || (c4TotalRaw !== null && c4TotalRaw <= 0) || (annualTotalRaw !== null && annualTotalRaw < 0)) {
      exclusions.badDenominatorOrAmount += 1;
      continue;
    }
    if (collided.has(fips)) { exclusions.duplicateFips += 1; continue; }
    if (byFips.has(fips)) { byFips.delete(fips); collided.add(fips); exclusions.duplicateFips += 2; continue; }

    const windowStartRaw = cleanNumeric(r.cycle4_window_start_year);
    byFips.set(fips, {
      year: targetYear, windowStart: windowStartRaw !== null ? Math.trunc(windowStartRaw) : targetYear,
      stateAbbr: abbr, fips, countyName: formatCountyLabel(store, fips, str(r.county_name)),
      costClass: str(r.cost_class) || 'unsplit', authorityTier: str(r.authority_coverage_tier),
      sizeBand: sizeBandFor(activeVoters), totalPerVoter,
      opPerVoter: positiveNum(r.cycle4_operating_spend_per_active_voter),
      c4CapitalUsd: cleanNumeric(r.cycle4_capital_spend_usd, { allowNegative: true }), c4TotalUsd: c4TotalRaw,
    });
  }
  return { rows: [...byFips.values()], exclusions };
}

function evaluatePeers(rows: readonly AdmittedRow[]): EvaluatedRow[] {
  const groups = new Map<string, AdmittedRow[]>();
  for (const row of rows) {
    const key = `${row.stateAbbr}|${row.sizeBand.key}`;
    groups.set(key, [...(groups.get(key) ?? []), row]);
  }
  const minDiff = minGapFor('dollars');
  return rows.map((row) => {
    const peers = (groups.get(`${row.stateAbbr}|${row.sizeBand.key}`) ?? []).filter((p) => p.fips !== row.fips);
    const totalCmp = classifyVsPeers(row.totalPerVoter, peers.map((p) => p.totalPerVoter), { minAbsoluteDiff: minDiff });
    const opPeers = peers.map((p) => p.opPerVoter).filter((v): v is number => v !== null);
    const opCmp =
      row.opPerVoter !== null && row.costClass === 'split_op_cap'
        ? classifyVsPeers(row.opPerVoter, opPeers, { minAbsoluteDiff: minDiff })
        : null;
    const capitalShift =
      opCmp !== null && totalCmp.peerCount > 0 && opCmp.peerCount > 0 &&
      totalCmp.status !== opCmp.status && row.c4CapitalUsd !== null && row.c4CapitalUsd > 0;
    return { ...row, totalCmp, opCmp, capitalShift };
  });
}

function buildGrantIndex(store: CoreStore, budgets: readonly Row[], mart6: readonly Row[], targetYear: number) {
  const budget2020 = new Map<string, number>();
  for (const r of budgets) {
    if (!isPreferredElectionYearRow(store, r, 2020)) continue;
    const fips = validFips(r.county_fips_2022);
    const tot = positiveNum(r.election_spend_total_usd);
    if (fips && tot !== null && !budget2020.has(fips)) budget2020.set(fips, tot);
  }
  const byFips = new Map<string, GrantContext>();
  const havaStateAwards = new Map<string, number>();
  for (const r of mart6) {
    const yr = cleanNumeric(r.Year);
    const abbr = str(r.State_Abbr).toUpperCase();
    const fips = validFips(r.county_fips_2022);
    if (!yr || !is50StateOrDc(store, abbr)) continue;
    if (yr === targetYear) {
      const hava = positiveNum(r.hava_state_total_award_amount);
      if (hava !== null && !havaStateAwards.has(abbr)) havaStateAwards.set(abbr, hava);
    }
    if (!fips || (yr !== 2020 && yr !== targetYear)) continue;
    const prev = byFips.get(fips) ?? { grant2020Usd: null, grant2020IsRolled: false, budget2020Usd: budget2020.get(fips) ?? null, grantTargetUsd: null, hasMart6Row: false };
    const irs = cleanNumeric(r.irs990_election_grants_usd, { allowNegative: true });
    const ctcl = cleanNumeric(r.ctcl_grant_amount_usd, { allowNegative: true });
    const fromIrs = irs !== null && irs >= 0; // Prefer IRS Form 990 (covers MI); never sum overlapping 2020 CTCL.
    const chosen = fromIrs ? irs : ctcl !== null && ctcl >= 0 ? ctcl : null;
    byFips.set(fips, {
      ...prev, hasMart6Row: true,
      grant2020Usd: yr === 2020 && chosen !== null ? chosen : prev.grant2020Usd,
      grant2020IsRolled: yr === 2020 && chosen !== null ? fromIrs : prev.grant2020IsRolled,
      grantTargetUsd: yr === targetYear && fromIrs ? irs : prev.grantTargetUsd,
    });
  }
  return { byFips, havaStateAwards };
}

function selectFeaturedRows(evaluated: readonly EvaluatedRow[]): EvaluatedRow[] {
  const chosen: EvaluatedRow[] = [];
  const used = new Set<string>();
  const add = (row: EvaluatedRow | undefined) => {
    if (!row || used.has(row.fips) || chosen.length >= MAX_DISPLAY_ROWS) return;
    used.add(row.fips);
    chosen.push(row);
  };
  for (const abbr of [...new Set(evaluated.map((r) => r.stateAbbr))].sort()) {
    const byStatus = (st: 'lower' | 'higher') =>
      evaluated.filter((r) => r.stateAbbr === abbr && r.totalCmp.status === st && r.totalCmp.ratio !== null);
    add(byStatus('lower').sort((a, b) => a.totalCmp.ratio! - b.totalCmp.ratio! || (a.totalCmp.zScore ?? 0) - (b.totalCmp.zScore ?? 0) || a.fips.localeCompare(b.fips))[0]);
    add(byStatus('higher').sort((a, b) => b.totalCmp.ratio! - a.totalCmp.ratio! || (b.totalCmp.zScore ?? 0) - (a.totalCmp.zScore ?? 0) || a.fips.localeCompare(b.fips))[0]);
  }
  const flips = evaluated
    .filter((r) => r.capitalShift && !used.has(r.fips))
    .sort((a, b) => Number(b.totalCmp.status === 'higher') - Number(a.totalCmp.status === 'higher') || ((b.c4CapitalUsd ?? 0) / (b.c4TotalUsd || 1)) - ((a.c4CapitalUsd ?? 0) / (a.c4TotalUsd || 1)) || a.fips.localeCompare(b.fips))
    .slice(0, MAX_CAPITAL_FLIPS);
  flips.forEach(add);
  return chosen;
}

function formatOpCapCell(row: EvaluatedRow): PanelCell {
  if (row.costClass === 'operating') return { text: 'Operating only (capital left out)' };
  if (row.costClass === 'split_op_cap' && row.opPerVoter !== null) {
    let capPart = '';
    if (row.c4CapitalUsd !== null && row.c4TotalUsd !== null && row.c4TotalUsd > 0) {
      capPart = row.c4CapitalUsd < 0 ? ' · net capital credit' : ` · ${fmtSharePct(row.c4CapitalUsd, row.c4TotalUsd)} capital`;
    }
    const shift = row.capitalShift && row.opCmp ? ` (op: ${row.opCmp.label.toLowerCase()})` : '';
    return { text: `${fmtDollars(row.opPerVoter)} op${capPart}${shift}` };
  }
  return { text: 'Unsplit (operating + capital)' };
}

function formatGrantCell(row: EvaluatedRow, ctx: GrantContext | undefined): PanelCell {
  if (!ctx || !ctx.hasMart6Row) return { text: 'No grant record', missing: true };
  const parts: string[] = [];
  if (row.year > 2020 && ctx.grantTargetUsd !== null && ctx.grantTargetUsd > 0) parts.push(`${row.year - 1}–${row.year}: ${fmtCompactUsd(ctx.grantTargetUsd)}`);
  if (ctx.grant2020Usd !== null && ctx.grant2020Usd > 0) {
    const label = ctx.grant2020IsRolled ? '2019–2020' : '2020';
    const share = ctx.budget2020Usd !== null && ctx.budget2020Usd > 0 ? ` (${fmtSharePct(ctx.grant2020Usd, ctx.budget2020Usd)} of 2020)` : '';
    parts.push(`${label}: ${fmtCompactUsd(ctx.grant2020Usd)}${share}`);
  }
  return { text: parts.length > 0 ? parts.join('; ') : 'None recorded' };
}

function formatStatusCell(row: EvaluatedRow): PanelCell {
  const ratio = row.totalCmp.ratio;
  if ((row.totalCmp.status === 'lower' || row.totalCmp.status === 'higher') && ratio !== null) {
    return { text: `${UNUSUAL} (${row.totalCmp.status}, ${ratio.toFixed(2)}×)`, sort: ratio };
  }
  if (row.capitalShift && row.opCmp && ratio !== null) {
    return { text: `Total typical · op ${row.opCmp.label.toLowerCase()}`, sort: ratio };
  }
  return ratio !== null ? { text: row.totalCmp.label, sort: ratio } : { text: row.totalCmp.label, missing: true };
}

function buildScopeNote(store: CoreStore, admitted: readonly AdmittedRow[], stateAbbrs: readonly string[]): string {
  if (stateAbbrs.length <= 1) return '';
  const describe = (abbr: string) => {
    const rows = admitted.filter((r) => r.stateAbbr === abbr);
    const tiers = new Set(rows.map((r) => r.authorityTier));
    const classes = new Set(rows.map((r) => r.costClass));
    const name = store.statesByAbbr.get(abbr)?.name ?? abbr;
    const auth = tiers.has('county_plus_muni_twp_total') ? 'combines city and township costs'
      : tiers.has('planning_region_town_rollup') ? 'adds up town costs by planning region' : '';
    const costParts = [
      classes.has('split_op_cap') ? 'splits operating and equipment costs' : '',
      classes.has('operating') ? 'reports operating costs only' : '',
      classes.has('unsplit') ? 'reports one combined total' : '',
    ].filter(Boolean);
    if (auth && costParts.length === 1 && classes.has('unsplit')) return `${name} ${auth} as one combined total`;
    if (auth) return `${name} ${auth}${costParts.length ? ` and ${joinWords(costParts)}` : ''}`;
    return `${name} ${joinWords(costParts)}`;
  };
  return ` Never compare across state lines: ${joinWords(stateAbbrs.map(describe))}.`;
}

function buildHavaNote(havaValues: readonly number[], targetYear: number): string {
  if (havaValues.length === 0) return '';
  const [minText, maxText] = [fmtCompactUsd(Math.min(...havaValues)), fmtCompactUsd(Math.max(...havaValues))];
  if (havaValues.length === 1) return ` Federal Help America Vote Act (HAVA) state grant in ${targetYear} was ${minText} (state total, not county share).`;
  if (minText === maxText) return ` Federal Help America Vote Act (HAVA) state grants in ${targetYear} were ${minText} in each of these states (state totals, not county shares).`;
  return ` Federal Help America Vote Act (HAVA) state grants in ${targetYear} ranged from ${minText} to ${maxText} across these states (state totals, not county shares).`;
}

function buildExclusionsNote(ex: ExclusionStats, targetYear: number): string {
  const parts = [
    ex.generalAdminProxy > 0 ? `${countOf(ex.generalAdminProxy, 'general-government stand-in row')} (state general-government totals, not election-only)` : '',
    ex.otherNonElectionScope > 0 ? countOf(ex.otherNonElectionScope, 'partial-authority or bundled-clerk row') : '',
    ex.contractCeilings > 0 ? countOf(ex.contractCeilings, 'contract-ceiling row') : '',
    ex.nonComparableOrPartial > 0 ? countOf(ex.nonComparableOrPartial, 'non-comparable or flagged row') : '',
    ex.badDenominatorOrAmount > 0 ? countOf(ex.badDenominatorOrAmount, 'missing/zero voter or negative-spend row') : '',
    ex.duplicateFips > 0 ? countOf(ex.duplicateFips, 'conflicting duplicate county row') : '',
  ].filter(Boolean);
  return parts.length > 0 ? ` Left out for ${targetYear}: ${joinWords(parts)}.` : '';
}

export async function moneyOutliersPanels(
  store: CoreStore,
  loadOptional: MoneyOutliersLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const isDefaultLoader = loadOptional === loadOptionalParquetTable;
  if (isDefaultLoader && !store.catalog?.tableMap?.has(BUDGET_TABLE)) return [];
  const loadMart6 = !isDefaultLoader || Boolean(store.catalog?.tableMap?.has(MART6_TABLE));
  const [budgets, mart6] = await Promise.all([
    loadOptional(BUDGET_TABLE, BUDGET_COLUMNS),
    loadMart6 ? loadOptional(MART6_TABLE, MART6_COLUMNS) : Promise.resolve([]),
  ]);
  if (budgets.length === 0) return [];
  const targetYear = pickTargetYear(store, budgets);
  if (targetYear === null) return [];
  const { rows: admitted, exclusions } = admitYearRows(store, budgets, targetYear);
  if (admitted.length === 0) return [];
  const featured = selectFeaturedRows(evaluatePeers(admitted));
  if (featured.length === 0) return [];

  const { byFips: grants, havaStateAwards } = buildGrantIndex(store, budgets, mart6, targetYear);
  const windowStart = Math.min(...admitted.map((r) => r.windowStart));
  const stateAbbrs = [...new Set(admitted.map((r) => r.stateAbbr))].sort();
  const stateNames = stateAbbrs.map((abbr) => store.statesByAbbr.get(abbr)?.name ?? abbr);
  const havaValues = stateAbbrs.map((abbr) => havaStateAwards.get(abbr)).filter((v): v is number => v !== undefined);
  const havaNote = buildHavaNote(havaValues, targetYear);
  const scopeNote = buildScopeNote(store, admitted, stateAbbrs);
  const grantNote = mart6.length > 0 ? ' Private grants use IRS Form 990 tax-year records rolled into two-year cycles (never added to overlapping 2020 Center for Tech and Civic Life (CTCL) records and never subtracted from local budgets). Shares compare 2019–2020 grants against 2020 county spending only; grant tax years and county budget years can differ.' : '';
  const flipNote = featured.some((r) => r.capitalShift && r.totalCmp.status === 'higher' && r.opCmp?.status === 'typical') ? ' Equipment buys can push a county above similar counties even when recurring operating costs are typical.' : '';

  return [
    {
      id: MONEY_OUTLIERS_PANEL_ID,
      eyebrow: `County budgets and grants, ${windowStart < targetYear ? `${windowStart}–${targetYear}` : targetYear}`,
      heading: 'Which counties spent unusually little or much?',
      text: `We compare four-year average spending per active voter against counties of a similar size in the same state (${countOf(admitted.length, 'county', 'counties')} in ${joinWords(stateNames)}). Grouping by voter count separates fixed small-county costs from sharp differences among similar counties.${flipNote}`,
      table: {
        columns: ['County', 'Similar counties', 'Avg. / voter', 'Group median', 'Operating vs. capital', 'Private grants', 'Status'],
        rows: featured.map((row) => [
          { text: `${row.countyName}, ${row.stateAbbr}`, to: countyPath(row.stateAbbr, row.fips) },
          { text: `${row.sizeBand.label} (${row.totalCmp.peerCount} others)`, sort: row.totalCmp.peerCount },
          { text: fmtDollars(row.totalPerVoter), sort: row.totalPerVoter },
          row.totalCmp.peerMedian !== null ? { text: fmtDollars(row.totalCmp.peerMedian), sort: row.totalCmp.peerMedian } : { text: 'Too few', missing: true },
          formatOpCapCell(row),
          formatGrantCell(row, grants.get(row.fips)),
          formatStatusCell(row),
        ]),
      },
      note: `“${UNUSUAL}” flags sharp gaps from similar counties, not waste or underfunding. Actual spending only (never contract ceilings).${scopeNote}${grantNote}${havaNote}${buildExclusionsNote(exclusions, targetYear)}`,
      link: { label: 'Open the full county-budget table', to: `/data/${BUDGET_TABLE}` },
    },
  ];
}
