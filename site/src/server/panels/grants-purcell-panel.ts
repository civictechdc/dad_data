/**
 * Story 13 topic panel builders:
 * - `/topics/money`: IRS Form 990 / 990-PF funder filings + Macoupin County, IL itemized grant receipts.
 * - `/topics/laws`: CourtListener federal court citations of *Purcell v. Gonzalez* (549 U.S. 1).
 * Pure transforms with DI-injectable optional Parquet loaders; zero global side effects.
 */
import { cleanNumeric } from '../analytics.js';
import { boolVal, str, type CoreStore } from '../core-store.js';
import { validatedSourceUrl } from '../county-press-kit.js';
import { countOf, yearSpan } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import type { DataPanel } from '../types.js';

export const GRANT_RECEIPTS_PANEL_ID = 'grant-receipts-filings';
export const PURCELL_CITATIONS_PANEL_ID = 'purcell-federal-citations';
export const FUNDER_FILINGS_TABLE = 'irs-990-funder-filings-summary';
export const MACOUPIN_GRANT_ITEMS_TABLE = 'macoupin-alliance-grant-items';
export const PURCELL_CITATIONS_TABLE = 'courtlistener-purcell-citations';

const PURCELL_NAME = 'Purcell v. Gonzalez';
const RNC_NAME = 'RNC v. DNC';
const PURCELL_URL = 'https://www.courtlistener.com/opinion/145774/purcell-v-gonzalez/';
const MAX_ITEM_BARS = 8;
const YEAR_BAR_WINDOW = 10;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

/** Intentionally omits `recipient_irc_section` (13 XML-shifted rows in `irs-990-election-grants-2021-2025`). */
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

const FEDERAL_LEVELS = new Set([
  'federal_district', 'federal_appellate', 'scotus', 'federal_special', 'federal_bankruptcy',
]);
const ORDINALS: Readonly<Record<string, string>> = { '1': '1st', '2': '2nd', '3': '3rd' };
const n = (v: number) => Math.round(v).toLocaleString('en-US');
const usdExact = (v: number) => `$${Math.round(v).toLocaleString('en-US')}`;
const usdCents = (v: number) => `$${v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const usdCompact = (v: number) => (v >= 1_000_000 ? `$${(v / 1_000_000).toFixed(1)} million` : usdExact(v));
const pctWhole = (part: number, total: number) => (total > 0 ? `${Math.round((part / total) * 100)}%` : '0%');
const MISSING_CELL = { text: 'Not recorded', missing: true as const };

/** Rejects blank, numeric-only, IRC-code, or XML-like strings in funder names. */
export function isCleanFunderName(raw: unknown): boolean {
  const s = str(raw);
  return s.length >= 3 && !/[<>]/.test(s) && !/^[\d-]+$/.test(s) && !/^(n\/a|none|null|unknown|501\s*\(c\))/i.test(s);
}

const formatForm = (raw: unknown) => {
  const s = str(raw).toUpperCase().replace(/\s+/g, '');
  return s === '990PF' ? 'Form 990-PF' : s === '990' ? 'Form 990' : s ? `Form ${str(raw)}` : 'Not recorded';
};
const validYear = (raw: unknown, min = 1990): number | null => {
  const v = cleanNumeric(raw);
  return v !== null && Number.isInteger(v) && v >= min && v <= 2100 ? v : null;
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

interface FunderRollup {
  name: string; form: string; years: number[]; returns: number;
  grantsCount: number; grantsUsd: number;
  latestRev: { year: number; usd: number } | null;
  latestExp: { year: number; usd: number } | null;
  missingFinanceYears: number[]; irs404Count: number;
}

function summarizeFunders(rows: readonly Row[]) {
  const map = new Map<string, FunderRollup>();
  let skippedMalformed = 0;
  let totalReturns = 0;
  let totalIrs404 = 0;
  for (const r of rows) {
    const name = str(r.funder_name);
    const year = validYear(r.tax_year);
    if (!isCleanFunderName(name) || year === null) {
      skippedMalformed += 1;
      continue;
    }
    const g = map.get(name) ?? {
      name, form: formatForm(r.form_type), years: [], returns: 0, grantsCount: 0, grantsUsd: 0,
      latestRev: null, latestExp: null, missingFinanceYears: [], irs404Count: 0,
    };
    g.years.push(year);
    g.returns += 1;
    totalReturns += 1;
    g.grantsCount += cleanNumeric(r.xml_grants_extracted_count) ?? 0;
    g.grantsUsd += cleanNumeric(r.xml_grants_extracted_usd) ?? 0;
    const rev = cleanNumeric(r.propublica_totrevenue_usd);
    const exp = cleanNumeric(r.propublica_totfuncexpns_usd);
    if (rev !== null && (!g.latestRev || year >= g.latestRev.year)) g.latestRev = { year, usd: rev };
    if (exp !== null && (!g.latestExp || year >= g.latestExp.year)) g.latestExp = { year, usd: exp };
    if (rev === null && exp === null) g.missingFinanceYears.push(year);
    if (str(r.irs_teos_batch_status) === 'batch_unavailable_irs_404') {
      g.irs404Count += 1;
      totalIrs404 += 1;
    }
    map.set(name, g);
  }
  return {
    funders: [...map.values()].sort((a, b) => b.grantsUsd - a.grantsUsd || a.name.localeCompare(b.name)),
    skippedMalformed, totalReturns, totalIrs404,
  };
}

function summarizeMacoupin(rows: readonly Row[]) {
  const items: Array<{ description: string; amount: number }> = [];
  let summaryTotal: number | null = null;
  let countyName = '';
  let program = '';
  let sourceUrl: string | null = null;
  for (const r of rows) {
    const isTotal = boolVal(r.is_summary_total);
    const amount = cleanNumeric(r.amount_usd);
    if (isTotal === null || amount === null || amount <= 0) continue;
    countyName ||= str(r.jurisdiction_name);
    program ||= str(r.grant_program);
    sourceUrl ??= validatedSourceUrl(str(r.source_url));
    if (isTotal) {
      summaryTotal = amount;
    } else {
      const description = str(r.item_description);
      if (description) items.push({ description, amount });
    }
  }
  if (items.length === 0) return null;
  items.sort((a, b) => b.amount - a.amount || a.description.localeCompare(b.description));
  const itemSum = items.reduce((s, x) => s + x.amount, 0);
  const top = items.slice(0, MAX_ITEM_BARS);
  const rest = items.slice(MAX_ITEM_BARS);
  const restSum = rest.reduce((s, x) => s + x.amount, 0);
  const bars: NonNullable<DataPanel['bars']> = top.map((x) => ({
    label: x.description, value: x.amount, formatted: `${usdExact(x.amount)} (${pctWhole(x.amount, itemSum)})`,
  }));
  if (rest.length > 0 && restSum > 0) {
    bars.push({
      label: `Other ${n(rest.length)} smaller itemized purchases`,
      value: restSum,
      formatted: `${usdExact(restSum)} (${pctWhole(restSum, itemSum)})`,
    });
  }
  return {
    items, itemSum, summaryTotal, bars, sourceUrl,
    countyName: countyName || 'Macoupin County',
    program: program || 'U.S. Alliance for Election Excellence',
  };
}

const loadTable = (
  store: CoreStore, loadOptional: OptionalPanelLoader, alias: string, columns: readonly string[],
): Promise<Row[]> =>
  loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias)
    ? Promise.resolve([])
    : loadOptional(alias, [...columns]);

/** Builds the `/topics/money` panel pairing IRS Form 990 funder filings with Macoupin County, IL line-item receipts. */
export async function buildGrantReceiptsPanel(
  store: CoreStore,
  loadOptional: OptionalPanelLoader = loadOptionalParquetTable,
): Promise<DataPanel | null> {
  const [filingRows, macoupinRows] = await Promise.all([
    loadTable(store, loadOptional, FUNDER_FILINGS_TABLE, FUNDER_FILINGS_COLUMNS),
    loadTable(store, loadOptional, MACOUPIN_GRANT_ITEMS_TABLE, MACOUPIN_GRANT_ITEMS_COLUMNS),
  ]);
  const filings = summarizeFunders(filingRows);
  const macoupin = summarizeMacoupin(macoupinRows);
  if (filings.funders.length === 0 && !macoupin) return null;
  const missingYears = filings.funders
    .filter((f) => f.missingFinanceYears.length > 0)
    .map((f) => `${f.name} (${[...f.missingFinanceYears].sort((a, b) => a - b).join(', ')})`);
  const text: string[] = [];
  if (filings.funders.length > 0) text.push(`Summary of ${n(filings.totalReturns)} tax returns filed by ${countOf(filings.funders.length, 'grant maker')}, covering each group’s full budget rather than grants to public offices alone.`);
  if (macoupin) text.push(`The bars show one county’s itemized grant record: ${macoupin.countyName}, Illinois (${usdCents(macoupin.itemSum)} across ${n(macoupin.items.length)} items from the ${macoupin.program}). This is one county’s record, not a national breakdown of all private grants.`);
  const notes: string[] = [];
  if (macoupin) {
    const check = macoupin.summaryTotal === null ? ''
      : Math.abs(macoupin.itemSum - macoupin.summaryTotal) < 0.01
        ? ` The ${n(macoupin.items.length)} items match the county’s reported ${usdCents(macoupin.summaryTotal)} total, with the summary row excluded.`
        : ` The ${n(macoupin.items.length)} items sum to ${usdCents(macoupin.itemSum)}, while the excluded summary row lists ${usdCents(macoupin.summaryTotal)}.`;
    notes.push(`Scope: ${macoupin.countyName}, Illinois is a single county and a single grant — not typical of all private election grants.${check}`);
  }
  if (filings.funders.length > 0) {
    notes.push('Grant-maker totals cover each nonprofit as a whole, not only election work. Democracy Fund also funds journalism and civic projects. The grants column counts all listed recipients (public offices and nonprofits), so it exceeds the government-only table above.');
    if (missingYears.length > 0) notes.push(`ProPublica financial totals are not yet listed for ${missingYears.join('; ')}, so earlier recorded years are shown with their year.`);
    if (filings.totalIrs404 > 0) notes.push(`${n(filings.totalIrs404)} of ${n(filings.totalReturns)} returns returned 404 from the IRS batch archive and came from the open XML mirror instead.`);
    if (filings.skippedMalformed > 0) notes.push(`${countOf(filings.skippedMalformed, 'row')} left out due to missing or invalid funder or year fields.`);
    notes.push('Corrupted recipient IRS-section text in the separate grant-award file is excluded here.');
  }

  return {
    id: GRANT_RECEIPTS_PANEL_ID,
    eyebrow: macoupin && filings.funders.length > 0 ? 'IRS Form 990 filings & one county’s receipts' : macoupin ? `${macoupin.countyName}, Illinois` : 'IRS Form 990 filings',
    heading: macoupin && filings.funders.length > 0
      ? 'What do grant makers file, and what did one county buy?'
      : macoupin ? `What did ${macoupin.countyName}, Illinois buy with its election grant?` : 'What do the four election grant makers report on their tax returns?',
    text: text.join(' '),
    ...(macoupin ? { bars: macoupin.bars } : {}),
    ...(filings.funders.length > 0 ? {
      table: {
        columns: ['Organization', 'Form', 'Tax years', 'Returns', 'Grants listed (all recipients)', 'Latest recorded revenue', 'Latest recorded spending', 'IRS batch 404'],
        rows: filings.funders.map((f) => [
          { text: f.name }, { text: f.form },
          { text: yearSpan(f.years), sort: Math.max(...f.years) },
          { text: n(f.returns), sort: f.returns },
          { text: `${usdCompact(f.grantsUsd)} (${countOf(f.grantsCount, 'grant')})`, sort: f.grantsUsd },
          moneyYearCell(f.latestRev?.usd ?? null, f.latestRev?.year ?? null),
          moneyYearCell(f.latestExp?.usd ?? null, f.latestExp?.year ?? null),
          { text: f.irs404Count > 0 ? `${n(f.irs404Count)} via mirror` : 'None', sort: f.irs404Count },
        ]),
      },
    } : {}),
    note: notes.join(' '),
    link: macoupin
      ? { label: 'Open Macoupin County’s itemized grant table', to: `/data/${MACOUPIN_GRANT_ITEMS_TABLE}` }
      : { label: 'Open the grant-maker tax-return table', to: `/data/${FUNDER_FILINGS_TABLE}` },
    ...(macoupin?.sourceUrl ? { source: { label: 'Macoupin County open-data source', href: macoupin.sourceUrl } } : {}),
  };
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
  let selfCitations = 0;
  let undatedFederal = 0;

  for (const r of rows) {
    if (boolVal(r.is_purcell_citation) !== true) continue;
    const citedCluster = str(r.cited_cluster_id);
    const citingCluster = str(r.citing_cluster_id);
    const key = citingCluster || (str(r.citing_opinion_id) ? `op:${str(r.citing_opinion_id)}` : '');
    if (!key) continue;
    if (citedCluster && citingCluster && citedCluster === citingCluster) { selfCitations += 1; continue; }
    const level = str(r.court_level);
    const landmark = str(r.cited_landmark_name);
    if (!FEDERAL_LEVELS.has(level)) { if (landmark === PURCELL_NAME) nonFedKeys.add(key); continue; }
    const date = str(r.date_filed);
    const year = validYear(r.Year, 2006);
    const month = ISO_DATE_RE.test(date) ? date.slice(5, 7) : '';
    if (year === null || !month || Number(month) < 1 || Number(month) > 12) {
      if (landmark === PURCELL_NAME) undatedFederal += 1;
      continue;
    }
    if (landmark === RNC_NAME) { rncFedKeys.add(key); continue; }
    if (landmark !== PURCELL_NAME) continue;
    const prev = casesByKey.get(key);
    if (!prev || date < prev.date) {
      const c = circuitBucket(r);
      casesByKey.set(key, { year, date, month, level, circuitKey: c.key, circuitLabel: c.label });
    }
  }

  const cases = [...casesByKey.values()];
  if (cases.length === 0) return null;

  const rncOnly = [...rncFedKeys].filter((k) => !casesByKey.has(k)).length;
  const byYear = new Map<number, number>();
  const byCircuit = new Map<string, { label: string; district: number; appellate: number; scotus: number; total: number; sepOct: number; latest: string }>();
  let evenYears = 0;
  let sepOct = 0;
  let minDate = cases[0]!.date;
  let maxDate = cases[0]!.date;
  for (const c of cases) {
    byYear.set(c.year, (byYear.get(c.year) ?? 0) + 1);
    if (c.year % 2 === 0) evenYears += 1;
    const late = c.month === '09' || c.month === '10';
    if (late) sepOct += 1;
    if (c.date < minDate) minDate = c.date;
    if (c.date > maxDate) maxDate = c.date;
    const g = byCircuit.get(c.circuitKey) ?? { label: c.circuitLabel, district: 0, appellate: 0, scotus: 0, total: 0, sepOct: 0, latest: c.date };
    if (c.level === 'scotus') g.scotus += 1;
    else if (c.level === 'federal_appellate') g.appellate += 1;
    else g.district += 1;
    g.total += 1;
    if (late) g.sepOct += 1;
    if (c.date > g.latest) g.latest = c.date;
    byCircuit.set(c.circuitKey, g);
  }

  const maxYear = Number(maxDate.slice(0, 4));
  const startBarYear = Math.max(2006, maxYear - YEAR_BAR_WINDOW + 1);
  const bars = Array.from({ length: maxYear - startBarYear + 1 }, (_, i) => {
    const count = byYear.get(startBarYear + i) ?? 0;
    return { label: String(startBarYear + i), value: count, formatted: countOf(count, 'case') };
  });
  const earlier = cases.filter((c) => c.year < startBarYear).length;
  const circuits = [...byCircuit.values()].sort((a, b) => b.total - a.total || a.label.localeCompare(b.label));
  const exclusions = [
    nonFedKeys.size > 0 ? countOf(nonFedKeys.size, 'state-court or other non-federal case') : '',
    rncOnly > 0 ? `${countOf(rncOnly, 'federal case')} citing RNC v. DNC alone` : '',
    selfCitations > 0 ? countOf(selfCitations, 'self-citation') : '',
    undatedFederal > 0 ? `${countOf(undatedFederal, 'federal record')} missing a date` : '',
  ].filter(Boolean);

  return {
    id: PURCELL_CITATIONS_PANEL_ID,
    eyebrow: `CourtListener citations, ${minDate.slice(0, 4)}–${maxDate.slice(0, 4)}`,
    heading: 'How often do federal courts cite Purcell v. Gonzalez?',
    text: `Federal courts cited Purcell v. Gonzalez (549 U.S. 1) in ${countOf(cases.length, 'case')} from ${minDate} through ${maxDate}. ${pctWhole(evenYears, cases.length)} landed in even-numbered general-election years, and ${pctWhole(sepOct, cases.length)} were filed in September or October. Unlike the Supreme Court emergency-order table above, this covers full opinions and orders across trial courts, appeals courts, and the Supreme Court.`,
    bars,
    table: {
      columns: ['Court', 'Trial courts', 'Appeals courts', 'Supreme Court', 'Total cases', 'Sept–Oct', 'Latest filing'],
      rows: circuits.map((g) => [
        { text: g.label },
        { text: n(g.district), sort: g.district }, { text: n(g.appellate), sort: g.appellate },
        { text: n(g.scotus), sort: g.scotus }, { text: n(g.total), sort: g.total },
        { text: n(g.sepOct), sort: g.sepOct }, { text: g.latest },
      ]),
    },
    note: [
      'A citation shows only that a court mentioned Purcell v. Gonzalez. It does not show whether the court agreed with it, or granted or denied a late rule change. Automated citation lists from CourtListener can include incidental mentions or non-election rulings.',
      `Counted once per case cluster across ${minDate} through ${maxDate}, so partial year ${maxYear} looks smaller.`,
      earlier > 0 ? `Earlier years before ${startBarYear} add ${countOf(earlier, 'more federal case')}.` : '',
      exclusions.length > 0 ? `Excluded: ${exclusions.join('; ')}.` : '',
    ].filter(Boolean).join(' '),
    link: { label: 'Open the full citation table', to: `/data/${PURCELL_CITATIONS_TABLE}` },
    source: { label: 'Read Purcell v. Gonzalez on CourtListener', href: PURCELL_URL },
  };
}
