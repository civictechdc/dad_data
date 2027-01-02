/**
 * Voter-roll topic panels comparing county removals with an estimate from moves and deaths,
 * and multistate removals after ERIC exits. Uses only `mart-3-list-maintenance-policy` and
 * `eric-exit-multistate-panel-2009-2026` via optional Parquet loading.
 */
import { percent } from '../../percent.js';
import { countyPath, statePath } from '../../places.js';
import { cleanNumeric, computeQuantiles } from '../analytics.js';
import { boolVal, is50StateOrDc, normalizeFips, str, type CoreStore } from '../core-store.js';
import type { LoadParquetOptions } from '../ddk-client.js';
import { wrongCounts } from '../held-back.js';
import { countOf, countStates, joinWords } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { Row } from '../topic-panels.js';
import type { DataPanel } from '../types.js';

export type ChurnEricTableLoader = (tableName: string, columns?: string[], options?: LoadParquetOptions) => Promise<Row[]>;

const MART3_TABLE = 'mart-3-list-maintenance-policy';
const ERIC_PANEL_TABLE = 'eric-exit-multistate-panel-2009-2026';
const MAX_ROWS = 10;
const LEVERAGE_SHARE_THRESHOLD = 0.5;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

const MART3_OPTIONAL_COLUMNS = ['has_upstream_errata_flag', 'is_partial_county_reporting', 'excess_purge_anomaly_flag', 'voter_churn_rate', 'sentinel_expected_churn_rate', 'sentinel_churn_anomaly_z', 'sentinel_churn_anomaly_flag'];
const ERIC_COLUMNS = ['State_Abbr', 'geo_level', 'Year', 'Month', 'period_granularity', 'period_start_date', 'period_end_date', 'eric_treatment_group', 'eric_membership_status', 'eric_exit_date', 'removed_total', 'removed_nvra_mail_verif'];

const n = (v: number) => Math.round(v).toLocaleString('en-US');
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
const finiteNum = (v: unknown): number | null => (v === null || v === undefined || v === '' ? null : Number.isFinite(Number(v)) ? Number(v) : null);
const formatYearMonth = (iso: string): string => {
  const m = /^(\d{4})-(\d{2})/.exec(iso);
  return m ? `${MONTHS[Number(m[2]) - 1] ?? m[2]} ${m[1]}` : iso;
};
const formatSignedPct = (ratio: number): string => {
  const p = ratio * 100;
  return `${p > 0 ? '+' : p < 0 ? '−' : ''}${Math.abs(p).toFixed(1)}%`;
};

interface CleanCountyChurn {
  readonly abbr: string; readonly fips: string; readonly obs: number; readonly exp: number;
  readonly z: number | null; readonly ratio: number; readonly flagged: boolean; readonly excess2x: boolean;
}

function buildChurnPanel(store: CoreStore, martRows: readonly Row[]): DataPanel | null {
  const usableByYear = new Map<number, CleanCountyChurn[]>();
  const excludedFlagsByYear = new Map<number, number>();
  const cleanFlagsNoObsByYear = new Map<number, number>();
  const cleanFlagsNoExpByYear = new Map<number, number>();
  const cleanFlagsBelowByYear = new Map<number, number>();
  const inc = (m: Map<number, number>, y: number) => m.set(y, (m.get(y) ?? 0) + 1);

  for (const r of martRows) {
    const year = cleanNumeric(r.Year);
    const abbr = str(r.State_Abbr).toUpperCase();
    const fips = normalizeFips(r.county_fips_2022);
    if (!year || !is50StateOrDc(store, abbr) || !/^\d{5}$/.test(fips)) continue;
    const flagged = boolVal(r.sentinel_churn_anomaly_flag) === true;
    const rec = store.countyYearMap?.get(`${year}:${fips}`), wrong = wrongCounts(rec?.heldBack);
    const isExcluded = boolVal(r.has_upstream_errata_flag) === true || boolVal(r.is_partial_county_reporting) === true ||
      wrong.has('removed') || wrong.has('registered') || rec?.rates?.purge_rate?.missing === 'inconsistent';
    if (isExcluded) { if (flagged) inc(excludedFlagsByYear, year); continue; }
    const obs = cleanNumeric(r.voter_churn_rate, { maxRate: 1 });
    if (obs === null) { if (flagged) inc(cleanFlagsNoObsByYear, year); continue; }
    const exp = cleanNumeric(r.sentinel_expected_churn_rate, { maxRate: 1 });
    if (exp === null || exp <= 0) { if (flagged) inc(cleanFlagsNoExpByYear, year); continue; }
    if (flagged && obs <= exp) inc(cleanFlagsBelowByYear, year);
    const list = usableByYear.get(year) ?? [];
    list.push({ abbr, fips, obs, exp, z: finiteNum(r.sentinel_churn_anomaly_z), ratio: obs / exp, flagged, excess2x: boolVal(r.excess_purge_anomaly_flag) === true });
    usableByYear.set(year, list);
  }

  const latestYear = [...usableByYear.keys()].sort((a, b) => b - a)[0];
  if (!latestYear) return null;
  const rows = usableByYear.get(latestYear)!;
  const obsMedian = computeQuantiles(rows.map((r) => r.obs))?.median;
  const expMedian = computeQuantiles(rows.map((r) => r.exp))?.median;
  if (obsMedian === undefined || expMedian === undefined) return null;
  const highFlagged = rows.filter((r) => r.flagged && r.obs > r.exp).sort((a, b) => (b.z ?? -Infinity) - (a.z ?? -Infinity) || b.ratio - a.ratio);
  if (highFlagged.length === 0) return null;

  const placeSpread = countStates([...new Set(rows.map((r) => r.abbr))]);
  const excess2xCount = highFlagged.filter((r) => r.excess2x).length;
  const excludedFlags = excludedFlagsByYear.get(latestYear) ?? 0;
  const cleanFlagsNoObs = cleanFlagsNoObsByYear.get(latestYear) ?? 0;
  const cleanFlagsNoExp = cleanFlagsNoExpByYear.get(latestYear) ?? 0;
  const cleanFlagsBelow = cleanFlagsBelowByYear.get(latestYear) ?? 0;
  const marked = (count: number) => countOf(count, 'marked county', 'marked counties');
  const noteParts = [
    'The estimate comes from tax returns that moved to another county and from deaths. Both rates are for two years.',
    'A high number can follow late address checks, a backlog of several years or the removal of duplicates. The mark is a reason to look closer, not a sign that anyone did something wrong.',
    excludedFlags > 0 ? `We left out ${countOf(excludedFlags, 'more marked county', 'more marked counties')} where a number is known to be wrong or covers only a part of the county.` : '',
    cleanFlagsNoObs > 0 ? `For ${marked(cleanFlagsNoObs)} we have no usable number of removals.` : '',
    cleanFlagsNoExp > 0 ? `For ${marked(cleanFlagsNoExp)} we have no estimate.` : '',
    cleanFlagsBelow > 0 ? `In ${marked(cleanFlagsBelow)} removals weren’t above the estimate.` : '',
  ].filter(Boolean);

  return {
    id: 'expected-churn-vs-removals',
    eyebrow: `Federal election survey and Census estimates, ${latestYear}`,
    heading: 'Where were more voters taken off than moves and deaths would suggest?',
    text:
      `For ${countOf(rows.length, 'county', 'counties')} in ${placeSpread}, we have usable numbers. In the two years before the ${latestYear} election, the typical county took ${(obsMedian * 100).toFixed(1)} of every 100 registered voters off its list.` +
      ` If voters moved to another county or died as often as the people who live there do, it would be about ${(expMedian * 100).toFixed(1)}.` +
      ` In ${n(rows.filter((r) => r.obs < r.exp).length)} of the counties, removals were below this estimate, so read it as an upper limit.` +
      ` A statistical model marks ${countOf(highFlagged.length, 'county', 'counties')} as far above theirs` +
      `${excess2xCount > 0 ? `, ${n(excess2xCount)} of them with more than twice as many` : ''}.` +
      `${highFlagged.length > MAX_ROWS ? ` These are the ${MAX_ROWS} with the highest scores.` : ''}`,
    table: {
      columns: ['County', 'Taken off in two years', 'Estimate from moves and deaths', 'Times the estimate'],
      rows: highFlagged.slice(0, MAX_ROWS).map((c) => [
        { text: `${store.countiesByFips.get(c.fips)?.name ?? c.fips}, ${nameOf(store, c.abbr)}`, to: countyPath(c.abbr, c.fips) },
        { text: percent(c.obs, 1), sort: c.obs },
        { text: percent(c.exp, 1), sort: c.exp },
        { text: `${c.ratio.toFixed(1)}×`, sort: c.ratio },
      ]),
    },
    note: noteParts.join(' '),
    link: { label: 'Open county list-maintenance data', to: `/data/${MART3_TABLE}` },
  };
}

interface PeriodTotals {
  readonly count: number; readonly sum: number; readonly annualized: number;
  readonly firstStart: string; readonly lastEnd: string; readonly nvraCycles: number; readonly nvraSum: number;
}
interface EricStateSummary {
  readonly abbr: string; readonly isExit: boolean; readonly exitDate: string | null; readonly isMonthly: boolean;
  readonly before: PeriodTotals; readonly after: PeriodTotals;
  readonly transitionCount: number; readonly preJoinCount: number; readonly pctChange: number | null;
}
export interface LeaveOneOutDriver {
  readonly abbr: string; readonly shareOfShift: number; readonly reverses: boolean;
  readonly withoutBeforeAnnual: number; readonly withoutAfterAnnual: number;
}

export function computeLeaveOneOutLeverage(
  exitStates: readonly EricStateSummary[],
): { pooledBefore: number; pooledAfter: number; drivers: LeaveOneOutDriver[] } | null {
  if (exitStates.length < 2) return null;
  const pooledBefore = exitStates.reduce((s, r) => s + r.before.annualized, 0);
  const pooledAfter = exitStates.reduce((s, r) => s + r.after.annualized, 0);
  const pooledDelta = pooledAfter - pooledBefore;
  if (pooledDelta === 0) return null;
  const drivers: LeaveOneOutDriver[] = [];
  for (const state of exitStates) {
    const withoutBefore = pooledBefore - state.before.annualized;
    const withoutAfter = pooledAfter - state.after.annualized;
    const withoutDelta = withoutAfter - withoutBefore;
    const reverses = withoutDelta * pooledDelta < 0;
    if (reverses || Math.abs(withoutDelta) < (1 - LEVERAGE_SHARE_THRESHOLD) * Math.abs(pooledDelta)) {
      drivers.push({
        abbr: state.abbr, shareOfShift: (state.after.annualized - state.before.annualized) / pooledDelta,
        reverses, withoutBeforeAnnual: withoutBefore, withoutAfterAnnual: withoutAfter,
      });
    }
  }
  drivers.sort((a, b) => Math.abs(b.shareOfShift) - Math.abs(a.shareOfShift));
  return { pooledBefore, pooledAfter, drivers };
}

function aggregatePeriods(rows: readonly Row[], isMonthly: boolean): PeriodTotals | null {
  if (rows.length === 0) return null;
  const periods = new Map<string, { sum: number; start: string; end: string; nvra: number | null }>();
  for (const r of rows) {
    const rem = cleanNumeric(r.removed_total);
    if (rem === null) continue;
    const yr = cleanNumeric(r.Year), mo = cleanNumeric(r.Month);
    const start = str(r.period_start_date), end = str(r.period_end_date), nvra = cleanNumeric(r.removed_nvra_mail_verif);
    const key = isMonthly && yr !== null && mo !== null ? `${yr}-${String(mo).padStart(2, '0')}` : `${yr ?? start}`;
    const prev = periods.get(key) ?? { sum: 0, start, end, nvra: null };
    periods.set(key, {
      sum: prev.sum + rem,
      start: start && (!prev.start || start < prev.start) ? start : prev.start,
      end: end && (!prev.end || end > prev.end) ? end : prev.end,
      nvra: nvra === null ? prev.nvra : (prev.nvra ?? 0) + nvra,
    });
  }
  if (periods.size === 0) return null;
  const vals = [...periods.values()];
  const sum = vals.reduce((s, p) => s + p.sum, 0);
  const nvraRows = vals.filter((p) => p.nvra !== null);
  return {
    count: vals.length, sum, annualized: isMonthly ? (sum / vals.length) * 12 : sum / vals.length,
    firstStart: vals.map((p) => p.start).filter(Boolean).sort()[0] ?? '',
    lastEnd: vals.map((p) => p.end).filter(Boolean).sort().at(-1) ?? '',
    nvraCycles: nvraRows.length, nvraSum: nvraRows.reduce((s, p) => s + (p.nvra ?? 0), 0),
  };
}

function buildEricPanel(store: CoreStore, ericRows: readonly Row[]): DataPanel | null {
  if (ericRows.length === 0) return null;
  const byState = new Map<string, Row[]>();
  for (const r of ericRows) {
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;
    const list = byState.get(abbr) ?? [];
    list.push(r); byState.set(abbr, list);
  }
  const earliestExitDate = [...byState.values()].flatMap((rs) => rs.map((r) => str(r.eric_exit_date))).filter((d) => ISO_DATE_RE.test(d)).sort()[0] ?? null;
  const summaries: EricStateSummary[] = [];
  const noRemovalStates: string[] = [];

  for (const [abbr, allRows] of [...byState.entries()].sort(([a], [b]) => a.localeCompare(b))) {
    const stateRows = allRows.filter((r) => str(r.geo_level) === 'state' && cleanNumeric(r.removed_total) !== null);
    const rows = stateRows.length > 0 ? stateRows : allRows.filter((r) => str(r.geo_level) === 'county' && cleanNumeric(r.removed_total) !== null);
    if (rows.length === 0) { noRemovalStates.push(nameOf(store, abbr)); continue; }
    const isMonthly = rows.some((r) => str(r.period_granularity) === 'monthly');
    const treatment = str(rows.find((r) => str(r.eric_treatment_group))?.eric_treatment_group);
    const isExit = treatment.startsWith('eric_exit');
    const exitDate = rows.map((r) => str(r.eric_exit_date)).find((d) => ISO_DATE_RE.test(d)) ?? null;
    const periodKey = (r: Row) => (isMonthly ? `${r.Year}-${r.Month}` : String(r.Year));
    let beforeRows: Row[]; let afterRows: Row[]; let transitionCount = 0; let preJoinCount = 0;
    if (isExit) {
      beforeRows = rows.filter((r) => str(r.eric_membership_status) === 'active_eric');
      afterRows = rows.filter((r) => str(r.eric_membership_status) === 'ex_eric');
      transitionCount = new Set(rows.filter((r) => str(r.eric_membership_status) === 'transition_exit_year').map((r) => str(r.Year))).size;
      preJoinCount = new Set(rows.filter((r) => str(r.eric_membership_status) === 'pre_eric_join').map(periodKey)).size;
    } else if (earliestExitDate) {
      beforeRows = rows.filter((r) => str(r.period_start_date) <= earliestExitDate);
      afterRows = rows.filter((r) => str(r.period_start_date) > earliestExitDate);
    } else continue;

    const before = aggregatePeriods(beforeRows, isMonthly);
    const after = aggregatePeriods(afterRows, isMonthly);
    if (!before || !after) continue;
    summaries.push({
      abbr, isExit, exitDate, isMonthly, before, after, transitionCount, preJoinCount,
      pctChange: before.annualized > 0 ? (after.annualized - before.annualized) / before.annualized : null,
    });
  }

  const exitStates = summaries.filter((s) => s.isExit);
  const controlStates = summaries.filter((s) => !s.isExit);
  if (exitStates.length === 0) return null;
  const leverage = computeLeaveOneOutLeverage(exitStates);
  const driver = leverage?.drivers[0] ?? null;
  const otherLabel = exitStates.length === 2 ? 'the other state' : `the other ${countOf(exitStates.length - 1, 'state')}`;
  const driverText = driver
    ? driver.reverses
      ? ` Without ${nameOf(store, driver.abbr)}, the combined change would go the other way.`
      : ` ${(driver.shareOfShift * 100).toFixed(1)}% of the combined change is in one state, ${nameOf(store, driver.abbr)}.` +
        ` Without it, ${otherLabel} averaged ${n(driver.withoutBeforeAnnual)} removals a year before leaving and ${n(driver.withoutAfterAnnual)} after.`
    : '';
  const ordered = [...summaries].sort((a, b) => Number(b.isExit) - Number(a.isExit) || a.abbr.localeCompare(b.abbr));
  const controlClause = controlStates.length > 0 ? `, alongside ${countOf(controlStates.length, 'state')} that stayed` : '';
  const nvraNotes = summaries.filter((s) => s.isExit && s.after.nvraCycles > 0).map((s) =>
    `${nameOf(store, s.abbr)} reported removals after unanswered mail checks in ${s.before.nvraCycles} of ${s.before.count} member ${s.before.count === 1 ? 'year' : 'years'} and ${s.after.nvraCycles} of ${s.after.count} after leaving; blank years are not zero.`,
  );
  const exclNotes = [
    ...summaries.filter((s) => s.transitionCount > 0).map((s) => `${nameOf(store, s.abbr)}’s exit year is kept out of before and after totals.`),
    ...summaries.filter((s) => s.preJoinCount > 0).map((s) => `${nameOf(store, s.abbr)}’s ${countOf(s.preJoinCount, 'month')} before joining ERIC are kept separate.`),
    noRemovalStates.length > 0 ? `${joinWords(noRemovalStates)} ${noRemovalStates.length === 1 ? 'has' : 'have'} voter counts only in this file, with no removal history to compare.` : '',
  ].filter(Boolean);

  return {
    id: 'eric-exit-state-panel',
    eyebrow: `State voter-roll reports, ${ordered.map((s) => s.before.firstStart.slice(0, 4)).sort()[0] ?? ''}–${ordered.map((s) => s.after.lastEnd.slice(0, 4)).sort().at(-1) ?? ''}`,
    heading: 'What changed in removals after states left ERIC?',
    text: `ERIC is a group of states that share voter list records to spot people who moved or died. The table has the voters taken off the list in an average year, before and after ${countOf(exitStates.length, 'state')} left ERIC in ${earliestExitDate?.slice(0, 4) ?? ''}${controlClause}.${driverText}`,
    table: {
      columns: ['State', 'ERIC status', 'Before (per year)', 'After (per year)', 'Change', 'Data tracked'],
      rows: ordered.map((s) => {
        const unit = s.isMonthly ? 'month' : 'year';
        return [
          { text: nameOf(store, s.abbr), to: statePath(s.abbr) },
          { text: s.isExit && s.exitDate ? `Left ${formatYearMonth(s.exitDate)}` : 'Stayed in ERIC' },
          { text: n(s.before.annualized), sort: s.before.annualized },
          { text: n(s.after.annualized), sort: s.after.annualized },
          s.pctChange !== null ? { text: formatSignedPct(s.pctChange), sort: s.pctChange } : { text: 'Cannot calculate', missing: true as const },
          { text: `${countOf(s.before.count, unit)} before, ${s.after.count} after` },
        ];
      }),
    },
    note: [
      'These are counts, not shares of the registered voters, because not every state publishes a matching number of voters.',
      'This shows what happened after states left, not why. When a state cleans its list, how fast the list grows and the pauses of 2020 matter too.',
      ...nvraNotes,
      ...exclNotes,
    ].join(' '),
    link: { label: 'Open the multistate ERIC panel', to: `/data/${ERIC_PANEL_TABLE}` },
  };
}

/** Builds up to two voter-roll topic panels from verified clean live tables (gracefully empty on older releases). */
export async function churnEricPanels(
  store: CoreStore,
  loadOptional: ChurnEricTableLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const loadTable = (alias: string, columns: string[], options?: LoadParquetOptions) =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias) ? Promise.resolve<Row[]>([]) : loadOptional(alias, columns, options);
  const [martRows, ericRows] = await Promise.all([
    loadTable(MART3_TABLE, ['Year', 'State_Abbr', 'county_fips_2022', ...MART3_OPTIONAL_COLUMNS], { optionalColumns: MART3_OPTIONAL_COLUMNS }),
    loadTable(ERIC_PANEL_TABLE, ERIC_COLUMNS),
  ]);
  return [
    buildChurnPanel(store, martRows),
    buildEricPanel(store, ericRows),
  ].filter((p): p is DataPanel => p !== null);
}
