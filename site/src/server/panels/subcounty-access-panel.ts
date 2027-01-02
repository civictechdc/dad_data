// Sub-county polling access panels for /topics/polling-places: 2016 building types and
// neighborhood visit times (Chen et al., 2022) plus 2020-2026 NC polling-place shifts.
// Aggregate non-causal summaries only; never projects addresses or restricted daily/check-in tables.
import { countyPath, STATE_ABBR_BY_NAME, STATE_NAME_BY_ABBR } from '../../places.js';
import { cleanNumeric, computeQuantiles, formatMeasureValue } from '../analytics.js';
import { is50StateOrDc, str, type CoreStore } from '../core-store.js';
import { countOf, countStates, joinWords, perHundred } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel } from '../types.js';

type Row = Record<string, unknown>;
type PanelCell = NonNullable<DataPanel['table']>['rows'][number][number];
export type OptionalTableLoader = (tableName: string, columns?: string[]) => Promise<Row[]>;

const MAX_NC_ROWS = 10;
const MIN_GROUP_OBS = 11;
const MIN_WITHIN_STATE_OBS = 200;
const ALL_51_ABBRS = [...STATE_NAME_BY_ABBR.keys()].sort();

export const CHEN_BUILDINGS_COLUMNS = [
  'state_name', 'county_fips_2020', 'facility_category', 'precincts_in_poll',
  'building_match', 'pseudo_building', 'building_area_m2',
] as const;
export const CHEN_WAITS_COLUMNS = [
  'state_abbr', 'block_group_fips', 'voter_obs_n', 'wait_mean_minutes',
  'wait_over_30min_count', 'facility_category', 'bg_race_black_share',
  'bg_race_hispanic_share', 'bg_race_white_share', 'bg_poverty_share',
] as const;
export const NC_PLACES_COLUMNS = [
  'election_year', 'election_dt', 'state_abbr', 'county_fips_2022',
  'county_name', 'polling_place_id', 'polling_place_name', 'site_key_norm',
] as const;

const BUILDING_LABELS: Readonly<Record<string, string>> = {
  Public: 'Public buildings', School: 'Schools', Religious: 'Churches and religious sites',
  Private: 'Private buildings', Commercial: 'Commercial spaces', Medical: 'Medical facilities',
};
const BG_GROUPS = [
  ['black', 'Majority-Black block group (50%+)'],
  ['hispanic', 'Majority-Hispanic block group (50%+)'],
  ['mixed', 'No single majority group'],
  ['white', 'Majority-white block group (50%+)'],
] as const;
type BgGroupKey = (typeof BG_GROUPS)[number][0];

const n = (v: number) => Math.round(v).toLocaleString('en-US');
const pct = (v: number | null) => formatMeasureValue(v, 'percent');
const mins = (v: number) => `${v.toFixed(1)} min`;
const titleCase = (s: string) => s.toLowerCase().replace(/\b([a-z])/g, (m) => m.toUpperCase());
const stateName = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? STATE_NAME_BY_ABBR.get(abbr) ?? abbr;
const missingStatesList = (store: CoreStore, present: ReadonlySet<string>) => ALL_51_ABBRS.filter((a) => !present.has(a)).map((a) => stateName(store, a));
const missingCell = (text = 'Not given'): PanelCell => ({ text, missing: true });
const numCell = (v: number | null, text?: string): PanelCell => (v === null ? missingCell() : { text: text ?? n(v), sort: v });
const deltaCell = (v: number): PanelCell => ({ text: v > 0 ? `+${n(v)}` : v < 0 ? `−${n(-v)}` : '0', sort: v });

interface WaitAgg { obs: number; weightedMin: number; over30Obs: number; over30Count: number; bgs: Set<string>; }
const newWaitAgg = (): WaitAgg => ({ obs: 0, weightedMin: 0, over30Obs: 0, over30Count: 0, bgs: new Set() });
const waitMean = (a: WaitAgg | undefined) => (a && a.obs > 0 ? a.weightedMin / a.obs : null);
const over30Share = (a: WaitAgg | undefined) => (a && a.over30Obs > 0 ? a.over30Count / a.over30Obs : null);
function addWaitObs(agg: WaitAgg, obs: number, meanMin: number, over30: number | null, bg?: string): void {
  agg.obs += obs;
  agg.weightedMin += meanMin * obs;
  if (over30 !== null && over30 <= obs) { agg.over30Obs += obs; agg.over30Count += over30; }
  if (bg) agg.bgs.add(bg);
}

interface CleanWaitRow {
  stateAbbr: string; bg: string; obs: number; meanMin: number; over30: number | null;
  category: string; bgGroup: BgGroupKey | null; poverty: number | null;
}

function classifyBgGroup(black: number | null, hisp: number | null, white: number | null): BgGroupKey | null {
  if (black === null || hisp === null || white === null) return null;
  if (black >= 0.5 && black > hisp && black > white) return 'black';
  if (hisp >= 0.5 && hisp > black && hisp > white) return 'hispanic';
  if (white >= 0.5 && white > black && white > hisp) return 'white';
  return 'mixed';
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
    clean.push({
      stateAbbr: abbr, bg: str(r.block_group_fips), obs, meanMin,
      over30: rawOver30 !== null && rawOver30 <= obs ? rawOver30 : null,
      category: str(r.facility_category),
      bgGroup: classifyBgGroup(cleanNumeric(r.bg_race_black_share, { maxRate: 1 }), cleanNumeric(r.bg_race_hispanic_share, { maxRate: 1 }), cleanNumeric(r.bg_race_white_share, { maxRate: 1 })),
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
  let comparable = 0, aLonger = 0;
  let loo: { stateAbbr: string; looGap: number; shift: number } | null = null;
  for (const [stateAbbr, { a, b }] of byState) {
    if (a.obs >= MIN_WITHIN_STATE_OBS && b.obs >= MIN_WITHIN_STATE_OBS) {
      comparable += 1;
      if ((waitMean(a) ?? 0) > (waitMean(b) ?? 0)) aLonger += 1;
    }
    if (fullGap != null && a.obs > 0 && totA.obs > a.obs && totB.obs > b.obs) {
      const looGap = (totA.weightedMin - a.weightedMin) / (totA.obs - a.obs) - (totB.weightedMin - b.weightedMin) / (totB.obs - b.obs);
      const shift = Math.abs(looGap - fullGap);
      if (!loo || shift > loo.shift) loo = { stateAbbr, looGap, shift };
    }
  }
  return { comparable, aLonger, loo: loo ? { stateAbbr: loo.stateAbbr, looGap: loo.looGap } : null };
}

function buildBuildingsPanel(store: CoreStore, buildingRows: Row[], waitRows: readonly CleanWaitRow[]): DataPanel | null {
  const cats = new Map<string, { sites: number; multi: number; precKnown: number; areas: number[] }>();
  const states = new Set<string>();
  const counties = new Set<string>();
  let totalSites = 0, matchedReal = 0, pseudoCount = 0, totalMulti = 0, totalPrecKnown = 0;
  for (const r of buildingRows) {
    const abbr = STATE_ABBR_BY_NAME[str(r.state_name)] ?? '';
    const cat = str(r.facility_category);
    if (!is50StateOrDc(store, abbr) || !cat) continue;
    totalSites += 1;
    states.add(abbr);
    if (str(r.county_fips_2020)) counties.add(str(r.county_fips_2020));
    const entry = cats.get(cat) ?? { sites: 0, multi: 0, precKnown: 0, areas: [] };
    entry.sites += 1;
    const prec = cleanNumeric(r.precincts_in_poll);
    if (prec !== null && prec >= 1) { entry.precKnown += 1; totalPrecKnown += 1; if (prec > 1) { entry.multi += 1; totalMulti += 1; } }
    const pseudo = cleanNumeric(r.pseudo_building) === 1, area = cleanNumeric(r.building_area_m2);
    if (pseudo) pseudoCount += 1;
    if (cleanNumeric(r.building_match) === 1 && !pseudo && area !== null && area > 0) { matchedReal += 1; entry.areas.push(area); }
    cats.set(cat, entry);
  }
  if (totalSites === 0) return null;

  const waitsByCat = new Map<string, WaitAgg>();
  for (const r of waitRows) {
    if (!r.category) continue;
    const agg = waitsByCat.get(r.category) ?? newWaitAgg();
    addWaitObs(agg, r.obs, r.meanMin, r.over30);
    waitsByCat.set(r.category, agg);
  }
  const relVsSchool = compareStates(waitRows, (r) =>
    r.category === 'Religious' ? 'a' : r.category === 'School' ? 'b' : null,
  );
  const missing = missingStatesList(store, states);
  const stateCmp = relVsSchool.comparable > 0
    ? ` In the ${relVsSchool.comparable} states with at least ${MIN_WITHIN_STATE_OBS} visits at both, religious sites averaged longer stays than schools in ${relVsSchool.aLonger}.`
    : '';
  const multiSentence = totalPrecKnown > 0 ? `, ${perHundred(totalMulti / totalPrecKnown)} served two or more precincts` : '';
  return {
    id: 'chen-2016-buildings-waits',
    eyebrow: `Smartphone-location study (Chen et al., 2022), 2016 · ${countStates([...states])}`,
    heading: 'What kinds of buildings hosted voting, and how long did people stay?',
    text: `In 2016 records covering ${countOf(totalSites, 'polling place')} across ${countOf(counties.size, 'county', 'counties')}${multiSentence}.${stateCmp}`,
    table: {
      columns: ['Building type', 'Polling places', 'Share', '2+ precincts', 'Typical size (sq m)', 'Avg time (2016)', 'Over 30 min (2016)'],
      rows: [...cats.entries()].sort((a, b) => b[1].sites - a[1].sites).map(([cat, g]) => {
        const w = waitsByCat.get(cat);
        const wm = w && w.obs >= MIN_GROUP_OBS ? waitMean(w) : null;
        const o30 = w && w.over30Obs >= MIN_GROUP_OBS ? over30Share(w) : null;
        const medArea = computeQuantiles(g.areas)?.median ?? null;
        const multiShare = g.precKnown > 0 ? g.multi / g.precKnown : null;
        return [
          { text: BUILDING_LABELS[cat] ?? cat }, numCell(g.sites),
          numCell(g.sites / totalSites, pct(g.sites / totalSites)),
          numCell(multiShare, multiShare === null ? undefined : pct(multiShare)),
          numCell(medArea, medArea === null ? undefined : n(medArea)),
          numCell(wm, wm === null ? undefined : mins(wm)),
          numCell(o30, o30 === null ? undefined : pct(o30)),
        ];
      }),
    },
    note: `These records are from 2016, not 2024 or 2026${missing.length ? `, and leave out ${joinWords(missing)}` : ''}. Building sizes use only ${n(matchedReal)} sites matched to a real map outline${pseudoCount > 0 ? ` (${n(pseudoCount)} grouped placeholders excluded)` : ''}. Times come from smartphone locations and include walking in, checking in and voting, not just waiting in line. Connecticut uses its eight 2020 counties in this table.`,
    link: { label: 'Open the 2016 polling-building table', to: '/data/chen-2016-polling-buildings' },
  };
}

function buildNeighborhoodWaitPanel(store: CoreStore, waitRows: readonly CleanWaitRow[], droppedInvalid: number): DataPanel | null {
  if (waitRows.length === 0) return null;
  const states = new Set<string>();
  const byGroup = new Map<BgGroupKey, WaitAgg>(BG_GROUPS.map(([k]) => [k, newWaitAgg()]));
  const ge11ByGroup = new Map<BgGroupKey, WaitAgg>(BG_GROUPS.map(([k]) => [k, newWaitAgg()]));
  const pov = { low: newWaitAgg(), mid: newWaitAgg(), high: newWaitAgg() };
  let missingRaceRows = 0, missingRaceObs = 0, missingPovRows = 0;

  for (const r of waitRows) {
    states.add(r.stateAbbr);
    if (r.bgGroup === null) { missingRaceRows += 1; missingRaceObs += r.obs; }
    else {
      addWaitObs(byGroup.get(r.bgGroup)!, r.obs, r.meanMin, r.over30, r.bg);
      if (r.obs >= MIN_GROUP_OBS) addWaitObs(ge11ByGroup.get(r.bgGroup)!, r.obs, r.meanMin, r.over30, r.bg);
    }
    if (r.poverty === null) missingPovRows += 1;
    else addWaitObs(r.poverty < 0.1 ? pov.low : r.poverty < 0.2 ? pov.mid : pov.high, r.obs, r.meanMin, r.over30);
  }
  if (![...byGroup.values()].some((a) => a.obs >= MIN_GROUP_OBS)) return null;

  const bAgg = byGroup.get('black')!, wAgg = byGroup.get('white')!;
  const bwOk = bAgg.obs >= MIN_GROUP_OBS && wAgg.obs >= MIN_GROUP_OBS;
  const bMean = waitMean(bAgg), wMean = waitMean(wAgg), bO30 = over30Share(bAgg), wO30 = over30Share(wAgg);
  const fullGap = bwOk && bMean !== null && wMean !== null ? bMean - wMean : null;
  const cmp = compareStates(waitRows, (r) => r.bgGroup === 'black' ? 'a' : r.bgGroup === 'white' ? 'b' : null, fullGap);
  const textParts = [
    bwOk && bMean !== null && wMean !== null
      ? `In 2016 smartphone records, visits from majority-Black block groups averaged ${mins(bMean)}${bO30 !== null ? ` (${perHundred(bO30)} over 30 minutes)` : ''}, compared with ${mins(wMean)}${wO30 !== null ? ` (${perHundred(wO30)} over 30 minutes)` : ''} from majority-white block groups.`
      : '',
    cmp.comparable > 0
      ? `Within the ${cmp.comparable} states with at least ${MIN_WITHIN_STATE_OBS} visits in both groups, majority-Black block groups averaged longer stays in ${cmp.aLonger} and shorter stays in ${cmp.comparable - cmp.aLonger}.`
      : '',
    cmp.loo && fullGap !== null
      ? `Dropping the single state with the largest shift (${stateName(store, cmp.loo.stateAbbr)}) moves the gap from ${fullGap.toFixed(1)} to ${cmp.loo.looGap.toFixed(1)} min.`
      : '',
  ].filter(Boolean);

  const missing = missingStatesList(store, states);
  const ge11B = ge11ByGroup.get('black')!, ge11W = ge11ByGroup.get('white')!;
  const [ge11Bm, ge11Wm, povLow, povHigh] = [waitMean(ge11B), waitMean(ge11W), waitMean(pov.low), waitMean(pov.high)];
  const povOk = pov.low.obs >= MIN_GROUP_OBS && pov.high.obs >= MIN_GROUP_OBS && povLow !== null && povHigh !== null;
  const ge11Ok = ge11B.obs >= MIN_GROUP_OBS && ge11W.obs >= MIN_GROUP_OBS && ge11Bm !== null && ge11Wm !== null;
  const exclusions = [
    missingRaceRows > 0 ? `${countOf(missingRaceRows, 'row')} (${n(missingRaceObs)} visits) missing neighborhood demographics` : '',
    droppedInvalid > 0 ? `${countOf(droppedInvalid, 'row')} with unusable counts or times` : '',
  ].filter(Boolean);
  const notes = [
    'These figures describe the neighborhood (Census block group) where observed smartphones lived, not the background of individual voters waiting in line.',
    `Time inside measures how long phones stayed in or near the building, not time in line alone. This table covers 2016, not 2024 or 2026${missing.length ? `, and leaves out ${joinWords(missing)}` : ''}. Connecticut uses its eight 2020 counties.`,
    povOk ? `By neighborhood poverty rate, stays averaged ${mins(povLow)} where under 10% live below the poverty line and ${mins(povHigh)} where 20% or more do${missingPovRows > 0 ? ` (${n(missingPovRows)} rows lacked poverty data)` : ''}.` : '',
    ge11Ok ? `Checking only site rows with ${MIN_GROUP_OBS}+ visits gives ${mins(ge11Bm)} for majority-Black block groups and ${mins(ge11Wm)} for majority-white block groups.` : '',
    exclusions.length ? `Excluded: ${exclusions.join(' and ')}.` : '',
  ].filter(Boolean);

  return {
    id: 'chen-2016-neighborhood-waits',
    eyebrow: `Smartphone-location study (Chen et al., 2022), 2016 · ${countStates([...states])}`,
    heading: 'How did 2016 stays vary across neighborhoods?',
    text: textParts.join(' ') || 'Average 2016 smartphone time at polling places by the home neighborhood group.',
    table: {
      columns: ['Neighborhood (block group)', 'Block groups', 'Visits counted', 'Avg time (min)', 'Over 30 min'],
      rows: BG_GROUPS.map(([key, label]) => {
        const a = byGroup.get(key)!, ok = a.obs >= MIN_GROUP_OBS;
        const wm = ok ? waitMean(a) : null, o30 = ok && a.over30Obs >= MIN_GROUP_OBS ? over30Share(a) : null;
        return [{ text: label }, numCell(ok ? a.bgs.size : null), ok ? numCell(a.obs) : missingCell(`Under ${MIN_GROUP_OBS}`), numCell(wm, wm === null ? undefined : mins(wm)), numCell(o30, o30 === null ? undefined : pct(o30))];
      }),
    },
    note: notes.join(' '),
    link: { label: 'Open the 2016 neighborhood wait table', to: '/data/chen-2016-site-bg-wait-summary' },
  };
}

function buildNcShiftsPanel(store: CoreStore, ncRows: Row[]): DataPanel | null {
  const byYear = new Map<number, Set<string>>();
  const byCounty = new Map<string, { fips: string; name: string; counts: Map<number, Set<string>> }>();
  const siteYears = new Map<string, Set<number>>();
  const idByYear = new Map<string, { key: string; name: string }>();
  let droppedRows = 0;

  for (const r of ncRows) {
    const yr = cleanNumeric(r.election_year), fips = str(r.county_fips_2022), siteKey = str(r.site_key_norm);
    if (str(r.state_abbr).toUpperCase() !== 'NC' || !yr || !/^\d{5}$/.test(fips) || !siteKey) {
      droppedRows += 1; continue;
    }
    (byYear.get(yr) ?? byYear.set(yr, new Set()).get(yr)!).add(siteKey);
    (siteYears.get(siteKey) ?? siteYears.set(siteKey, new Set()).get(siteKey)!).add(yr);
    const c = byCounty.get(fips) ?? byCounty.set(fips, {
      fips, name: store.countiesByFips.get(fips)?.name ?? titleCase(str(r.county_name)), counts: new Map(),
    }).get(fips)!;
    (c.counts.get(yr) ?? c.counts.set(yr, new Set()).get(yr)!).add(siteKey);
    if (str(r.polling_place_id)) {
      idByYear.set(`${yr}|${fips}|${str(r.polling_place_id)}`, { key: siteKey, name: str(r.polling_place_name).toUpperCase() });
    }
  }
  const years = [...byYear.keys()].sort((a, b) => a - b);
  if (years.length < 2) return null;
  const firstY = years[0]!, lastY = years.at(-1)!;
  const prevPresY = years.filter((y) => y < lastY && y % 4 === 0).at(-1) ?? lastY;
  const firstSet = byYear.get(firstY)!, lastSet = byYear.get(lastY)!, cmpSet = byYear.get(prevPresY)!;
  const dropped = (a: Set<string>, b: Set<string>) => [...a].filter((k) => !b.has(k)).length;
  const keptAll = [...siteYears.values()].filter((ys) => ys.size === years.length).length;

  let diffAddrPairs = 0, sameNameDiffAddr = 0;
  for (const [k, a] of idByYear) {
    if (!k.startsWith(`${firstY}|`)) continue;
    const b = idByYear.get(`${prevPresY}|${k.slice(String(firstY).length + 1)}`);
    if (!b || a.key === b.key) continue;
    diffAddrPairs += 1;
    if (a.name && a.name === b.name) sameNameDiffAddr += 1;
  }
  const counties = [...byCounty.values()];
  const top = counties
    .map((c) => ({ c, delta: (c.counts.get(lastY)?.size ?? 0) - (c.counts.get(firstY)?.size ?? 0), deltaPrev: (c.counts.get(prevPresY)?.size ?? 0) - (c.counts.get(firstY)?.size ?? 0) }))
    .sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta) || Math.abs(b.deltaPrev) - Math.abs(a.deltaPrev) || a.c.name.localeCompare(b.c.name))
    .slice(0, MAX_NC_ROWS);
  const fewer = counties.filter((c) => (c.counts.get(lastY)?.size ?? 0) < (c.counts.get(firstY)?.size ?? 0)).length;
  const more = counties.filter((c) => (c.counts.get(lastY)?.size ?? 0) > (c.counts.get(firstY)?.size ?? 0)).length;
  const churnNote = prevPresY !== firstY && prevPresY !== lastY
    ? `Between ${firstY} and ${prevPresY}, ${n(dropped(firstSet, cmpSet))} addresses left the list and ${n(dropped(cmpSet, firstSet))} appeared. `
    : '';
  const driftNote = diffAddrPairs > 0
    ? `Address matching can also count spelling updates or temporary moves as turnover: between ${firstY} and ${prevPresY}, ${n(sameNameDiffAddr)} of ${n(diffAddrPairs)} polling-place IDs with changed addresses kept the exact same building name.`
    : '';

  return {
    id: 'nc-polling-place-shifts',
    eyebrow: `North Carolina State Board of Elections · General elections, ${firstY}–${lastY} (NC only)`,
    heading: `How did North Carolina's polling places shift from ${firstY} to ${lastY}?`,
    text: `Across all ${countOf(counties.length, 'county', 'counties')}, North Carolina's unique polling-place addresses went from ${n(firstSet.size)} in ${firstY} to ${n(lastSet.size)} in ${lastY}. That steady total hides turnover: ${n(dropped(firstSet, lastSet))} addresses from ${firstY} were not on the ${lastY} list, and ${n(dropped(lastSet, firstSet))} new addresses appeared. ${churnNote}${n(keptAll)} of ${n(siteYears.size)} addresses used across the period stayed open in all ${years.length} general elections. Overall, ${n(fewer)} counties had fewer addresses in ${lastY} than in ${firstY} and ${n(more)} had more.`,
    table: {
      columns: ['County', ...years.map(String), `Change (${firstY}–${lastY})`],
      rows: top.map(({ c, delta }) => [{ text: c.name, to: countyPath('NC', c.fips) }, ...years.map((y) => numCell(c.counts.get(y)?.size ?? null)), deltaCell(delta)]),
    },
    note: `North Carolina only — this does not describe other states. Counts distinct normalized street addresses (county, address and ZIP code), so precincts sharing one building count once. ${driftNote}${droppedRows > 0 ? ` ${countOf(droppedRows, 'row')} with missing codes or addresses excluded.` : ''}`.trim(),
    link: { label: 'Open the North Carolina polling-place table', to: '/data/nc-2020-2026-polling-places' },
  };
}

/** Sub-county polling-place panels folded into /topics/polling-places when live tables exist. */
export async function subcountyAccessPanels(
  store: CoreStore,
  loadOptional: OptionalTableLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const load = (alias: string, cols: readonly string[]): Promise<Row[]> =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias) ? Promise.resolve([]) : loadOptional(alias, [...cols]);
  const [buildings, waits, ncRows] = await Promise.all([
    load('chen-2016-polling-buildings', CHEN_BUILDINGS_COLUMNS),
    load('chen-2016-site-bg-wait-summary', CHEN_WAITS_COLUMNS),
    load('nc-2020-2026-polling-places', NC_PLACES_COLUMNS),
  ]);
  const { clean, droppedInvalid } = parseWaitRows(store, waits);
  return [
    buildBuildingsPanel(store, buildings, clean),
    buildNeighborhoodWaitPanel(store, clean, droppedInvalid),
    buildNcShiftsPanel(store, ncRows),
  ].filter((p): p is DataPanel => p !== null);
}
