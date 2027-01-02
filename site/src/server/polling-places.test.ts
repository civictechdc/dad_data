import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore, CountyYearRecord } from './core-store.js';
import type { Office } from './offices.js';
import { countsPrecincts, mayBePrecincts, pollingPlaceDropUnknown, pollingPlacePanels, precinctNote } from './polling-places.js';

/** Counties with one office each, as [code, [places, precincts] in 2020, the same in 2024]. */
type Line = [fips: string, then: [number, number | null], now: [number, number | null]];

function storeOf(lines: Line[], stateAbbr = 'PA'): CoreStore {
  const county = (year: number, fips: string, places: number) =>
    ({ year, fips, stateAbbr, countyName: `County ${fips}`, pollingPlaces: places, registTot: null, turnoutTot: null }) as unknown as CountyYearRecord;
  const office = (year: number, fips: string, [places, precincts]: [number, number | null]) =>
    ({ year, stateAbbr, countyFips: fips, pollingPlaces: places, precincts }) as unknown as Office;
  return {
    statesByAbbr: new Map([[stateAbbr, { abbr: stateAbbr, name: 'Pennsylvania', isTerritory: false }]]),
    countiesByYear: new Map([[2024, lines.map(([fips, , now]) => county(2024, fips, now[0]))]]),
    countyYearMap: new Map(lines.flatMap(([fips, then, now]) => [[`2020:${fips}`, county(2020, fips, then[0])], [`2024:${fips}`, county(2024, fips, now[0])]] as const)),
    officesByStateYear: new Map([
      [`2020:${stateAbbr}`, lines.map(([fips, then]) => office(2020, fips, then))],
      [`2024:${stateAbbr}`, lines.map(([fips, , now]) => office(2024, fips, now))],
    ]),
  } as unknown as CoreStore;
}

const unclear = (then: Line[1], now: Line[2]) => {
  const store = storeOf([['42003', then, now]]);
  return mayBePrecincts(store, store.countyYearMap.get('2020:42003')!, store.countyYearMap.get('2024:42003')!);
};

test('a fall from the number of precincts to fewer places may only be a change in counting', () => {
  assert.equal(unclear([1323, 1323], [797, 1327]), true);
  assert.equal(unclear([1323, 1323], [797, null]), true);
  // Counted the same way in both years, or the smaller number is the precincts: the places did change.
  assert.equal(unclear([163, 163], [150, 150]), false);
  assert.equal(unclear([232, 249], [126, 265]), false);
  assert.equal(unclear([200, 220], [150, 150]), false);
  // A rise is the same, the other way around.
  assert.equal(unclear([10, 90], [90, 90]), true);
  assert.equal(unclear([90, 90], [95, 99]), false);
  assert.equal(unclear([90, 90], [90, 95]), false);
  assert.equal(unclear([90, null], [70, 95]), false);
});

test('the biggest drops leave out those counties, and a second list shows them with their precincts', async () => {
  const store = storeOf([
    ['42003', [1323, 1323], [797, 1327]],
    ['42101', [700, 1600], [600, 1700]],
    ['42005', [20, 30], [25, 30]],
  ]);
  const link = { label: 'More', to: '/wait-times' };
  const [drops, unsure] = await pollingPlacePanels(store, link, async () => [{ stateAbbr: 'PA', listed: 900 }]);
  assert.match(drops!.text, /^Of the 3 counties .* 1 had fewer polling places in 2024 and 1 had more\. In 1 more, the number changed/);
  assert.deepEqual(drops!.table!.rows.map((r) => r.map((c) => c.text)), [['County 42101, PA', '700', '600', '−100', '+100']]);
  assert.deepEqual(unsure!.table!.rows.map((r) => r.map((c) => c.text)), [['County 42003, PA', '1,323', '797', '1,327']]);
  // Three offices are too few to say that the whole state counted precincts.
  assert.doesNotMatch(unsure!.note!, /separate list/);
  const one = await pollingPlacePanels(storeOf([['42101', [700, 1600], [600, 1700]]]), link, async () => []);
  assert.equal(one.length, 1);
  assert.deepEqual(await pollingPlacePanels(storeOf([]), link, async () => []), []);
});

test('a separate list of places is quoted only for a state that counted precincts, and only where it has clearly fewer', async () => {
  const lines: Line[] = Array.from({ length: 12 }, (_, i) => [`420${String(i).padStart(2, '0')}`, [100, 100], [80 - i, 100]]);
  const store = storeOf([...lines, ['42999', [9, 20], [8, 20]]]);
  const note = async (listed: number) => (await pollingPlacePanels(store, { label: '', to: '' }, async () => [{ stateAbbr: 'PA', listed }]))[1]!;
  assert.match((await note(1000)).note!, /For Pennsylvania, the survey has 1,209 polling places in 2020 and the list has 1,000\.$/);
  assert.ok((await note(1000)).source);
  assert.doesNotMatch((await note(1190)).note!, /Pennsylvania/);
  assert.equal((await note(1190)).source, undefined);
});

test('the note under voters for each polling place needs nearly all of at least ten offices', () => {
  const office = (places: number, precincts: number) => ({ pollingPlaces: places, precincts }) as unknown as Office;
  const same = (k: number) => Array.from({ length: k }, () => office(20, 20));
  assert.equal(countsPrecincts(same(9)), false);
  assert.equal(countsPrecincts(same(10)), true);
  assert.equal(countsPrecincts([...same(18), office(5, 20), office(5, 20)]), true);
  assert.equal(countsPrecincts([...same(17), office(5, 20), office(5, 20)]), false);
  // An office with few precincts may well have a building for each.
  assert.equal(countsPrecincts(Array.from({ length: 30 }, () => office(2, 2))), false);
  assert.match(precinctNote(same(10), 'Mississippi'), /^Nearly every election office in Mississippi/);
  assert.equal(precinctNote(same(3), 'Mississippi'), '');
});

test('mayBePrecincts guards 0/null polling places and prefers published county_polling_shock_features values', () => {
  const store = storeOf([['42003', [20, 20], [0, 20]]]);
  const c2020 = store.countyYearMap.get('2020:42003')!;
  const c2024 = store.countyYearMap.get('2024:42003')!;
  assert.equal(mayBePrecincts(store, c2020, c2024), false);
  assert.equal(mayBePrecincts(store, { ...c2020, pollingPlaces: null }, { ...c2024, pollingPlaces: 10 }), false);

  // Published boolean takes precedence over timeseries when present for 2020 -> 2024.
  const emptyOffices = storeOf([]);
  const pub2020 = { ...c2020, pollingPlaces: 20, pollingPrecincts: 20, pollingPlaceChangeMayBePrecincts: null };
  const pub2024 = { ...c2024, pollingPlaces: 4, pollingPrecincts: 15, pollingPlaceChangeMayBePrecincts: true };
  assert.equal(mayBePrecincts(emptyOffices, pub2020, pub2024), true);
  assert.equal(mayBePrecincts(emptyOffices, pub2020, { ...pub2024, pollingPlaceChangeMayBePrecincts: false }), false);
  // Published pollingPrecincts is used when flag is null even without timeseries rows.
  assert.equal(mayBePrecincts(emptyOffices, pub2020, { ...pub2024, pollingPlaceChangeMayBePrecincts: null }), true);
  // Published SQL NULL in eavs_precinct_tot_{year} stays null and NEVER resurrects unblanked timeseries precincts!
  const withRaw = storeOf([['42003', [20, 20], [4, 15]]]);
  const raw2020 = withRaw.countyYearMap.get('2020:42003')!;
  const raw2024 = withRaw.countyYearMap.get('2024:42003')!;
  assert.equal(mayBePrecincts(withRaw, { ...raw2020, pollingPrecincts: undefined }, { ...raw2024, pollingPrecincts: undefined }), true);
  assert.equal(mayBePrecincts(withRaw, { ...raw2020, pollingPrecincts: null }, { ...raw2024, pollingPrecincts: 15 }), false);
});

test('pollingPlaceDropUnknown flags 5x drops with precinct-change explanation and skips smaller drops', () => {
  const store = storeOf([['42003', [100, 100], [10, 105]], ['42101', [100, 200], [10, 200]], ['42005', [100, 200], [50, 200]]]);
  (store as unknown as Record<string, unknown>).countyHistoryByFips = new Map([
    ['42003', [store.countyYearMap.get('2020:42003')!, store.countyYearMap.get('2024:42003')!]],
    ['42101', [store.countyYearMap.get('2020:42101')!, store.countyYearMap.get('2024:42101')!]],
    ['42005', [store.countyYearMap.get('2020:42005')!, store.countyYearMap.get('2024:42005')!]],
  ]);
  assert.match(pollingPlaceDropUnknown(store, store.countyYearMap.get('2024:42003')!) ?? '', /same as the county's number of precincts/);
  assert.match(pollingPlaceDropUnknown(store, store.countyYearMap.get('2024:42101')!) ?? '', /check voters per polling place/);
  assert.equal(pollingPlaceDropUnknown(store, store.countyYearMap.get('2024:42005')!), null);
});

test('pollingPlacePanels skips loading listed places when there are no clear drops', async () => {
  let called = false;
  const store = storeOf([['42003', [100, 100], [20, 100]]]);
  const panels = await pollingPlacePanels(store, { label: 'More', to: '/wait-times' }, async () => {
    called = true;
    return [];
  });
  assert.deepEqual(panels, []);
  assert.equal(called, false);
});
