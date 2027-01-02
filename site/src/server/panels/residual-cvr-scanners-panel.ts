/**
 * `/topics/machines`: how often voters leave a race blank, from the election offices' own ballot records
 * that fit the official totals, and how often a ballot scanner stops, from Rhode Island's scanners in 2018.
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

// Deliberately omit `successful_scans`: upstream notes it overlaps with errors on all 555 scanners.
export const RI_DS200_COLUMNS = [
  'state_abbr', 'county_fips_2022', 'municipality_name', 'election_year', 'total_scans',
  'jam_scans', 'non_jam_error_scans', 'no_error_scan_type_count', 'duration_mean_sec',
  'ballot_sheets', 'bilingual_ballot_flag', 'top_error_scan_type',
] as const;

const RECONCILED_GRADES = new Set(['reconciled_strict_1pct', 'reconciled_within_5pct']);
const HIDDEN = { text: 'Hidden', missing: true as const };
const NOT_IN_TABLES = { text: 'Not in our tables', missing: true as const };
const n = (v: number) => Math.round(v).toLocaleString('en-US');
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
const isSmall = (v: number | null) => v !== null && v > 0 && v < K_SUPPRESSION_THRESHOLD;
const isNonNegInt = (v: number | null) => v !== null && Number.isInteger(v) && v >= 0;
const isPresidentialRace = (name: string) =>
  /\bpresident(?:ial)?\b/i.test(name) && /\b(?:vice|electors?|united states)\b/i.test(name);
const placeLink = (store: CoreStore, abbr: string, rawFips: string) => {
  const fips = normalizeFips(rawFips);
  return /^\d{5}$/.test(fips) && store.countiesByFips.has(fips) ? countyPath(abbr, fips) : statePath(abbr);
};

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

interface StateCvrAgg {
  abbr: string; records: number; years: Set<number>; places: Set<string>;
  onlyLabel: string; onlyFips: string; onlyGrain: string;
  races: number; blank: number; tooMany: number;
  president: { ballots: number; uncounted: number; hidden: boolean } | null;
}

/** How often voters leave a race blank, in the ballot records that tell a blank from too many marks. */
function buildBlankRacesPanel(store: CoreStore, rows: readonly Row[]): DataPanel | null {
  let fromOthers = 0, candidateOnly = 0, suppressed = 0, otherOfficial = 0, inconsistent = 0;
  const otherTopRace: string[] = [];
  const byState = new Map<string, StateCvrAgg>();
  interface EligibleCvrRow {
    abbr: string; year: number; geo: string; grain: string; label: string; fips: string;
    races: number; blank: number; tooMany: number;
    topName: string; ballots: number | null; noVote: number | null;
  }
  const eligible: EligibleCvrRow[] = [];
  const subStateYears = new Set<string>();

  for (const r of rows) {
    if (str(r.trust_lane) !== 'official') { fromOthers += 1; continue; }
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;
    const mode = str(r.residual_reporting_mode);
    if (mode === 'candidate_selections_only') { candidateOnly += 1; continue; }
    if (boolVal(r.is_suppressed) !== false) { suppressed += 1; continue; }
    const year = cleanNumeric(r.Year), geo = str(r.geo_code);
    const ok = boolVal(r.reconciled_vs_official) === true && boolVal(r.partial_cvr_coverage) === false &&
      RECONCILED_GRADES.has(str(r.reconciliation_grade)) && str(r.election_type) === 'general' && mode === 'separable_explicit';
    if (!ok || !year || !geo) { otherOfficial += 1; continue; }

    const races = cleanNumeric(r.all_contests_ballot_evaluations);
    const blank = cleanNumeric(r.all_contests_undervotes);
    const tooMany = cleanNumeric(r.all_contests_overvotes);
    const uncounted = cleanNumeric(r.all_contests_residual_votes);
    if (races === null || races <= 0 || blank === null || tooMany === null || uncounted === null) { inconsistent += 1; continue; }
    if (races < K_SUPPRESSION_THRESHOLD || isSmall(blank) || isSmall(tooMany) || isSmall(uncounted) || isSmall(races - uncounted)) {
      suppressed += 1; continue;
    }
    if (Math.abs(blank + tooMany - uncounted) > 0.5 || uncounted > races) { inconsistent += 1; continue; }

    const grain = str(r.geo_grain).toLowerCase();
    if (grain && grain !== 'state') subStateYears.add(`${abbr}:${year}`);
    eligible.push({
      abbr, year, geo, grain,
      label: expandGeoLabel(store, abbr, str(r.canonical_geo_label) || nameOf(store, abbr)),
      fips: str(r.county_fips_2022), races, blank, tooMany,
      topName: str(r.top_contest_name),
      ballots: cleanNumeric(r.top_contest_ballots_evaluated),
      noVote: cleanNumeric(r.top_contest_residual_votes),
    });
  }

  // Prevent double-counting if both `state` and sub-state (`county`, `city`, `multi_county_city`, etc.) rows exist for the same (State_Abbr, Year).
  for (const r of eligible) {
    if (r.grain === 'state' && subStateYears.has(`${r.abbr}:${r.year}`)) continue;
    const g: StateCvrAgg = byState.get(r.abbr) ?? {
      abbr: r.abbr, records: 0, years: new Set(), places: new Set(),
      onlyLabel: r.label, onlyFips: r.fips, onlyGrain: r.grain,
      races: 0, blank: 0, tooMany: 0, president: null,
    };
    g.records += 1; g.years.add(r.year); g.places.add(r.geo);
    g.races += r.races; g.blank += r.blank; g.tooMany += r.tooMany;

    // The table has the votes of one race for each place: the one on the most ballots.
    if (r.topName && !isPresidentialRace(r.topName)) otherTopRace.push(`${r.label} (${r.year})`);
    else if (r.topName && r.ballots !== null && r.noVote !== null && r.noVote <= r.ballots) {
      g.president ??= { ballots: 0, uncounted: 0, hidden: false };
      if (isSmall(r.noVote) || r.ballots < K_SUPPRESSION_THRESHOLD || isSmall(r.ballots - r.noVote)) g.president.hidden = true;
      else { g.president.ballots += r.ballots; g.president.uncounted += r.noVote; }
    }
    byState.set(r.abbr, g);
  }

  const states = [...byState.values()].sort((a, b) => b.races - a.races || a.abbr.localeCompare(b.abbr));
  if (states.length === 0) return null;
  const sum = (pick: (g: StateCvrAgg) => number) => states.reduce((total, g) => total + pick(g), 0);
  const records = sum((g) => g.records), races = sum((g) => g.races);
  const presidentBallots = sum((g) => (g.president && !g.president.hidden ? g.president.ballots : 0));
  const presidentUncounted = sum((g) => (g.president && !g.president.hidden ? g.president.uncounted : 0));
  const years = yearSpan(states.flatMap((g) => [...g.years]));
  const leftOut = [
    [fromOthers, 'from other groups, because they can hold the same ballots'],
    [candidateOnly, 'with only the votes for candidates'],
    [suppressed, 'where a group of 1 to 10 ballots is hidden for privacy'],
    [otherOfficial, 'that put blanks and too many marks together, don\'t fit the official totals, cover only a part of the vote, or aren\'t from a general election'],
    [inconsistent, 'with numbers that don\'t add up'],
  ].filter(([count]) => Number(count) > 0).map(([count, why]) => `${n(Number(count))} ${why}`);

  return {
    id: 'cvr-residual-breakdown',
    eyebrow: `Election offices' ballot records, ${years}`,
    heading: 'How often do voters leave a race blank?',
    text: [
      `In ${countOf(records, 'set')} of ballot records from ${countStates(states.map((g) => g.abbr))}, voters left ${percent(sum((g) => g.blank) / races, 1)} of the races on their ballots blank.`,
      `Marking too many candidates was rare: ${percent(sum((g) => g.tooMany) / races, 2)}.`,
      presidentBallots > 0 ? `In the race for president, blanks and too many marks together were ${percent(presidentUncounted / presidentBallots, 1)}.` : '',
      'A blank can be the voter\'s choice. The records don\'t say why a race was left blank.',
    ].filter(Boolean).join(' '),
    table: {
      columns: ['Place', 'Races left blank', 'Too many marks', 'No valid vote for president', 'Years'],
      rows: states.map((g) => {
        const single = g.places.size === 1;
        const sets = g.records > g.places.size ? `, ${countOf(g.records, 'set')}` : '';
        const label = !single ? `${nameOf(store, g.abbr)} (${countOf(g.places.size, 'county', 'counties')}${sets})`
          : g.onlyGrain === 'state' ? `${nameOf(store, g.abbr)} (statewide${sets})`
          : `${g.onlyLabel}${g.records > 1 ? ` (${countOf(g.records, 'set')})` : ''}`;
        return [
          { text: label, to: single && g.onlyGrain !== 'state' ? placeLink(store, g.abbr, g.onlyFips) : statePath(g.abbr) },
          { text: percent(g.blank / g.races, 1), sort: g.blank / g.races },
          { text: percent(g.tooMany / g.races, 2), sort: g.tooMany / g.races },
          g.president?.hidden ? HIDDEN
            : g.president ? { text: percent(g.president.uncounted / g.president.ballots, 1), sort: g.president.uncounted / g.president.ballots }
            : NOT_IN_TABLES,
          { text: yearSpan([...g.years]), sort: Math.max(...g.years) },
        ];
      }),
    },
    note: [
      'Only races with one winner are counted. Where voters rank the candidates, only their first choice counts.',
      'These places aren\'t a sample of the country: they are the ones whose records tell a blank from too many marks and fit the official totals.',
      otherTopRace.length > 0 ? `The column on president leaves out ${joinWithLimit(otherTopRace, 4)}. For each place, our table gives only the race on the most ballots, and there it was another one.` : '',
      leftOut.length > 0 ? `We left out these sets of records: ${leftOut.join('; ')}.` : '',
    ].filter(Boolean).join(' '),
    link: { label: 'Open the table of blank and over-marked ballots', to: '/data/cvr-county-forensics-summary' },
  };
}

const OTHER_MESSAGE = 'Something else';
/** What the scanner's message says, in the order in which they are looked for. */
const SCANNER_MESSAGES: ReadonlyArray<readonly [RegExp, string]> = [
  [/unreadable mark/i, 'It gave a ballot back because of a mark it couldn\'t read'],
  [/could not be read/i, 'It couldn\'t read a ballot, which had to go in the other way round'],
  [/multiple ballots/i, 'It found more than one ballot at a time'],
  [/accepted blank/i, 'The voter turned in a blank ballot after a warning'],
  [/accepted overvot/i, 'The voter turned in a ballot with too many marks after a warning'],
];
const plainMessage = (raw: string) => SCANNER_MESSAGES.find(([pattern]) => pattern.test(raw))?.[1] ?? OTHER_MESSAGE;

interface ScannerGroup { sheets: number; bilingual: boolean; scanners: number; towns: Set<string>; counties: Set<string>; scans: number; jams: number; stops: number; means: number[] }

function buildScannerPanel(store: CoreStore, rawRows: readonly Row[]): DataPanel | null {
  const messages = new Map<string, number>();
  const groups = new Map<string, ScannerGroup>();
  let scanners = 0, skipped = 0, year: number | null = null;
  for (const r of rawRows) {
    const scans = cleanNumeric(r.total_scans), noErr = cleanNumeric(r.no_error_scan_type_count);
    const jams = cleanNumeric(r.jam_scans), stops = cleanNumeric(r.non_jam_error_scans);
    const sheets = cleanNumeric(r.ballot_sheets), bilingual = boolVal(r.bilingual_ballot_flag);
    if (str(r.state_abbr).toUpperCase() !== 'RI' || !scans || ![scans, noErr, jams, stops].every(isNonNegInt) ||
      noErr! + jams! + stops! !== scans || sheets === null || bilingual === null) { skipped += 1; continue; }
    scanners += 1;
    year ??= cleanNumeric(r.election_year);
    const message = plainMessage(str(r.top_error_scan_type));
    messages.set(message, (messages.get(message) ?? 0) + 1);
    const key = `${sheets}|${bilingual}`;
    const g = groups.get(key) ?? { sheets, bilingual, scanners: 0, towns: new Set<string>(), counties: new Set<string>(), scans: 0, jams: 0, stops: 0, means: [] };
    g.scanners += 1; g.scans += scans; g.jams += jams!; g.stops += stops!;
    const muni = str(r.municipality_name); if (muni) g.towns.add(muni);
    g.counties.add(normalizeFips(r.county_fips_2022));
    const mean = cleanNumeric(r.duration_mean_sec); if (mean !== null) g.means.push(mean);
    groups.set(key, g);
  }
  if (scanners === 0) return null;

  const layouts = [...groups.values()].sort((a, b) => a.sheets - b.sheets || Number(a.bilingual) - Number(b.bilingual));
  const total = (pick: (g: ScannerGroup) => number, of: readonly ScannerGroup[] = layouts) => of.reduce((s, g) => s + pick(g), 0);
  const scans = total((g) => g.scans);
  const stopShare = (of: readonly ScannerGroup[]) => total((g) => g.stops, of) / total((g) => g.scans, of);
  const one = layouts.filter((g) => g.sheets === 1), two = layouts.filter((g) => g.sheets === 2);
  const special = layouts.filter((g) => g.sheets > 1 || g.bilingual);
  const specialCountyFips = [...new Set(special.flatMap((g) => [...g.counties]))];
  const specialCounties = specialCountyFips.map((f) => store.countiesByFips.get(f)?.name).filter((name): name is string => Boolean(name)).sort();
  const common = [...messages].filter(([m, count]) => m !== OTHER_MESSAGE && count >= K_SUPPRESSION_THRESHOLD).sort((a, b) => b[1] - a[1]);
  const rest = scanners - common.reduce((s, [, count]) => s + count, 0);
  const bars = [...common, ...(rest > 0 ? [[OTHER_MESSAGE, rest] as const] : [])];

  return {
    id: 'ri-2018-ds200-calibration',
    eyebrow: `Rhode Island, ${year}`,
    heading: 'How often does a ballot scanner stop?',
    text: [
      `In ${year}, ballots went into ${n(scanners)} scanners in Rhode Island ${n(scans)} times. Paper jams were rare (${percent(total((g) => g.jams) / scans, 2)}), but on ${percent(stopShare(layouts), 1)} the scanner stopped for something else.`,
      one.length > 0 && two.length > 0 ? `It was ${percent(stopShare(two), 1)} where the ballot had two sheets, and ${percent(stopShare(one), 1)} where it had one.` : '',
      'The bars count the scanners by what stopped them most often.',
    ].filter(Boolean).join(' '),
    bars: bars.map(([label, value]) => ({ label, value, formatted: `${n(value)} (${percent(value / scanners)})` })),
    table: {
      columns: ['Ballot', 'Stopped for something else', 'Jammed', 'Seconds for a ballot', 'Times a ballot went in', 'Scanners'],
      rows: layouts.map((g) => {
        const seconds = computeQuantiles(g.means)?.median ?? null;
        return [
          { text: `${countOf(g.sheets, 'sheet')}, ${g.bilingual ? 'two languages' : 'English only'}` },
          { text: percent(g.stops / g.scans, 1), sort: g.stops / g.scans },
          { text: percent(g.jams / g.scans, 2), sort: g.jams / g.scans },
          seconds !== null ? { text: seconds.toFixed(1), sort: seconds } : NOT_IN_TABLES,
          { text: n(g.scans), sort: g.scans },
          { text: g.towns.size > 0 ? `${n(g.scanners)} (${countOf(g.towns.size, 'town')})` : n(g.scanners), sort: g.scanners },
        ];
      }),
    },
    note: [
      'This is one election in one state, with one kind of scanner (the DS200 by Election Systems & Software), so it says little about others.',
      specialCounties.length > 0 && specialCounties.length === specialCountyFips.length ? `All the towns with two sheets or two languages are in ${joinWords(specialCounties)}, so we can't tell whether the ballots or the places made the difference.` : '',
      'The seconds are the middle one of the scanners\' averages. They are the time that the scanner took, not the time that voters waited in line.',
      skipped > 0 ? `${countOf(skipped, 'scanner')} ${skipped === 1 ? 'is' : 'are'} left out because the numbers are missing or don't add up.` : '',
    ].filter(Boolean).join(' '),
    link: { label: 'Open the table of Rhode Island\'s scanners', to: '/data/ri-2018-ds200-scanner-calibration' },
  };
}

export async function residualCvrScannersPanels(
  store: CoreStore,
  loadOptional: OptionalPanelLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const load = (alias: string, cols: readonly string[]): Promise<Row[]> =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias)
      ? Promise.resolve([])
      : loadOptional(alias, [...cols]);
  const [ballotRecords, scanners] = await Promise.all([
    load('cvr-county-forensics-summary', CVR_FORENSICS_COLUMNS),
    load('ri-2018-ds200-scanner-calibration', RI_DS200_COLUMNS),
  ]);
  return [buildBlankRacesPanel(store, ballotRecords), buildScannerPanel(store, scanners)].filter((p) => p !== null);
}
