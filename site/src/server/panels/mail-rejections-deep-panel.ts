/**
 * Deep mail-ballot rejection panels for `/topics/mail-voting` (Story 9):
 *   1. `mail-signature-history-vs-late`: signature rejections in the states with a count for every election
 *      (2010–2022), and Washington's signature and late-arrival counts side by side.
 *   2. `mail-returns-newest`: the newest counts of returned mail ballots from four states' own files.
 *   3. `usps-late-letters`: U.S. Postal Service district shares of letters that came more than three days late.
 *
 * Leaves out surname-guessed race breakdowns, static `all_cures_count` repeats and the quarter with 12 older postal districts.
 * It doesn't use `ucs-7county-precinct-rejections` either: nearly all of its rejected ballots are provisional ones, not mail ballots.
 */
import { countyPath } from '../../places.js';
import { cleanNumeric, computeQuantiles, formatMeasureValue } from '../analytics.js';
import { is50StateOrDc, normalizeFips, str, type CoreStore } from '../core-store.js';
import { countOf, countStates, joinWords, yearSpan } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { TrendView } from '../survey-series.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import type { DataPanel } from '../types.js';

const MIN_POST_REORG_DISTRICTS = 40;
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
const n = (v: number) => Math.round(v).toLocaleString('en-US');
const pct = (v: number) => formatMeasureValue(v, 'percent');
const statePath = (abbr: string) => `/places/${abbr.toLowerCase()}`;
const stateName = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
const rawNum = (v: unknown) => cleanNumeric(v, { allowNegative: true });

function formatQuarterWindow(start: string, end: string, fallback: string): string {
  const m1 = /^(\d{4})-(\d{2})/.exec(start);
  const m2 = /^(\d{4})-(\d{2})/.exec(end);
  if (!m1 || !m2) return fallback;
  const [y1, mo1, mo2] = [Number(m1[1]), Number(m1[2]), Number(m2[2])];
  if (!MONTHS[mo1 - 1] || !MONTHS[mo2 - 1]) return fallback;
  return `${MONTHS[mo1 - 1]} to ${MONTHS[mo2 - 1]} ${y1}`;
}

function formatPlainDate(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  return m && MONTHS[Number(m[2]) - 1] ? `${MONTHS[Number(m[2]) - 1]} ${Number(m[3])}, ${Number(m[1])}` : iso;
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
  let textNote = `In the ${balWords} with a count for every election in ${yearSpan(years)}, offices rejected ${pct(latest.pooled)} of mail ballots over the signature in ${latest.yr}.`;
  if (prev) {
    const delta = latest.pooled - prev.pooled;
    const from = delta > 0 ? `up from ${pct(prev.pooled)} in ${prev.yr}` : delta < 0 ? `down from ${pct(prev.pooled)} in ${prev.yr}` : `as in ${prev.yr}`;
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
        ? ` More than half of that change comes from ${stateName(store, maxState)} alone.`
        : ' No single state makes up more than half of that change.';
    }
    textNote = `In the ${balWords} with a count for every election in ${yearSpan(years)}, offices rejected ${pct(latest.pooled)} of mail ballots over the signature in ${latest.yr}, ${from}.${loo}`;
  }

  const reportingLatest = [...allStates].filter((abbr) => valid.has(`${abbr}:${latest.yr}`));
  const rankedBars = reportingLatest
    .map((abbr) => ({ label: stateName(store, abbr), value: valid.get(`${abbr}:${latest.yr}`)!.rate, formatted: pct(valid.get(`${abbr}:${latest.yr}`)!.rate), to: statePath(abbr) }))
    .sort((a, b) => b.value - a.value)
    .slice(0, 8);
  const trend: TrendView[] = [{
    label: `States with a count for every election (${balWords})`,
    text: `Mail ballots rejected over the signature, in the ${balWords} with a count for every election in ${yearSpan(years)}.`,
    lines: [
      { label: 'All of them together', points: yearly.map((y) => ({ year: y.yr, value: y.pooled, detail: `${n(y.sig)} of ${n(y.abs)} mail ballots` })) },
      { label: 'The state in the middle', points: yearly.map((y) => ({ year: y.yr, value: y.median, detail: `half of the ${balWords} are higher, half are lower` })) },
    ],
    ...(rankedBars.length ? { ranked: { heading: `The highest shares in ${latest.yr}, of ${countStates(reportingLatest)} with a count`, bars: rankedBars } } : {}),
  }];
  const missing = [...allStates].filter((s) => !valid.has(`${s}:${latest.yr}`)).sort();
  const missingText = missing.length ? ` ${joinWords(missing.map((s) => stateName(store, s)))} ${missing.length === 1 ? 'has' : 'have'} no count for ${latest.yr}.` : '';
  const caveat = `The file covers only states that check signatures, ${allWords} in all.${missingText} States count ballots that voters fixed in different ways.`;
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

  // Which of the two reasons was the more common one, election by election.
  const named = (list: typeof picked) => joinWords(list.map((g) => shortWaElection(g.label, g.year)));
  const [bySignature, byLate] = [picked.filter((g) => g.sig > g.late), picked.filter((g) => g.late > g.sig)];
  const summary = bySignature.length && byLate.length
    ? `In Washington, where nearly everyone votes by mail, more ballots failed over the signature in the ${named(bySignature)}, and more came too late in the ${named(byLate)}.`
    : bySignature.length || byLate.length
      ? `In Washington, where nearly everyone votes by mail, more ballots ${bySignature.length ? 'failed over the signature than came too late' : 'came too late than failed over the signature'} in the ${named(picked)}.`
      : '';
  const tableRows = picked.map((g) => [
    { text: shortWaElection(g.label, g.year), to: statePath('WA'), sort: g.year * 10 + (/general/i.test(g.label) ? 2 : 1) },
    { text: n(g.counties.size), sort: g.counties.size }, { text: n(g.total), sort: g.total },
    { text: `${n(g.sig)} (${pct(g.sig / g.total)})`, sort: g.sig / g.total },
    { text: `${n(g.late)} (${pct(g.late / g.total)})`, sort: g.late / g.total },
    { text: `${n(g.rej)} (${pct(g.rej / g.total)})`, sort: g.rej / g.total },
  ]);
  return { rows: tableRows, summary, years: picked.map((g) => g.year) };
}

/** The newest count of each place. They were taken at different times after the election, so the table gives the day. */
function buildNewestReturns(rows: readonly Row[], store: CoreStore): { rows: NonNullable<DataPanel['table']>['rows']; years: number[]; inPerson: string } {
  const all = rows.filter((r) => str(r.party_group).toUpperCase() === 'ALL');
  const generals = (abbr: string, level: string) =>
    latestSnapshotByYear(all.filter((r) => str(r.State_Abbr).toUpperCase() === abbr && str(r.geo_level) === level && /general/i.test(str(r.election_label))));
  const none = { text: 'Not in the file', missing: true as const };
  const out: { place: string; to: string; election: string; year: number; list: readonly Row[] }[] = [];
  for (const [year, list] of [...generals('MD', 'county')].sort((a, b) => b[0] - a[0])) out.push({ place: stateName(store, 'MD'), to: statePath('MD'), election: `${year} general`, year, list });
  const wi = [...generals('WI', 'county')].sort((a, b) => b[0] - a[0])[0];
  if (wi) out.push({ place: stateName(store, 'WI'), to: statePath('WI'), election: `${wi[0]} general`, year: wi[0], list: wi[1] });
  const or = [...generals('OR', 'state_daily_cumulative')].sort((a, b) => b[0] - a[0])[0];
  if (or) out.push({ place: stateName(store, 'OR'), to: statePath('OR'), election: `${or[0]} general`, year: or[0], list: or[1].slice(0, 1) });
  const az = all
    .filter((r) => str(r.State_Abbr).toUpperCase() === 'AZ' && str(r.geo_level) === 'county' && normalizeFips(r.county_fips_2022) === '04013')
    .sort((a, b) => (cleanNumeric(b.Year) ?? 0) - (cleanNumeric(a.Year) ?? 0) || str(b.report_date).localeCompare(str(a.report_date)))[0];
  const azYear = az ? cleanNumeric(az.Year) : null;
  if (az && azYear !== null) out.push({ place: 'Maricopa County, Arizona', to: countyPath('AZ', '04013'), election: `${azYear} ${/primary/i.test(str(az.election_label)) ? 'primary' : 'election'}`, year: azYear, list: [az] });

  const inPersonNotes: string[] = [];
  const table = out.flatMap((o) => {
    // Wisconsin counts absentee ballots that were cast in person among those sent and returned. They never were in the mail.
    const person = (r: Row) => cleanNumeric(r.in_person_absentee) ?? 0;
    const list: Row[] = o.list.map((r) => {
      const [sent, returned] = [rawNum(r.ballots_sent), rawNum(r.ballots_returned)];
      return { ...r, ballots_sent: sent === null ? null : sent - person(r), ballots_returned: returned === null ? null : returned - person(r) };
    });
    const cast = o.list.reduce((s, r) => s + person(r), 0);
    const sent = sumValidPair(list, 'ballots_returned', 'ballots_sent');
    const accepted = sumValidPair(list, 'ballots_accepted', 'ballots_returned');
    const returned = sent?.num ?? accepted?.den ?? list.reduce((s, r) => s + Math.max(rawNum(r.ballots_returned) ?? 0, 0), 0);
    if (returned <= 0) return [];
    if (cast > 0) inPersonNotes.push(`${o.place}’s file also has ${n(cast)} absentee ballots that voters cast in person. They aren’t counted here.`);
    const date = str(o.list[0]!.report_date);
    return [{
      year: o.year,
      cells: [
        { text: o.place, to: o.to }, { text: o.election, sort: o.year }, { text: formatPlainDate(date), sort: Number(date.replace(/-/g, '')) || 0 },
        sent ? { text: n(sent.den), sort: sent.den } : none,
        { text: sent ? `${n(returned)} (${pct(sent.rate)} of those sent)` : n(returned), sort: returned },
        accepted ? { text: `${n(accepted.num)} (${pct(accepted.rate)} of those returned)`, sort: accepted.num } : none,
      ],
    }];
  });
  const inPerson = inPersonNotes.length > 0 ? ` ${inPersonNotes.join(' ')}` : '';
  return { rows: table.map((r) => r.cells), years: table.map((r) => r.year), inPerson };
}

function buildUspsTail(rows: readonly Row[]) {
  const byQ = new Map<string, { start: string; end: string; natTail: number | null; distTails: number[]; oigPct: number | null }>();
  for (const r of rows) {
    const qc = str(r.quarter_code);
    if (!qc) continue;
    const g = byQ.get(qc) ?? { start: str(r.delivery_window_start), end: str(r.delivery_window_end), natTail: null, distTails: [], oigPct: null };
    const tail = rawNum(r.three_to_five_day_beyond_3d_tail_pct);
    if (tail !== null && tail >= 0 && tail <= 100) {
      if (str(r.geo_level) === 'national') g.natTail = tail;
      else if (str(r.geo_level) === 'district') g.distTails.push(tail);
    }
    const oig = rawNum(r.oig_unbarcoded_excl_pct);
    if (oig !== null && oig >= 0 && oig <= 100 && g.oigPct === null) g.oigPct = oig;
    byQ.set(qc, g);
  }
  const comparable = [...byQ.entries()].filter(([, g]) => g.distTails.length >= MIN_POST_REORG_DISTRICTS && g.natTail !== null).sort(([a], [b]) => b.localeCompare(a));
  const years = comparable.flatMap(([, g]) => { const m = /^(\d{4})-/.exec(g.start); return m ? [Number(m[1])] : []; });
  const bars = comparable.map(([qc, g]) => ({
    label: formatQuarterWindow(g.start, g.end, qc),
    value: g.natTail! / 100,
    formatted: `${pct(g.natTail! / 100)} (from ${pct(Math.min(...g.distTails) / 100)} to ${pct(Math.max(...g.distTails) / 100)} by district)`,
  }));
  const peak = [...comparable].sort((a, b) => (b[1].natTail ?? 0) - (a[1].natTail ?? 0))[0] ?? null;
  return { bars, excludedCount: byQ.size - comparable.length, oigPct: comparable[0]?.[1].oigPct ?? null, peak, years };
}

export async function mailRejectionsDeepPanels(store: CoreStore, loadOptional: OptionalPanelLoader = loadOptionalParquetTable): Promise<DataPanel[]> {
  const safeLoad: OptionalPanelLoader = (alias, cols) =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias) ? Promise.resolve([]) : loadOptional(alias, cols);
  const [streetRows, waRows, returnRows, tailRows] = await Promise.all([
    safeLoad('street-50state-sigrej-2010-2022', ['Year', 'State_Abbr', 'absmail_total', 'sigrej_count']),
    safeLoad('wa-signature-late-rejections', ['Year', 'election_label', 'State_Abbr', 'county_fips_2022', 'total_votes', 'rejected_total', 'sig_mismatch_rej', 'too_late_rej']),
    safeLoad('wi-md-or-az-mail-returns-2024-2026', ['State_Abbr', 'Year', 'election_label', 'geo_level', 'county_fips_2022', 'report_date', 'party_group', 'ballots_sent', 'ballots_returned', 'ballots_accepted', 'in_person_absentee']),
    safeLoad('usps-district-tail-variance-fy21-fy26', ['quarter_code', 'delivery_window_start', 'delivery_window_end', 'geo_level', 'three_to_five_day_beyond_3d_tail_pct', 'oig_unbarcoded_excl_pct']),
  ]);
  const panels: DataPanel[] = [];
  const [street, wa, newest, usps] = [buildStreetSummary(streetRows, store), buildWaRows(waRows), buildNewestReturns(returnRows, store), buildUspsTail(tailRows)];
  if (street || wa.rows.length > 0) {
    panels.push({
      id: 'mail-signature-history-vs-late',
      eyebrow: `State records, ${yearSpan([...(street?.years ?? []), ...wa.years])}`,
      heading: 'How many mail ballots fail over the signature, and how many come too late?',
      text: [street?.textNote, wa.summary].filter(Boolean).join(' '),
      ...(street ? { trend: street.trend } : {}),
      ...(wa.rows.length ? { table: { columns: ['Washington election', 'Counties', 'Mail ballots', 'Signature didn’t match', 'Came too late', 'All rejected'], rows: wa.rows } } : {}),
      note: [street?.caveat, wa.rows.length ? 'In Washington, voters can fix a problem with the signature before the results are final.' : ''].filter(Boolean).join(' '),
      link: { label: street ? 'Open signature-rejection records (2010–2022)' : 'Open Washington signature and late-mail records', to: street ? '/data/street-50state-sigrej-2010-2022' : '/data/wa-signature-late-rejections' },
    });
  }
  if (newest.rows.length > 0) {
    panels.push({
      id: 'mail-returns-newest',
      eyebrow: `State and county files, ${yearSpan(newest.years)}`,
      heading: 'How many mail ballots came back in the newest counts?',
      text: 'These places publish their own counts of mail ballots, some of them for the November 2026 election already. They count at different times, so compare a place only with itself.',
      table: { columns: ['Place', 'Election', 'Counted on', 'Sent', 'Returned', 'Accepted'], rows: newest.rows },
      note: `A count taken around Election Day can leave out ballots that came later and still count.${newest.inPerson}`,
      link: { label: 'Open the counts of all four places', to: '/data/wi-md-or-az-mail-returns-2024-2026' },
    });
  }
  if (usps.bars.length > 0) {
    const peak = usps.peak![1];
    panels.push({
      id: 'usps-late-letters',
      eyebrow: `U.S. Postal Service, ${yearSpan(usps.years)}`,
      heading: 'How many letters come more than three days late?',
      text: `These are letters that should take three to five days. The share that came more than three days late was highest in ${formatQuarterWindow(peak.start, peak.end, usps.peak![0])}: ${pct(peak.natTail! / 100)} in the whole country, and from ${pct(Math.min(...peak.distTails) / 100)} to ${pct(Math.max(...peak.distTails) / 100)} by postal district.`,
      bars: usps.bars,
      note: `This is First-Class Mail of all kinds, not ballots. A postal district covers many counties, sometimes more than one state. We only have some of the quarters.${usps.excludedCount > 0 ? ` ${countOf(usps.excludedCount, 'older quarter')} ${usps.excludedCount === 1 ? 'isn’t' : 'aren’t'} here, because the districts were different then.` : ''}${usps.oigPct !== null ? ` The Postal Service’s inspector general found that these scores leave out ${pct(usps.oigPct / 100)} of the mail, such as stamped letters without a barcode.` : ''}`,
      link: { label: 'Open postal-district late-mail records', to: '/data/usps-district-tail-variance-fy21-fy26' },
    });
  }
  return panels;
}
