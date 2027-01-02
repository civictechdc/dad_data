/**
 * Deep mail-ballot rejection panels for `/topics/mail-voting` (Story 9):
 *   1. `mail-signature-history-vs-late`: balanced-panel signature rejections (2010–2022),
 *      Washington signature vs. late-arrival contrast, and 4-state recent return snapshots.
 *   2. `mail-precinct-spread-and-usps-tail`: within-county precinct rejection spread across
 *      validated selected counties (2016–2024) and U.S. Postal Service district late-tail variance.
 *
 * Excludes surname-guessed race breakdowns, UCS 2024 racial share columns (>100% errors),
 * static `all_cures_count` repeats, Rule-3 inconsistent UCS county-years (0–1 vs. 0–100 scale
 * mismatches and incomplete zero-heavy filings), and legacy 12-district postal rows.
 */
import { countyPath } from '../../places.js';
import { cleanNumeric, computeQuantiles, formatMeasureValue } from '../analytics.js';
import { is50StateOrDc, normalizeFips, str, type CoreStore } from '../core-store.js';
import { countOf, countStates, joinWords, yearSpan } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { TrendView } from '../survey-series.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import type { DataPanel } from '../types.js';

const MIN_CANONICAL_PRECINCTS = 10;
const MIN_POST_REORG_DISTRICTS = 40;
const MAX_DISPLAY_COUNTIES = 10;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const PLAIN_MONTHS = ['Jan.', 'Feb.', 'Mar.', 'Apr.', 'May', 'June', 'July', 'Aug.', 'Sept.', 'Oct.', 'Nov.', 'Dec.'];
const n = (v: number) => Math.round(v).toLocaleString('en-US');
const pct = (v: number) => formatMeasureValue(v, 'percent');
const statePath = (abbr: string) => `/places/${abbr.toLowerCase()}`;
const stateName = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
const rawNum = (v: unknown) => cleanNumeric(v, { allowNegative: true });

function cleanCountyLabel(raw: string, abbr: string, fips: string, store: CoreStore): string {
  const fullState = stateName(store, abbr);
  const known = store.countiesByFips.get(fips)?.name;
  if (known) return `${known}, ${fullState}`;
  const base = raw.replace(/,\s*[A-Z]{2}$/, '').replace(/\s+County$/i, '').trim() || fips;
  const titled = base === base.toUpperCase() ? base.toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase()) : base;
  return `${titled}, ${fullState}`;
}

function formatQuarterWindow(start: string, end: string, fallback: string): string {
  const m1 = /^(\d{4})-(\d{2})/.exec(start);
  const m2 = /^(\d{4})-(\d{2})/.exec(end);
  if (!m1 || !m2) return fallback;
  const [y1, mo1, mo2] = [Number(m1[1]), Number(m1[2]), Number(m2[2])];
  if (!MONTHS[mo1 - 1] || !MONTHS[mo2 - 1]) return fallback;
  const base = `${MONTHS[mo1 - 1]}–${MONTHS[mo2 - 1]} ${y1}`;
  return mo1 === 10 && y1 % 2 === 0 ? `${base} (election quarter)` : base;
}

function formatPlainDate(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  return m && PLAIN_MONTHS[Number(m[2]) - 1] ? `${PLAIN_MONTHS[Number(m[2]) - 1]} ${Number(m[3])}, ${Number(m[1])}` : iso;
}
function shortWaElection(label: string, year: number): string {
  if (/presidential primary/i.test(label)) return `${year} presidential primary`;
  if (/primary/i.test(label)) return `${year} primary`;
  return /general/i.test(label) ? `${year} general` : /special/i.test(label) ? `${year} special` : `${year} (${label.replace(/\s+/g, ' ').trim()})`;
}
function sumValidPair(list: readonly Row[], numKey: string, denKey: string) {
  let [num, den] = [0, 0];
  for (const r of list) {
    const [a, b] = [rawNum(r[numKey]), rawNum(r[denKey])];
    if (a !== null && b !== null && a >= 0 && b > 0 && a <= b) { num += a; den += b; }
  }
  return den > 0 ? { num, den, rate: num / den } : null;
}
function latestSnapshotByYear(list: readonly Row[]): Map<number, Row[]> {
  const byYr = new Map<number, Row[]>();
  for (const r of list) {
    const yr = cleanNumeric(r.Year);
    if (yr !== null) byYr.set(yr, [...(byYr.get(yr) ?? []), r]);
  }
  return new Map([...byYr].map(([yr, yrRows]) => {
    const maxDate = yrRows.map((r) => str(r.report_date)).sort().at(-1) ?? '';
    return [yr, maxDate ? yrRows.filter((r) => str(r.report_date) === maxDate) : yrRows];
  }));
}

function buildStreetSummary(rows: readonly Row[], store: CoreStore) {
  const allStates = new Set<string>();
  const valid = new Map<string, { sig: number; abs: number; rate: number }>();
  const yearSet = new Set<number>();
  for (const r of rows) {
    const [abbr, yr] = [str(r.State_Abbr).toUpperCase(), cleanNumeric(r.Year)];
    if (!abbr || !is50StateOrDc(store, abbr) || yr === null) continue;
    allStates.add(abbr); yearSet.add(yr);
    const [abs, sig] = [rawNum(r.absmail_total), rawNum(r.sigrej_count)];
    if (abs !== null && sig !== null && abs > 0 && sig >= 0 && sig <= abs) {
      valid.set(`${abbr}:${yr}`, { sig, abs, rate: sig / abs });
    }
  }
  const years = [...yearSet].sort((a, b) => a - b);
  const balanced = years.length ? [...allStates].filter((s) => years.every((y) => valid.has(`${s}:${y}`))).sort() : [];
  if (balanced.length === 0) return null;

  const yearly = years.map((yr) => {
    const entries = balanced.map((s) => valid.get(`${s}:${yr}`)!);
    const sig = entries.reduce((sum, e) => sum + e.sig, 0);
    const abs = entries.reduce((sum, e) => sum + e.abs, 0);
    return { yr, sig, abs, pooled: sig / abs, median: computeQuantiles(entries.map((e) => e.rate))?.median ?? null };
  });
  const latest = yearly.at(-1)!;
  const prev = yearly.length >= 2 ? yearly.at(-2)! : null;
  const [balWords, allWords] = [countStates(balanced), countStates([...allStates])];
  let textNote = `Across the ${balWords} reporting every election in ${yearSpan(years)} (of ${allWords} tracked in the file), signature rejections were ${pct(latest.pooled)} of mail ballots in ${latest.yr}.`;
  if (prev) {
    const delta = latest.pooled - prev.pooled;
    const dir = delta > 0 ? 'rose' : delta < 0 ? 'fell' : 'held steady';
    let loo = '';
    if (balanced.length >= 3 && Math.abs(delta) > 0) {
      const rateWithout = (drop: string, yr: number) => {
        const rest = balanced.filter((s) => s !== drop);
        return rest.reduce((s, st) => s + valid.get(`${st}:${yr}`)!.sig, 0) / rest.reduce((s, st) => s + valid.get(`${st}:${yr}`)!.abs, 0);
      };
      let [maxShare, maxState] = [0, ''];
      for (const drop of balanced) {
        const explained = (delta - (rateWithout(drop, latest.yr) - rateWithout(drop, prev.yr))) / delta;
        if (explained > maxShare) [maxShare, maxState] = [explained, drop];
      }
      loo = maxShare > 0.5 && maxState
        ? ` Removing ${stateName(store, maxState)} accounts for over half of that shift.`
        : ' No single state accounts for more than half of that shift.';
    }
    textNote = `In the ${balWords} reporting every election in ${yearSpan(years)} (of ${allWords} in the file), signature rejections ${dir} from ${pct(prev.pooled)} in ${prev.yr} to ${pct(latest.pooled)} in ${latest.yr}.${loo}`;
  }

  const reportingLatest = [...allStates].filter((abbr) => valid.has(`${abbr}:${latest.yr}`));
  const rankedBars = reportingLatest
    .map((abbr) => ({ label: stateName(store, abbr), value: valid.get(`${abbr}:${latest.yr}`)!.rate, formatted: pct(valid.get(`${abbr}:${latest.yr}`)!.rate), to: statePath(abbr) }))
    .sort((a, b) => b.value - a.value)
    .slice(0, 8);
  const trend: TrendView[] = [{
    label: `Balanced panel (${balWords})`,
    text: `Share of mail ballots rejected over signatures across the ${balWords} with complete ${yearSpan(years)} counts. Solid blue weights by ballots; orange shows the median.`,
    lines: [
      { label: `Weighted (${balWords})`, points: yearly.map((y) => ({ year: y.yr, value: y.pooled, detail: `${n(y.sig)} of ${n(y.abs)} mail ballots` })) },
      { label: 'Median across panel', points: yearly.map((y) => ({ year: y.yr, value: y.median, detail: `middle of ${balWords}` })) },
    ],
    ...(rankedBars.length ? { ranked: { heading: `Highest signature-rejection rates in ${latest.yr} (top ${rankedBars.length} of ${countStates(reportingLatest)} reporting)`, bars: rankedBars } } : {}),
  }];
  const missing = [...allStates].filter((s) => !valid.has(`${s}:${latest.yr}`)).sort();
  const missingText = missing.length ? ` ${joinWords(missing.map((s) => stateName(store, s)))} ${missing.length === 1 ? 'has' : 'have'} no ${latest.yr} count in the file.` : '';
  const caveat = `Although the dataset's file name mentions 50 states, it tracks ${allWords} that check signatures across ${yearSpan(years)}.${missingText} Repeated static cure counts across years are omitted so they are not summed as annual totals.`;
  return { trend, years, textNote, caveat };
}

function buildWaRows(rows: readonly Row[]) {
  const byElection = new Map<string, { year: number; label: string; counties: Set<string>; total: number; rej: number; sig: number; late: number }>();
  for (const r of rows) {
    if (str(r.State_Abbr).toUpperCase() !== 'WA') continue;
    const [yr, label] = [cleanNumeric(r.Year), str(r.election_label).replace(/\s+/g, ' ').trim()];
    const [tot, rej, sig, late] = [rawNum(r.total_votes), rawNum(r.rejected_total), rawNum(r.sig_mismatch_rej), rawNum(r.too_late_rej)];
    if (yr === null || !label || tot === null || rej === null || sig === null || late === null || tot < 0 || rej < 0 || sig < 0 || late < 0 || sig + late > rej || rej > tot) continue;
    const g = byElection.get(label) ?? { year: yr, label, counties: new Set<string>(), total: 0, rej: 0, sig: 0, late: 0 };
    g.total += tot; g.rej += rej; g.sig += sig; g.late += late;
    const fips = normalizeFips(r.county_fips_2022);
    if (/^\d{5}$/.test(fips)) g.counties.add(fips);
    byElection.set(label, g);
  }
  const full = [...byElection.values()].filter((g) => g.total > 0 && g.counties.size >= 30);
  const generals = full.filter((g) => /general/i.test(g.label)).sort((a, b) => b.year - a.year).slice(0, 4);
  const primary = full.filter((g) => /primary/i.test(g.label) && !/presidential/i.test(g.label)).sort((a, b) => b.year - a.year)[0];
  const picked = [...generals, ...(primary ? [primary] : [])].sort((a, b) => b.year - a.year || a.label.localeCompare(b.label));
  if (!picked.length) return { rows: [] as NonNullable<DataPanel['table']>['rows'], summary: '', years: [] as number[] };

  const parts: string[] = [];
  if (generals[0]) {
    const g = generals[0];
    const ratio = g.late > 0 ? Math.round((g.sig / g.late) * 10) / 10 : null;
    parts.push(`In Washington's ${g.year} general election (${countOf(g.counties.size, 'county', 'counties')}), signature mismatches (${pct(g.sig / g.total)}) ${ratio ? `ran about ${ratio} times as high as` : 'exceeded'} late arrivals (${pct(g.late / g.total)}).`);
  }
  if (primary && primary.sig > 0 && primary.late > primary.sig) {
    parts.push(`In its ${primary.year} primary, the pattern flipped: late arrivals (${pct(primary.late / primary.total)}) outpaced signature mismatches (${pct(primary.sig / primary.total)}).`);
  }
  const tableRows = picked.map((g) => [
    { text: shortWaElection(g.label, g.year), to: statePath('WA'), sort: g.year * 10 + (/general/i.test(g.label) ? 2 : 1) },
    { text: n(g.counties.size), sort: g.counties.size }, { text: n(g.total), sort: g.total },
    { text: `${n(g.sig)} (${pct(g.sig / g.total)})`, sort: g.sig / g.total },
    { text: `${n(g.late)} (${pct(g.late / g.total)})`, sort: g.late / g.total },
    { text: `${n(g.rej)} (${pct(g.rej / g.total)})`, sort: g.rej / g.total },
  ]);
  return { rows: tableRows, summary: parts.join(' '), years: picked.map((g) => g.year) };
}

function buildFourStateNote(rows: readonly Row[]): { note: string; years: number[] } {
  const all = rows.filter((r) => str(r.party_group).toUpperCase() === 'ALL');
  const [parts, years]: [string[], number[]] = [[], []];

  const mdSnaps = latestSnapshotByYear(all.filter((r) => str(r.State_Abbr).toUpperCase() === 'MD' && str(r.geo_level) === 'county' && /general/i.test(str(r.election_label))));
  const mdBits = [...mdSnaps.entries()].sort((a, b) => a[0] - b[0]).flatMap(([yr, list]) => {
    const acc = sumValidPair(list, 'ballots_accepted', 'ballots_returned');
    if (!acc) return [];
    years.push(yr);
    return [`${yr} general: ${n(acc.num)} of ${n(acc.den)} returned ballots accepted, ${pct(acc.rate)}`];
  });
  if (mdBits.length) parts.push(`Maryland (${mdBits.join('; ')})`);

  const wiSnaps = latestSnapshotByYear(all.filter((r) => str(r.State_Abbr).toUpperCase() === 'WI' && str(r.geo_level) === 'county' && /general/i.test(str(r.election_label))));
  if (wiSnaps.size) {
    const yr = Math.max(...wiSnaps.keys());
    const ret = sumValidPair(wiSnaps.get(yr)!, 'ballots_returned', 'ballots_sent');
    if (ret) { years.push(yr); parts.push(`Wisconsin (${yr} general county snapshot: ${n(ret.num)} of ${n(ret.den)} sent returned, ${pct(ret.rate)}; accepted counts not reported)`); }
  }
  const orSnaps = latestSnapshotByYear(all.filter((r) => str(r.State_Abbr).toUpperCase() === 'OR' && str(r.geo_level) === 'state_daily_cumulative' && /general/i.test(str(r.election_label))));
  if (orSnaps.size) {
    const yr = Math.max(...orSnaps.keys());
    const latest = orSnaps.get(yr)![0];
    const ret = latest ? rawNum(latest.ballots_returned) : null;
    if (latest && ret !== null && ret >= 0) {
      years.push(yr);
      parts.push(`Oregon (${yr} general, Election Day snapshot ${formatPlainDate(str(latest.report_date))} before postmark-grace arrivals: ${n(ret)} returned; sent and accepted not reported)`);
    }
  }
  const azLatest = all
    .filter((r) => str(r.State_Abbr).toUpperCase() === 'AZ' && str(r.geo_level) === 'county' && normalizeFips(r.county_fips_2022) === '04013')
    .sort((a, b) => (cleanNumeric(b.Year) ?? 0) - (cleanNumeric(a.Year) ?? 0) || str(b.report_date).localeCompare(str(a.report_date)))[0];
  if (azLatest) {
    const ret = sumValidPair([azLatest], 'ballots_returned', 'ballots_sent');
    const yr = cleanNumeric(azLatest.Year);
    if (ret && yr !== null) { years.push(yr); parts.push(`Maricopa County, Arizona (${yr} primary, one county only: ${n(ret.num)} of ${n(ret.den)} sent returned, ${pct(ret.rate)})`); }
  }
  return { note: parts.length ? `Recent state return files measure different stages and dates, so compare each only with itself: ${parts.join('. ')}.` : '', years };
}

function isScaleMismatch(valid: readonly { pct: number; pv: number | null }[]): boolean {
  if (Math.max(...valid.map((v) => v.pct)) > 1) return false;
  const nz = valid.filter((v): v is { pct: number; pv: number } => v.pv !== null && v.pv > 0 && v.pct > 0);
  if (nz.length < MIN_CANONICAL_PRECINCTS) return false;
  return nz.filter((v) => Math.round(v.pv / v.pct) >= v.pv && Math.abs(v.pv / v.pct - Math.round(v.pv / v.pct)) < 0.02).length / nz.length >= 0.8;
}

function buildPrecinctSpread(rows: readonly Row[], store: CoreStore) {
  const buckets = new Map<string, { abbr: string; fips: string; rawName: string; year: number; valid: Array<{ pct: number; pv: number | null }>; skipped: number }>();
  let totalInvalid = 0;
  for (const r of rows) {
    const [abbr, fips, yr] = [str(r.State_Abbr).toUpperCase(), normalizeFips(r.county_fips_2022), cleanNumeric(r.Year)];
    const val = rawNum(r.rej_pct);
    const invalid = val === null || val < 0 || val > 100;
    if (invalid) totalInvalid += 1;
    if (!abbr || !/^\d{5}$/.test(fips) || yr === null) continue;
    const key = `${fips}:${yr}`;
    const b = buckets.get(key) ?? { abbr, fips, rawName: str(r.county_name), year: yr, valid: [], skipped: 0 };
    if (!b.rawName && str(r.county_name)) b.rawName = str(r.county_name);
    if (invalid) b.skipped += 1;
    else b.valid.push({ pct: val, pv: rawNum(r.pv_rej_count) });
    buckets.set(key, b);
  }
  const [scaleExcluded, sparseExcluded]: [string[], string[]] = [[], []];
  const cleanAll = [...buckets.values()].filter((b) => b.valid.length >= MIN_CANONICAL_PRECINCTS).flatMap((b) => {
    const label = cleanCountyLabel(b.rawName, b.abbr, b.fips, store);
    if (isScaleMismatch(b.valid)) { scaleExcluded.push(`${label} (${b.year})`); return []; }
    const pvSum = b.valid.reduce((s, v) => s + (v.pv ?? 0), 0);
    if (b.valid.length >= 50 && pvSum < 10) { sparseExcluded.push(`${label} (${b.year})`); return []; }
    const q = computeQuantiles(b.valid.map((v) => v.pct))!;
    return [{ abbr: b.abbr, fips: b.fips, year: b.year, label, count: b.valid.length, skipped: b.skipped, median: q.median, p90: q.p90 }];
  });
  const latestByFips = new Map<string, (typeof cleanAll)[number]>();
  for (const row of cleanAll) {
    const cur = latestByFips.get(row.fips);
    if (!cur || row.year > cur.year) latestByFips.set(row.fips, row);
  }
  const displayed = [...latestByFips.values()]
    .sort((a, b) => b.year - a.year || b.median - a.median || a.label.localeCompare(b.label))
    .slice(0, MAX_DISPLAY_COUNTIES);
  return {
    displayed,
    olderCount: Math.max(0, cleanAll.length - displayed.length),
    totalRows: rows.length,
    totalInvalid,
    keptSkipped: displayed.reduce((s, c) => s + c.skipped, 0),
    scaleExcluded: scaleExcluded.sort(),
    sparseExcluded: sparseExcluded.sort(),
  };
}

function buildUspsTail(rows: readonly Row[]) {
  const byQ = new Map<string, { start: string; end: string; natTail: number | null; distTails: number[]; oigPct: number | null; oigId: string }>();
  for (const r of rows) {
    const qc = str(r.quarter_code);
    if (!qc) continue;
    const g = byQ.get(qc) ?? { start: str(r.delivery_window_start), end: str(r.delivery_window_end), natTail: null, distTails: [], oigPct: null, oigId: '' };
    const tail = rawNum(r.three_to_five_day_beyond_3d_tail_pct);
    if (tail !== null && tail >= 0 && tail <= 100) {
      if (str(r.geo_level) === 'national') g.natTail = tail;
      else if (str(r.geo_level) === 'district') g.distTails.push(tail);
    }
    const oig = rawNum(r.oig_unbarcoded_excl_pct);
    if (oig !== null && oig >= 0 && oig <= 100 && g.oigPct === null) g.oigPct = oig;
    if (!g.oigId && str(r.oig_caveat_report_id)) g.oigId = str(r.oig_caveat_report_id);
    byQ.set(qc, g);
  }
  const comparable = [...byQ.entries()].filter(([, g]) => g.distTails.length >= MIN_POST_REORG_DISTRICTS && g.natTail !== null).sort(([a], [b]) => b.localeCompare(a));
  const counts = comparable.map(([, g]) => g.distTails.length);
  const [minDist, maxDist] = counts.length ? [Math.min(...counts), Math.max(...counts)] : [0, 0];
  const years = comparable.flatMap(([, g]) => { const m = /^(\d{4})-/.exec(g.start); return m ? [Number(m[1])] : []; });
  const bars = comparable.map(([qc, g]) => ({
    label: `Postal districts, ${formatQuarterWindow(g.start, g.end, qc)}`,
    value: g.natTail! / 100,
    formatted: `${pct(g.natTail! / 100)} (districts ${pct(Math.min(...g.distTails) / 100)}–${pct(Math.max(...g.distTails) / 100)})`,
  }));
  const peak = [...comparable].sort((a, b) => (b[1].natTail ?? 0) - (a[1].natTail ?? 0))[0] ?? null;
  return { bars, excludedCount: byQ.size - comparable.length, oigPct: comparable[0]?.[1].oigPct ?? null, oigId: comparable[0]?.[1].oigId ?? '', peak, quarterCount: comparable.length, distLabel: minDist === maxDist ? `${minDist} postal districts each` : `${minDist}–${maxDist} postal districts`, years };
}

export async function mailRejectionsDeepPanels(store: CoreStore, loadOptional: OptionalPanelLoader = loadOptionalParquetTable): Promise<DataPanel[]> {
  const safeLoad: OptionalPanelLoader = (alias, cols) =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias) ? Promise.resolve([]) : loadOptional(alias, cols);
  const [streetRows, waRows, fourStateRows, ucsRows, tailRows] = await Promise.all([
    safeLoad('street-50state-sigrej-2010-2022', ['Year', 'State_Abbr', 'absmail_total', 'sigrej_count']),
    safeLoad('wa-signature-late-rejections', ['Year', 'election_label', 'State_Abbr', 'county_fips_2022', 'total_votes', 'rejected_total', 'sig_mismatch_rej', 'too_late_rej']),
    safeLoad('wi-md-or-az-mail-returns-2024-2026', ['State_Abbr', 'Year', 'election_label', 'geo_level', 'county_fips_2022', 'report_date', 'party_group', 'ballots_sent', 'ballots_returned', 'ballots_accepted']),
    safeLoad('ucs-7county-precinct-rejections', ['Year', 'State_Abbr', 'county_fips_2022', 'county_name', 'rej_pct', 'pv_rej_count']),
    safeLoad('usps-district-tail-variance-fy21-fy26', ['quarter_code', 'delivery_window_start', 'delivery_window_end', 'geo_level', 'three_to_five_day_beyond_3d_tail_pct', 'oig_unbarcoded_excl_pct', 'oig_caveat_report_id']),
  ]);
  const panels: DataPanel[] = [];
  const [street, wa, fourState] = [buildStreetSummary(streetRows, store), buildWaRows(waRows), buildFourStateNote(fourStateRows)];
  if (street || wa.rows.length > 0) {
    panels.push({
      id: 'mail-signature-history-vs-late',
      eyebrow: `State records, ${yearSpan([...(street?.years ?? []), ...wa.years, ...fourState.years])}`,
      heading: 'How do signature rejections compare with late mail over time?',
      text: [street?.textNote, wa.summary].filter(Boolean).join(' '),
      ...(street ? { trend: street.trend } : {}),
      ...(wa.rows.length ? { table: { columns: ['Washington election', 'Counties', 'Mail ballots', 'Signature mismatch', 'Arrived too late', 'All rejected'], rows: wa.rows } } : {}),
      note: [street?.caveat, wa.rows.length ? 'Washington figures cover all-mail elections where voters can fix signature problems before certification. Surname-estimated race breakdowns in the source file are omitted because name guesses can be wrong for many voters.' : '', fourState.note].filter(Boolean).join(' '),
      link: { label: street ? 'Open signature-rejection records (2010–2022)' : 'Open Washington signature and late-mail records', to: street ? '/data/street-50state-sigrej-2010-2022' : '/data/wa-signature-late-rejections' },
    });
  }
  const [ucs, usps] = [buildPrecinctSpread(ucsRows, store), buildUspsTail(tailRows)];
  if (ucs.displayed.length > 0 || usps.bars.length > 0) {
    const textParts: string[] = [];
    if (usps.peak) {
      const [pLo, pHi] = [Math.min(...usps.peak[1].distTails), Math.max(...usps.peak[1].distTails)];
      textParts.push(`Across ${usps.quarterCount} comparable quarters (${usps.distLabel}), tracked 3–5 day First-Class letters arriving more than 3 days late peaked in ${formatQuarterWindow(usps.peak[1].start, usps.peak[1].end, usps.peak[0])} at ${pct(usps.peak[1].natTail! / 100)} nationally (districts ${pct(pLo / 100)}–${pct(pHi / 100)}).`);
    }
    if (ucs.displayed.length) {
      const yrs = yearSpan(ucs.displayed.map((c) => c.year));
      textParts.push(`Within-county precinct spreads below show the latest clean year for ${ucs.displayed.length} selected counties across ${yrs} (${ucs.displayed.map((c) => `${c.label}, ${c.year}`).join('; ')}), never a national average.`);
    }
    const excludedNotes = [
      ucs.scaleExcluded.length ? `Excluded under Rule 3 (0–1 vs. 0–100 scale mismatch): ${ucs.scaleExcluded.join('; ')}.` : '',
      ucs.sparseExcluded.length ? `Excluded under Rule 3 (incomplete zero-heavy rejection counts): ${ucs.sparseExcluded.join('; ')}.` : '',
    ].filter(Boolean).join(' ');
    const oigNote = usps.oigPct !== null && usps.oigId ? ` U.S. Postal Service Inspector General report ${usps.oigId} notes that ${pct(usps.oigPct / 100)} of mail lacked tracking barcodes and is excluded from these scores.` : '';
    const eyebrowParts = [
      ucs.displayed.length ? `Selected counties (${yearSpan(ucs.displayed.map((c) => c.year))})` : '',
      usps.years.length ? `postal districts (${yearSpan(usps.years)})` : '',
    ].filter(Boolean).join(' and ');
    panels.push({
      id: 'mail-precinct-spread-and-usps-tail',
      eyebrow: eyebrowParts[0]!.toUpperCase() + eyebrowParts.slice(1),
      heading: 'How wide are rejection gaps inside a county, and how late does the slowest mail run?',
      text: textParts.join(' '),
      ...(usps.bars.length ? { bars: usps.bars } : {}),
      ...(ucs.displayed.length ? {
        table: {
          columns: ['County', 'Year', 'Precincts', 'Median', '90th percentile'],
          rows: ucs.displayed.map((c) => [
            { text: c.label, to: countyPath(c.abbr, c.fips) }, { text: String(c.year), sort: c.year },
            { text: n(c.count), sort: c.count }, { text: pct(c.median / 100), sort: c.median }, { text: pct(c.p90 / 100), sort: c.p90 },
          ]),
        },
      } : {}),
      note: [
    ucs.displayed.length ? `The Union of Concerned Scientists file mixes provisional-ballot and mail-ballot rejection denominators across counties and years (for example, Cuyahoga County's 2020 provisional counts vs. 2024 mail counts) and omits the denominator column separately—so do not compare rates directly across counties or across years in the same county. Across the entire file, ${n(ucs.totalInvalid)} of ${n(ucs.totalRows)} rows have blank or out-of-range rates (including Wayne County, Michigan; Allegheny County, Pennsylvania; and most 2024 counties)${ucs.keptSkipped > 0 ? `, including ${n(ucs.keptSkipped)} blank rows inside displayed county-years` : ''}; none are treated as zero.${ucs.olderCount > 0 ? ` ${countOf(ucs.olderCount, 'earlier clean county-year')} ${ucs.olderCount === 1 ? 'remains' : 'remain'} in the full table.` : ''} ${excludedNotes} Border-sliver county codes with under ${MIN_CANONICAL_PRECINCTS} precincts and 2024 racial-share columns (some over 100%) are excluded. Non-commercial license.`.replace(/\s+/g, ' ').trim() : '',
        usps.bars.length ? `U.S. Postal Service districts are large multi-county or multi-state regions, not single counties, and these bars measure First-Class letters in general, not ballots.${usps.excludedCount > 0 ? ` ${countOf(usps.excludedCount, 'earlier quarter')} using legacy districts ${usps.excludedCount === 1 ? 'is' : 'are'} excluded.` : ''}${oigNote}` : '',
      ].filter(Boolean).join(' '),
      link: { label: ucs.displayed.length ? 'Open precinct rejection records' : 'Open postal-district late-mail records', to: ucs.displayed.length ? '/data/ucs-7county-precinct-rejections' : '/data/usps-district-tail-variance-fy21-fy26' },
    });
  }
  return panels;
}
