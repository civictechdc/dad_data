/**
 * Story 13 topic panel builders:
 * - `/topics/money`: sibling panels for Macoupin County, IL itemized grant receipts and IRS Form 990 / 990-PF funder filings.
 * - `/topics/laws`: CourtListener federal court citations of *Purcell v. Gonzalez* (549 U.S. 1).
 * Pure transforms with DI-injectable optional Parquet loaders; zero global side effects.
 */
import { cleanNumeric } from '../analytics.js';
import { boolVal, normalizeFips, str, type CoreStore } from '../core-store.js';
import { validatedSourceUrl } from '../county-press-kit.js';
import { countOf, yearSpan } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import type { DataPanel } from '../types.js';

export const MACOUPIN_PANEL_ID = 'macoupin-grant-items';
export const FUNDER_FILINGS_PANEL_ID = 'grant-maker-filings';
export const PURCELL_CITATIONS_PANEL_ID = 'purcell-federal-citations';
export const FUNDER_FILINGS_TABLE = 'irs-990-funder-filings-summary';
export const MACOUPIN_GRANT_ITEMS_TABLE = 'macoupin-alliance-grant-items';
export const PURCELL_CITATIONS_TABLE = 'courtlistener-purcell-citations';
const MACOUPIN_STATE = 'IL', MACOUPIN_FIPS = '17117', GT990_SOURCE = 'gt990_open_xml_mirror';
const PURCELL_NAME = 'Purcell v. Gonzalez', RNC_NAME = 'RNC v. DNC';
const PURCELL_URL = 'https://www.courtlistener.com/opinion/145774/purcell-v-gonzalez/';
const MAX_ITEM_BARS = 8, MAX_COURT_ROWS = 10, YEAR_BAR_WINDOW = 10;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

/** Intentionally omits `recipient_irc_section` (shifted XML text in the companion grant-award file). */
export const FUNDER_FILINGS_COLUMNS = [
  'funder_ein', 'funder_name', 'tax_year', 'form_type', 'irs_teos_batch_status',
  'xml_fetch_source', 'xml_verified_ein_match', 'xml_grants_extracted_count',
  'xml_grants_extracted_usd', 'propublica_totrevenue_usd', 'propublica_totfuncexpns_usd',
] as const;
export const MACOUPIN_GRANT_ITEMS_COLUMNS = [
  'State_Abbr', 'county_fips_2022', 'jurisdiction_name', 'grant_program',
  'item_description', 'amount_usd', 'is_summary_total', 'source_url',
] as const;
export const PURCELL_CITATIONS_COLUMNS = [
  'cited_landmark_name', 'cited_cluster_id', 'citing_opinion_id', 'citing_cluster_id',
  'is_purcell_citation', 'Year', 'date_filed', 'federal_circuit', 'court_level',
] as const;

const FEDERAL_LEVELS = new Set(['federal_district', 'federal_appellate', 'scotus', 'federal_special', 'federal_bankruptcy']);
const ORDINALS: Readonly<Record<string, string>> = { '1': '1st', '2': '2nd', '3': '3rd' };
const n = (v: number) => Math.round(v).toLocaleString('en-US');
const usdExact = (v: number) => `$${Math.round(v).toLocaleString('en-US')}`;
const usdCents = (v: number) => `$${v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const usdCompact = (v: number) => (v >= 1_000_000 ? `$${(v / 1_000_000).toFixed(1)} million` : usdExact(v));
const pctWhole = (part: number, total: number) => (total > 0 ? `${Math.round((part / total) * 100)}%` : '0%');
const MISSING_CELL = { text: 'Not recorded', missing: true as const };
const NA_CELL = { text: 'Not applicable', missing: true as const };

/** Rejects blank, numeric-only, tax-code, or markup-like strings in funder names. */
export function isCleanFunderName(raw: unknown): boolean {
  const s = str(raw);
  return s.length >= 3 && !/[<>]/.test(s) && !/^[\d-]+$/.test(s) && !/^(n\/a|none|null|unknown|501\s*\(c\))/i.test(s);
}

const normEin = (raw: unknown): string => {
  const digits = str(raw).replace(/\D/g, '');
  return digits.length === 9 ? digits : '';
};
const formatForm = (raw: unknown) => {
  const s = str(raw).toUpperCase().replace(/\s+/g, '');
  return s === '990PF' ? 'Form 990-PF' : s === '990' ? 'Form 990' : s ? `Form ${str(raw)}` : 'Not recorded';
};
const validYear = (raw: unknown, min = 1990): number | null => {
  const v = cleanNumeric(raw);
  return v !== null && Number.isInteger(v) && v >= min && v <= 2100 ? v : null;
};
const formatMonthYear = (iso: string): string => {
  const m = Number(iso.slice(5, 7));
  return m >= 1 && m <= 12 ? `${MONTHS[m - 1]} ${iso.slice(0, 4)}` : iso;
};
const moneyYearCell = (usd: number | null, year: number | null) =>
  usd === null ? MISSING_CELL : { text: year !== null ? `${usdCompact(usd)} (${year})` : usdCompact(usd), sort: usd };

const circuitBucket = (r: Row): { key: string; label: string } => {
  if (str(r.court_level) === 'scotus') return { key: 'SCOTUS', label: 'Supreme Court' };
  const raw = str(r.federal_circuit).toUpperCase();
  if (raw === 'DC') return { key: raw, label: 'D.C. Circuit' };
  if (raw === 'FED') return { key: raw, label: 'Federal Circuit' };
  if (/^(?:[1-9]|1[01])$/.test(raw)) return { key: raw, label: `${ORDINALS[raw] ?? `${raw}th`} Circuit` };
  return { key: 'OTHER_FED', label: 'Other federal court' };
};

const loadTable = (
  store: CoreStore, loadOptional: OptionalPanelLoader, alias: string, columns: readonly string[],
): Promise<Row[]> =>
  loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias)
    ? Promise.resolve([])
    : loadOptional(alias, [...columns]);

interface DedupFiling {
  ein: string; name: string; year: number; form: string; verified: boolean; completeness: number;
  grantsCount: number | null; grantsUsd: number | null; rev: number | null; exp: number | null;
  fromGt990: boolean; bulkUnavailable: boolean;
}
interface FunderRollup {
  ein: string; name: string; form: string; years: number[]; returns: number;
  grantsCountSum: number; grantsCountSeen: number; grantsUsdSum: number; grantsUsdSeen: number;
  grantsMissingYears: number[]; missingFinanceYears: number[];
  latestRev: { year: number; usd: number } | null;
  latestExp: { year: number; usd: number } | null;
}

function summarizeFunders(rows: readonly Row[]) {
  const byEinYear = new Map<string, DedupFiling>();
  let skippedMalformed = 0;
  let skippedUnverified = 0;
  let duplicateReturns = 0;

  for (const r of rows) {
    const verifiedFlag = boolVal(r.xml_verified_ein_match);
    if (verifiedFlag === false) { skippedUnverified += 1; continue; }
    const ein = normEin(r.funder_ein);
    const name = str(r.funder_name);
    const year = validYear(r.tax_year);
    if (!ein || !isCleanFunderName(name) || year === null) { skippedMalformed += 1; continue; }
    const grantsCount = cleanNumeric(r.xml_grants_extracted_count);
    const grantsUsd = cleanNumeric(r.xml_grants_extracted_usd);
    const rev = cleanNumeric(r.propublica_totrevenue_usd);
    const exp = cleanNumeric(r.propublica_totfuncexpns_usd);
    const candidate: DedupFiling = {
      ein, name, year, form: formatForm(r.form_type), verified: verifiedFlag === true,
      completeness: [grantsCount, grantsUsd, rev, exp].filter((v) => v !== null).length,
      grantsCount, grantsUsd, rev, exp,
      fromGt990: str(r.xml_fetch_source) === GT990_SOURCE,
      bulkUnavailable: str(r.irs_teos_batch_status) === 'batch_unavailable_irs_404',
    };
    const key = `${ein}|${year}`;
    const prev = byEinYear.get(key);
    if (prev) {
      duplicateReturns += 1;
      const beats = (candidate.verified && !prev.verified)
        || (candidate.verified === prev.verified && candidate.completeness >= prev.completeness);
      if (!beats) continue;
    }
    byEinYear.set(key, candidate);
  }

  const byEin = new Map<string, FunderRollup>();
  let totalReturns = 0;
  let gt990Count = 0;
  let bulkUnavailableCount = 0;
  for (const f of byEinYear.values()) {
    totalReturns += 1;
    if (f.fromGt990) gt990Count += 1;
    if (f.bulkUnavailable) bulkUnavailableCount += 1;
    const g = byEin.get(f.ein) ?? {
      ein: f.ein, name: f.name, form: f.form, years: [], returns: 0,
      grantsCountSum: 0, grantsCountSeen: 0, grantsUsdSum: 0, grantsUsdSeen: 0,
      grantsMissingYears: [], missingFinanceYears: [], latestRev: null, latestExp: null,
    };
    if (f.year >= Math.max(0, ...g.years)) { g.name = f.name; g.form = f.form; }
    g.years.push(f.year);
    g.returns += 1;
    if (f.grantsCount !== null) { g.grantsCountSum += f.grantsCount; g.grantsCountSeen += 1; }
    if (f.grantsUsd !== null) { g.grantsUsdSum += f.grantsUsd; g.grantsUsdSeen += 1; }
    if (f.grantsCount === null || f.grantsUsd === null) g.grantsMissingYears.push(f.year);
    if (f.rev !== null && (!g.latestRev || f.year >= g.latestRev.year)) g.latestRev = { year: f.year, usd: f.rev };
    if (f.exp !== null && (!g.latestExp || f.year >= g.latestExp.year)) g.latestExp = { year: f.year, usd: f.exp };
    if (f.rev === null || f.exp === null) g.missingFinanceYears.push(f.year);
    byEin.set(f.ein, g);
  }

  const funders = [...byEin.values()].sort((a, b) => {
    const aVal = a.grantsUsdSeen > 0 ? a.grantsUsdSum : -1;
    const bVal = b.grantsUsdSeen > 0 ? b.grantsUsdSum : -1;
    return bVal - aVal || a.name.localeCompare(b.name);
  });
  return { funders, totalReturns, gt990Count, bulkUnavailableCount, duplicateReturns, skippedMalformed, skippedUnverified };
}

function grantsCell(f: FunderRollup) {
  if (f.grantsUsdSeen === 0) return MISSING_CELL;
  const label = f.grantsCountSeen === 0
    ? usdCompact(f.grantsUsdSum)
    : `${usdCompact(f.grantsUsdSum)} (${countOf(f.grantsCountSum, 'grant')}${f.grantsMissingYears.length > 0 ? ', partial' : ''})`;
  return { text: label, sort: f.grantsUsdSum };
}

const rowItems = (items: readonly { description: string; amount: number }[], total: number): NonNullable<DataPanel['bars']> => {
  const top = items.slice(0, MAX_ITEM_BARS);
  const rest = items.slice(MAX_ITEM_BARS);
  const restSum = rest.reduce((s, x) => s + x.amount, 0);
  const bars = top.map((x) => ({ label: x.description, value: x.amount, formatted: `${usdExact(x.amount)} (${pctWhole(x.amount, total)})` }));
  return rest.length > 0 && restSum > 0 ? [...bars, { label: `Other ${n(rest.length)} smaller itemized purchases`, value: restSum, formatted: `${usdExact(restSum)} (${pctWhole(restSum, total)})` }] : bars;
};

function summarizeMacoupin(rows: readonly Row[], store: CoreStore) {
  const items: Array<{ description: string; amount: number }> = [];
  let summaryTotal: number | null = null;
  let countyName = '';
  let program = '';
  let sourceUrl: string | null = null;
  for (const r of rows) {
    if (str(r.State_Abbr).toUpperCase() !== MACOUPIN_STATE || normalizeFips(r.county_fips_2022) !== MACOUPIN_FIPS) continue;
    const isTotal = boolVal(r.is_summary_total);
    const amount = cleanNumeric(r.amount_usd);
    if (isTotal === null || amount === null || amount <= 0) continue;
    countyName ||= str(r.jurisdiction_name);
    program ||= str(r.grant_program);
    sourceUrl ??= validatedSourceUrl(str(r.source_url));
    if (isTotal) summaryTotal = amount;
    else if (str(r.item_description)) items.push({ description: str(r.item_description), amount });
  }
  if (items.length === 0) return null;
  items.sort((a, b) => b.amount - a.amount || a.description.localeCompare(b.description));
  const itemSum = items.reduce((s, x) => s + x.amount, 0);
  return {
    items, itemSum, summaryTotal, bars: rowItems(items, itemSum), sourceUrl,
    stateName: store.statesByAbbr.get(MACOUPIN_STATE)?.name ?? 'Illinois',
    countyName: countyName || 'Macoupin County', program: program || 'U.S. Alliance for Election Excellence',
  };
}

/** Builds two sibling `/topics/money` panels: Macoupin County receipts and IRS Form 990 funder filings. */
export async function buildGrantReceiptsPanels(
  store: CoreStore,
  loadOptional: OptionalPanelLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const [filingRows, macoupinRows] = await Promise.all([
    loadTable(store, loadOptional, FUNDER_FILINGS_TABLE, FUNDER_FILINGS_COLUMNS),
    loadTable(store, loadOptional, MACOUPIN_GRANT_ITEMS_TABLE, MACOUPIN_GRANT_ITEMS_COLUMNS),
  ]);
  const panels: DataPanel[] = [];
  const macoupin = summarizeMacoupin(macoupinRows, store);
  if (macoupin) {
    const check = macoupin.summaryTotal === null ? ''
      : Math.abs(macoupin.itemSum - macoupin.summaryTotal) < 0.01
        ? ` The ${n(macoupin.items.length)} items match the county’s reported ${usdCents(macoupin.summaryTotal)} total, with the summary row excluded.`
        : ` The ${n(macoupin.items.length)} items sum to ${usdCents(macoupin.itemSum)}, while the excluded summary row lists ${usdCents(macoupin.summaryTotal)}.`;
    panels.push({
      id: MACOUPIN_PANEL_ID,
      eyebrow: `${macoupin.countyName}, ${macoupin.stateName}`,
      heading: 'What did one county buy with its election grant?',
      text: `${macoupin.countyName}, ${macoupin.stateName} published ${usdCents(macoupin.itemSum)} in itemized purchases across ${n(macoupin.items.length)} items from its ${macoupin.program} grant. This is one county’s record, not a national breakdown of all private grants.`,
      bars: macoupin.bars,
      note: `Scope: ${macoupin.countyName}, ${macoupin.stateName} is a single county and a single grant — not typical of all private election grants.${check}`,
      link: { label: 'Open Macoupin County’s itemized grant table', to: `/data/${MACOUPIN_GRANT_ITEMS_TABLE}` },
      ...(macoupin.sourceUrl ? { source: { label: 'Macoupin County open-data source', href: macoupin.sourceUrl } } : {}),
    });
  }

  const filings = summarizeFunders(filingRows);
  const yearsText = (fs: readonly FunderRollup[], pick: (f: FunderRollup) => number[]) =>
    fs.filter((f) => pick(f).length > 0).map((f) => `${f.name} (${[...pick(f)].sort((a, b) => a - b).join(', ')})`).join('; ');
  if (filings.funders.length > 0) {
    const pfNames = filings.funders.filter((f) => f.form === 'Form 990-PF').map((f) => f.name);
    const missingFinance = yearsText(filings.funders, (f) => f.missingFinanceYears);
    const missingGrants = yearsText(filings.funders, (f) => f.grantsMissingYears);
    const sourceLine = filings.gt990Count === filings.totalReturns
      ? `All ${n(filings.totalReturns)} filings come from GivingTuesday’s public copy of Internal Revenue Service (IRS) filings`
      : filings.gt990Count > 0 ? `${n(filings.gt990Count)} of ${n(filings.totalReturns)} filings come from GivingTuesday’s public copy of Internal Revenue Service (IRS) filings`
        : `${n(filings.totalReturns)} filings from Internal Revenue Service (IRS) tax records`;
    const notes = [
      'Numbers in parentheses after tax years show how many annual returns are included. Grant-maker totals cover each nonprofit as a whole, not only election work. The grants column sums all listed recipients (public offices and nonprofits) across those years, so it is higher than the government-only table above.',
      pfNames.length > 0 ? `Public charities file Form 990; private foundations (${pfNames.join(', ')}) file Form 990-PF. Democracy Fund also funds journalism and civic projects.` : 'Democracy Fund also funds journalism and civic projects.',
      `${sourceLine}${filings.bulkUnavailableCount > 0 ? `, and ${n(filings.bulkUnavailableCount)} could not be downloaded from the IRS bulk archive.` : '.'}`,
      missingFinance ? `ProPublica financial totals are incomplete or not yet listed for ${missingFinance}, so each organization’s latest recorded revenue and spending appear with their tax year.` : '',
      missingGrants ? `Grant counts or dollar amounts are missing on some returns for ${missingGrants}.` : '',
      filings.duplicateReturns > 0 ? `${countOf(filings.duplicateReturns, 'duplicate return')} sharing the same organization and tax year left out.` : '',
      filings.skippedUnverified > 0 ? `${countOf(filings.skippedUnverified, 'return')} left out because the tax ID did not match.` : '',
      filings.skippedMalformed > 0 ? `${countOf(filings.skippedMalformed, 'row')} left out due to missing or invalid organization, tax ID, or year fields.` : '',
    ].filter(Boolean);
    panels.push({
      id: FUNDER_FILINGS_PANEL_ID, eyebrow: 'Internal Revenue Service (IRS) tax filings',
      heading: 'What do the four election grant makers report on their tax returns?',
      text: `Summary of ${n(filings.totalReturns)} annual returns filed by ${countOf(filings.funders.length, 'grant maker')}, showing each organization’s full budget rather than grants to public offices alone.`,
      table: {
        columns: ['Organization', 'Tax years', 'Grants listed (all years)', 'Latest revenue', 'Latest spending'],
        rows: filings.funders.map((f) => [
          { text: f.name }, { text: `${yearSpan(f.years)} (${n(f.returns)})`, sort: Math.max(...f.years) },
          grantsCell(f), moneyYearCell(f.latestRev?.usd ?? null, f.latestRev?.year ?? null), moneyYearCell(f.latestExp?.usd ?? null, f.latestExp?.year ?? null),
        ]),
      },
      note: notes.join(' '),
      link: { label: 'Open the grant-maker tax-return table', to: `/data/${FUNDER_FILINGS_TABLE}` },
    });
  }
  return panels;
}

/** Builds the `/topics/laws` panel tracking federal court citations of *Purcell v. Gonzalez* (549 U.S. 1). */
export async function buildPurcellCitationsPanel(
  store: CoreStore,
  loadOptional: OptionalPanelLoader = loadOptionalParquetTable,
): Promise<DataPanel | null> {
  const rows = await loadTable(store, loadOptional, PURCELL_CITATIONS_TABLE, PURCELL_CITATIONS_COLUMNS);
  if (rows.length === 0) return null;

  const casesByKey = new Map<string, { year: number; date: string; month: string; level: string; circuitKey: string; circuitLabel: string }>();
  const rncFedKeys = new Set<string>();
  const nonFedKeys = new Set<string>();
  const orphanKeys = new Set<string>();
  let selfCitations = 0;
  let undatedFederal = 0;

  for (const r of rows) {
    if (boolVal(r.is_purcell_citation) !== true) continue;
    const citedCluster = str(r.cited_cluster_id);
    const citingCluster = str(r.citing_cluster_id);
    const key = citingCluster || (str(r.citing_opinion_id) ? `op:${str(r.citing_opinion_id)}` : '');
    if (!key) continue;
    if (citedCluster && citingCluster && citedCluster === citingCluster) { selfCitations += 1; continue; }
    const landmark = str(r.cited_landmark_name);
    const level = str(r.court_level);
    const date = str(r.date_filed);
    if (!citingCluster && !date && level === 'other') { if (landmark === PURCELL_NAME) orphanKeys.add(key); continue; }
    if (!FEDERAL_LEVELS.has(level)) { if (landmark === PURCELL_NAME) nonFedKeys.add(key); continue; }
    const year = validYear(r.Year, 2006);
    const month = ISO_DATE_RE.test(date) ? date.slice(5, 7) : '';
    if (year === null || !month || Number(month) < 1 || Number(month) > 12) { if (landmark === PURCELL_NAME) undatedFederal += 1; continue; }
    if (landmark === RNC_NAME) { rncFedKeys.add(key); continue; }
    if (landmark !== PURCELL_NAME) continue;
    const prev = casesByKey.get(key);
    if (!prev || date < prev.date) { const c = circuitBucket(r); casesByKey.set(key, { year, date, month, level, circuitKey: c.key, circuitLabel: c.label }); }
  }

  const cases = [...casesByKey.values()];
  if (cases.length === 0) return null;
  const rncOnly = [...rncFedKeys].filter((k) => !casesByKey.has(k)).length;
  const byYear = new Map<number, number>();
  type CourtGroup = { key: string; label: string; district: number; appellate: number; special: number; scotus: number; total: number; sepOct: number; latest: string };
  const byCircuit = new Map<string, CourtGroup>();
  let evenYears = 0, sepOct = 0, specialTotal = 0;
  let minDate = cases[0]!.date, maxDate = cases[0]!.date;
  for (const c of cases) {
    byYear.set(c.year, (byYear.get(c.year) ?? 0) + 1);
    if (c.year % 2 === 0) evenYears += 1;
    const late = c.month === '09' || c.month === '10';
    if (late) sepOct += 1;
    if (c.date < minDate) minDate = c.date;
    if (c.date > maxDate) maxDate = c.date;
    const g = byCircuit.get(c.circuitKey) ?? { key: c.circuitKey, label: c.circuitLabel, district: 0, appellate: 0, special: 0, scotus: 0, total: 0, sepOct: 0, latest: c.date };
    if (c.level === 'scotus') g.scotus += 1; else if (c.level === 'federal_appellate') g.appellate += 1; else if (c.level === 'federal_district') g.district += 1; else { g.special += 1; specialTotal += 1; }
    g.total += 1; if (late) g.sepOct += 1; if (c.date > g.latest) g.latest = c.date;
    byCircuit.set(c.circuitKey, g);
  }
  const maxYear = Number(maxDate.slice(0, 4)), startBarYear = Math.max(2006, maxYear - YEAR_BAR_WINDOW + 1);
  const bars = Array.from({ length: maxYear - startBarYear + 1 }, (_, i) => ({ label: String(startBarYear + i), value: byYear.get(startBarYear + i) ?? 0, formatted: countOf(byYear.get(startBarYear + i) ?? 0, 'case') }));
  const earlier = cases.filter((c) => c.year < startBarYear).length;
  const sorted = [...byCircuit.values()].sort((a, b) => b.total - a.total || a.label.localeCompare(b.label));
  const topRows = sorted.length > MAX_COURT_ROWS ? sorted.slice(0, MAX_COURT_ROWS - 1) : sorted;
  const restRows = sorted.length > MAX_COURT_ROWS ? sorted.slice(MAX_COURT_ROWS - 1) : [];
  const rowOf = (g: CourtGroup) => [
    { text: g.label }, g.key === 'SCOTUS' ? NA_CELL : { text: n(g.district), sort: g.district }, g.key === 'SCOTUS' ? NA_CELL : { text: n(g.appellate), sort: g.appellate },
    { text: n(g.total), sort: g.total }, { text: n(g.sepOct), sort: g.sepOct }, { text: g.latest },
  ];
  const tableRows = topRows.map(rowOf);
  let restNote = '';
  if (restRows.length > 0) {
    const sum = (pick: (g: CourtGroup) => number) => restRows.reduce((s, g) => s + pick(g), 0);
    const label = restRows.some((g) => g.key === 'SCOTUS') ? `Other ${n(restRows.length)} federal courts` : `Other ${n(restRows.length)} federal circuits`;
    const latest = restRows.reduce((m, g) => (g.latest > m ? g.latest : m), restRows[0]!.latest);
    tableRows.push(rowOf({ key: 'REST', label, district: sum((g) => g.district), appellate: sum((g) => g.appellate), special: sum((g) => g.special), scotus: sum((g) => g.scotus), total: sum((g) => g.total), sepOct: sum((g) => g.sepOct), latest }));
    restNote = `${label} combines ${restRows.map((g) => `${g.label} (${n(g.total)})`).join(', ')}.`;
  }
  const exclusions = [
    nonFedKeys.size > 0 ? countOf(nonFedKeys.size, 'state or territorial court case') : '',
    orphanKeys.size > 0 ? `${countOf(orphanKeys.size, 'unmatched record')} missing court and date` : '',
    rncOnly > 0 ? `${countOf(rncOnly, 'federal case')} citing Republican National Committee v. Democratic National Committee (2020) alone` : '',
    selfCitations > 0 ? countOf(selfCitations, 'self-citation') : '',
    undatedFederal > 0 ? `${countOf(undatedFederal, 'federal record')} missing a date` : '',
  ].filter(Boolean);

  return {
    id: PURCELL_CITATIONS_PANEL_ID,
    eyebrow: `CourtListener citations, ${minDate.slice(0, 4)}–${maxDate.slice(0, 4)}`,
    heading: 'How often do federal courts cite Purcell v. Gonzalez?',
    text: `Federal courts cited Purcell v. Gonzalez (549 U.S. 1) — the 2006 Supreme Court ruling warning courts not to change election rules shortly before voting — in ${countOf(cases.length, 'case')} from ${formatMonthYear(minDate)} through ${formatMonthYear(maxDate)}. ${pctWhole(evenYears, cases.length)} landed in even-numbered general-election years, and ${pctWhole(sepOct, cases.length)} were filed in September or October. Unlike the emergency-order table above, this covers full opinions and orders across trial courts, appeals courts, and the Supreme Court.`,
    bars,
    table: { columns: ['Court', 'Trial courts', 'Appeals courts', 'Total cases', 'Sept–Oct', 'Latest filing'], rows: tableRows },
    note: [
      'A citation shows only that a court mentioned Purcell v. Gonzalez, not whether it agreed or granted or denied a late change. CourtListener is not a complete record of every federal election injunction or emergency order; unpublished district-court orders and unsigned emergency orders can be missing, and automated lists can include incidental mentions or non-election rulings.',
      `Counted once per decision (so a majority opinion and dissent count as one) from ${formatMonthYear(minDate)} through ${formatMonthYear(maxDate)}, so partial year ${maxYear} looks smaller.`,
      earlier > 0 ? `Earlier years before ${startBarYear} add ${countOf(earlier, 'more federal case')}.` : '',
      specialTotal > 0 ? `Total cases includes ${countOf(specialTotal, 'special or bankruptcy federal court case')}.` : '',
      restNote,
      exclusions.length > 0 ? `Excluded: ${exclusions.join('; ')}.` : '',
    ].filter(Boolean).join(' '),
    link: { label: 'Open the full citation table', to: `/data/${PURCELL_CITATIONS_TABLE}` },
    source: { label: 'Read Purcell v. Gonzalez on CourtListener', href: PURCELL_URL },
  };
}
