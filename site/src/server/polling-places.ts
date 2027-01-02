// Election Day polling places, and when two elections can be compared. Several precincts can vote in one building. The
// survey asks for both numbers, and some offices give their precincts for both. Nearly all of Pennsylvania did in 2020,
// and few there did in 2024. The fall between the two would look like hundreds of closed places.

import { countyPath } from '../places.js';
import { cleanNumeric } from './analytics.js';
import { is50StateOrDc, str, type CoreStore, type CountyYearRecord } from './core-store.js';
import { countOf } from './narrative.js';
import { POLLING_PLACE_YEARS, type Office } from './offices.js';
import { loadOptionalParquetTable } from './sources.js';
import type { DataPanel } from './types.js';

/** Optional columns added to county_polling_shock_features; pre-release catalogs fall back to timeseries. */
export const POLL_SHOCK_OPTIONAL_COLUMNS = [
  'eavs_precinct_tot_2020',
  'eavs_precinct_tot_2024',
  'eavs_pollplace_change_may_be_precincts',
] as const;

/** A fall to a fifth or less in reported polling places gets a caution. */
const POLLING_PLACE_DROP = 5;
const MAX_ROWS = 10;
/** Footnote 57 of the report on the 2024 survey has the advice. */
const REPORT = { label: "Read the survey's report (PDF, see footnote 57)", href: 'https://www.eac.gov/sites/default/files/2025-07/2024_EAVS_Report_508.pdf' };
const LIST = { label: "The Center for Public Integrity's list", href: 'https://github.com/PublicI/us-polling-places' };
const n = (x: number) => x.toLocaleString('en-US');

/** A county where almost nobody on the voter list voted has a mistake in its row, so its counts can't be trusted. */
const MIN_BELIEVABLE_TURNOUT = 0.1;
const believable = (c: CountyYearRecord): boolean => !c.registTot || c.turnoutTot === null || c.turnoutTot / c.registTot >= MIN_BELIEVABLE_TURNOUT;

/** A county's precincts, or null where one of its offices gave no number. */
type Precincts = (c: CountyYearRecord) => number | null;

function precinctsIn(store: CoreStore): Precincts {
  const sums = new Map<string, number | null>();
  for (const offices of store.officesByStateYear.values()) {
    for (const o of offices) {
      // An office without polling places, such as an empty township, has no say.
      if (!o.countyFips || !o.pollingPlaces) continue;
      const key = `${o.year}:${o.countyFips}`;
      const before = sums.get(key);
      sums.set(key, before === null || o.precincts == null ? null : (before ?? 0) + o.precincts);
    }
  }
  return (c) => sums.get(`${c.year}:${c.fips}`) ?? null;
}

const counted = new WeakMap<CoreStore, Precincts>();
function precinctsOf(store: CoreStore, c: CountyYearRecord): number | null {
  if (c.pollingPrecincts !== undefined) return c.pollingPrecincts;
  const known = counted.get(store) ?? precinctsIn(store);
  counted.set(store, known);
  return known(c);
}

/**
 * Whether a fall or a rise between two elections may only be a change in what was counted. The larger of the two numbers
 * is then the number of precincts, and the smaller one isn't.
 */
export function mayBePrecincts(store: CoreStore, then: CountyYearRecord, now: CountyYearRecord): boolean {
  if (!then.pollingPlaces || !now.pollingPlaces) return false;
  const [y0, y1] = [POLLING_PLACE_YEARS[0]!, POLLING_PLACE_YEARS.at(-1)!];
  const published =
    then.year === y0 && now.year === y1
      ? now.pollingPlaceChangeMayBePrecincts
      : then.year === y1 && now.year === y0
        ? then.pollingPlaceChangeMayBePrecincts
        : null;
  if (published != null) return published;
  const [fewer, more] = then.pollingPlaces < now.pollingPlaces ? [then, now] : [now, then];
  return more.pollingPlaces !== fewer.pollingPlaces && more.pollingPlaces === precinctsOf(store, more) && fewer.pollingPlaces !== precinctsOf(store, fewer);
}

/** Said next to a fall that may only be a change in what was counted. */
export const precinctsThen = (year: number): string =>
  `The number for ${year} is the same as the county's number of precincts. Several precincts can share a building, so maybe only the way of counting changed.`;

/** Caution shown on a county page when reported polling places fell sharply from the previous election. */
export function pollingPlaceDropUnknown(store: CoreStore, rec: CountyYearRecord, minDropFactor = POLLING_PLACE_DROP): string | null {
  const before = (store.countyHistoryByFips.get(rec.fips) ?? [])
    .filter((h) => h.year < rec.year && h.pollingPlaces !== null)
    .sort((a, b) => b.year - a.year)[0];
  if (!rec.pollingPlaces || !before?.pollingPlaces || rec.pollingPlaces * minDropFactor > before.pollingPlaces) return null;
  const why = mayBePrecincts(store, before, rec)
    ? precinctsThen(before.year)
    : 'That may be a real change or a mistake in the report, so check voters per polling place with the county.';
  return `${rec.countyName} reported ${countOf(rec.pollingPlaces, 'polling place')} in ${rec.year}, down from ${before.pollingPlaces} in ${before.year}. ${why}`;
}

interface PlacesChange {
  c: CountyYearRecord;
  before: number;
  after: number;
  change: number;
  /** How many more or fewer precincts it had. */
  precincts: number | null;
  /** Set where the change may only be in what was counted. */
  unclear: boolean;
}

/** The counties with a number of polling places in both of the elections that were checked. */
function placesChanges(store: CoreStore): PlacesChange[] {
  const [y0, y1] = [POLLING_PLACE_YEARS[0]!, POLLING_PLACE_YEARS.at(-1)!];
  return (store.countiesByYear.get(y1) ?? []).flatMap((c) => {
    const then = store.countyYearMap.get(`${y0}:${c.fips}`);
    if (!is50StateOrDc(store, c.stateAbbr) || !then?.pollingPlaces || !c.pollingPlaces) return [];
    if (!believable(then) || !believable(c)) return [];
    const [p0, p1] = [precinctsOf(store, then), precinctsOf(store, c)];
    return [{
      c,
      before: then.pollingPlaces,
      after: c.pollingPlaces,
      change: c.pollingPlaces - then.pollingPlaces,
      precincts: p0 === null || p1 === null ? null : p1 - p0,
      unclear: mayBePrecincts(store, then, c),
    }];
  });
}

/** With fewer precincts than this, an office may well have a building for each. */
const MIN_PRECINCTS = 5;
const MIN_OFFICES = 10;
const NEARLY_ALL = 0.9;

/** Whether nearly all of a state's offices gave the same number for polling places as for precincts. */
export function countsPrecincts(offices: readonly Office[]): boolean {
  const both = offices.filter((o) => o.pollingPlaces && (o.precincts ?? 0) >= MIN_PRECINCTS);
  return both.length >= MIN_OFFICES && both.filter((o) => o.pollingPlaces === o.precincts).length >= NEARLY_ALL * both.length;
}

/** What a reader of the voters for each polling place must know in such a state. Empty elsewhere. */
export const precinctNote = (offices: readonly Office[], stateName: string): string =>
  countsPrecincts(offices)
    ? `Nearly every election office in ${stateName} gave the same number for polling places as for precincts. Where precincts share a building, fewer places were open, and each served more voters than this says.`
    : '';

/** A state's polling places in a list of addresses. */
export interface ListedPlaces {
  stateAbbr: string;
  listed: number;
}

async function loadListed(year: number): Promise<ListedPlaces[]> {
  const rows = await loadOptionalParquetTable('mart-4-polling-access-voter-exp', ['Year', 'State_Abbr', 'publici_state_site_count']);
  const byState = new Map<string, number>();
  for (const r of rows) {
    const listed = cleanNumeric(r.publici_state_site_count);
    if (cleanNumeric(r.Year) === year && listed) byState.set(str(r.State_Abbr), listed);
  }
  return [...byState].map(([stateAbbr, listed]) => ({ stateAbbr, listed }));
}

/** A list must have at least a tenth fewer places than the survey for the difference to say something. */
const CLEAR_GAP = 0.9;

/** The states where the list shows that the survey's number isn't the number of places. */
function listSays(store: CoreStore, year: number, lists: readonly ListedPlaces[]): string {
  const found = lists.flatMap(({ stateAbbr, listed }) => {
    const offices = store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [];
    const filed = offices.reduce((sum, o) => sum + (o.pollingPlaces ?? 0), 0);
    return countsPrecincts(offices) && listed <= CLEAR_GAP * filed ? [{ name: store.statesByAbbr.get(stateAbbr)?.name ?? stateAbbr, filed, listed }] : [];
  });
  if (!found.length) return '';
  const each = found
    .sort((a, b) => b.filed - b.listed - (a.filed - a.listed))
    .map((s) => `For ${s.name}, the survey has ${n(s.filed)} polling places in ${year} and the list has ${n(s.listed)}.`);
  return ` The Center for Public Integrity collected a separate list of polling places and their addresses. ${each.join(' ')}`;
}

/** Where the number of polling places fell most, and where a fall may not be real. */
export async function pollingPlacePanels(store: CoreStore, link: DataPanel['link'], load = loadListed): Promise<DataPanel[]> {
  const [y0, y1] = [POLLING_PLACE_YEARS[0]!, POLLING_PLACE_YEARS.at(-1)!];
  const all = placesChanges(store);
  const biggest = (xs: PlacesChange[]) => xs.filter((x) => x.change < 0).sort((a, b) => a.change - b.change).slice(0, MAX_ROWS);
  const clear = all.filter((x) => !x.unclear);
  const [fewer, more, unclear] = [clear.filter((x) => x.change < 0).length, clear.filter((x) => x.change > 0).length, all.length - clear.length];
  const drops = biggest(clear);
  if (!drops.length) return [];
  const falls = all.filter((x) => x.unclear && x.change < 0);
  const unsure = biggest(falls);
  const separate = unsure.length ? listSays(store, y0, await load(y0)) : '';
  const county = (c: CountyYearRecord) => ({ text: `${c.countyName}, ${c.stateAbbr}`, to: countyPath(c.stateAbbr, c.fips) });
  const number = (x: number | null) => (x === null ? { text: 'Not given', missing: true as const } : { text: n(x), sort: x });
  const change = (x: number | null) => (x === null ? number(x) : { text: x > 0 ? `+${n(x)}` : x < 0 ? `−${n(-x)}` : '0', sort: x });
  return [
    {
      id: 'fewer-places',
      eyebrow: `Federal election survey, ${y0} and ${y1}`,
      heading: 'Where did the number of polling places drop most?',
      text:
        `Of the ${countOf(all.length, 'county', 'counties')} that gave a number for Election Day in both years, ${n(fewer)} had fewer polling places in ${y1} and ${n(more)} had more.` +
        (unclear ? ` In ${n(unclear)} more, the number changed, but we can't tell whether the places did.` : '') +
        ' These are the biggest drops.',
      table: {
        columns: ['County', String(y0), String(y1), 'Change', 'Change in precincts'],
        rows: drops.map((x) => [county(x.c), number(x.before), number(x.after), change(x.change), change(x.precincts)]),
      },
      note:
        `The survey's own report advises against comparing these numbers between years, because offices left out some places in earlier surveys. ` +
        `Many counties also opened extra places or moved voters to mail in ${y0}, because of COVID-19. ` +
        `Precincts are the areas that voters are assigned to, so a county that merges some needs fewer places. So does one with vote centers, where any voter in the county can vote.`,
      link,
      source: REPORT,
    },
    ...(unsure.length
      ? [
          {
            id: 'precincts-not-places',
            eyebrow: `Federal election survey, ${y0} and ${y1}`,
            heading: 'Which drops may not be real?',
            text: `In ${y0}, these counties gave the same number for polling places as for precincts, the areas that voters are assigned to. In ${y1} they didn't. Several precincts can vote in one building, so maybe only the way of counting changed. The last column has their precincts in ${y1}.`,
            table: {
              columns: ['County', String(y0), String(y1), 'Precincts'],
              rows: unsure.map((x) => [county(x.c), number(x.before), number(x.after), number(precinctsOf(store, x.c))]),
            },
            note: `${falls.length > unsure.length ? `These are the ${unsure.length} biggest. ` : ''}The drops in all ${countOf(falls.length, 'such county', 'such counties')} add up to ${n(falls.reduce((sum, x) => sum - x.change, 0))} polling places.${separate}`,
            ...(separate ? { source: LIST } : {}),
          },
        ]
      : []),
  ];
}
