/**
 * Story 11 (`/topics/machines`): why "blank" or uncounted marks appear on paper ballots.
 * Combines official reconciled ballot-record summaries (strict trust-lane isolation,
 * k >= 11 guards, exact ballot-method join) with Rhode Island's 2018 DS200 optical scanner study.
 */
import { countyPath, statePath } from '../../places.js';
import { percent } from '../../percent.js';
import { cleanNumeric, computeQuantiles } from '../analytics.js';
import { boolVal, is50StateOrDc, normalizeFips, str, type CoreStore } from '../core-store.js';
import { K_SUPPRESSION_THRESHOLD } from '../k11-suppression.js';
import { countOf, countStates, joinWithLimit, joinWords, yearSpan } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import type { DataPanel } from '../types.js';

export const CVR_FORENSICS_COLUMNS = [
  'Year', 'State_Abbr', 'geo_code', 'election_type', 'trust_lane', 'county_fips_2022',
  'geo_grain', 'canonical_geo_label', 'residual_reporting_mode', 'partial_cvr_coverage',
  'reconciled_vs_official', 'reconciliation_grade', 'top_contest_name',
  'top_contest_ballots_evaluated', 'top_contest_residual_votes',
  'all_contests_ballot_evaluations', 'all_contests_undervotes', 'all_contests_overvotes',
  'all_contests_residual_votes', 'is_suppressed',
] as const;

export const CVR_METHODS_COLUMNS = [
  'Year', 'State_Abbr', 'geo_code', 'election_type', 'trust_lane', 'voting_method_group',
  'ballots_cast', 'county_total_ballots', 'ballot_share', 'is_suppressed',
] as const;

// Deliberately omit `successful_scans`: upstream notes it overlaps with errors on all 555 scanners.
export const RI_DS200_COLUMNS = [
  'state_abbr', 'county_fips_2022', 'municipality_name', 'election_year', 'total_scans',
  'jam_scans', 'non_jam_error_scans', 'no_error_scan_type_count', 'duration_mean_sec',
  'duration_median_sec', 'duration_p99_sec', 'ballot_sheets', 'bilingual_ballot_flag',
  'top_error_scan_type',
] as const;

const RECONCILED_GRADES = new Set(['reconciled_strict_1pct', 'reconciled_within_5pct']);
const MIN_METHOD_TOTAL_BALLOTS = 100;
const METHOD_LABELS: Readonly<Record<string, string>> = {
  mail_absentee: 'mail',
  in_person_ed: 'Election Day',
  early_in_person: 'early',
  provisional: 'provisional',
};
const HIDDEN = { text: 'Hidden', missing: true as const };
const OTHER_ALERT_LABEL = 'Other alert (stubs, rejected over-mark, jam, or setup)';
const n = (v: number) => Math.round(v).toLocaleString('en-US');
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
const isSmall = (v: number | null) => v !== null && v > 0 && v < K_SUPPRESSION_THRESHOLD;
const isNonNegInt = (v: number | null) => v !== null && Number.isInteger(v) && v >= 0;
const isPresidentialRace = (name: string) =>
  /\bpresident(?:ial)?\b/i.test(name) && /\b(?:vice|electors?|united states)\b/i.test(name);
const pkKey = (y: number, st: string, geo: string, et: string, lane: string) => `${y}|${st}|${geo}|${et}|${lane}`;
const placeLink = (store: CoreStore, abbr: string, rawFips: string) => {
  const fips = normalizeFips(rawFips);
  return /^\d{5}$/.test(fips) && store.countiesByFips.has(fips) ? countyPath(abbr, fips) : statePath(abbr);
};

function cleanTitle(name: string): string {
  const stripped = name.replace(/\s*\([A-Z0-9]+\)\s*$/i, '').trim();
  const bm = stripped.match(/^BM#(\d+)\b.*$/i);
  return bm ? `Ballot Measure ${bm[1]}` : stripped;
}

function expandGeoLabel(store: CoreStore, abbr: string, label: string): string {
  const full = nameOf(store, abbr);
  const cleaned = label.replace(/\s*\(Statewide\)/i, '').trim();
  if (!cleaned) return full;
  if (abbr === 'DC' && /district of columbia/i.test(cleaned)) return full;
  const match = cleaned.match(/^(.*?),\s*([A-Z]{2})$/);
  if (match && match[2] === abbr) {
    const base = match[1]!.trim();
    return base.toLowerCase() === full.toLowerCase() ? full : `${base}, ${full}`;
  }
  return cleaned;
}

interface MethodShare { readonly group: string; readonly share: number }
interface StateCvrAgg {
  abbr: string; records: number; years: Set<number>; places: Set<string>;
  onlyLabel: string; onlyFips: string; onlyGrain: string;
  evals: number; undervotes: number; overvotes: number; residual: number;
  topEvals: number; topResidual: number; topHasData: boolean; topSuppressed: boolean;
  presTopEvals: number; presTopResidual: number; presTopCount: number;
  methodTexts: string[]; methodSplitCount: number;
}

function indexOfficialMethods(rows: readonly Row[], store: CoreStore) {
  const byKey = new Map<string, MethodShare[]>();
  const splitGeneralKeys = new Set<string>();
  const splitGeneralStates = new Set<string>();
  for (const r of rows) {
    if (str(r.trust_lane) !== 'official' || boolVal(r.is_suppressed) !== false) continue;
    const abbr = str(r.State_Abbr).toUpperCase();
    const year = cleanNumeric(r.Year), geo = str(r.geo_code), et = str(r.election_type), group = str(r.voting_method_group);
    const ballots = cleanNumeric(r.ballots_cast), total = cleanNumeric(r.county_total_ballots);
    const share = cleanNumeric(r.ballot_share, { maxRate: 1 });
    if (!is50StateOrDc(store, abbr) || !year || !geo || !et || !(group in METHOD_LABELS)) continue;
    if (ballots === null || isSmall(ballots) || total === null || total < MIN_METHOD_TOTAL_BALLOTS) continue;
    if (share === null || isSmall(total - ballots)) continue;
    const key = pkKey(year, abbr, geo, et, 'official');
    (byKey.get(key) ?? byKey.set(key, []).get(key)!).push({ group, share });
    if (et === 'general') { splitGeneralKeys.add(key); splitGeneralStates.add(abbr); }
  }
  for (const list of byKey.values()) list.sort((a, b) => b.share - a.share);
  return { byKey, splitGeneralKeys, splitGeneralStates };
}

function buildCvrForensicsPanel(store: CoreStore, forensics: readonly Row[], methodRows: readonly Row[]): DataPanel | null {
  if (forensics.length === 0) return null;
  const methods = indexOfficialMethods(methodRows, store);
  let nonOfficial = 0, candidateOnly = 0, suppressed = 0, otherOfficial = 0, inconsistent = 0;
  let presEvals = 0, presResidual = 0, presCount = 0;
  const nonPresExamples: string[] = [];
  const byState = new Map<string, StateCvrAgg>();

  for (const r of forensics) {
    if (str(r.trust_lane) !== 'official') { nonOfficial += 1; continue; }
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;
    const mode = str(r.residual_reporting_mode);
    if (mode === 'candidate_selections_only') { candidateOnly += 1; continue; }
    if (boolVal(r.is_suppressed) !== false) { suppressed += 1; continue; }
    const year = cleanNumeric(r.Year), geo = str(r.geo_code), et = str(r.election_type);
    const ok = boolVal(r.reconciled_vs_official) === true && boolVal(r.partial_cvr_coverage) === false &&
      RECONCILED_GRADES.has(str(r.reconciliation_grade)) && et === 'general' && mode === 'separable_explicit';
    if (!ok || !year || !geo) { otherOfficial += 1; continue; }

    const evals = cleanNumeric(r.all_contests_ballot_evaluations);
    const under = cleanNumeric(r.all_contests_undervotes);
    const over = cleanNumeric(r.all_contests_overvotes);
    const residual = cleanNumeric(r.all_contests_residual_votes);
    if (evals === null || evals <= 0 || under === null || over === null || residual === null) { inconsistent += 1; continue; }
    if (evals < K_SUPPRESSION_THRESHOLD || isSmall(under) || isSmall(over) || isSmall(residual) || isSmall(evals - residual)) {
      suppressed += 1; continue;
    }
    if (Math.abs(under + over - residual) > 0.5 || under + over > evals) { inconsistent += 1; continue; }

    const g: StateCvrAgg = byState.get(abbr) ?? {
      abbr, records: 0, years: new Set(), places: new Set(),
      onlyLabel: expandGeoLabel(store, abbr, str(r.canonical_geo_label) || nameOf(store, abbr)),
      onlyFips: str(r.county_fips_2022), onlyGrain: str(r.geo_grain),
      evals: 0, undervotes: 0, overvotes: 0, residual: 0,
      topEvals: 0, topResidual: 0, topHasData: false, topSuppressed: false,
      presTopEvals: 0, presTopResidual: 0, presTopCount: 0,
      methodTexts: [], methodSplitCount: 0,
    };
    g.records += 1; g.years.add(year); g.places.add(geo);
    g.evals += evals; g.undervotes += under; g.overvotes += over; g.residual += residual;

    const topName = str(r.top_contest_name);
    const topEvals = cleanNumeric(r.top_contest_ballots_evaluated);
    const topRes = cleanNumeric(r.top_contest_residual_votes);
    if (topRes !== null) {
      if (isSmall(topRes) || topEvals === null || topEvals < K_SUPPRESSION_THRESHOLD || (topRes <= topEvals && isSmall(topEvals - topRes))) {
        g.topSuppressed = true;
      } else if (topRes <= topEvals) {
        g.topEvals += topEvals; g.topResidual += topRes; g.topHasData = true;
        if (isPresidentialRace(topName)) {
          presEvals += topEvals; presResidual += topRes; presCount += 1;
          g.presTopEvals += topEvals; g.presTopResidual += topRes; g.presTopCount += 1;
        } else if (topName) {
          nonPresExamples.push(`${expandGeoLabel(store, abbr, str(r.canonical_geo_label) || nameOf(store, abbr))} (${year}: ${cleanTitle(topName)})`);
        }
      }
    }
    const split = (methods.byKey.get(pkKey(year, abbr, geo, et, 'official')) ?? [])
      .filter((m) => m.share >= 0.01).slice(0, 3)
      .map((m) => `${percent(m.share)} ${METHOD_LABELS[m.group]}`).join(', ');
    if (split) { g.methodSplitCount += 1; g.methodTexts.push(split); }
    byState.set(abbr, g);
  }

  const states = [...byState.values()].sort((a, b) => b.evals - a.evals || a.abbr.localeCompare(b.abbr));
  if (states.length === 0) return null;

  const totalRecords = states.reduce((s, g) => s + g.records, 0);
  const totalEvals = states.reduce((s, g) => s + g.evals, 0);
  const totalUnder = states.reduce((s, g) => s + g.undervotes, 0);
  const totalOver = states.reduce((s, g) => s + g.overvotes, 0);
  const totalRes = states.reduce((s, g) => s + g.residual, 0);
  const placesPhrase = countStates(states.map((g) => g.abbr));
  const mixedTopNotes = states
    .filter((g) => !g.topSuppressed && g.topHasData && g.presTopCount > 0 && g.presTopCount < g.records && g.presTopEvals > 0)
    .map((g) => {
      const allRate = percent(g.topResidual / g.topEvals, 1);
      const presRate = percent(g.presTopResidual / g.presTopEvals, 1);
      return allRate === presRate ? '' : `Leaving out non-presidential top contests in ${nameOf(store, g.abbr)} changes its top-contest rate from ${allRate} to ${presRate}.`;
    })
    .filter(Boolean);
  const presSentence = presCount > 0 && presEvals > 0
    ? ` On the ${countOf(presCount, 'record')} led by president, about ${percent(presResidual / presEvals, 1)} of ballots had no countable vote there; blank choices were far more common in down-ballot races than in the presidential race.`
    : '';
  const noteParts = [
    `Covers only official, reconciled general-election records that separate blank marks from too many marks (${countOf(totalRecords, 'record')} across ${placesPhrase}, not a national sample).`,
    nonPresExamples.length > 0 ? `Top-contest rows not led by president: ${joinWithLimit(nonPresExamples, 4)}.` : '',
    ...mixedTopNotes,
    `Kept separate from these totals: ${joinWords([
      `${countOf(nonOfficial, 'third-party or civic-reference record')} (never mixed so ballots are not double-counted)`,
      `${countOf(candidateOnly, 'official record')} that ${candidateOnly === 1 ? 'lists' : 'list'} only candidate choices`,
      `${countOf(suppressed, 'privacy-hidden official record')} (groups of 1 to 10)`,
      `${countOf(otherOfficial, 'official record')} that combine blank and over-marked counts, lack a matching official total, cover only part of the election, or are not general elections`,
    ])}.${inconsistent > 0 ? ` ${countOf(inconsistent, 'conflicting record')} ${inconsistent === 1 ? 'was' : 'were'} excluded.` : ''}`,
    methods.splitGeneralKeys.size > 0
      ? `Voting-method splits appear on ${countOf(methods.splitGeneralKeys.size, 'official general-election record')} across ${countStates([...methods.splitGeneralStates])}, though most cannot measure blank or over-marked rates by method.`
      : '',
  ].filter(Boolean);

  return {
    id: 'cvr-residual-breakdown',
    eyebrow: `Official ballot records, ${yearSpan(states.flatMap((g) => [...g.years]))} general elections (${placesPhrase})`,
    heading: 'Why do ballots show blank or uncounted marks?',
    text: `In ${countOf(totalRecords, 'official record')} matching certified vote totals (${n(totalEvals)} single-winner contest checks), ${percent(totalUnder / totalEvals, 1)} of contest marks were blank and ${percent(totalOver / totalEvals, 2)} had too many marks (${percent(totalRes > 0 ? totalOver / totalRes : 0, 1)} of all uncounted marks).${presSentence}`,
    table: {
      columns: ['Place', 'Years', 'Blank marks', 'Too many marks', 'Top contest uncounted', 'Ballot method recorded'],
      rows: states.map((g) => {
        const single = g.places.size === 1;
        const label = single
          ? (g.onlyGrain === 'state'
            ? `${nameOf(store, g.abbr)} (statewide${g.records > 1 ? `, ${countOf(g.records, 'record')}` : ''})`
            : `${g.onlyLabel}${g.records > 1 ? ` (${countOf(g.records, 'record')})` : ''}`)
          : `${nameOf(store, g.abbr)} (${countOf(g.places.size, 'county', 'counties')}${g.records > g.places.size ? `, ${countOf(g.records, 'record')}` : ''})`;
        const to = single && g.onlyGrain !== 'state' ? placeLink(store, g.abbr, g.onlyFips) : statePath(g.abbr);
        const topCell = g.topSuppressed
          ? HIDDEN
          : g.topHasData && !isSmall(g.topResidual) && !isSmall(g.topEvals - g.topResidual)
            ? { text: percent(g.topResidual / g.topEvals, 1), sort: g.topResidual / g.topEvals }
            : { text: 'Not given', missing: true as const };
        return [
          { text: label, to },
          { text: yearSpan([...g.years]), sort: Math.max(...g.years) },
          isSmall(g.undervotes) ? HIDDEN : { text: percent(g.undervotes / g.evals, 1), sort: g.undervotes / g.evals },
          isSmall(g.overvotes) ? HIDDEN : { text: percent(g.overvotes / g.evals, 2), sort: g.overvotes / g.evals },
          topCell,
          g.methodSplitCount === 1 && g.methodTexts[0]
            ? { text: g.methodTexts[0] }
            : g.methodSplitCount > 1
              ? { text: `${g.methodSplitCount} of ${g.records} split` }
              : { text: 'Not split by method', missing: true as const },
        ];
      }),
    },
    note: noteParts.join(' '),
    link: { label: 'Open the blank and over-marked ballots table', to: '/data/cvr-county-forensics-summary' },
  };
}

function plainScannerAlert(raw: string): string {
  if (/unreadable mark/i.test(raw)) return 'Unreadable mark (returned by scanner)';
  if (/could not be read/i.test(raw)) return 'Could not read — re-insert opposite end';
  if (/multiple ballots/i.test(raw)) return 'Multiple ballots detected together';
  if (/accepted blank/i.test(raw)) return 'Voter accepted blank ballot';
  if (/accepted overvot/i.test(raw)) return 'Voter accepted over-marked ballot';
  return OTHER_ALERT_LABEL;
}

function buildRiScannerPanels(store: CoreStore, rawRows: readonly Row[]): DataPanel[] {
  const verified = rawRows.filter((r) => {
    if (str(r.state_abbr).toUpperCase() !== 'RI') return false;
    const total = cleanNumeric(r.total_scans), noErr = cleanNumeric(r.no_error_scan_type_count);
    const jams = cleanNumeric(r.jam_scans), nonJam = cleanNumeric(r.non_jam_error_scans);
    return total !== null && total > 0 && isNonNegInt(total) && isNonNegInt(noErr) &&
      isNonNegInt(jams) && isNonNegInt(nonJam) && noErr! + jams! + nonJam! === total;
  });
  if (verified.length === 0) return [];

  const totalScans = verified.reduce((s, r) => s + cleanNumeric(r.total_scans)!, 0);
  const totalJams = verified.reduce((s, r) => s + cleanNumeric(r.jam_scans)!, 0);
  const totalNonJam = verified.reduce((s, r) => s + cleanNumeric(r.non_jam_error_scans)!, 0);
  const medDuration = computeQuantiles(verified.map((r) => cleanNumeric(r.duration_median_sec)))?.median ?? null;
  const p99Duration = computeQuantiles(verified.map((r) => cleanNumeric(r.duration_p99_sec)))?.median ?? null;
  const year = cleanNumeric(verified[0]!.election_year) ?? 2018;
  const counties = new Set(verified.map((r) => normalizeFips(r.county_fips_2022)).filter(Boolean));
  const twoSheetNames = joinWords([...new Set(
    verified.filter((r) => cleanNumeric(r.ballot_sheets) === 2 || boolVal(r.bilingual_ballot_flag) === true)
      .map((r) => normalizeFips(r.county_fips_2022)),
  )].filter((f) => store.countiesByFips.has(f)).map((f) => store.countiesByFips.get(f)!.name));
  const skipped = rawRows.length - verified.length;

  const alertCounts = new Map<string, number>();
  const strataMap = new Map<string, { sheets: number; bilingual: boolean; scanners: number; munis: Set<string>; scans: number; jams: number; nonJam: number; means: number[] }>();
  for (const r of verified) {
    const label = plainScannerAlert(str(r.top_error_scan_type));
    alertCounts.set(label, (alertCounts.get(label) ?? 0) + 1);
    const sheets = cleanNumeric(r.ballot_sheets), bilingual = boolVal(r.bilingual_ballot_flag);
    if (sheets === null || bilingual === null) continue;
    const key = `${sheets}|${bilingual}`;
    const g = strataMap.get(key) ?? { sheets, bilingual, scanners: 0, munis: new Set(), scans: 0, jams: 0, nonJam: 0, means: [] };
    g.scanners += 1; g.scans += cleanNumeric(r.total_scans)!;
    g.jams += cleanNumeric(r.jam_scans)!; g.nonJam += cleanNumeric(r.non_jam_error_scans)!;
    const muni = str(r.municipality_name); if (muni) g.munis.add(muni);
    const meanSec = cleanNumeric(r.duration_mean_sec); if (meanSec !== null) g.means.push(meanSec);
    strataMap.set(key, g);
  }

  const primaryBars: Array<{ label: string; value: number }> = [];
  let rolledOther = 0;
  for (const [label, value] of alertCounts) {
    if (label === OTHER_ALERT_LABEL || value < K_SUPPRESSION_THRESHOLD) rolledOther += value;
    else primaryBars.push({ label, value });
  }
  primaryBars.sort((a, b) => b.value - a.value);
  if (rolledOther > 0) primaryBars.push({ label: OTHER_ALERT_LABEL, value: rolledOther });
  const strata = [...strataMap.values()].sort((a, b) => a.sheets - b.sheets || Number(a.bilingual) - Number(b.bilingual));
  const unreadableCount = alertCounts.get('Unreadable mark (returned by scanner)') ?? 0;
  const twoSheetEng = strata.find((g) => g.sheets === 2 && !g.bilingual);
  const twoSheetCaveat = twoSheetEng && twoSheetEng.munis.size === 1
    ? ` (note that the two-sheet English-only group covers just ${countOf(twoSheetEng.munis.size, 'town')}: ${countOf(twoSheetEng.scanners, 'scanner')}, ${countOf(twoSheetEng.jams, 'jam')})`
    : '';

  return [
    {
      id: 'ri-2018-ds200-error-types',
      eyebrow: `Rhode Island, ${year} (${n(verified.length)} optical ballot scanners)`,
      heading: 'Most common alert on each ballot scanner',
      text: 'Each Election Systems & Software (ES&S) DS200 scanner is counted once by its most frequent alert. In-person scanners alert voters to blank, over-marked, or unreadable marks right away; mail ballots do not get that live warning.',
      bars: primaryBars.map((b) => ({ label: b.label, value: b.value, formatted: `${n(b.value)} (${percent(b.value / verified.length)})` })),
      note: `One state, one ${year} election, and one scanner model — not a national failure rate. Counts scanners, not total rejected ballots.`,
      link: { label: 'Open Ballot scanner speed and jams in Rhode Island, 2018', to: '/data/ri-2018-ds200-scanner-calibration' },
    },
    {
      id: 'ri-2018-ds200-calibration',
      eyebrow: `Rhode Island, ${year} (${countOf(counties.size, 'county', 'counties')}, ${n(totalScans)} scans)`,
      heading: 'How paper length and alerts differed on optical scanners',
      text: `Across ${n(verified.length)} Election Systems & Software (ES&S) DS200 scanners, physical jams were rare (${percent(totalJams / totalScans, 2)}), while non-jam stops happened on ${percent(totalNonJam / totalScans, 1)} of scans (${n(unreadableCount)} of ${n(verified.length)} scanners stopped most often for an unreadable mark). Two-sheet ballots saw more non-jam stops than single-sheet ballots for both English-only and bilingual layouts${twoSheetCaveat}.`,
      table: {
        columns: ['Ballot layout', 'Scanners', 'Total scans', 'Jam share', 'Non-jam stops', 'Average scan time'],
        rows: strata.map((g) => {
          const medMean = computeQuantiles(g.means)?.median ?? null;
          return [
            { text: `${g.sheets} ${g.sheets === 1 ? 'sheet' : 'sheets'} · ${g.bilingual ? 'Bilingual' : 'English only'}` },
            { text: `${n(g.scanners)} (${countOf(g.munis.size, 'town')})`, sort: g.scanners },
            { text: n(g.scans), sort: g.scans },
            { text: percent(g.jams / g.scans, 2), sort: g.jams / g.scans },
            { text: percent(g.nonJam / g.scans, 1), sort: g.nonJam / g.scans },
            medMean !== null ? { text: `${medMean.toFixed(1)} sec`, sort: medMean } : { text: 'Not given', missing: true as const },
          ];
        }),
      },
      note:
        `Scope: one state, one ${year} election, and one scanner model — not a national equipment failure rate. ` +
        `The table shows each group’s typical scanner average (pulled up by stops); across all ${n(verified.length)} scanners, the middle single scan took ${medDuration !== null ? `${medDuration.toFixed(1)} sec` : 'not given'} and the 99th-percentile scan took ${p99Duration !== null ? `${p99Duration.toFixed(1)} sec` : 'not given'}. ` +
        'Those times measure how long a scanner took with a ballot, not how long voters waited in line. ' +
        `${twoSheetNames ? `Every bilingual and two-sheet scanner was in ${twoSheetNames}, so one election cannot separate sheet count, city rules, and bilingual layout. ` : ''}` +
        `Uses no-error scans + jams + non-jam stops = total scans across ${n(verified.length)} verified scanners${skipped > 0 ? ` (${countOf(skipped, 'row')} excluded for missing or conflicting counts)` : ''}; the source’s overlapping successful-scan column is excluded.`,
      link: { label: 'Open Ballot scanner speed and jams in Rhode Island, 2018', to: '/data/ri-2018-ds200-scanner-calibration' },
    },
  ];
}

export async function residualCvrScannersPanels(
  store: CoreStore,
  loadOptional: OptionalPanelLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const load = (alias: string, cols: readonly string[]): Promise<Row[]> =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias)
      ? Promise.resolve([])
      : loadOptional(alias, [...cols]);
  const [forensics, methodRows, riRows] = await Promise.all([
    load('cvr-county-forensics-summary', CVR_FORENSICS_COLUMNS),
    load('cvr-county-ballot-method-summary', CVR_METHODS_COLUMNS),
    load('ri-2018-ds200-scanner-calibration', RI_DS200_COLUMNS),
  ]);
  const cvrPanel = buildCvrForensicsPanel(store, forensics, methodRows);
  const riPanels = buildRiScannerPanels(store, riRows);
  return [...(riPanels[0] ? [riPanels[0]] : []), ...(cvrPanel ? [cvrPanel] : []), ...(riPanels[1] ? [riPanels[1]] : [])];
}
