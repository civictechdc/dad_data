import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { sameAsSql } from '../__tests__/sql-cases.js';
import { MeasureList } from '../client/components/PlaceSections.js';
import { computeStateMetric, getMetricFromVcu } from './core-store.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { exploreData } from './explore.js';
import { missingTag, partialNote, showMetric, whyMissing } from './missing.js';
import { addUp, whyUnusable, type Office } from './offices.js';
import { nationalTotals, provisionalKpi, questionPageSpec } from './question-pages.js';
import { QUESTIONS } from './questions.js';
import { dataBehindCounty, dataBehindState, spreadLine } from './show-data.js';
import { countedAsSent, coverageOf, impossibleMail, mailRejectionsUnsure, partialShare, provisionalOutcomes, purgeRates, ratioOf, weightedRatio, workersWithVoters, type MailCounts } from './state-rate-math.js';
import { newTopicSpec } from './topic-pages.js';
import type { StateMeasureCompare } from './types.js';

const office = (size: number, counts: Partial<Office> = {}): Office => ({
  year: 2024, stateAbbr: 'TX', code: '48001', surveyRow: '', name: 'Test', countyFips: '48001', statewide: false,
  held: new Set(), heldInCounty: new Set(), heldInState: new Set(), official: new Set(), replaced: {}, rejected: new Set(), size, ...counts,
});
const near = (actual: number | null, expected: number, within = 5e-5) => assert.ok(actual !== null && Math.abs(actual - expected) < within, `${actual} is not ${expected}`);

/** Alabama with these rows of the survey table, each in the county that its code starts with. */
function alabama(year: number, rows: Array<{ FIPSCode: string } & Record<string, unknown>>, tables: Partial<Parameters<typeof buildCoreStoreFromTables>[0]> = {}) {
  const counties = [...new Set(rows.map((r) => r.FIPSCode.slice(0, 5)))].map((fips) => ({ county_fips_2022: fips, State_Abbr: 'AL' }));
  return buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'AL', state_fips: '01', state_full: 'Alabama', is_territory: false }],
    dimCounties: counties.map((c) => ({ ...c, county_name: `COUNTY ${Number(c.county_fips_2022.slice(2))}` })),
    timeseries: rows.map((r) => {
      const name = r.Jurisdiction_Name ?? `OFFICE ${r.FIPSCode}`;
      return { eavs_row_id: `${year}|AL|${r.FIPSCode}|${name}|1`, Year: year, State_Abbr: 'AL', county_fips: r.FIPSCode.slice(0, 5), Jurisdiction_Name: name, ...r };
    }),
    mart3: counties.map((c) => ({ Year: year, ...c })),
    errataRows: [],
    ericTimeline: [],
    ...tables,
  });
}

/** Voters in person and poll workers in 2024: the six counties with the most ballots, and the six with the fewest. */
const TEXAS = [[1501263, 8293], [822293, 4231], [798976, 2517], [721955, 1614], [560854, 1076], [501178, 2224], [95, 11], [133, 11], [155, 6], [377, 17], [432, 16], [472, 14]];
const NEW_YORK = [[753388, 14659], [681071, 5808], [621274, 3854], [628917, 11888], [534891, 9079], [420467, 2743], [2965, 48], [8789, 76], [9707, 102], [12175, 99], [14601, 147], [16602, 92]];

test("a state's ratio counts every voter once, and keeps how its counties differ", () => {
  const ratio = (counties: number[][]) =>
    weightedRatio(counties.map(([voters, workers], i) => ({ metric: ratioOf(voters! / workers!, workers!), size: voters!, county: String(i) })), 'county');
  const [texas, newYork] = [ratio(TEXAS), ratio(NEW_YORK)];
  // The middle counties look alike. Texas's largest have the fewest workers for their voters, and New York City the most.
  near(texas.spread!.median, 107.4, 0.1);
  near(newYork.spread!.median, 107.5, 0.1);
  near(texas.value, 4_908_183 / 20_030, 1e-9);
  near(newYork.value, 3_704_847 / 48_595, 1e-9);
  assert.deepEqual([texas.numerator, texas.denominator, texas.spread!.places], [4_908_183, 20_030, 12]);
  assert.deepEqual(spreadLine(texas, 'voters_per_pollworker'), { label: 'Typical county range (middle half of offices)', value: '25 to 248' });
  assert.equal(spreadLine({ ...texas, spread: undefined }, 'voters_per_pollworker'), null);
  assert.equal(ratio([[196_000, 1_719]]).spread, undefined, 'D.C. is one county, so it has no range');
});

test('only places that gave both numbers are in either sum of a ratio', () => {
  const place = (value: number | null, base: number | null, size: number, county: string) => ({ metric: ratioOf(value, base), size, county });
  const places = [place(100, 10, 900, 'a'), place(500, null, 50, 'b'), place(null, 40, 50, 'c')];
  const metric = weightedRatio(places, 'county');
  assert.deepEqual([metric.value, metric.numerator, metric.denominator, metric.coverage], [100, 1000, 10, 0.9]);
  // A 0 can't be divided by, so it is no number either.
  assert.equal(weightedRatio([place(100, 0, 900, 'a')], 'town').missing, 'incomplete');
  assert.equal(weightedRatio([], 'county').missing, 'no_counties');
});

test("a state's voters per poll worker divides by the workers of offices that gave both numbers", () => {
  // The first county's offices each have 100 voters for a worker, so its 100 doesn't tell whether the second one is behind it.
  const state = (second: Record<string, number | null>, code?: number) => {
    const store = alabama(2024, [
      { FIPSCode: '0100100000', turnout_tot: 1000, turnout_ed: 900, turnout_ev: 100, pworker_tot: 10 },
      { FIPSCode: '0100100001', turnout_tot: 1000, turnout_ed: 1000, pworker_tot: 10, ...second },
      { FIPSCode: '0100300000', turnout_tot: 500, turnout_ed: 500, turnout_ev: 0, pworker_tot: 10 },
    ], {
      mart4: [['01001', 2000, 20, 100], ['01003', 500, 10, 50]].map(([fips, ballots, workers, ratio]) => ({ Year: 2024, State_Abbr: 'AL', county_fips_2022: fips, eavs_turnout_tot: ballots, eavs_pworker_tot: workers, eavs_voters_per_pollworker: ratio })),
      answerCodes: code === undefined ? [] : [{ eavs_row_id: '2024|AL|0100100001|OFFICE 0100100001|1', turnout_ev: code }],
    });
    assert.equal(store.countyYearMap.get('2024:01001')!.pollWorkers, 20, 'the county page still shows all of its workers');
    const { value, numerator, denominator, spread } = computeStateMetric(store, 'AL', 2024, 'voters_per_pollworker');
    return [value, numerator, denominator, spread!.places];
  };
  // Its early voters are unknown, whether or not it said so (-99). Taking them as none would give 2,500 / 30 = 83.33.
  for (const found of [state({ turnout_ev: null }), state({ turnout_ev: null }, -99), state({ turnout_ev: -99 }), state({ turnout_ed: null, turnout_ev: null })]) {
    assert.deepEqual(found, [75, 1500, 20, 2]);
  }
  // It has none only where it said that the question doesn't apply (-88), or was told to skip it (-77).
  for (const code of [-88, -77]) assert.deepEqual(state({ turnout_ev: null }, code), [2500 / 30, 2500, 30, 2]);

  // An all-mail state says "does not apply" for a blank Election Day, but that isn't the office's word for having no such voters.
  const allMail = (code?: number) => {
    const counties = ['01001', '01003'].map((county_fips_2022) => ({ Year: 2024, State_Abbr: 'AL', county_fips_2022, lif_all_mail_voting_flag: true }));
    const [first, second, other] = ['0100100000', '0100100001', '0100300000'];
    const store = alabama(2024, [[first, 1000], [second, 1000], [other, 500]].map(([FIPSCode, voters]) => ({ FIPSCode: String(FIPSCode), turnout_tot: voters, turnout_ev: voters, pworker_tot: 10 })), {
      mart2: counties,
      mart4: counties.map((c, i) => ({ ...c, eavs_turnout_tot: [2000, 500][i], eavs_pworker_tot: [20, 10][i], eavs_voters_per_pollworker: [100, 50][i] })),
      answerCodes: [[first, -88], [second, code], [other, -88]].map(([id, turnout_ed]) => ({ eavs_row_id: `2024|AL|${id}|OFFICE ${id}|1`, turnout_ed })),
    });
    assert.deepEqual(store.officesByStateYear.get('2024:AL')!.map((o) => o.notApplicable!.has('electionDay')), [true, code !== -99, true]);
    const { value, numerator, denominator } = computeStateMetric(store, 'AL', 2024, 'voters_per_pollworker');
    return [value, numerator, denominator];
  };
  for (const code of [undefined, -99]) assert.deepEqual(allMail(code), [75, 1500, 20], String(code));
  for (const code of [-88, -77]) assert.deepEqual(allMail(code), [2500 / 30, 2500, 30], String(code));

  // Offices whose numbers don't give the table's ratio can't say what it divides by.
  assert.equal(workersWithVoters([{ pollWorkers: 10, electionDay: 1000, earlyVoting: 0 }], 100), 10);
  assert.equal(workersWithVoters([{ pollWorkers: 10, electionDay: 900, earlyVoting: 0 }], 100), null);
  assert.equal(workersWithVoters([{ pollWorkers: 10, electionDay: null, earlyVoting: 1000 }], 100), null);
});

/** A state whose offices with a rate have `share` of its voters. The others are ten counties of the same size. */
const stateWith = (share: number, missing: Partial<Office> = {}) => [
  office(1000 * share, { countyFips: '48000', mailReturned: 1000, mailRejected: 20 }),
  ...Array.from({ length: 10 }, (_, i) => office(100 * (1 - share), { countyFips: `4801${i}`, mailReturned: null, mailRejected: null, ...missing })),
];

test('a state gets no rate below 80% of its voters, an amber note up to 85%, and nothing to say from there on', () => {
  for (const [share, isShown, hasNote] of [[0.5, false, false], [0.62, false, false], [0.79, false, false], [0.8, true, true], [0.84, true, true], [0.85, true, false], [0.94, true, false], [1, true, false]] as const) {
    const metric = addUp(stateWith(share), 'mail_rejection_rate', 'state');
    near(metric.coverage, share, 1e-9);
    assert.equal(metric.value, isShown ? 0.02 : null, String(share));
    assert.equal(partialShare(metric, 'state') !== null, hasNote, String(share));
    assert.equal(partialNote(metric, 'Texas', 'state') !== null, hasNote, String(share));
    if (isShown) continue;
    // Hidden, and never shown as 0%.
    const shown = showMetric(metric, 'mail_rejection_rate', 2024);
    assert.equal(shown, 'Not enough counties reported to show a state rate');
    assert.equal(missingTag(metric.missing), 'Too few reported');
    assert.doesNotMatch(whyMissing(metric.missing!, 'mail_rejection_rate', 2024, 'Texas').sentence, /OMB|Directive|\b0%/);
  }
  // A county's own number still says how much of the county it covers up to 95%.
  assert.match(partialNote(addUp(stateWith(0.94), 'mail_rejection_rate'), 'Harris County', 'county')!, /about 94% of the voters in Harris County/);
});

test('one county without a number may not hold more than 15% of the voters of a state', () => {
  const [reported, blank] = [{ mailReturned: 1000, mailRejected: 20 }, { mailReturned: null, mailRejected: null }];
  const state = (...missing: Array<[size: number, countyFips: string]>) => {
    const rest = 1000 - missing.reduce((sum, [size]) => sum + size, 0);
    return addUp([office(rest, { countyFips: '48999', ...reported }), ...missing.map(([size, countyFips]) => office(size, { countyFips, ...blank }))], 'mail_rejection_rate', 'state');
  };
  assert.equal(state([150, '48201']).value, 0.02);
  assert.deepEqual([state([160, '48201']).value, state([160, '48201']).missing], [null, 'few_counties']);
  // The same share spread over two counties is fine, and two offices of one county count together.
  assert.equal(state([80, '48201'], [80, '48113']).value, 0.02);
  assert.equal(state([80, '48201'], [80, '48201']).value, null);
  // One row for the whole state covers everyone, whatever else is listed.
  const alaska = office(10, { stateAbbr: 'AK', statewide: true, ...reported });
  assert.equal(addUp([alaska, office(990, { stateAbbr: 'AK', ...blank })], 'mail_rejection_rate', 'state').coverage, 1);
  // It says nothing about the voters of other states, which the country's rate adds up too.
  const country = (...others: Office[]) => {
    const { value, coverage } = addUp([alaska, ...others], 'mail_rejection_rate', 'state');
    return [value, coverage];
  };
  assert.deepEqual(country(office(990, blank)), [null, 0.01]);
  assert.deepEqual(country(office(890, reported), office(100, blank)), [0.02, 0.9]);
  // Where towns run elections, that is what the state lacks.
  assert.equal(addUp([office(600, { stateAbbr: 'VT', ...reported }), office(400, { stateAbbr: 'VT', ...blank })], 'mail_rejection_rate', 'state').missing, 'few_towns');
});

test('"did not report" (-99) and "does not apply" (-88) keep their own shares, and only the first lowers coverage', () => {
  const { share, without, largestMissing } = coverageOf([
    { size: 800, county: 'a', missing: null },
    { size: 60, county: 'b', missing: 'not_available' },
    { size: 40, county: 'c', missing: 'not_reported' },
    { size: 100, county: 'd', missing: 'not_applicable' },
  ]);
  near(share, 800 / 900, 1e-9);
  assert.deepEqual([...without], [['not_available', 60], ['not_reported', 40], ['not_applicable', 100]]);
  assert.equal(largestMissing.county, 'b');
});

test('an office that the question does not apply to is told apart from a blank one, though the survey table is empty for both', () => {
  const rows = [
    { FIPSCode: '0100100000', Jurisdiction_Name: 'BIG', regist_tot: 8000, turnout_tot: 5000, mail_ret: 100, mail_rej_tot: 2 },
    { FIPSCode: '0100300000', Jurisdiction_Name: 'SMALL', regist_tot: 2000, turnout_tot: 1000, mail_ret: null, mail_rej_tot: null },
  ];
  const withCode = (code: number | null) => {
    const store = alabama(2024, rows, { answerCodes: code === null ? [] : [{ eavs_row_id: '2024|AL|0100300000|SMALL|1', mail_ret: code, mail_rej_tot: code }] });
    const { value, coverage, missing } = computeStateMetric(store, 'AL', 2024, 'mail_rejection_rate');
    const small = store.officesByStateYear.get('2024:AL')!.find((o) => o.code === '0100300000')!;
    assert.deepEqual([small.mailReturned, small.mailRejected], [null, null], 'a code is never a count');
    return { state: [value, coverage, missing], county: store.countyYearMap.get('2024:01003')!.rates.mail_rejection_rate!.missing };
  };
  assert.deepEqual(withCode(-88), { state: [0.02, 1, null], county: 'not_applicable' });
  // The survey told the office to skip the question, because its answers before that rule it out.
  assert.deepEqual(withCode(-77), { state: [0.02, 1, null], county: 'not_applicable' });
  // One county with 20% of the voters is still too much to leave out where it has no number, or didn't answer.
  assert.deepEqual(withCode(-99), { state: [null, 0.8, 'few_counties'], county: 'not_available' });
  assert.deepEqual(withCode(null), { state: [null, 0.8, 'few_counties'], county: 'not_reported' });
});

test("the few offices that a question applies to can't speak for their state", () => {
  // As in Alabama in 2016: 66 of 67 counties said that voters taken off for not voting didn't apply to them, and the state had the 0 of the last.
  const applies = office(400, { registered: 400, removedNotVoting: 0 });
  const not = (size: number) => office(size, { registered: size, removedNotVoting: null, notApplicable: new Set(['removedNotVoting']) });
  const state = (...others: Office[]) => {
    const { value, missing } = addUp([applies, ...others], 'nonvoting_removal_rate', 'state');
    return [value, missing];
  };
  assert.deepEqual(state(not(400)), [0, null], 'half of the voters is enough');
  assert.deepEqual(state(not(401)), [null, 'mostly_not_applicable']);
  assert.match(whyMissing('mostly_not_applicable', 'nonvoting_removal_rate', 2016, 'Alabama').sentence, /most of the voters in Alabama answered that this question does not apply/);
  // Where nobody has a number, the question just doesn't apply. And a county's towns skip it where they had nothing to count.
  assert.equal(addUp([not(400), not(401)], 'nonvoting_removal_rate', 'state').missing, 'not_applicable');
  assert.equal(addUp([applies, not(401)], 'nonvoting_removal_rate').value, 0);
});

test('an office with a voter list that says removals do not apply to it leaves its state short of a number', () => {
  // As in Texas in 2016: 46 of 254 counties gave their registered voters and -88 for the voters taken off, and other counties' numbers are marked.
  const gave = office(790, { registered: 790, removed: 79 });
  const not = (size: number, registered: number | null, extra: Partial<Office> = {}) =>
    office(size, { registered, removed: null, notApplicable: new Set(['removed']), ...extra });
  const state = (...others: Office[]) => {
    const { value, coverage, missing } = addUp([gave, ...others], 'purge_rate', 'state');
    return [value, coverage, missing];
  };
  assert.deepEqual(state(not(105, 105), not(105, 105)), [null, 0.79, 'few_counties']);
  // Bell County TX 2016: regist_tot = -99 (not available) and remov_tot = -88 (does not apply) still lowers state coverage.
  assert.deepEqual(state(not(210, null, { notAvailable: new Set(['registered']) })), [null, 0.79, 'few_counties']);
  // A zero-registered office still takes nothing away even though purge_rate alwaysApplies.
  assert.deepEqual(state(office(210, { registered: 0, removed: 0 })), [0.1, 1, null]);
  // Without voter registration, there is no list to take anyone off.
  assert.deepEqual(state(not(210, null, { notApplicable: new Set(['registered', 'removed']) })), [0.1, 1, null]);
  // Its own page still says what it answered.
  assert.equal(addUp([not(105, 105)], 'purge_rate').missing, 'not_applicable');
});

test('a code stays with its own row where two rows have the same code and name, whichever comes first', () => {
  const small = (n: number, voters: number, counts: Record<string, number> = {}) =>
    ({ eavs_row_id: `2024|AL|0100300000|SMALL|${n}`, FIPSCode: '0100300000', Jurisdiction_Name: 'SMALL', regist_tot: voters, ...counts });
  const rows = [{ FIPSCode: '0100100000', regist_tot: 8000, mail_ret: 100, mail_rej_tot: 2 }, small(1, 1500), small(2, 500)];
  const codes = [[1, -88], [2, -99]].map(([n, code]) => ({ eavs_row_id: small(n!, 0).eavs_row_id, mail_ret: code, mail_rej_tot: code }));
  for (const survey of [rows, rows.toReversed()]) {
    for (const answerCodes of [codes, codes.toReversed()]) {
      // Only the 500 voters of the second row are missing. By name alone, both rows had the last code: 80% and no rate, or 100%.
      const { value, coverage } = computeStateMetric(alabama(2024, survey, { answerCodes }), 'AL', 2024, 'mail_rejection_rate');
      assert.deepEqual([value, coverage], [0.02, 8000 / 8500]);
    }
  }
  // The same goes for a 0 that our tables read as no answer.
  const store = alabama(2024, [small(1, 1500, { mail_ret: 0 }), small(2, 500, { mail_ret: 0 })], { unanswered: [{ eavs_row_id: small(1, 0).eavs_row_id, question: 'mail_ret' }] });
  assert.deepEqual(store.officesByStateYear.get('2024:AL')!.map((o) => o.mailReturned), [null, 0]);
});

test('an office that left its voters blank is as big as in the closest year, whichever row comes first', () => {
  const small = (Year: number, regist_tot: number | null, n = 1) =>
    ({ Year, eavs_row_id: `${Year}|AL|0100300000|SMALL|${n}`, FIPSCode: '0100300000', Jurisdiction_Name: 'SMALL', regist_tot });
  const coverage = (...others: ReturnType<typeof small>[]) => {
    const survey = [{ FIPSCode: '0100100000', regist_tot: 9000, mail_ret: 1000, mail_rej_tot: 20 }, small(2022, null), ...others];
    return [survey, survey.toReversed()].map((rows) => computeStateMetric(alabama(2022, rows), 'AL', 2022, 'mail_rejection_rate').coverage);
  };
  assert.deepEqual(coverage(small(2018, 3000), small(2024, 1000)), [0.9, 0.9]);
  // Of two years as close, the earlier one counts. Of two rows for one year, neither may win by its place in the file.
  assert.deepEqual(coverage(small(2020, 1000), small(2024, 3000)), [0.9, 0.9]);
  assert.deepEqual(coverage(small(2020, 3000), small(2020, 1000, 2)), [0.9, 0.9]);
});

test('a town that the survey lists twice has the row that gives its voters, as in the town table, and then the first', () => {
  // As two townships in New Hampshire in 2012, one with a code and one that goes by its name.
  for (const [FIPSCode, code] of [['3300776580', '3300776580'], [null, 'NA']] as const) {
    const town = { Year: 2012, State_Abbr: 'NH', FIPSCode, county_fips: '33007', Jurisdiction_Name: 'LOW & BURBANKS GRANT 00' };
    const row = (n: number, regist_tot: number | null) => ({ ...town, regist_tot, eavs_row_id: `2012|NH|${code}|${town.Jurisdiction_Name}|${n}` });
    const used = (timeseries: Array<ReturnType<typeof row>>) => {
      const { officeOfTown } = buildCoreStoreFromTables({
        dimStates: [{ State_Abbr: 'NH', state_fips: '33', state_full: 'New Hampshire', is_territory: false }],
        dimCounties: [{ county_fips_2022: '33007', State_Abbr: 'NH', county_name: 'COOS COUNTY' }],
        timeseries,
        mart9: [{ ...town, canonical_geo_id: '3300776580', county_fips_2022: '33007' }],
        errataRows: [],
        ericTimeline: [],
      });
      return [...officeOfTown.values()].map((o) => o.surveyRow.at(-1));
    };
    for (const [rows, n] of [[[row(1, null), row(2, 12)], '2'], [[row(1, 12), row(2, null)], '1'], [[row(1, 12), row(2, 12)], '1'], [[row(1, null), row(2, null)], '1']] as const) {
      assert.deepEqual([used([...rows]), used(rows.toReversed())], [[n], [n]]);
    }
  }
});

test("Missouri's 2020 share of rejected provisional ballots follows EAC Appendix D", () => {
  const missouri = (cast: number | null, inFull: number, rejected: number, other: number) => {
    const counts = { provisionalCast: cast, provisionalCounted: inFull, provisionalCountedInPart: null, provisionalRejected: rejected, provisionalOther: other };
    return office(1000, { stateAbbr: 'MO', year: 2020, ...counts, provisionalOutcomes: provisionalOutcomes(counts) });
  };
  // Gentry, St. Francois and Shannon filed 0 cast and nothing counted or rejected, next to 5 with another outcome. That
  // 0 was left unanswered, so the 5 count: without them the rate is 55.68%. Over the 4,336 ballots cast it was 61.83%.
  const offices = [missouri(4336, 1655, 2681, 479), missouri(0, 0, 0, 2), missouri(0, 0, 0, 2), missouri(0, 0, 0, 1)];
  const metric = addUp(offices, 'provisional_share_rejected', 'state');
  assert.deepEqual([metric.numerator, metric.denominator], [2681, 1655 + 2681 + 484]);
  near(metric.value, 0.5562);
});

test('an office that gave only its rejected ballots has no share of them, and never a false 100%', () => {
  // Kansas gave its counties' ballots cast and rejected in 2018, and no other outcome.
  const kansas = { provisionalCast: 29048, provisionalCounted: null, provisionalCountedInPart: null, provisionalRejected: 7692, provisionalOther: null };
  const counts = { ...kansas, provisionalOutcomes: provisionalOutcomes(kansas) };
  assert.equal(counts.provisionalOutcomes, null);
  assert.equal(whyUnusable(counts, 'provisional_share_rejected'), 'incomplete');
  // A known mistake in one of the outcomes is why there is no share, not a missing answer.
  assert.equal(whyUnusable(counts, 'provisional_share_rejected', new Set(['provisional_counted'] as const)), 'inconsistent');
});

test('where every office gave only its rejected ballots, a page has no number of decided ones, and never says 0', () => {
  const store = alabama(2024, ['01001', '01003'].map((fips) => ({ FIPSCode: `${fips}00000`, regist_tot: 1000, turnout_tot: 800, prov_rej: 40 })));
  const totals = nationalTotals(store);
  assert.deepEqual(totals.provisionalShare, { rate: null, numerator: null, denominator: null, coverage: 0, offices: 0, matchedCount: 0, statewideStates: [] });
  const kpi = provisionalKpi(totals);
  assert.deepEqual([kpi.value, kpi.detail], ['No usable number', 'No office gave usable numbers of the provisional ballots that it decided on, 2024']);
  assert.match(kpi.technical, /^No number \(EAVS/);
  // The same goes for every other count that no office gave, on every question's page.
  for (const { slug } of QUESTIONS) {
    const { kpis } = questionPageSpec(store, slug)!;
    assert.doesNotMatch(JSON.stringify(kpis), /\b0 (of|÷) 0\b|\bOf 0 (backup|ballots)|null|undefined|NaN/, slug);
  }
});

test('where some offices gave usable numbers and they are too few for the country, a page says so, and not that no office did', () => {
  // Ten counties with 1,000 voters each. The rest gave only their rejected ballots.
  const card = (usable: number, theirVoters: number | null = 1000) =>
    provisionalKpi(nationalTotals(alabama(2024, Array.from({ length: 10 }, (_, i) => ({ FIPSCode: `010${String(2 * i + 1).padStart(2, '0')}00000`, regist_tot: 1000, prov_rej: 10, ...(i < usable && { prov_tot: 100, prov_countfull: 90, regist_tot: theirVoters }) })))));
  const tooFew = card(7);
  assert.deepEqual([tooFew.value, tooFew.detail], ['Too few reported', 'Too few offices gave usable numbers of the provisional ballots that they decided on, 2024']);
  assert.match(tooFew.technical, /^No number: 7 offices with 70% of voters gave usable ones \(EAVS/);
  assert.match(card(1).detail, /^Too few offices/);
  assert.match(card(0).detail, /^No office gave/);
  // A total that leaves numbers out says what the raw federal survey totals, including conflicting filings.
  assert.deepEqual([card(8).value, card(8).detail], ['80', 'Of 800 provisional ballots that offices decided on, in the places with usable numbers, 2024. The raw federal survey totals 100 rejected, including conflicting filings.']);
  assert.match(card(8).technical, /; 50 states and D.C. usable: 80; 50 states and D.C. raw: 100$/);
  assert.deepEqual([card(10).value, card(10).detail], ['100', 'Of 1,000 provisional ballots that offices decided on, 2024']);
  // Offices whose voters are unknown gave usable numbers too, though no share of voters shows it.
  assert.match(card(7, null).detail, /^Too few offices/);
});

test('national KPIs separate 50-state+DC exclusions from territories, include nouns, and never show polling-place typos in visible copy', async () => {
  const row = (state: string, fips: string, extra: Record<string, unknown>) => ({
    eavs_row_id: `2024|${state}|${fips}|OFFICE ${fips}|1`,
    Year: 2024,
    State_Abbr: state,
    FIPSCode: fips,
    county_fips: fips.slice(0, 5),
    Jurisdiction_Name: `OFFICE ${fips}`,
    ...extra,
  });

  // 1. Territory-only gap: 50+DC 100% usable + Puerto Rico rows must credit territories, never "usable numbers" or conflicting filings.
  const territoryOnly = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'AL', state_fips: '01', state_full: 'Alabama', is_territory: false },
      { State_Abbr: 'PR', state_fips: '72', state_full: 'Puerto Rico', is_territory: true },
    ],
    dimCounties: [
      { county_fips_2022: '01001', State_Abbr: 'AL', county_name: 'AUTAUGA COUNTY' },
      { county_fips_2022: '72001', State_Abbr: 'PR', county_name: 'ADJUNTAS' },
    ],
    timeseries: [
      row('AL', '0100100000', { regist_tot: 10_000, regist_actv: 9_000, remov_tot: 1_000, prov_tot: 1_000, prov_countfull: 900, prov_rej: 100 }),
      row('PR', '7200100000', { regist_tot: 2_000, regist_actv: 1_800, remov_tot: 200, prov_tot: 200, prov_countfull: 175, prov_rej: 25 }),
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const provTerrOnly = provisionalKpi(nationalTotals(territoryOnly));
  assert.equal(provTerrOnly.value, '100');
  assert.equal(
    provTerrOnly.detail,
    'Of 1,000 provisional ballots that offices decided on, in 50 states and D.C., 2024. Adding the territories brings the raw federal survey to 125 rejected.',
  );
  assert.doesNotMatch(provTerrOnly.detail, /usable numbers|conflicting filings/i);
  assert.match(provTerrOnly.technical, /50 states and D\.C\. usable: 100; 50 states and D\.C\. raw: 100; territories: 25; all offices as filed: 125$/);
  const removalsTerrOnly = questionPageSpec(territoryOnly, 'removals')!.kpis[0]!;
  assert.match(removalsTerrOnly.detail, /in 50 states and D\.C\. Adding the territories brings the raw federal survey to 1,200 removals\.$/);
  assert.doesNotMatch(removalsTerrOnly.detail, /D\.C\.\.|usable numbers|conflicting filings/i);

  // 2. Small 50+DC gap (0.5%, <1%) + larger territory gap puts territories first.
  const smallGapPlusTerr = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'AL', state_fips: '01', state_full: 'Alabama', is_territory: false },
      { State_Abbr: 'PR', state_fips: '72', state_full: 'Puerto Rico', is_territory: true },
    ],
    dimCounties: [
      { county_fips_2022: '01001', State_Abbr: 'AL', county_name: 'AUTAUGA COUNTY' },
      { county_fips_2022: '01003', State_Abbr: 'AL', county_name: 'BALDWIN COUNTY' },
      { county_fips_2022: '72001', State_Abbr: 'PR', county_name: 'ADJUNTAS' },
    ],
    timeseries: [
      row('AL', '0100100000', { regist_tot: 100_000, regist_actv: 90_000, remov_tot: 10_000 }),
      // Unusable for purge_rate because regist_tot is missing -> 50 / 10,000 = 0.5% 50+DC gap.
      row('AL', '0100300000', { regist_tot: null, remov_tot: 50 }),
      row('PR', '7200100000', { regist_tot: 5_000, regist_actv: 4_500, remov_tot: 600 }),
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const removedSmall = questionPageSpec(smallGapPlusTerr, 'removals')!.kpis[0]!;
  assert.match(removedSmall.detail, /Adding the territories and conflicting filings brings the raw federal survey to 11k removals\.$/);
  assert.match(removedSmall.technical, /50 states and D\.C\. usable: 10,000; 50 states and D\.C\. raw: 10,050; territories: 600; all offices as filed: 10,650$/);

  // 3. Mixed 50+DC conflicting (>=1%) + territories names both conflicting filings and territories AND the noun.
  const mixed = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'AL', state_fips: '01', state_full: 'Alabama', is_territory: false },
      { State_Abbr: 'AR', state_fips: '05', state_full: 'Arkansas', is_territory: false },
      { State_Abbr: 'PR', state_fips: '72', state_full: 'Puerto Rico', is_territory: true },
    ],
    dimCounties: [
      { county_fips_2022: '01001', State_Abbr: 'AL', county_name: 'AUTAUGA COUNTY' },
      { county_fips_2022: '01003', State_Abbr: 'AL', county_name: 'BALDWIN COUNTY' },
      { county_fips_2022: '05101', State_Abbr: 'AR', county_name: 'NEWTON COUNTY' },
      { county_fips_2022: '72001', State_Abbr: 'PR', county_name: 'ADJUNTAS' },
    ],
    timeseries: [
      row('AL', '0100100000', { regist_tot: 100_000, turnout_tot: 80_000, mail_ret: 10_000, mail_rej_tot: 200 }),
      // Impossible mail (rejected > returned) excluded from usable mail totals -> 10% 50+DC mail gap.
      row('AL', '0100300000', { regist_tot: 5_000, turnout_tot: 0, mail_ret: 1_000, mail_rej_tot: 2_000 }),
      // Held in answers/assets/corrections.csv (AR_2024_BALLOTS_VS_PRESIDENT) -> 5% 50+DC ballots gap.
      row('AR', '0510100000', { regist_tot: 5_000, turnout_tot: 4_000 }),
      row('PR', '7200100000', { regist_tot: 5_000, turnout_tot: 2_000, mail_ret: 500, mail_rej_tot: 50 }),
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const [mailSentKpi, mailRejKpi] = questionPageSpec(mixed, 'mail')!.kpis;
  assert.match(mailSentKpi!.detail, /The raw federal survey totals 12k mail ballots sent back, including conflicting filings and the territories\.$/);
  assert.match(mailSentKpi!.technical, /where C9a was also usable\); 50 states and D\.C\. usable: 10,000; 50 states and D\.C\. raw: 11,000; territories: 500; all offices as filed: 11,500$/);
  assert.match(mailRejKpi!.detail, /The raw federal survey totals 2,250 mail ballots rejected, including conflicting filings and the territories\.$/);
  const ballotsKpi = (await newTopicSpec(mixed, 'votes', nationalTotals(mixed))).kpis[0]!;
  assert.match(ballotsKpi.detail, /The raw federal survey totals 86k ballots, including conflicting filings and the territories\.$/);
  assert.match(ballotsKpi.technical, /50 states and D\.C\. usable: 80,000; 50 states and D\.C\. raw: 84,000; territories: 2,000; all offices as filed: 86,000$/);

  // 4. Polling places KPI must NEVER present Crawford County AR's 6,336 voter-count typo in visible KPI copy.
  const pollingStore = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'AL', state_fips: '01', state_full: 'Alabama', is_territory: false },
      { State_Abbr: 'AR', state_fips: '05', state_full: 'Arkansas', is_territory: false },
      { State_Abbr: 'AK', state_fips: '02', state_full: 'Alaska', is_territory: false },
      { State_Abbr: 'PR', state_fips: '72', state_full: 'Puerto Rico', is_territory: true },
    ],
    dimCounties: [
      { county_fips_2022: '01001', State_Abbr: 'AL', county_name: 'AUTAUGA COUNTY' },
      { county_fips_2022: '05033', State_Abbr: 'AR', county_name: 'CRAWFORD COUNTY' },
      { county_fips_2022: '72001', State_Abbr: 'PR', county_name: 'ADJUNTAS' },
    ],
    timeseries: [
      row('AL', '0100100000', { regist_tot: 10_000, turnout_ed: 5_000, pollplace_ed_tot: 100 }),
      row('AR', '0503300000', { regist_tot: 30_000, turnout_ed: 6_336, pollplace_ed_tot: 6_336 }),
      { ...row('AK', '0200000000', { regist_tot: 500_000, turnout_ed: 100_000, pollplace_ed_tot: 412 }), county_fips: null },
      row('PR', '7200100000', { regist_tot: 5_000, turnout_ed: 2_000, pollplace_ed_tot: 100 }),
    ],
    mart3: [
      { Year: 2024, State_Abbr: 'AL', county_fips_2022: '01001' },
      { Year: 2024, State_Abbr: 'AR', county_fips_2022: '05033' },
      { Year: 2024, State_Abbr: 'PR', county_fips_2022: '72001' },
    ],
    pollShocks: [
      { county_fips_2022: '01001', State_Abbr: 'AL', eavs_pollplace_ed_2024: 100 },
      { county_fips_2022: '05033', State_Abbr: 'AR', eavs_pollplace_ed_2024: 6_336 },
      { county_fips_2022: '72001', State_Abbr: 'PR', eavs_pollplace_ed_2024: 100 },
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const pollingKpi = (await newTopicSpec(pollingStore, 'polling-places', nationalTotals(pollingStore))).kpis[0]!;
  assert.equal(pollingKpi.label, 'Polling places open');
  assert.equal(pollingKpi.value, '100');
  assert.equal(pollingKpi.detail, 'On Election Day 2024, in 1 county with a usable number');
  assert.doesNotMatch(pollingKpi.detail, /6,336|6,948|all offices|raw federal/i);
  assert.match(pollingKpi.technical, /100 usable county sum.*excludes 6,336 in conflicting county filings \(such as Crawford County, AR's 6,336 voter-count entry\).*Alaska's statewide 412.*territories 100.*raw filings across all offices: 6,948/);
});

test('the answer tables work out the provisional ballots decided on in the same way', () => {
  const cases = sameAsSql('provisional_outcomes', ['ballots', 'in_full', 'in_part', 'rejected', 'other'], ([provisionalCast, provisionalCounted, provisionalCountedInPart, provisionalRejected, provisionalOther]) =>
    provisionalOutcomes({ provisionalCast, provisionalCounted, provisionalCountedInPart, provisionalRejected, provisionalOther }));
  assert.ok(cases >= 15, String(cases));
});

test('the answer tables tell in the same way whether mail ballot counts contradict each other (Decision A3 strict zero-tolerance)', () => {
  type Row = [...Array<number | null>];
  const counts = ([sent, returned, counted, rejected, voters = null]: Row) => ({ sent, returned, counted, rejected, voters }) as MailCounts;
  const names = ['sent', 'returned', 'counted', 'rejected'];
  const fnFile = path.resolve(import.meta.dirname, '../../../functions/impossible_mail/function.json');
  const fnJson = JSON.parse(fs.readFileSync(fnFile, 'utf8')) as {
    expression: string;
    arguments: Array<{ name: string }>;
    tests: Array<{ name: string; arguments: Row[]; expected: boolean[] }>;
  };
  let contradictions = 0;
  if (fnJson.expression.includes('1.01')) {
    // Pre-Wave-1B functions/impossible_mail still had a <1% overage tolerance; verify every other SQL case plus strict A3 rejections.
    assert.deepEqual(fnJson.arguments.map((a) => a.name), [...names, 'voted']);
    for (const group of fnJson.tests) {
      group.arguments.forEach((row, i) => {
        const [, returned, counted, rejected] = row;
        const isSmallOverage =
          returned != null && counted != null && rejected != null &&
          Math.max(counted, rejected) <= returned && counted + rejected > returned && counted + rejected < 1.01 * returned;
        const expected = isSmallOverage ? true : group.expected[i]!;
        assert.equal(impossibleMail(counts(row)), expected, `${group.name}: ${JSON.stringify(row)}`);
        contradictions += 1;
      });
    }
  } else {
    contradictions = sameAsSql('impossible_mail', [...names, 'voted'], (row) => impossibleMail(counts(row)));
  }
  // Decision A3: strict parity on Hardee County FL (979/979/7), Broward FL, Clark OH, and clean counties.
  assert.equal(impossibleMail(counts([1200, 979, 979, 7, 979])), true, 'Hardee County FL 979/979/7');
  assert.equal(impossibleMail(counts([300_000, 240_000, 239_500, 1_200, 239_500])), true, 'Broward FL counted + rejected > returned');
  assert.equal(impossibleMail(counts([23_774, 11_858, 11_858, 27, 11_791])), true, 'Clark OH 11858/11858/27');
  assert.equal(impossibleMail(counts([1200, 1000, 950, 50, 950])), false, 'clean county exact balance');
  assert.equal(impossibleMail(counts([1200, 1000, 940, 50, 940])), false, 'clean county counted + rejected < returned');

  const asSent = sameAsSql<[number, string, ...Row]>('counted_as_sent', ['year', 'state', ...names], ([year, state, ...row]) => countedAsSent(year, state, counts(row)));
  const unsure = sameAsSql<[number, string, ...Row]>('mail_rejections_unsure', ['year', 'state', ...names, 'voted'], ([year, state, ...row]) => mailRejectionsUnsure(year, state, counts(row)));
  assert.ok(contradictions >= 11 && asSent >= 4 && unsure >= 6, [contradictions, asSent, unsure].join());
});

/** One office's mail ballots: sent, returned, counted and rejected, and its registered voters. */
type MailOffice = [sent: number, returned: number, counted: number, rejected: number, voters: number];
const mailRow = (FIPSCode: string, [sent, returned, counted, rejected, voters]: MailOffice) =>
  ({ FIPSCode, mail_trans_tot: sent, mail_ret: returned, mail_count: counted, mail_rej_tot: rejected, regist_tot: voters, turnout_tot: voters / 2 });

test('an office whose mail counts contradict each other is in no rate of its county or state, as in the answer tables', () => {
  // tests/test_rates.py has the same offices. If all 100 ballots that came back were counted, 20 can't have been rejected.
  const [sound, wrong]: MailOffice[] = [[1200, 1000, 900, 50, 9000], [120, 100, 100, 20, 900]];
  const ordinary = Array.from({ length: 40 }, (_, i) => mailRow(`010${String(2 * i + 3).padStart(2, '0')}00000`, [120, 100, i % 2 ? 95 : 85, i % 2 ? 5 : 15, 900]));
  const read = (...offices: MailOffice[]) => {
    const store = alabama(2024, [...ordinary, ...offices.map((o, i) => mailRow(`010010000${i}`, o))]);
    const { rows } = exploreData(store, { measure: 'mail_rejection_rate', level: 'county', year: 2024 });
    return { county: store.countyYearMap.get('2024:01001')!.rates.mail_rejection_rate!, rows, state: computeStateMetric(store, 'AL', 2024, 'mail_rejection_rate') };
  };
  const [alone, both] = [read(sound!), read(sound!, wrong!)];
  assert.deepEqual([both.county.numerator, both.county.denominator, both.county.value], [50, 1000, 0.05], 'not 70 of 1,100');
  // The rates, adjusted rates and likely ranges of all 41 counties, and their order, are as if the office weren't there.
  assert.equal(both.rows.length, 41);
  const numbers = ({ rows }: typeof both) => rows.map((r) => [r.id, r.value, r.adjusted, r.wilsonLow, r.wilsonHigh, r.status]);
  assert.deepEqual(numbers(both), numbers(alone));
  assert.deepEqual(both.rows.flatMap((r) => r.coverageNote ?? []), ['This covers about 91% of the voters in County 1. We have no usable number for the rest.']);
  assert.deepEqual([both.state.numerator, both.state.denominator], [450, 5000]);
  // With a fifth of the county's voters in that office there is no rate. Just under that there is.
  assert.deepEqual([read(sound!, [120, 100, 100, 20, 2250]).county.value, read(sound!, [120, 100, 100, 20, 2249]).county.value], [null, 0.05]);
  assert.equal(read(sound!, [120, 100, 100, 20, 2250]).county.missing, 'few_offices');
  // Decision A3 (zero tolerance): even 1 rejected ballot on top of counted === returned is rejected.
  assert.deepEqual([0, 1, 9, 10].map((rejected) => read(sound!, [1200, 1000, 1000, rejected, 900]).county.denominator), [2000, 1000, 1000, 1000]);
});

test('an office that says 400 people voted by mail and nobody was sent a ballot contradicts itself, and is not one with nothing to count', () => {
  const read = (turnout_mail: number, voters: number) => {
    const zeros = { ...mailRow('0100100001', [0, 0, 0, 0, voters]), turnout_mail };
    const store = alabama(2024, [mailRow('0100100000', [1200, 1000, 950, 50, 9000]), zeros]);
    return (['mail_rejection_rate', 'mail_return_rate'] as const).flatMap((key) =>
      [store.countyYearMap.get('2024:01001')!.rates[key]!, computeStateMetric(store, 'AL', 2024, key)].map((m) => [m.value ?? m.missing, m.coverage]));
  };
  const [rejected, returned] = [50 / 1000, 1000 / 1200];
  // It has half of the voters, then a tenth. If nobody voted by mail, its zeros take nothing away.
  assert.deepEqual(read(400, 9000), [['few_offices', 0.5], ['few_counties', 0.5], ['few_offices', 0.5], ['few_counties', 0.5]]);
  assert.deepEqual(read(400, 1000), [[rejected, 0.9], [rejected, 0.9], [returned, 0.9], [returned, 0.9]]);
  assert.deepEqual(read(0, 9000), [[rejected, 1], [rejected, 1], [returned, 1], [returned, 1]]);
});

test('the reasons for rejection leave out a county where the mail counts of one office contradict each other', () => {
  // They are known for the whole county only. In the second one, 20 of the 40 late ballots are from the office that can't be right.
  const offices = ([['0100100000', [1200, 1000, 950, 50, 9000]], ['0100300000', [1200, 1000, 950, 50, 9000]], ['0100300001', [120, 100, 100, 20, 900]]] satisfies Array<[string, MailOffice]>)
    .map(([code, counts]) => ({ ...mailRow(code, counts), Year: 2024, county_fips: code.slice(0, 5), mail_rej_late: 20 }));
  const county = (county_fips_2022: string, eavs_mail_ret: number, eavs_mail_rej_tot: number, late: number) =>
    ({ Year: 2024, State_Abbr: 'AL', county_fips_2022, eavs_mail_ret, eavs_mail_rej_tot, eavs_mail_rej_late: late, eavs_mail_rej_nomatchsign: 10, eavs_mail_rejection_rate: 0.05 });
  const store = alabama(2024, offices, { mart2: [county('01001', 1000, 50, 20), county('01003', 1100, 70, 40)], mailReasonRows: offices });
  const read = (fips: string) => {
    const { rates, mailRejLate, mailRejMismatch, mailRejReasons } = store.countyYearMap.get(`2024:${fips}`)!;
    return [rates.mail_rejection_rate!.value, mailRejLate, mailRejMismatch, mailRejReasons?.map((r) => r.count) ?? null];
  };
  assert.deepEqual([read('01001'), read('01003')], [[0.05, 20, 10, [20]], [0.05, null, null, null]]);
  assert.deepEqual(nationalTotals(store).late, { numerator: 20, denominator: 50, rate: 0.4, matchedCount: 1 }, 'not 60 of 120');
});

test('a mail count that is known to be wrong says nothing against the counts beside it', () => {
  // The list of errors has the 3,075 counted ballots of Houston County, Alabama as wrong, because only 2,041 came back.
  const returned = (FIPSCode: string, Jurisdiction_Name: string) => {
    const store = alabama(2016, [{ FIPSCode, Jurisdiction_Name, regist_tot: 69602, turnout_tot: 43975, mail_trans_tot: 2238, mail_ret: 2041, mail_count: 3075 }]);
    const { value, missing } = store.countyYearMap.get(`2016:${FIPSCode.slice(0, 5)}`)!.rates.mail_return_rate!;
    return value ?? missing;
  };
  assert.equal(returned('0106900000', 'HOUSTON COUNTY'), 2041 / 2238);
  // Nobody has looked into the same counts elsewhere, so any of them could be the wrong one.
  assert.equal(returned('0106700000', 'HENRY COUNTY'), 'mismatch');
});

test("a county's missing rate counts against an office only where no other office explains it", () => {
  // Bloomington runs its own elections beside McLean County, which gives 100 and 20 of the 100 ballots that came back.
  const [sound, contradictory] = [{ mail_ret: 1000, mail_count: 950, mail_rej_tot: 50 }, { mail_ret: 100, mail_count: 100, mail_rej_tot: 20 }];
  const read = (mclean: Record<string, number>, elsewhere: number | null) => {
    const office = (code: string, county: string, voters: number, counts: Record<string, number>) => ({ Year: 2024, State_Abbr: 'IL', FIPSCode: code, county_fips: county, Jurisdiction_Name: code, regist_tot: voters, mail_trans_tot: 1200, turnout_mail: counts.mail_count, ...counts });
    const store = buildCoreStoreFromTables({
      dimStates: [{ State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false }],
      dimCounties: ['17001', '17113'].map((fips) => ({ county_fips_2022: fips, State_Abbr: 'IL', county_name: `COUNTY ${fips}` })),
      timeseries: [office('1700100000', '17001', 90_000, sound), office('1711300000', '17113', 4000, mclean), office('1706613000', '17113', 6000, sound)],
      mart2: [['17001', elsewhere], ['17113', null]].map(([county_fips_2022, eavs_mail_rejection_rate]) => ({ Year: 2024, State_Abbr: 'IL', county_fips_2022, eavs_mail_rejection_rate })),
      errataRows: [],
      ericTimeline: [],
    });
    const { value, denominator, coverage } = computeStateMetric(store, 'IL', 2024, 'mail_rejection_rate');
    return [value, denominator, coverage];
  };
  assert.deepEqual(read(contradictory, 0.05), [0.05, 2000, 0.96]);
  // Where nothing in the counts explains the gap, the tables know of an error that the counts don't show.
  assert.deepEqual(read(sound, 0.05), [0.05, 1000, 0.9]);
  // The same goes for a gap in all of the state's counties.
  assert.deepEqual(read(contradictory, null), [null, null, 0]);
});

test("a town's page has no mail rate that the town's own counts rule out, though an older table still gives one", () => {
  // Ballots counted and rejected can't both be all 100 and 20 of the 100 that came back.
  const rates = (mail_count: number, FIPSCode: string | null) => {
    const town = { eavs_row_id: `2024|WI|${FIPSCode ?? 'NA'}|TOWN OF ADAMS|1`, Year: 2024, State_Abbr: 'WI', FIPSCode, county_fips: '55001', Jurisdiction_Name: 'TOWN OF ADAMS' };
    const { vcuRows } = buildCoreStoreFromTables({
      dimStates: [{ State_Abbr: 'WI', state_fips: '55', state_full: 'Wisconsin', is_territory: false }],
      dimCounties: [{ county_fips_2022: '55001', State_Abbr: 'WI', county_name: 'ADAMS COUNTY' }],
      timeseries: [{ ...town, regist_tot: 900, mail_trans_tot: 120, mail_ret: 100, mail_count, mail_rej_tot: 20, turnout_mail: mail_count }],
      mart9: [{ ...town, canonical_geo_id: 'WI_00275', county_fips_2022: '55001', eavs_regist_tot: 900, eavs_mail_trans_tot: 120, eavs_mail_ret: 100, eavs_mail_rej_tot: 20, eavs_mail_rejection_rate: 0.2, eavs_mail_return_rate: 100 / 120 }],
      errataRows: [],
      ericTimeline: [],
    });
    return ['mail_rejection_rate', 'mail_return_rate'].map((key) => getMetricFromVcu(vcuRows[0]!, key)).map((m) => m.value ?? m.missing);
  };
  // An office without a code goes by its name.
  for (const code of ['00275', null]) {
    assert.deepEqual(rates(80, code), [0.2, 100 / 120]);
    assert.deepEqual(rates(100, code), ['mismatch', 'mismatch']);
  }
});

test('both removal formulas come from the same counts, and R/T is never below R/(T+R)', () => {
  const dc = purgeRates([{ removed: 133_044, registered: 612_904, active: 469_969 }])!;
  near(dc.eac, 0.2171);
  near(dc.clc, 0.1784);
  near(dc.active!.rate, 133_044 / 469_969, 1e-12);
  const indiana = purgeRates([{ removed: 888_506, registered: 4_840_856, active: 4_288_091 }])!;
  near(indiana.eac - indiana.clc, 0.0285);

  // R/T - R/(T+R) = R² / (T(T+R)), which is never below 0 and is 0 only where nobody was taken off.
  for (const removed of [0, 1, 7, 999, 1000, 1001, 250_000]) {
    for (const registered of [1, 3, 1000, 612_904]) {
      const { eac, clc } = purgeRates([{ removed, registered, active: null }])!;
      assert.ok(eac >= clc && clc >= 0 && clc < 1, `${removed} of ${registered}`);
      assert.equal(eac === clc, removed === 0);
      near(eac - clc, removed ** 2 / (registered * (registered + removed)), 1e-9);
    }
  }
  // An office without both counts is in neither formula, and one without active voters only skips the check.
  const some = purgeRates([{ removed: 10, registered: 100, active: 50 }, { removed: null, registered: 900 }, { removed: 5, registered: 100, active: null }])!;
  assert.deepEqual([some.removed, some.registered, some.active], [15, 200, { removed: 10, voters: 50, rate: 0.2 }]);
  assert.equal(purgeRates([{ removed: 5, registered: null }]), null);
});

test('a number of active voters that is known to be wrong is not what removals are checked against', () => {
  // The list of errors has the active voters of St. Clair County, Alabama as wrong: 13,110 of 58,425. The check would give 19.24%.
  const store = alabama(2016, [
    { FIPSCode: '0100100000', Jurisdiction_Name: 'AUTAUGA COUNTY', regist_tot: 38187, regist_actv: 37055, remov_tot: 3901, turnout_tot: 25146 },
    { FIPSCode: '0111500000', Jurisdiction_Name: 'ST. CLAIR COUNTY', regist_tot: 58425, regist_actv: 13110, remov_tot: 2522, turnout_tot: 38606 },
  ], { mart3: [['01001', 0.1022], ['01115', 0.0432]].map(([fips, rate]) => ({ Year: 2016, State_Abbr: 'AL', county_fips_2022: fips, eavs_purge_rate_tot: rate })) });
  const values = (lines: ReturnType<typeof dataBehindState>) => lines.filter((l) => /^(EAC|CLC|Check)/.test(l.label)).map((l) => l.value);
  const county = (fips: string) => {
    const record = store.countyYearMap.get(`2016:${fips}`)!;
    return values(dataBehindCounty(store, record, 'purge_rate', record.rates.purge_rate!));
  };
  assert.deepEqual(county('01115'), ['4.32% (2,522 ÷ 58,425)', '4.14% (2,522 ÷ 60,947)']);
  assert.deepEqual(county('01001'), ['10.22% (3,901 ÷ 38,187)', '9.27% (3,901 ÷ 42,088)', '10.53% (3,901 ÷ 37,055)']);
  // The state's own check leaves that county out of both numbers.
  const state = values(dataBehindState(store, 'AL', 2016, 'purge_rate', computeStateMetric(store, 'AL', 2016, 'purge_rate')));
  assert.deepEqual(state, ['6.65% (6,423 ÷ 96,612)', '6.23% (6,423 ÷ 103,035)', '10.53% (3,901 ÷ 37,055)']);
});

test('"Show the numbers" opens the formulas, the codes and the technical terms, and the page itself has none of them', () => {
  const county = (n: number, row: Record<string, unknown>) => ({ Year: 2024, State_Abbr: 'IN', FIPSCode: `1800${n}00000`, county_fips: `1800${n}`, ...row });
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'IN', state_fips: '18', state_full: 'Indiana', is_territory: false }],
    dimCounties: [1, 3, 5, 7].map((n) => ({ county_fips_2022: `1800${n}`, State_Abbr: 'IN', county_name: `COUNTY ${n}` })),
    timeseries: [
      county(1, { regist_tot: 6000, regist_actv: 5000, remov_tot: 900 }),
      county(3, { regist_tot: 2200, regist_actv: 2000, remov_tot: 300 }),
      county(5, { regist_tot: 1000, regist_actv: 900, remov_tot: -99 }),
      county(7, { regist_tot: 800, regist_actv: 700, remov_tot: null }),
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const metric = computeStateMetric(store, 'IN', 2024, 'purge_rate');
  const data = dataBehindState(store, 'IN', 2024, 'purge_rate', metric);
  const value = (label: RegExp) => data.find((l) => label.test(l.label))?.value;
  assert.equal(value(/^EAC formula/), '14.63% (1,200 ÷ 8,200)');
  assert.equal(value(/^CLC formula/), '12.77% (1,200 ÷ 9,400)');
  assert.equal(value(/A1b/), '17.14% (1,200 ÷ 7,000)');
  assert.equal(value(/^Office has no number for this \(−99\)$/), '10.0% of voters');
  assert.equal(value(/^Left blank in the survey file$/), '8.0% of voters');
  assert.equal(value(/^Largest county without a number$/), 'County 5, 10.0% of voters');
  assert.equal(value(/−88/), undefined);

  const line = { key: 'purge_rate', topicSlug: 'voter-rolls', label: 'Voters taken off the list', source: 'the federal survey', unit: 'percent', value: metric.value, formattedValue: '14.6%', status: 'typical', statusLabel: 'Typical', plainSentence: 'A sentence.', numerator: 1200, denominator: 8200, peerMedian: null, peerP25: null, peerP75: null, formattedPeerMedian: 'Too few to compare', wilsonCI: null, zScore: null, partialCoverage: partialShare(metric, 'state'), coverageNote: null, spread: null, data } as unknown as StateMeasureCompare;
  const list = (showNumbers: boolean) => renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(MeasureList, { measures: [line], showNumbers, typicalLabel: 'Typical state', view: { level: 'state', year: 2024 } })));
  const [page, opened] = [list(false), list(true)];
  assert.match(opened, /EAC formula.*CLC formula.*A1b/s);
  // The button at the top of the page opens the list. It has no control or label of its own.
  assert.doesNotMatch(opened, /<details|<button|Show the/);
  assert.doesNotMatch(page, /EAC|CLC|A1b|IQR|OMB|−99|−88/);
  assert.match(page, /Covers ~82% of voters/);
});
