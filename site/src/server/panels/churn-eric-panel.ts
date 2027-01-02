/**
 * Voter-roll topic panels comparing expected natural churn against observed county removals
 * (plus Utah k>=11 record-privacy snapshots) and multistate removals after ERIC exits.
 * Uses only `mart-3-list-maintenance-policy`, `ut-nvra-panel-cohorts`, and
 * `eric-exit-multistate-panel-2009-2026` via optional Parquet loading.
 */
import { UNUSUAL } from '../../inconsistent.js';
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
const UT_COHORTS_TABLE = 'ut-nvra-panel-cohorts';
const ERIC_PANEL_TABLE = 'eric-exit-multistate-panel-2009-2026';
const UT_OVERLAP_GUARD = 'do_not_union_with_ut_nvra_monthly';
const K_MIN = 11;
const MAX_ROWS = 10;
const LEVERAGE_SHARE_THRESHOLD = 0.5;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

const MART3_OPTIONAL_COLUMNS = ['has_upstream_errata_flag', 'is_partial_county_reporting', 'excess_purge_anomaly_flag', 'voter_churn_rate', 'sentinel_expected_churn_rate', 'sentinel_churn_anomaly_z', 'sentinel_churn_anomaly_flag'];
const UT_COLUMNS = ['Year', 'State_Abbr', 'snapshot_date', 'is_all_suppressed', 'removal_reason', 'panel_removal_records', 'k_suppressed', 'gold_overlap_guard'];
const ERIC_COLUMNS = ['State_Abbr', 'geo_level', 'Year', 'Month', 'period_granularity', 'period_start_date', 'period_end_date', 'eric_treatment_group', 'eric_membership_status', 'eric_exit_date', 'removed_total', 'removed_nvra_mail_verif'];
const UT_PRIVACY_CLASS_LABELS: Readonly<Record<string, string>> = {
  voters_removed_public: 'public', voters_removed_private: 'private', voters_removed_withheld: 'withheld', voters_removed_at_risk: 'at-risk',
};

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

interface UtahCohortSummary {
  readonly minDate: string;
  readonly maxDate: string;
  readonly visibleByClass: ReadonlyArray<{ readonly label: string; readonly count: number }>;
  readonly hiddenCells: number;
  readonly pooledRows: number;
}

/** Fail-closed k>=11 summary of Utah snapshots grouped by record privacy class (not removal reason). */
export function summarizeUtahCohorts(rows: readonly Row[]): UtahCohortSummary | null {
  if (rows.length === 0) return null;
  const dates: string[] = [];
  const byClass = new Map<string, number>();
  let hiddenCells = 0;
  let pooledRows = 0;

  for (const r of rows) {
    if (str(r.State_Abbr).toUpperCase() !== 'UT' || str(r.gold_overlap_guard) !== UT_OVERLAP_GUARD) continue;
    const isAll = boolVal(r.is_all_suppressed) === true;
    const rawClass = str(r.removal_reason);
    if (boolVal(r.k_suppressed) !== false || isAll || rawClass === 'ALL_SUPPRESSED') {
      hiddenCells += 1;
      if (isAll || rawClass === 'ALL_SUPPRESSED') pooledRows += 1;
      continue;
    }
    const rawCount = cleanNumeric(r.panel_removal_records);
    if (rawCount === null || !Number.isInteger(rawCount) || (rawCount > 0 && rawCount < K_MIN)) {
      hiddenCells += 1;
      continue;
    }
    const label = UT_PRIVACY_CLASS_LABELS[rawClass];
    const dt = str(r.snapshot_date);
    if (!label || !ISO_DATE_RE.test(dt)) continue;
    dates.push(dt);
    byClass.set(label, (byClass.get(label) ?? 0) + rawCount);
  }

  dates.sort();
  if (dates.length === 0 || byClass.size === 0) return null;
  const visibleByClass = [...byClass.entries()].map(([label, count]) => ({ label, count })).sort((a, b) => b.count - a.count);
  return { minDate: dates[0]!, maxDate: dates.at(-1)!, visibleByClass, hiddenCells, pooledRows };
}

function buildUtahNote(summary: UtahCohortSummary | null): string {
  if (!summary) return '';
  const classText = summary.visibleByClass.map((c) => `${n(c.count)} ${c.label}`).join(', ');
  const hiddenNote = summary.hiddenCells > 0
    ? ` ${n(summary.hiddenCells)} ${summary.hiddenCells === 1 ? 'cell is' : 'cells are'} hidden under privacy rules for groups under ${K_MIN}` +
      `${summary.pooledRows > 0 ? ` (including ${countOf(summary.pooledRows, 'pooled row')})` : ''}, never shown as zero.`
    : '';
  const fromLabel = formatYearMonth(summary.minDate), toLabel = formatYearMonth(summary.maxDate);
  const span = fromLabel === toLabel ? fromLabel : `${fromLabel}–${toLabel}`;
  return ` For monthly context, Utah’s ${span} snapshots (${classText}) sort records by privacy class, not removal reason, despite the file’s column name.${hiddenNote} Never add them to Utah’s official monthly removal totals.`;
}

interface CleanCountyChurn {
  readonly abbr: string; readonly fips: string; readonly obs: number; readonly exp: number;
  readonly z: number | null; readonly ratio: number; readonly flagged: boolean; readonly excess2x: boolean;
}

function buildChurnPanel(store: CoreStore, martRows: readonly Row[], utah: UtahCohortSummary | null): DataPanel | null {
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
  const noteParts = [
    'Both rates cover two years of removals, so natural churn is compounded over two years rather than one.',
    'Higher totals can follow delayed address-check cleanups, multi-year backlogs, or duplicate-record cleanups.',
    excludedFlags > 0 ? `${countOf(excludedFlags, 'other flagged county record')} ${excludedFlags === 1 ? 'was' : 'were'} left out because of any known survey error or partial reporting.` : '',
    cleanFlagsNoObs > 0 ? `${countOf(cleanFlagsNoObs, 'flagged county', 'flagged counties')} lacked a usable observed removal rate.` : '',
    cleanFlagsNoExp > 0 ? `${countOf(cleanFlagsNoExp, 'flagged county', 'flagged counties')} lacked a matching expected rate from moves and deaths.` : '',
    cleanFlagsBelow > 0 ? `${countOf(cleanFlagsBelow, 'flagged county', 'flagged counties')} sat at or below ${cleanFlagsBelow === 1 ? 'its' : 'their'} expected rate.` : '',
  ].filter(Boolean);

  return {
    id: 'expected-churn-vs-removals',
    eyebrow: `Federal election survey and Census estimates, ${latestYear}`,
    heading: 'Where did removals sit well above expected natural churn?',
    text:
      `Across ${n(rows.length)} counties in ${placeSpread} with clean two-year counts, the typical county took off about ${(obsMedian * 100).toFixed(1)} voters per 100 registered.` +
      ` Moves and deaths alone account for about ${(expMedian * 100).toFixed(1)} per 100 over two years.` +
      ` ${countOf(highFlagged.length, 'county', 'counties')} stood out well above expected` +
      `${excess2xCount > 0 ? `, including ${countOf(excess2xCount, 'county', 'counties')} above twice that mark` : ''}.` +
      ` Showing the top ${Math.min(MAX_ROWS, highFlagged.length)}.`,
    table: {
      columns: ['County', 'Taken off (2 yrs)', 'Expected from moves & deaths', 'Vs. expected', 'Status'],
      rows: highFlagged.slice(0, MAX_ROWS).map((c) => [
        { text: `${store.countiesByFips.get(c.fips)?.name ?? c.fips}, ${nameOf(store, c.abbr)}`, to: countyPath(c.abbr, c.fips) },
        { text: percent(c.obs, 1), sort: c.obs },
        { text: percent(c.exp, 1), sort: c.exp },
        { text: `${c.ratio.toFixed(1)}×`, sort: c.ratio },
        { text: UNUSUAL },
      ]),
    },
    note: `${noteParts.join(' ')}${buildUtahNote(utah)}`,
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
      ? ` Dropping ${nameOf(store, driver.abbr)} reverses the combined change across states that left.`
      : ` One state drives most of the combined shift: ${nameOf(store, driver.abbr)} accounts for ${(driver.shareOfShift * 100).toFixed(1)}% of the combined yearly change.` +
        ` Without ${nameOf(store, driver.abbr)}, ${otherLabel} averaged ${n(driver.withoutBeforeAnnual)} removals a year before leaving and ${n(driver.withoutAfterAnnual)} after.`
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
    heading: 'What shifted in removals after states left ERIC?',
    text: `Average yearly voters taken off the list before and after ${countOf(exitStates.length, 'state')} left ERIC in ${earliestExitDate?.slice(0, 4) ?? ''}${controlClause}.${driverText}`,
    table: {
      columns: ['State', 'ERIC status', 'Before (per year)', 'After (per year)', 'Change', 'Data tracked'],
      rows: ordered.map((s) => {
        const unit = s.isMonthly ? 'mo' : 'yr';
        return [
          { text: nameOf(store, s.abbr), to: statePath(s.abbr) },
          { text: s.isExit && s.exitDate ? `Left ${formatYearMonth(s.exitDate)}` : 'Stayed in ERIC' },
          { text: n(s.before.annualized), sort: s.before.annualized },
          { text: n(s.after.annualized), sort: s.after.annualized },
          s.pctChange !== null ? { text: formatSignedPct(s.pctChange), sort: s.pctChange } : { text: 'Cannot calculate', missing: true as const },
          { text: `${s.before.count} ${unit} before, ${s.after.count} ${unit} after` },
        ];
      }),
    },
    note: [
      'Counts are raw yearly averages, not rates per registered voter, because not every state publishes matching voter counts here.',
      'These comparisons show what changed after exits, without showing why; state cleanup schedules, roll growth, and 2020 pauses also matter.',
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
  const [martRows, utRows, ericRows] = await Promise.all([
    loadTable(MART3_TABLE, ['Year', 'State_Abbr', 'county_fips_2022', ...MART3_OPTIONAL_COLUMNS], { optionalColumns: MART3_OPTIONAL_COLUMNS }),
    loadTable(UT_COHORTS_TABLE, UT_COLUMNS),
    loadTable(ERIC_PANEL_TABLE, ERIC_COLUMNS),
  ]);
  return [
    buildChurnPanel(store, martRows, summarizeUtahCohorts(utRows)),
    buildEricPanel(store, ericRows),
  ].filter((p): p is DataPanel => p !== null);
}
