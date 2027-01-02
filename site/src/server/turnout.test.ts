// A state's turnout can divide by eligible citizens or by all voting-age citizens, and the two give different rates. Every
// rate must say which it is, and no map, ranking, typical value or line over the years may mix them.
import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { readAllStates, readStateDetail, type AllStatesSummaryResponse } from '../client/api.js';
import { CompareTable, onOneBasis, sortMeasures, type Place } from '../client/components/CompareTable.js';
import { computeStateMetric, metricsByState, ownStateMetric } from './core-store.js';
import { buildCoreStoreFromTables, stateTurnouts } from './data-service.js';
import { exploreCsv, exploreData } from './explore.js';
import { dataBehindState } from './show-data.js';
import { noMetric } from './state-rate-math.js';
import { commonBasis, turnoutKpis, turnoutOn, type TurnoutFacts } from './turnout.js';
import type { StateDetailResponse } from './types.js';
import { buildStateTileMap } from './views.js';

const NAMES = { AL: 'Alabama', GA: 'Georgia', IA: 'Iowa', OH: 'Ohio', VA: 'Virginia', PR: 'Puerto Rico' };
type State = keyof typeof NAMES;

/** One state and year, in hundreds: ballots, eligible citizens and voting-age citizens. `uf` is UF's own count of ballots. */
const row = (Year: number, State_Abbr: State, uf: number | null, eligible: number | null, survey: number | null, votingAge: number | null) => ({
  Year, State_Abbr,
  uf_vep: eligible, uf_total_ballots_counted: uf, uf_vep_turnout_rate: uf && eligible ? uf / eligible : null,
  eavs_turnout_tot: survey, eavs_cvap_est: votingAge, eavs_turnout_rate_cvap: survey && votingAge ? survey / votingAge : null,
});
const MART1 = [
  // 2022: UF covers all but Iowa, which has only voting-age citizens. UF has no usable count of Virginia's ballots.
  row(2022, 'AL', 400, 1000, 400, 1250), row(2022, 'GA', 500, 1000, 500, 1250), row(2022, 'OH', 600, 1000, 600, 1250),
  row(2022, 'VA', null, 1000, 450, 1250), row(2022, 'IA', null, null, 900, 1000), row(2022, 'PR', null, null, 480, 1000),
  // 2024: UF has published one state so far.
  row(2024, 'AL', 700, 1000, 700, 1250), row(2024, 'GA', null, null, 800, 1250), row(2024, 'OH', null, null, 600, 1250),
  row(2024, 'VA', null, null, 650, 1250), row(2024, 'IA', null, null, null, 1000), row(2024, 'PR', null, null, 500, 1000),
];
const store = buildCoreStoreFromTables({
  dimStates: Object.entries(NAMES).map(([State_Abbr, state_full]) => ({ State_Abbr, state_full, is_territory: State_Abbr === 'PR' })),
  dimCounties: [], errataRows: [], ericTimeline: [], mart1: MART1,
  // The years that a store covers are those with a county.
  mart2: [2022, 2024].map((Year) => ({ Year, State_Abbr: 'AL', county_fips_2022: '01001', eavs_turnout_tot: 100 })),
});
const rates = (numbers: Iterable<[string, { value: number | null }]>) => Object.fromEntries([...numbers].flatMap(([abbr, m]) => (m.value === null ? [] : [[abbr, m.value]])));

test('a turnout rate says what it divides by, and never takes the other count of people instead', () => {
  const alabama = computeStateMetric(store, 'AL', 2022, 'turnout_rate');
  assert.deepEqual([alabama.value, alabama.numerator, alabama.denominator, alabama.denominatorBasis], [0.4, 400, 1000, 'uf_vep']);
  assert.deepEqual(computeStateMetric(store, 'AL', 2022, 'turnout_rate', 'acs_cvap').denominatorBasis, 'acs_cvap');
  assert.equal(computeStateMetric(store, 'AL', 2022, 'turnout_rate', 'acs_cvap').value, 0.32);

  const iowa = computeStateMetric(store, 'IA', 2022, 'turnout_rate');
  assert.equal(iowa.value, null, 'without eligible citizens there is no such rate, though the other one exists');
  assert.equal('denominatorBasis' in iowa, false);
  assert.equal(computeStateMetric(store, 'AL', 2022, 'purge_rate').denominatorBasis, undefined);
});

test("the survey's ballots stand in for a count that UF lacks, over UF's eligible citizens", () => {
  const virginia = ownStateMetric(store, 'VA', 2022, 'turnout_rate');
  assert.deepEqual([virginia.value, virginia.numerator, virginia.denominator, virginia.denominatorBasis], [0.45, 450, 1000, 'uf_vep']);

  const facts: TurnoutFacts = { uf: { rate: null, ballots: null, eligible: 1000 }, survey: { rate: 0.36, ballots: 450, votingAge: 1250 }, surveyTotal: 450, official: null, isWrong: false };
  assert.equal(turnoutOn('uf_vep', facts).value, 0.45);
  // Planted: a wrong total, and one that the answer table gives no rate for because offices are missing from it.
  assert.deepEqual([turnoutOn('uf_vep', { ...facts, isWrong: true }).missing, turnoutOn('acs_cvap', { ...facts, isWrong: true }).missing], ['inconsistent', 'inconsistent']);
  assert.equal(turnoutOn('uf_vep', { ...facts, survey: { ...facts.survey, rate: null } }).value, null);
  // UF's own count still holds where the survey's is wrong, but not where it is the same number.
  const uf = { rate: 0.5, ballots: 500, eligible: 1000 };
  assert.equal(turnoutOn('uf_vep', { ...facts, uf, isWrong: true }).value, 0.5);
  assert.equal(turnoutOn('uf_vep', { ...facts, uf, surveyTotal: 500, isWrong: true }).missing, 'inconsistent');
  assert.equal(turnoutOn('uf_vep', { ...facts, uf, surveyTotal: 500, official: 480 }).value, 0.48);
});

test("a count of ballots is better than UF's estimate, which is a round number", () => {
  const facts: TurnoutFacts = { uf: { rate: 0.587, ballots: 2_270_000, eligible: 3_867_406 }, survey: { rate: 0.58, ballots: 2_272_911, votingAge: 3_900_000 }, surveyTotal: 2_272_911, official: null, isWrong: false };
  assert.equal(turnoutOn('uf_vep', facts).numerator, 2_272_911);
  assert.equal(turnoutOn('uf_vep', { ...facts, uf: { ...facts.uf, ballots: 2_270_001 } }).numerator, 2_270_001, "UF's own count stays");
  // The survey's total is wrong, or offices are missing from it. Then the estimate is the best there is, unless the state has a count.
  assert.equal(turnoutOn('uf_vep', { ...facts, isWrong: true }).numerator, 2_270_000);
  assert.equal(turnoutOn('uf_vep', { ...facts, survey: { ...facts.survey, rate: null } }).numerator, 2_270_000);
  assert.equal(turnoutOn('uf_vep', { ...facts, isWrong: true, official: 2_271_234 }).numerator, 2_271_234);
});

test('states that are set side by side have one basis', () => {
  // Iowa's 90% of voting-age citizens would lead a ranking of rates that divide by eligible citizens.
  assert.deepEqual(rates(metricsByState(store, 2022, 'turnout_rate')), { AL: 0.4, GA: 0.5, OH: 0.6, VA: 0.45 });
  // Alabama's 70% of eligible citizens would lead a ranking of the others, so its other rate is in the list. Georgia leads that.
  assert.deepEqual(rates(metricsByState(store, 2024, 'turnout_rate')), { AL: 0.56, GA: 0.64, OH: 0.48, VA: 0.52 });
  for (const year of [2022, 2024]) {
    const bases = new Set([...metricsByState(store, year, 'turnout_rate').values()].flatMap((m) => m.denominatorBasis ?? []));
    assert.equal(bases.size, 1, `${year}`);
  }

  const map = (year: number) => buildStateTileMap(store, year, 'turnout_rate');
  assert.deepEqual([map(2022).measureLabel, map(2024).measureLabel], ['Turnout of eligible citizens', 'Turnout of voting-age citizens']);
  assert.match(map(2022).description, /^Of the citizens eligible to vote,/);
  assert.match(map(2024).description, /^Of the citizens old enough to vote, .* Some of them may not vote/);
  const iowa = map(2022).states.find((s) => s.stateAbbr === 'IA')!;
  assert.deepEqual([iowa.value, iowa.level, iowa.denominatorBasis], [null, 0, undefined]);
});

/** A state on the page that compares places. Its own page has the rate that `ownStateMetric` picks. */
const compared = (abbr: State, year: number, only?: 'uf_vep' | 'acs_cvap'): Place => {
  const turnouts = stateTurnouts(store, store.statesByAbbr.get(abbr)!, year).filter((t) => !only || t.denominatorBasis === only);
  const own = ownStateMetric(store, abbr, year, 'turnout_rate');
  return { id: abbr, name: NAMES[abbr], to: `/places/${abbr}`, year, comparedWith: 'other states', turnouts, measures: turnouts.filter((t) => t.value === own.value) };
};
const table = (places: Place[]) =>
  renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(CompareTable, { places, groups: [{ topic: null, rows: [['turnout_rate', 'Turnout']] }], sort: null, onSort: () => {}, onRemove: () => {} })));

test('places that a reader compares have one basis, though each state shows its best rate on its own page', () => {
  // By their own pages, Alabama's 70% (of eligible citizens) is above Georgia's 64% (of voting-age citizens).
  const own = [compared('AL', 2024), compared('GA', 2024)];
  assert.deepEqual(own.map((p) => [p.measures[0]!.formattedValue, p.measures[0]!.denominatorBasis]), [['70.0%', 'uf_vep'], ['64.0%', 'acs_cvap']]);
  // Out of the same people it is the other way round.
  const same = onOneBasis(own);
  assert.deepEqual(same.map((p) => [p.measures[0]!.value, p.measures[0]!.denominatorBasis]), [[0.56, 'acs_cvap'], [0.64, 'acs_cvap']]);
  const html = table(same);
  assert.match(html, /56\.0%.*of voting-age citizens.*64\.0%.*of voting-age citizens/s);
  assert.doesNotMatch(html, /70\.0%|of eligible citizens/);

  // Where both have both, the better count of citizens stays.
  assert.deepEqual(onOneBasis([compared('AL', 2022), compared('GA', 2022)]).map((p) => p.measures[0]!.formattedValue), ['40.0%', '50.0%']);
  // Two states without a rate in common: one of them gets none, and never the other kind.
  const apart = onOneBasis([compared('AL', 2024, 'uf_vep'), compared('GA', 2024)]);
  assert.deepEqual(apart.map((p) => p.measures[0]!.formattedValue), ['70.0%', 'No rate of eligible citizens']);
  assert.doesNotMatch(table(apart), /64\.0%|voting-age/);
});

test('a place without a rate on the common basis has no rank for it either, so the blank cell sorts last', () => {
  // Georgia's rate of voting-age citizens is the highest of all states. Only Alabama has one of eligible citizens.
  const georgia = compared('GA', 2024);
  const [turnout] = georgia.measures;
  const measure = (key: string, status: 'higher' | 'lower' | 'not_reported', zScore: number | null) => ({ ...turnout!, key, status, zScore, value: status === 'not_reported' ? null : 0.64 });
  const place = { ...georgia, measures: [measure('purge_rate', 'lower', -3), measure('turnout_rate', 'higher', 3), measure('rate_without_a_number', 'not_reported', null)] };
  const order = (p: Place, dir: 'asc' | 'desc') => sortMeasures(p.measures.map((m) => [m.key, m.label]), p, dir).map(([key]) => key);
  assert.deepEqual([order(place, 'desc'), order(place, 'asc')], [['turnout_rate', 'purge_rate', 'rate_without_a_number'], ['purge_rate', 'turnout_rate', 'rate_without_a_number']]);

  const [, blank] = onOneBasis([compared('AL', 2024, 'uf_vep'), place]);
  assert.deepEqual([order(blank!, 'desc'), order(blank!, 'asc')].map((o) => o[0]), ['purge_rate', 'purge_rate']);
  // Nothing in the cell comes from the rate that is left out.
  const cell = blank!.measures.find((m) => m.key === 'turnout_rate')!;
  assert.equal(cell.formattedValue, 'No rate of eligible citizens');
  assert.doesNotMatch(JSON.stringify(cell), /\d|voting-age|Census|higher/i);
  assert.deepEqual(blank!.measures.filter((m) => m !== cell), place.measures.filter((m) => m.key !== 'turnout_rate'));
});

test('an answer that another version of the site saved never gives "NaN%" or "undefined"', () => {
  const sentence = ({ kpis }: Pick<StateDetailResponse, 'kpis'>) => (kpis.turnoutRate === null ? null : `${(kpis.turnoutRate * 100).toFixed(1)}% of ${kpis.turnoutOf}`);
  // A new page and an old answer, which has the rate's former name and no second rate. The rate was of eligible citizens, or
  // of voting-age citizens where there was no other, as for Puerto Rico. It doesn't say which, so the page doesn't either.
  const old = (turnoutRateCvap: number | null) => readStateDetail({ kpis: { turnoutTotal: 5, turnoutRateCvap } } as unknown as StateDetailResponse);
  assert.deepEqual([sentence(old(0.484)), sentence(old(null)), old(0.484).turnouts], ['48.4% of eligible or voting-age citizens', null, []]);
  assert.equal(readAllStates({ states: [] } as unknown as AllStatesSummaryResponse).turnoutLabel, 'Turnout of eligible or voting-age citizens');

  // A new answer says whose turnout it is. An old page reads the former name, writes "of eligible voters" after the rate, and nothing where it is null.
  const now = (abbr: State) => readStateDetail({ kpis: turnoutKpis(ownStateMetric(store, abbr, 2022, 'turnout_rate')) } as StateDetailResponse);
  assert.deepEqual([sentence(now('AL')), now('AL').kpis.turnoutRateCvap], ['40.0% of eligible citizens', 0.4]);
  assert.deepEqual([sentence(now('PR')), now('PR').kpis.turnoutRateCvap], ['48.0% of voting-age citizens', null]);
});

test('a state or two without an estimate do not change the basis for everyone', () => {
  const [some, none] = [turnoutOn('uf_vep', { uf: { rate: 0.5, ballots: 5, eligible: 10 }, survey: { rate: null, ballots: null, votingAge: null }, surveyTotal: 0, official: null, isWrong: false }), noMetric('not_reported')];
  const withEligible = (count: number) => commonBasis((basis) => Array.from({ length: 51 }, (_, i) => (basis === 'acs_cvap' || i < count ? some : none)));
  assert.deepEqual([51, 50, 41, 40, 0].map(withEligible), ['uf_vep', 'uf_vep', 'uf_vep', 'acs_cvap', 'acs_cvap']);
  assert.equal(commonBasis(() => []), 'uf_vep');
});

test("one state's years have one basis, so a line over them never jumps from one count of people to the other", () => {
  const years = [2022, 2024];
  const lineOf = (abbr: State) => {
    const on = (basis: 'uf_vep' | 'acs_cvap') => years.map((year) => computeStateMetric(store, abbr, year, 'turnout_rate', basis));
    return on(commonBasis(on)).map((m) => [m.value, m.denominatorBasis]);
  };
  // Ohio: 60% of eligible citizens, then 48% of voting-age citizens, would read as a fall of 12 points. It was level.
  assert.deepEqual(lineOf('OH'), [[0.48, 'acs_cvap'], [0.48, 'acs_cvap']]);
  assert.deepEqual(lineOf('AL'), [[0.4, 'uf_vep'], [0.7, 'uf_vep']]);
  // Even a line that never asks gets a gap and not the other rate.
  assert.deepEqual(years.map((year) => computeStateMetric(store, 'OH', year, 'turnout_rate').value), [0.6, null]);
});

test('Explore and its download name the basis on every row with a turnout rate', () => {
  const ranked = exploreData(store, { measure: 'turnout_rate', level: 'state', year: 2022 });
  assert.equal(ranked.measureLabel, 'Turnout of eligible citizens');
  assert.deepEqual(ranked.rows.map((r) => [r.id, r.value, r.denominatorBasis]), [['OH', 0.6, 'uf_vep'], ['GA', 0.5, 'uf_vep'], ['VA', 0.45, 'uf_vep'], ['AL', 0.4, 'uf_vep'], ['IA', null, undefined]]);
  assert.equal(ranked.summary.median, 0.475);

  const cells = (params: Parameters<typeof exploreCsv>[1]) => {
    const [head, ...lines] = exploreCsv(store, { level: 'state', year: 2024, sortBy: 'name', sortDir: 'asc', ...params }).csv.trim().split('\n').map((l) => l.split(','));
    return lines.map((l) => [l[head!.indexOf('state_abbr')], l[head!.indexOf('turnout_rate')], l[head!.indexOf('denominator_basis')]]);
  };
  assert.deepEqual(cells({ measure: 'turnout_rate' }), [['AL', '0.56', 'acs_cvap'], ['GA', '0.64', 'acs_cvap'], ['IA', '', ''], ['OH', '0.48', 'acs_cvap'], ['VA', '0.52', 'acs_cvap']]);
  // Also when turnout is the second column, and not at all when it is neither.
  assert.deepEqual(cells({ measure: 'purge_rate', compareWith: 'turnout_rate' })[0], ['AL', '0.56', 'acs_cvap']);
  assert.doesNotMatch(exploreCsv(store, { measure: 'purge_rate', level: 'state' }).csv, /denominator_basis/);
});

test("Show the numbers names the people behind a state's turnout", () => {
  const behind = (abbr: State) => dataBehindState(store, abbr, 2022, 'turnout_rate', ownStateMetric(store, abbr, 2022, 'turnout_rate'));
  assert.deepEqual(behind('VA'), [
    { label: 'Formula', value: 'Ballots counted ÷ eligible citizens (UF Election Lab, VEP)' },
    { label: 'Counts', value: '450 ÷ 1,000' },
    { label: 'Divided by', value: 'Eligible citizens (uf_vep)' },
  ]);
  assert.deepEqual(behind('PR').at(-1), { label: 'Divided by', value: 'Voting-age citizens (acs_cvap)' });
});
