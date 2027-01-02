// Sub-county polling access panels for /topics/polling-places: 2016 building types and
// visit times by the polling place's neighborhood (Chen and others, 2022) plus NC polling-place addresses, 2020-2026.
// Aggregate non-causal summaries only; never projects addresses or restricted daily/check-in tables.
import { countyPath, STATE_ABBR_BY_NAME, STATE_NAME_BY_ABBR } from '../../places.js';
import { cleanNumeric, computeQuantiles, formatMeasureValue } from '../analytics.js';
import { is50StateOrDc, str, type CoreStore } from '../core-store.js';
import { formatDay, isIsoDay } from '../law-status.js';
import { capitalize, countOf, countStates, joinWords, perHundred, perHundredShort } from '../narrative.js';
import { POLLING_PLACE_YEARS } from '../offices.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel } from '../types.js';

type Row = Record<string, unknown>;
type PanelCell = NonNullable<DataPanel['table']>['rows'][number][number];
export type OptionalTableLoader = (tableName: string, columns?: string[]) => Promise<Row[]>;

const MAX_NC_ROWS = 10;
const MIN_GROUP_OBS = 11;
const MIN_WITHIN_STATE_OBS = 200;
const SQUARE_FEET = 10.7639;
const ALL_51_ABBRS = [...STATE_NAME_BY_ABBR.keys()];

export const CHEN_BUILDINGS_COLUMNS = [
  'state_name', 'facility_category', 'precincts_in_poll',
  'building_match', 'pseudo_building', 'building_area_m2',
] as const;
export const CHEN_WAITS_COLUMNS = [
  'state_abbr', 'voter_obs_n', 'wait_mean_minutes',
  'wait_over_30min_count', 'facility_category', 'bg_race_black_share',
  'bg_race_hispanic_share', 'bg_race_white_share', 'bg_poverty_share',
] as const;
export const NC_PLACES_COLUMNS = [
  'election_year', 'election_dt', 'state_abbr', 'county_fips_2022',
  'county_name', 'polling_place_id', 'polling_place_name', 'site_key_norm',
] as const;
export const DISASTER_COLUMNS = [
  'disaster_number', 'election_year', 'county_fips_2020', 'incident_type', 'incident_begin_date', 'declaration_date',
] as const;

const BUILDING_LABELS: Readonly<Record<string, string>> = {
  Public: 'Public buildings', School: 'Schools', Religious: 'Churches and other religious sites',
  Private: 'Private buildings', Commercial: 'Commercial spaces', Medical: 'Medical facilities',
};
const BG_GROUPS = [
  ['black', 'Mostly Black'],
  ['hispanic', 'Mostly Hispanic'],
  ['mixed', 'Other or no single majority'],
  ['white', 'Mostly white'],
] as const;
type BgGroupKey = (typeof BG_GROUPS)[number][0];

/** Said with every time from the smartphone study. */
const WHAT_TIME_MEANS =
  "The time includes walking in, checking in and voting, so don't compare it with the waits in line from the voter survey on this page. " +
  "People without a smartphone that shares its location aren't in the data.";

const n = (v: number) => Math.round(v).toLocaleString('en-US');
const pct = (v: number | null) => formatMeasureValue(v, 'percent');
const mins = (v: number) => `${v.toFixed(1)} ${v.toFixed(1) === '1.0' ? 'minute' : 'minutes'}`;
const titleCase = (s: string) => s.toLowerCase().replace(/\b([a-z])/g, (m) => m.toUpperCase());
const stateName = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? STATE_NAME_BY_ABBR.get(abbr) ?? abbr;
const missingStatesList = (store: CoreStore, present: ReadonlySet<string>) =>
  ALL_51_ABBRS.filter((a) => !present.has(a)).map((a) => stateName(store, a)).sort((a, b) => a.localeCompare(b));
const missingCell = (text = 'Not given'): PanelCell => ({ text, missing: true });
const numCell = (v: number | null, text?: string): PanelCell => (v === null ? missingCell() : { text: text ?? n(v), sort: v });
const deltaCell = (v: number): PanelCell => ({ text: v > 0 ? `+${n(v)}` : v < 0 ? `−${n(-v)}` : '0', sort: v });

interface WaitAgg { obs: number; weightedMin: number; over30Obs: number; over30Count: number; places: number; }
const newWaitAgg = (): WaitAgg => ({ obs: 0, weightedMin: 0, over30Obs: 0, over30Count: 0, places: 0 });
const waitMean = (a: WaitAgg | undefined) => (a && a.obs > 0 ? a.weightedMin / a.obs : null);
const safeOver30Share = (a: WaitAgg | undefined) =>
  a && a.over30Obs >= MIN_GROUP_OBS && (a.over30Count === 0 || (a.over30Count >= MIN_GROUP_OBS && a.over30Obs - a.over30Count >= MIN_GROUP_OBS))
    ? a.over30Count / a.over30Obs
    : null;
function addWaitObs(agg: WaitAgg, obs: number, meanMin: number, over30: number | null): void {
  agg.places += 1;
  agg.obs += obs;
  agg.weightedMin += meanMin * obs;
  if (over30 !== null && over30 <= obs) { agg.over30Obs += obs; agg.over30Count += over30; }
}

/** One polling place. The shares are those of the Census block group it is in, as the study has them, not of its voters. */
interface CleanWaitRow {
  stateAbbr: string; obs: number; meanMin: number; over30: number | null;
  category: string; bgGroup: BgGroupKey | null; otherMajority: boolean; poverty: number | null;
}

function classifyBgGroup(black: number | null, hisp: number | null, white: number | null): { bgGroup: BgGroupKey | null; otherMajority: boolean } {
  if (black === null || hisp === null || white === null) return { bgGroup: null, otherMajority: false };
  if (black >= 0.5 && black > hisp && black > white) return { bgGroup: 'black', otherMajority: false };
  if (hisp >= 0.5 && hisp > black && hisp > white) return { bgGroup: 'hispanic', otherMajority: false };
  if (white >= 0.5 && white > black && white > hisp) return { bgGroup: 'white', otherMajority: false };
  return { bgGroup: 'mixed', otherMajority: 1 - black - hisp - white >= 0.5 };
}

function parseWaitRows(store: CoreStore, rows: Row[]): { clean: CleanWaitRow[]; droppedInvalid: number } {
  const clean: CleanWaitRow[] = [];
  let droppedInvalid = 0;
  for (const r of rows) {
    const abbr = str(r.state_abbr).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;
    const obs = cleanNumeric(r.voter_obs_n), meanMin = cleanNumeric(r.wait_mean_minutes);
    if (!obs || obs <= 0 || meanMin === null) { droppedInvalid += 1; continue; }
    const rawOver30 = cleanNumeric(r.wait_over_30min_count);
    const { bgGroup, otherMajority } = classifyBgGroup(
      cleanNumeric(r.bg_race_black_share, { maxRate: 1 }),
      cleanNumeric(r.bg_race_hispanic_share, { maxRate: 1 }),
      cleanNumeric(r.bg_race_white_share, { maxRate: 1 }),
    );
    clean.push({
      stateAbbr: abbr, obs, meanMin,
      over30: rawOver30 !== null && rawOver30 <= obs ? rawOver30 : null,
      category: str(r.facility_category), bgGroup, otherMajority,
      poverty: cleanNumeric(r.bg_poverty_share, { maxRate: 1 }),
    });
  }
  return { clean, droppedInvalid };
}

function compareStates(rows: readonly CleanWaitRow[], pick: (r: CleanWaitRow) => 'a' | 'b' | null, fullGap?: number | null) {
  const byState = new Map<string, { a: WaitAgg; b: WaitAgg }>();
  const totA = newWaitAgg(), totB = newWaitAgg();
  for (const r of rows) {
    const side = pick(r);
    if (!side) continue;
    const pair = byState.get(r.stateAbbr) ?? { a: newWaitAgg(), b: newWaitAgg() };
    addWaitObs(pair[side], r.obs, r.meanMin, r.over30);
    addWaitObs(side === 'a' ? totA : totB, r.obs, r.meanMin, r.over30);
    byState.set(r.stateAbbr, pair);
  }
  const comparableAbbrs: string[] = [];
  let aLonger = 0;
  let loo: { stateAbbr: string; looGap: number; shift: number } | null = null;
  for (const [stateAbbr, { a, b }] of byState) {
    if (a.obs >= MIN_WITHIN_STATE_OBS && b.obs >= MIN_WITHIN_STATE_OBS) {
      comparableAbbrs.push(stateAbbr);
      if ((waitMean(a) ?? 0) > (waitMean(b) ?? 0)) aLonger += 1;
    }
    if (
      fullGap != null && a.obs >= MIN_GROUP_OBS && b.obs >= MIN_GROUP_OBS
      && totA.obs - a.obs >= MIN_GROUP_OBS && totB.obs - b.obs >= MIN_GROUP_OBS
    ) {
      const looGap = (totA.weightedMin - a.weightedMin) / (totA.obs - a.obs) - (totB.weightedMin - b.weightedMin) / (totB.obs - b.obs);
      const shift = Math.abs(looGap - fullGap);
      if (!loo || shift > loo.shift) loo = { stateAbbr, looGap, shift };
    }
  }
  return { comparableAbbrs, aLonger, loo: loo ? { stateAbbr: loo.stateAbbr, looGap: loo.looGap } : null };
}

function buildBuildingsPanel(store: CoreStore, buildingRows: Row[], waitRows: readonly CleanWaitRow[]): DataPanel | null {
  const cats = new Map<string, { sites: number; multi: number; precKnown: number; areas: number[] }>();
  const states = new Set<string>();
  let totalSites = 0, matchedReal = 0, totalMulti = 0, totalPrecKnown = 0;
  for (const r of buildingRows) {
    const abbr = STATE_ABBR_BY_NAME[str(r.state_name)] ?? '';
    const cat = str(r.facility_category);
    if (!is50StateOrDc(store, abbr) || !cat) continue;
    totalSites += 1; states.add(abbr);
    const entry = cats.get(cat) ?? { sites: 0, multi: 0, precKnown: 0, areas: [] };
    entry.sites += 1;
    const prec = cleanNumeric(r.precincts_in_poll);
    if (prec !== null && prec >= 1) { entry.precKnown += 1; totalPrecKnown += 1; if (prec > 1) { entry.multi += 1; totalMulti += 1; } }
    const pseudo = cleanNumeric(r.pseudo_building) === 1, area = cleanNumeric(r.building_area_m2);
    if (cleanNumeric(r.building_match) === 1 && !pseudo && area !== null && area > 0) { matchedReal += 1; entry.areas.push(area); }
    cats.set(cat, entry);
  }
  if (totalSites === 0) return null;

  const waitsByCat = new Map<string, WaitAgg>();
  let totalWaitObs = 0;
  for (const r of waitRows) {
    totalWaitObs += r.obs;
    if (!r.category) continue;
    const agg = waitsByCat.get(r.category) ?? newWaitAgg();
    addWaitObs(agg, r.obs, r.meanMin, r.over30);
    waitsByCat.set(r.category, agg);
  }
  const relVsSchool = compareStates(waitRows, (r) => r.category === 'Religious' ? 'a' : r.category === 'School' ? 'b' : null);
  const missing = missingStatesList(store, states);
  const [religious, school] = [waitMean(waitsByCat.get('Religious')), waitMean(waitsByCat.get('School'))];
  const stateCmp = relVsSchool.comparableAbbrs.length > 0 && religious !== null && school !== null
    ? ` On average, people spent ${mins(religious)} at churches and other religious sites and ${mins(school)} at schools. They spent longer at the religious sites in ${relVsSchool.aLonger} of the ${countStates(relVsSchool.comparableAbbrs)} with at least ${MIN_WITHIN_STATE_OBS} measured visits to both.`
    : '';
  const ranked = [...cats.entries()].sort((a, b) => b[1].sites - a[1].sites);
  const common = ranked.slice(0, 3).map(([cat, g], i) => `${Math.round((g.sites / totalSites) * 100)} ${i ? 'were' : 'in every 100 were'} ${(BUILDING_LABELS[cat] ?? cat).toLowerCase()}`);
  const multiSentence = totalPrecKnown > 0 ? ` ${capitalize(perHundred(totalMulti / totalPrecKnown))} served two or more precincts, the areas that voters are assigned to.` : '';
  const times = waitRows.length > 0
    ? ` The times come from ${n(totalWaitObs)} visits with a smartphone to ${n(waitRows.length)} of the places. ${WHAT_TIME_MEANS}`
    : '';
  return {
    id: 'chen-2016-buildings-waits',
    eyebrow: `Smartphone-location study (Chen and others, 2022), 2016 · ${countStates([...states])}`,
    heading: 'What kinds of buildings did people vote in, and how long did it take?',
    text: `Of ${countOf(totalSites, 'polling place')} in 2016, about ${joinWords(common)}.${multiSentence}${stateCmp}`,
    table: {
      columns: ['Building', 'Polling places', 'Average time there', 'Longer than 30 minutes', 'For 2 or more precincts', 'Typical size (square feet)'],
      rows: ranked.map(([cat, g]) => {
        const w = waitsByCat.get(cat);
        const wm = w && w.obs >= MIN_GROUP_OBS ? waitMean(w) : null;
        const o30 = safeOver30Share(w);
        const medArea = computeQuantiles(g.areas)?.median ?? null;
        const multiShare = g.precKnown > 0 ? g.multi / g.precKnown : null;
        return [
          { text: BUILDING_LABELS[cat] ?? cat },
          numCell(g.sites, `${n(g.sites)} (${pct(g.sites / totalSites)})`),
          numCell(wm, wm === null ? undefined : mins(wm)),
          numCell(o30, o30 === null ? undefined : pct(o30)),
          numCell(multiShare, multiShare === null ? undefined : pct(multiShare)),
          numCell(medArea, medArea === null ? undefined : n(medArea * SQUARE_FEET)),
        ];
      }),
    },
    note: `These are records from 2016, not from a later election.${missing.length ? ` The study has no places in ${joinWords(missing)}.` : ''}${times}${matchedReal > 0 ? ` The sizes come from ${countOf(matchedReal, 'place')} that the study could match to a building on a map.` : ''}`,
    link: { label: 'Open the table of polling places in 2016', to: '/data/chen-2016-polling-buildings' },
  };
}

function buildNeighborhoodWaitPanel(store: CoreStore, waitRows: readonly CleanWaitRow[], droppedInvalid: number): DataPanel | null {
  if (waitRows.length === 0) return null;
  const states = new Set<string>();
  const byGroup = new Map<BgGroupKey, WaitAgg>(BG_GROUPS.map(([k]) => [k, newWaitAgg()]));
  const ge11ByGroup = new Map<BgGroupKey, WaitAgg>(BG_GROUPS.map(([k]) => [k, newWaitAgg()]));
  const pov = { low: newWaitAgg(), mid: newWaitAgg(), high: newWaitAgg() };
  let missingRaceRows = 0, missingRaceObs = 0, otherMajRows = 0;

  for (const r of waitRows) {
    states.add(r.stateAbbr);
    if (r.otherMajority) otherMajRows += 1;
    if (r.bgGroup === null) { missingRaceRows += 1; missingRaceObs += r.obs; }
    else {
      addWaitObs(byGroup.get(r.bgGroup)!, r.obs, r.meanMin, r.over30);
      if (r.obs >= MIN_GROUP_OBS) addWaitObs(ge11ByGroup.get(r.bgGroup)!, r.obs, r.meanMin, r.over30);
    }
    if (r.poverty !== null) addWaitObs(r.poverty < 0.1 ? pov.low : r.poverty < 0.2 ? pov.mid : pov.high, r.obs, r.meanMin, r.over30);
  }
  if (![...byGroup.values()].some((a) => a.obs >= MIN_GROUP_OBS)) return null;

  const bAgg = byGroup.get('black')!, wAgg = byGroup.get('white')!;
  const bwOk = bAgg.obs >= MIN_GROUP_OBS && wAgg.obs >= MIN_GROUP_OBS;
  const bMean = waitMean(bAgg), wMean = waitMean(wAgg), bO30 = safeOver30Share(bAgg), wO30 = safeOver30Share(wAgg);
  const fullGap = bwOk && bMean !== null && wMean !== null ? bMean - wMean : null;
  const cmp = compareStates(waitRows, (r) => r.bgGroup === 'black' ? 'a' : r.bgGroup === 'white' ? 'b' : null, fullGap);
  const lead = bwOk && bMean !== null && wMean !== null
    ? `In 2016, people spent ${mins(bMean)} on average at polling places in mostly Black neighborhoods, and ${mins(wMean)} at polling places in mostly white ones.` +
      (bO30 !== null && wO30 !== null ? ` ${capitalize(perHundred(bO30))} spent longer than 30 minutes in mostly Black neighborhoods, compared with ${perHundredShort(wO30)} in mostly white ones.` : '') +
      (cmp.comparableAbbrs.length ? ` Voting took longer in mostly Black neighborhoods in ${cmp.aLonger} of the ${countStates(cmp.comparableAbbrs)} with at least ${MIN_WITHIN_STATE_OBS} measured visits in both.` : '')
    : 'How long people spent at their polling place in 2016, by the neighborhood that the place is in.';

  const missing = missingStatesList(store, states);
  const ge11B = ge11ByGroup.get('black')!, ge11W = ge11ByGroup.get('white')!;
  const [ge11Bm, ge11Wm, povLow, povHigh] = [waitMean(ge11B), waitMean(ge11W), waitMean(pov.low), waitMean(pov.high)];
  const povOk = pov.low.obs >= MIN_GROUP_OBS && pov.high.obs >= MIN_GROUP_OBS && povLow !== null && povHigh !== null;
  const ge11Ok = ge11B.obs >= MIN_GROUP_OBS && ge11W.obs >= MIN_GROUP_OBS && ge11Bm !== null && ge11Wm !== null;
  const missVisitLabel = missingRaceObs >= MIN_GROUP_OBS ? countOf(missingRaceObs, 'visit') : `fewer than ${MIN_GROUP_OBS} visits`;
  const notes = [
    `A neighborhood is the Census block group that a polling place is in, and "mostly" means at least half of the people who live there. The study doesn't say who the voters were or where they lived.`,
    `The source table lists Black, Hispanic and white shares separately, so majority-Asian, Native or other neighborhoods appear under "Other or no single majority"${otherMajRows > 0 ? ` (${countOf(otherMajRows, 'polling place')})` : ''}.`,
    `The times come from smartphone locations. ${WHAT_TIME_MEANS}`,
    cmp.loo && fullGap !== null ? `${stateName(store, cmp.loo.stateAbbr)} changes the difference between the two most: it is ${mins(fullGap)} with it and ${mins(cmp.loo.looGap)} without it.` : '',
    ge11Ok ? `At the polling places with at least ${MIN_GROUP_OBS} measured visits, the averages are ${mins(ge11Bm)} in mostly Black and ${mins(ge11Wm)} in mostly white neighborhoods.` : '',
    povOk ? `The average was ${mins(povLow)} in neighborhoods where fewer than 10 in every 100 people live in poverty, and ${mins(povHigh)} where 20 or more do.` : '',
    missing.length ? `The study has no visits in ${joinWords(missing)}.` : '',
    missingRaceRows > 0 ? `We left out ${missVisitLabel} in neighborhoods without these numbers.` : '',
    droppedInvalid > 0 ? `We also left out ${countOf(droppedInvalid, 'row')} without a usable number of visits or time.` : '',
  ].filter(Boolean);

  return {
    id: 'chen-2016-neighborhood-waits',
    eyebrow: `Smartphone-location study (Chen and others, 2022), 2016 · ${countStates([...states])}`,
    heading: 'Did voting take longer in some neighborhoods?',
    text: lead,
    table: {
      columns: ['Neighborhood', 'Average time', 'Longer than 30 minutes', 'Visits measured', 'Polling places'],
      rows: BG_GROUPS.map(([key, label]) => {
        const a = byGroup.get(key)!;
        if (a.obs === 0) return [{ text: label }, missingCell(), missingCell(), numCell(0), numCell(0)];
        if (a.obs < MIN_GROUP_OBS) {
          const under = missingCell(`Fewer than ${MIN_GROUP_OBS}`);
          return [{ text: label }, missingCell(), missingCell(), under, under];
        }
        const wm = waitMean(a), o30 = safeOver30Share(a);
        return [{ text: label }, numCell(wm, wm === null ? undefined : mins(wm)), numCell(o30, o30 === null ? undefined : pct(o30)), numCell(a.obs), numCell(a.places)];
      }),
    },
    note: notes.join(' '),
    link: { label: 'Open the table of times by neighborhood', to: '/data/chen-2016-site-bg-wait-summary' },
  };
}

/** With fewer counties than this, a fall in one election doesn't say much about a disaster. */
const MIN_STORM_COUNTIES = 3;

interface NcCounty { fips: string; name: string; /** The addresses in each election, and how many precincts voted there. */ byYear: Map<number, { places: Set<string>; precincts: number }>; }

/** Counties in one federal disaster area that had fewer addresses in one election than in the elections before and after it. */
function disasterDips(counties: readonly NcCounty[], years: readonly number[], dates: ReadonlyMap<number, string>, disasters: readonly Row[]) {
  const count = (c: NcCounty, y: number) => c.byYear.get(y)?.places.size ?? 0;
  const byDisaster = new Map<string, { id: string; before: number; year: number; after: number; kind: string; began: string; counties: NcCounty[] }>();
  for (const [i, year] of years.entries()) {
    const [before, after] = [years[i - 1], years[i + 1]];
    if (before === undefined || after === undefined) continue;
    const dipped = new Map(counties.filter((c) => count(c, year) > 0 && count(c, year) < Math.min(count(c, before), count(c, after))).map((c) => [c.fips, c]));
    for (const d of disasters) {
      const c = dipped.get(str(d.county_fips_2020));
      const id = str(d.disaster_number), kind = str(d.incident_type).toLowerCase();
      const declared = str(d.declaration_date), began = str(d.incident_begin_date);
      if (!c || cleanNumeric(d.election_year) !== year || !/^\d+$/.test(id) || !kind || !isIsoDay(declared) || !isIsoDay(began) || declared >= dates.get(year)!) continue;
      const key = `${year}|${id}`;
      const found = byDisaster.get(key) ?? { id, before, year, after, kind, began, counties: [] };
      if (!found.counties.includes(c)) found.counties.push(c);
      byDisaster.set(key, found);
    }
  }
  const most = [...byDisaster.values()].sort((a, b) => b.counties.length - a.counties.length || b.year - a.year || a.id.localeCompare(b.id))[0];
  if (!most || most.counties.length < MIN_STORM_COUNTIES) return null;
  const sum = (f: (c: NcCounty) => number) => most.counties.reduce((total, c) => total + f(c), 0);
  return {
    ...most,
    names: most.counties.map((c) => c.name.replace(/ County$/, '')).sort((a, b) => a.localeCompare(b)),
    precincts: sum((c) => c.byYear.get(most.year)!.precincts),
    places: (y: number) => sum((c) => count(c, y)),
  };
}

function buildNcPlacesPanel(store: CoreStore, ncRows: Row[], disasters: readonly Row[]): DataPanel | null {
  const byYear = new Map<number, Map<string, string>>();
  const byCounty = new Map<string, NcCounty>();
  const dates = new Map<number, string>();
  let droppedRows = 0;

  for (const r of ncRows) {
    const yr = cleanNumeric(r.election_year), dt = str(r.election_dt), fips = str(r.county_fips_2022), siteKey = str(r.site_key_norm);
    const validNov = yr !== null && isIsoDay(dt) && dt.startsWith(`${yr}-11-`);
    if (str(r.state_abbr).toUpperCase() !== 'NC' || !validNov || !/^\d{5}$/.test(fips) || !siteKey) {
      droppedRows += 1; continue;
    }
    dates.set(yr, dt);
    // The name says whether an address that left the list may be the same building under another address.
    const cleanName = str(r.polling_place_name).toUpperCase().replace(/[^A-Z0-9]/g, '');
    const yearMap = byYear.get(yr) ?? byYear.set(yr, new Map()).get(yr)!;
    const tag = cleanName.length >= 4 ? `${fips}|${cleanName}` : '';
    if (tag || !yearMap.has(siteKey)) yearMap.set(siteKey, tag);
    const c = byCounty.get(fips) ?? byCounty.set(fips, {
      fips, name: store.countiesByFips.get(fips)?.name ?? titleCase(str(r.county_name)), byYear: new Map(),
    }).get(fips)!;
    const then = c.byYear.get(yr) ?? c.byYear.set(yr, { places: new Set(), precincts: 0 }).get(yr)!;
    then.places.add(siteKey);
    then.precincts += 1;
  }
  const years = [...byYear.keys()].sort((a, b) => a - b);
  if (years.length < 2) return null;
  const firstY = years[0]!, lastY = years.at(-1)!;
  const first = byYear.get(firstY)!, last = byYear.get(lastY)!;
  const gone = [...first].filter(([k]) => !last.has(k)), added = [...last.keys()].filter((k) => !first.has(k));
  // The older files cut long names off, so the start of a name has to do; blank or very short names never match.
  const names = added.map((k) => last.get(k)!).filter(Boolean);
  const sameName = gone.filter(([, old]) => Boolean(old) && names.some((name) => name.startsWith(old) || old.startsWith(name))).length;

  const dip = disasterDips([...byCounty.values()], years, dates, disasters);
  const dipFips = new Set(dip?.counties.map((c) => c.fips) ?? []);
  const counties = [...byCounty.values()].map((c) => {
    const counts = years.map((y) => c.byYear.get(y)?.places.size ?? null);
    const known = counts.filter((v): v is number => v !== null);
    const precincts = (y: number) => c.byYear.get(y)?.precincts ?? 0;
    return { c, counts, delta: (counts.at(-1) ?? 0) - (counts[0] ?? 0), swing: Math.max(...known) - Math.min(...known), fewerPrecincts: precincts(lastY) < precincts(firstY) };
  });
  const ranked = counties
    .filter((x) => x.swing > 0)
    .sort((a, b) =>
      b.swing - a.swing
      || Number(dipFips.has(b.c.fips)) - Number(dipFips.has(a.c.fips))
      || Math.abs(b.delta) - Math.abs(a.delta)
      || a.c.name.localeCompare(b.c.name),
    );
  const table = ranked.slice(0, MAX_NC_ROWS);
  const cutoffSwing = table.length === MAX_NC_ROWS ? table.at(-1)!.swing : null;
  const tiedOmitted = cutoffSwing !== null ? ranked.slice(MAX_NC_ROWS).filter((x) => x.swing === cutoffSwing).length : 0;
  const fewer = counties.filter((x) => x.delta < 0), more = counties.filter((x) => x.delta > 0).length;
  const merged = fewer.filter((x) => x.fewerPrecincts).length;

  const [surveyFirst, surveyLast] = [POLLING_PLACE_YEARS[0]!, POLLING_PLACE_YEARS.at(-1)!];
  const filed = (y: number) => (dip?.counties ?? []).reduce<number | null>((sum, c) => {
    const places = store.countyYearMap.get(`${y}:${c.fips}`)?.pollingPlaces;
    return sum === null || !places ? null : sum + places;
  }, 0);
  const [filedFirst, filedLast] = [filed(surveyFirst), filed(surveyLast)];

  return {
    id: 'nc-polling-place-shifts',
    eyebrow: `North Carolina State Board of Elections, November ${joinWords(years.map(String))}`,
    heading: 'How often do polling places move in North Carolina?',
    text:
      `The state's list has ${countOf(first.size, 'address', 'addresses')} for ${firstY} and ${n(last.size)} for ${lastY}. ` +
      `Many places changed in between: ${n(gone.length)} of the addresses from ${firstY} aren't on the list for ${lastY}, and ${n(added.length)} on it are new.` +
      (dip
        ? ` In ${dip.year}, ${countOf(dip.counties.length, 'county', 'counties')} had fewer addresses for that election only, and were in the federal disaster area of a ${dip.kind} that began on ${formatDay(dip.began)}: ${joinWords(dip.names)}. ` +
          `Their ${countOf(dip.precincts, 'precinct')} voted at ${n(dip.places(dip.year))} addresses, after ${n(dip.places(dip.before))} in ${dip.before} and before ${n(dip.places(dip.after))} in ${dip.after}.`
        : ''),
    table: {
      columns: ['County', ...years.map(String), `Change (${firstY}–${lastY})`],
      rows: table.map(({ c, counts, delta }) => [{ text: c.name, to: countyPath('NC', c.fips) }, ...counts.map((v) => numCell(v)), deltaCell(delta)]),
    },
    note: [
      tiedOmitted > 0
        ? `These are the ${MAX_NC_ROWS} counties with the biggest difference between any two of the elections (${countOf(tiedOmitted, 'other county', 'other counties')} also changed by ${countOf(cutoffSwing!, 'address', 'addresses')}). An address counts once, also where several precincts vote there.`
        : 'These are the counties with the biggest difference between any two of the elections. An address counts once, also where several precincts vote there.',
      `Of all ${countOf(counties.length, 'county', 'counties')}, ${n(fewer.length)} had fewer addresses in ${lastY} than in ${firstY}, and ${n(more)} had more.` +
        (merged ? ` In ${n(merged)} of the ${n(fewer.length)}, the county also had fewer precincts, the areas that voters are assigned to.` : ''),
      sameName ? `For at least ${n(sameName)} of the ${n(gone.length)} addresses that left the list, a place with the same name is new on the list for ${lastY} in the same county. These may be the same building with its address written in another way.` : '',
      'The state makes each list before the election, so later changes are missing.',
      dip?.year === surveyLast && filedFirst && filedLast && filedLast >= filedFirst
        ? `The federal survey doesn't show the change of ${surveyLast}: these ${n(dip.counties.length)} counties reported ${countOf(filedFirst, 'polling place')} for ${surveyFirst} and ${n(filedLast)} for ${surveyLast}.`
        : '',
      'Other states may differ.',
      droppedRows > 0 ? `We left out ${countOf(droppedRows, 'row')} without an address or for another kind of election.` : '',
    ].filter(Boolean).join(' '),
    link: { label: "Open North Carolina's list of polling places", to: '/data/nc-2020-2026-polling-places' },
    ...(dip ? { source: { label: "The disaster on FEMA's website", href: `https://www.fema.gov/disaster/${dip.id}` } } : {}),
  };
}

/** Sub-county polling-place panels folded into /topics/polling-places when live tables exist. */
export async function subcountyAccessPanels(
  store: CoreStore,
  loadOptional: OptionalTableLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const load = (alias: string, cols: readonly string[]): Promise<Row[]> =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias) ? Promise.resolve([]) : loadOptional(alias, [...cols]);
  const [buildings, waits, ncRows, disasters] = await Promise.all([
    load('chen-2016-polling-buildings', CHEN_BUILDINGS_COLUMNS),
    load('chen-2016-site-bg-wait-summary', CHEN_WAITS_COLUMNS),
    load('nc-2020-2026-polling-places', NC_PLACES_COLUMNS),
    load('openfema-disasters', DISASTER_COLUMNS),
  ]);
  const { clean, droppedInvalid } = parseWaitRows(store, waits);
  return [
    buildBuildingsPanel(store, buildings, clean),
    buildNeighborhoodWaitPanel(store, clean, droppedInvalid),
    buildNcPlacesPanel(store, ncRows, disasters),
  ].filter((p): p is DataPanel => p !== null);
}
