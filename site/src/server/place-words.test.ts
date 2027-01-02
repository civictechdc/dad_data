import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { VendorLedger } from '../client/components/CountyPressKit.js';
import { NotFound } from '../client/components/UiPrimitives.js';
import { formatMeasureValue } from './analytics.js';
import { buildCoreStoreFromTables, getCountyDetail, getStateDetail, withCoreStoreForTest } from './data-service.js';
import { exploreCsv, exploreData, resolveExploreTarget } from './explore.js';
import { lateByDistance, type DeadlineDistanceCell } from './mail-essay-act1.js';
import { computeStateMetric, MEASURE_SPECS, MIN_TOWN_BASE } from './core-store.js';
import { timesAs } from './narrative.js';
import type { Metric } from './offices.js';
import { describeMeasure, measureLine, stateUnusualSensitivity } from './place-measures.js';
import { answeredWords, areaOfStatewideReport, perMany, sayYears, stateSummary, summaryOf, tooFewToCompare, townSummarySentence } from './place-words.js';
import { provisionalSentence, type Totals } from './question-pages.js';
import type { PeerComparison, StateMeasureCompare } from './types.js';
import { indexUnusual } from './unusual-numbers.js';

const measure = (key: string, label: string, status: StateMeasureCompare['status']) => ({ key, label, status }) as StateMeasureCompare;
const metric = (numerator: number, denominator: number) => ({ value: numerator / denominator, numerator, denominator }) as Metric;

test('a headline never makes a number about a named office larger than it is', () => {
  assert.equal(timesAs(1.77, 1), 'about 1.8 times');
  assert.equal(timesAs(2.04, 1), 'about twice');
  assert.equal(timesAs(2.6, 1), 'about 2.6 times', 'not "about 3 times"');
  assert.equal(timesAs(10.4, 1), 'about 10 times');
  assert.equal(timesAs(1.2, 1), null);
  assert.equal(timesAs(5, 0), null);
});

test('a summary says what is higher and what is lower, and leaves doubtful numbers out', () => {
  const measures = [measure('a', 'Mail ballots rejected', 'higher'), measure('b', 'Wait to vote', 'lower'), measure('c', 'Drop boxes', 'higher')];
  const said = summaryOf('Test County', 2024, 'similar counties', measures, new Set(['c']), '');
  assert.equal(said, 'In 2024, Test County was higher than most similar counties on mail ballots rejected. It was lower than most on wait to vote.');
  const typical = (n: number, setAside = '') => summaryOf('Test County', 2024, 'similar counties', Array.from({ length: n }, (_, i) => measure(`m${i}`, `M${i}`, 'typical')), new Set(), setAside);
  assert.equal(typical(8), 'In 2024, Test County looked typical next to similar counties on all 8 measures we could compare.');
  assert.match(typical(2), /on both measures we could compare\.$/, 'two measures are not "everything"');
  assert.match(typical(1), /on the one measure we could compare\.$/);
  assert.match(typical(4, 'We also show drop boxes below.'), /on the 4 other measures we could compare\. We also show drop boxes below\.$/);
  assert.equal(typical(0), 'We have no number for Test County in 2024 that we can call typical or not next to similar counties.');
});

test('a state that looks typical counts the measures its page calls typical', () => {
  const said = (score: StateMeasureCompare['status']) => {
    const measures = ['mail_rejection_rate', 'purge_rate', 'turnout_rate'].map((key) => ({ ...measure(key, key, 'typical'), value: 0.1 }) as StateMeasureCompare);
    return stateSummary('Ohio', 2024, [...measures, { ...measure('reporting_score', 'Reporting score', score), value: 0.9 } as StateMeasureCompare], new Set(), '', { answered: '', moreBallotsThanVoters: false });
  };
  assert.equal(said('typical'), 'In 2024, Ohio looked typical next to other states on all 4 measures we could compare.');
  assert.equal(said('lower'), 'In 2024, Ohio looked typical next to other states on all 3 measures we could compare, apart from the share of survey questions it answered.');
  const noTypicalWithLowScore = stateSummary(
    'Ohio',
    2024,
    [
      { ...measure('mail_rejection_rate', 'mail_rejection_rate', 'no_comparison'), value: 0.02 } as StateMeasureCompare,
      { ...measure('reporting_score', 'Reporting score', 'lower'), value: 0.5 } as StateMeasureCompare,
    ],
    new Set(),
    '',
    { answered: '', moreBallotsThanVoters: false },
  );
  assert.equal(
    noTypicalWithLowScore,
    'We have no number for Ohio in 2024 that we can call typical or not next to other states, apart from the share of survey questions it answered.',
  );
});

test('a page opens with the one number that stands out, and a small place shows its counts', () => {
  const rate = (key: string, status: StateMeasureCompare['status'], numerator: number, denominator: number, unit: StateMeasureCompare['unit'] = 'percent') =>
    ({ key, label: key, status, unit, value: numerator / denominator, numerator, denominator, plainSentence: 'About 8 in every 100 returned mail ballots were rejected. The typical similar county: 1.2 in 100, from 312 with a number.' }) as StateMeasureCompare;
  const said = (...measures: StateMeasureCompare[]) => summaryOf('Test County', 2024, 'similar counties', measures, new Set(), '');
  const big = said(rate('mail_rejection_rate', 'higher', 800, 10_000), rate('purge_rate', 'typical', 1, 10));
  assert.match(big, /^In 2024, Test County was higher than most similar counties on one measure: about 8 in every 100 .* were rejected\. The typical similar county: 1\.2 in 100\.$/);
  assert.doesNotMatch(big, /few ballots/);
  const small = said(rate('mail_rejection_rate', 'higher', 7, 272), rate('mail_return_rate', 'lower', 87, 109));
  assert.equal(small, 'In 2024, Test County was higher than most similar counties on rejected mail ballots (7 of 272). It was lower than most on returned mail ballots (87 of 109). In a small place, a few ballots can move a rate a lot.');
  assert.match(said(rate('nonvoting_removal_rate', 'lower', 1, 236)), /\(1 of 236\).*a few voters can move/);
});

test('spending says that it is compared within the state across single, same-direction, split-direction, state, and peerCount=0 summaries', () => {
  const spending = (status: StateMeasureCompare['status']) =>
    ({
      ...measure('spending_per_voter', 'Election spending per voter, per year', status),
      unit: 'dollars',
      value: 4.38,
      peerMedian: 8.02,
      plainSentence: '$4.38 a year per active registered voter. The typical county in the state: $8.02, from 73 with a number.',
    }) as StateMeasureCompare;
  const said = (...measures: StateMeasureCompare[]) => summaryOf('Test County', 2024, 'similar counties', measures, new Set(), '');

  // Single within-state outlier
  assert.equal(
    said(spending('lower')),
    'In 2024, Test County was lower than most other counties in its state on election spending per voter: $4.38 a year per active registered voter. The typical county in the state: $8.02.',
  );
  // Same-direction mixed with a similar-county measure
  assert.equal(
    said(measure('turnout_rate', 'Turnout', 'lower'), spending('lower')),
    'In 2024, Test County was lower than most similar counties on turnout and election spending per voter (next to other counties in its state).',
  );
  // Split-direction: higher ONLY on spending, lower ONLY on turnout
  assert.equal(
    said(spending('higher'), measure('turnout_rate', 'Turnout', 'lower')),
    'In 2024, Test County was higher than most other counties in its state on election spending per voter. It was lower than most similar counties on turnout.',
  );
  // Split-direction: higher ONLY on turnout, lower ONLY on spending
  assert.equal(
    said(measure('turnout_rate', 'Turnout', 'higher'), spending('lower')),
    'In 2024, Test County was higher than most similar counties on turnout. It was lower than most other counties in its state on election spending per voter.',
  );
  // State-level guard: peers === 'states' never injects "other counties in its state"
  assert.doesNotMatch(
    summaryOf('California', 2024, 'states', [spending('higher'), measure('turnout_rate', 'Turnout', 'lower')], new Set(), ''),
    /other counties in its state/,
  );
  // peerCount === 0 county where only spending_per_voter has a peerMedian and is typical
  assert.equal(
    said(spending('typical')),
    'In 2024, Test County looked typical next to other counties in its state on the one measure we could compare.',
  );
});

test('a state that answered little says what its offices wrote instead', () => {
  assert.equal(answeredWords('Iowa', 0.475, 0.525, 0), "Iowa answered 48 in every 100 of the federal survey's main questions that apply to it. For the other 52, its offices wrote “data not available”.");
  assert.match(answeredWords('Alabama', 0.658, 0.246, 0.097), /For another 25, its offices wrote/, 'blank answers are not "data not available"');
  assert.doesNotMatch(answeredWords('Ohio', 0.93, 0.07, 0), /data not available/);
  assert.equal(answeredWords('Ohio', null, null, null), '');
});

test('a share of only a few ballots is said as counts and not compared', () => {
  const one = tooFewToCompare('mail_return_rate', 'percent', metric(1, 1));
  assert.equal(one?.status, 'no_comparison');
  assert.match(one!.plainSentence, /^1 of 1 .*That is too few to compare\.$/);
  assert.match(tooFewToCompare('mail_rejection_rate', 'percent', metric(0, 1))!.plainSentence, /^0 of 1 /, 'none of one is no better known');
  assert.ok(tooFewToCompare('mail_return_rate', 'percent', metric(5, MIN_TOWN_BASE - 1)));
  assert.equal(tooFewToCompare('mail_return_rate', 'percent', metric(5, MIN_TOWN_BASE)), null, 'enough to compare');
  assert.equal(tooFewToCompare('wait_minutes', 'minutes', metric(5, 5)), null, 'only shares');
});

test('a small rate never reads as zero, and an area of a statewide report says what it has', () => {
  assert.deepEqual([perMany(0), perMany(0.01), perMany(1.25)], ['0.0', 'fewer than 0.1', '1.3']);
  assert.match(areaOfStatewideReport('Alaska', 'Bethel', 'state'), /as a whole.*only Alaska's average wait/);
  assert.match(areaOfStatewideReport('Alaska', 'Bethel', null), /no numbers of its own/);
});

test('the not-found page has ways on, and an old Connecticut county gets told why', () => {
  const html = (path: string) =>
    renderToStaticMarkup(React.createElement(MemoryRouter, { initialEntries: [path] }, React.createElement(NotFound)));
  assert.match(html('/places/ct/09001'), /planning region.*href="\/places\/ct"/);
  assert.match(html('/places/ct/09015'), /planning region.*href="\/places\/ct"/);
  for (const invalid of ['/places/ct/09002', '/places/ct/09017', '/places/tx/99999']) {
    const other = html(invalid);
    assert.match(other, /We can&#x27;t find that page/);
    assert.match(other, /href="\/places"/);
    assert.doesNotMatch(other, /planning region/);
  }
});

test('a payment never names its source by a file code', () => {
  const row = { year: 2025, payer: 'San Francisco', stateAbbr: 'CA', countyFips: null, vendorName: 'X Inc', canonicalCompany: 'X', amountKind: 'cash_disbursement' as const, amountUsd: 500, sourcePortalUrl: 'https://example.org/l' };
  const html = (sourcePortal: string) => renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(VendorLedger, { rows: [{ ...row, sourcePortal }] })));
  assert.match(html('sf_socrata_n9pm_xkyq'), /Public spending record/);
  assert.doesNotMatch(html('sf_socrata_n9pm_xkyq'), /sf_socrata/);
  assert.match(html('Open Checkbook'), /Open Checkbook/);
});

test('years of the survey read as spans', () => {
  assert.equal(sayYears('2004;2008;2010;2012;2014'), '2004, 2008–2014');
  assert.equal(sayYears('2016;2018;2022'), '2016, 2018, 2022');
  assert.equal(sayYears('2024'), '2024');
  assert.equal(sayYears(''), 'All');
});

test('the mail page answers its own question, from the rates it shows', () => {
  const cell = (deadlineRule: 'receipt' | 'postmark', far: boolean, rate: number | null, ci?: [number, number]) =>
    ({
      deadlineRule,
      distanceBand: far ? 'over_50mi' : 'under_or_50mi',
      weightedLateRejectionRate: rate,
      ...(ci ? { lateCoverage: { wilsonCI: { rate: rate ?? 0, low: ci[0], high: ci[1] } } } : {}),
    }) as DeadlineDistanceCell;
  const cells = (a: number, b: number, c: number, d: number | null) => [cell('receipt', true, a), cell('receipt', false, b), cell('postmark', true, c), cell('postmark', false, d)];
  assert.match(lateByDistance(cells(0.2, 0.25, 0.18, 0.21))!, /no more common.*either kind/);
  assert.match(lateByDistance(cells(0.2005, 0.2, 0.2, 0.2))!, /no more common.*either kind/, 'noise below 0.1pp');
  assert.match(lateByDistance(cells(0.35, 0.25, 0.3, 0.21))!, /were more common.*Other differences/);
  assert.match(lateByDistance(cells(0.3, 0.25, 0.25, 0.21))!, /no more common/, 'a fifth more is a small difference, as in the sentence about fixing ballots');
  const split = lateByDistance(cells(0.35, 0.25, 0.1, 0.21))!;
  assert.match(split, /due on or before Election Day, but not where later arrival was allowed with a timely postmark/);
  assert.match(split, /Other differences between the counties could be behind that\./);
  assert.match(lateByDistance([
    cell('receipt', true, 0.02, [0.015, 0.025]),
    cell('receipt', false, 0.015, [0.012, 0.018]),
  ])!, /no more common/, 'overlapping Wilson CIs');
  assert.match(lateByDistance([
    cell('receipt', true, 0.02, [0.018, 0.022]),
    cell('receipt', false, 0.01, [0.008, 0.012]),
  ])!, /were more common.*Other differences/, 'non-overlapping Wilson CIs');
  assert.equal(lateByDistance(cells(0.2, 0.25, 0.18, null)), 'Late ballots were no more common in counties with long trips.');
  assert.equal(lateByDistance([]), null);
});

test('a county with fewer than 30 mail ballots has no comparison on County, State, or Explore pages', async () => {
  const peerCount = 12;
  const fips = (i: number) => `17${String(2 * i + 1).padStart(3, '0')}`;
  const records = [
    ...Array.from({ length: peerCount }, (_, i) => ({ i, returned: 500, rejected: i % 2 ? 5 : 10 })),
    { i: peerCount, returned: 1, rejected: 1 },
    { i: peerCount + 1, returned: 30, rejected: 10 },
    { i: peerCount + 2, returned: null, rejected: null },
  ];
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false }],
    dimCounties: records.map(({ i }) => ({ county_fips_2022: fips(i), State_Abbr: 'IL', county_name: `COUNTY ${i}` })),
    timeseries: records.map(({ i, returned, rejected }) => ({
      Year: 2024, State_Abbr: 'IL', FIPSCode: `${fips(i)}00000`, county_fips: fips(i),
      regist_tot: 1000, turnout_tot: 600, mail_ret: returned, mail_rej_tot: rejected,
    })),
    mart3: records.map(({ i }) => ({
      Year: 2024, State_Abbr: 'IL', county_fips_2022: fips(i), eavs_regist_tot: 1000,
    })),
    mart2: records.map(({ i, returned, rejected }) => ({
      Year: 2024, State_Abbr: 'IL', county_fips_2022: fips(i),
      eavs_mail_ret: returned, eavs_mail_rej_tot: rejected,
      eavs_mail_rejection_rate: returned && rejected !== null ? rejected / returned : null,
    })),
    errataRows: [],
    ericTimeline: [],
  });
  const tinyFips = fips(peerCount);
  const enoughFips = fips(peerCount + 1);
  const nullFips = fips(peerCount + 2);
  await withCoreStoreForTest(store, async () => {
    const [county, state] = await Promise.all([getCountyDetail(tinyFips, 2024), getStateDetail('IL', 2024, 'mail_rejection_rate')]);
    const countyMeasure = county!.measures.find((m) => m.key === 'mail_rejection_rate')!;
    const stateTile = state!.countyGrid.find((c) => c.fips === tinyFips)!;
    const explore = exploreData(store, { measure: 'mail_rejection_rate', level: 'county', year: 2024 });
    const exploreTiny = explore.rows.find((r) => r.id === tinyFips)!;
    const exploreEnough = explore.rows.find((r) => r.id === enoughFips)!;
    assert.deepEqual([countyMeasure.status, stateTile.status, exploreTiny.status], ['no_comparison', 'no_comparison', 'no_comparison']);
    assert.deepEqual([countyMeasure.statusLabel, stateTile.statusLabel, exploreTiny.statusLabel], ['Too few to compare', 'Too few to compare', 'Too few to compare']);
    assert.equal(state!.furthestCounties.some((c) => c.fips === tinyFips), false);
    assert.equal(exploreEnough.status, 'higher');
    assert.equal(state!.furthestCounties.some((c) => c.fips === enoughFips), true);
  });
  const target = resolveExploreTarget(store, { measure: 'mail_rejection_rate', level: 'county', year: 2024 });
  assert.deepEqual([target.level, target.measureKey, target.year], ['county', 'mail_rejection_rate', 2024]);
  const lines = exploreCsv(store, { measure: 'mail_rejection_rate', level: 'county', year: 2024 }, new Set([nullFips, enoughFips])).csv.trim().split(/\r?\n/);
  const parseCsvLine = (line: string) =>
    line.split(/,(?=(?:[^"]*"[^"]*")*[^"]*$)/).map((cell) => cell.replace(/^"|"$/g, '').replace(/""/g, '"'));
  const headers = parseCsvLine(lines[0]!);
  const idx = (name: string) => headers.indexOf(name);
  const parsedRows = lines.slice(1).map(parseCsvLine);
  const rowFor = (id: string) => parsedRows.find((cols) => cols[idx('county_fips')] === id)!;
  assert.equal(rowFor(nullFips)[idx('uses_unusual_number')], 'false');
  assert.equal(rowFor(enoughFips)[idx('uses_unusual_number')], 'true');
  assert.equal(rowFor(tinyFips)[idx('status')], 'Too few to compare');
});

test('a count of zero is said in words, not as "0.0 for every 1,000 votes"', () => {
  const say = (key: string, value: number, peerMedian: number | null) =>
    describeMeasure(MEASURE_SPECS[key]!, value, { peerMedian, peerCount: 500 } as PeerComparison, 'county');
  assert.equal(
    say('dropboxes_per_100k', 0, 17.6),
    'No drop boxes were open before Election Day. The typical similar county: 17.6 for every 100,000 active voters, from 500 with a number.',
  );
  assert.equal(
    say('provisional_rejection_per_1k', 0, 0.02),
    'No provisional ballots were rejected. The typical similar county: fewer than 0.1 for every 1,000 votes, from 500 with a number.',
  );
  assert.equal(say('provisional_rejection_per_1k', 0, 0), 'No provisional ballots were rejected. The typical similar county: none, from 500 with a number.');
  assert.equal(say('provisional_rejection_per_1k', 1.25, 0), '1.3 for every 1,000 votes. The typical similar county: none, from 500 with a number.');
  assert.equal(say('provisional_rejection_per_1k', 0.01, null), 'Fewer than 0.1 for every 1,000 votes.');
});

test('a single-measure summary avoids echoing plain-word zero sentences while keeping non-zero labels', () => {
  const mk = (key: string, value: number, peerMedian: number, status: StateMeasureCompare['status']): StateMeasureCompare => ({
    ...measure(key, MEASURE_SPECS[key]!.label, status),
    unit: MEASURE_SPECS[key]!.unit,
    value,
    peerMedian,
    plainSentence: describeMeasure(MEASURE_SPECS[key]!, value, { peerMedian, peerCount: 500 } as PeerComparison, 'county'),
  });
  const said = (m: StateMeasureCompare) => summaryOf('Test County', 2024, 'similar counties', [m], new Set(), '');

  assert.equal(
    said(mk('dropboxes_per_100k', 0, 17.6, 'lower')),
    'In 2024, Test County was lower than most similar counties on one measure: no drop boxes were open before Election Day. The typical similar county: 17.6 for every 100,000 active voters.',
  );
  assert.equal(
    said(mk('provisional_rejection_per_1k', 0, 1.5, 'lower')),
    'In 2024, Test County was lower than most similar counties on one measure: no provisional ballots were rejected. The typical similar county: 1.5 for every 1,000 votes.',
  );
  assert.equal(
    said(mk('dropboxes_per_100k', 2.5, 17.6, 'lower')),
    'In 2024, Test County was lower than most similar counties on drop boxes open before Election Day: 2.5 for every 100,000 active voters. The typical similar county: 17.6.',
  );
  assert.equal(
    said(mk('provisional_rejection_per_1k', 7.2, 1.5, 'higher')),
    'In 2024, Test County was higher than most similar counties on rejected provisional ballots: 7.2 for every 1,000 votes. The typical similar county: 1.5.',
  );
  assert.equal(
    said(mk('wait_minutes', 0, 10, 'lower')),
    'In 2024, Test County was lower than most similar counties on time waiting to vote: about 0 minutes. The typical similar county: 10.',
  );
});

test('small per100k rates never round to 0.0 and provisionalSentence fallback stays valid', () => {
  assert.equal(formatMeasureValue(0.02, 'per100k'), 'under 0.1 per 100,000');
  assert.equal(formatMeasureValue(0, 'per100k'), '0.0 per 100,000');
  const fallback = provisionalSentence({
    yr: 2024,
    provisionalShare: { rate: null, numerator: null, denominator: null },
    provisional: { rate: 1.4 },
  } as Totals);
  assert.equal(fallback, 'In 2024, 1.4 provisional ballots were rejected for every 1,000 votes cast.');
  const stripped = fallback.replace(/^In \d{4},\s+/, '');
  assert.equal(`${stripped[0]!.toUpperCase()}${stripped.slice(1)}`, '1.4 provisional ballots were rejected for every 1,000 votes cast.');
  assert.equal(provisionalSentence({ yr: 2024, provisionalShare: { rate: null, numerator: null, denominator: null }, provisional: { rate: null } } as Totals), '');
});

test('measureLine capitalizes sentence-initial withArticle, and stateUnusualSensitivity adds "the" for a single WI office', () => {
  const states = ['WI', 'TX', 'FL', 'NY', 'PA', 'OH', 'IL', 'GA', 'NC', 'MI', 'VA', 'WA'];
  const store = buildCoreStoreFromTables({
    dimStates: states.map((abbr, i) => ({ State_Abbr: abbr, state_fips: String(i + 1).padStart(2, '0'), state_full: abbr, is_territory: false })),
    dimCounties: [
      { county_fips_2022: '55079', State_Abbr: 'WI', county_name: 'Milwaukee County' },
      { county_fips_2022: '55025', State_Abbr: 'WI', county_name: 'Dane County' },
    ],
    timeseries: [
      { eavs_row_id: '2024|WI|5507953000|CITY OF MILWAUKEE|1', Year: 2024, State_Abbr: 'WI', FIPSCode: '5507953000', county_fips: '55079', Jurisdiction_Name: 'CITY OF MILWAUKEE', regist_tot: 300_000, retrn_tot: 5000, rej_tot: 1200 },
      { eavs_row_id: '2024|WI|5502548000|CITY OF MADISON|1', Year: 2024, State_Abbr: 'WI', FIPSCode: '5502548000', county_fips: '55025', Jurisdiction_Name: 'CITY OF MADISON', regist_tot: 200_000, retrn_tot: 4000, rej_tot: 200 },
      { eavs_row_id: '2024|WI|5502500001|OTHER WI OFFICES|1', Year: 2024, State_Abbr: 'WI', FIPSCode: '5502500001', county_fips: '55025', Jurisdiction_Name: 'OTHER WI OFFICES', regist_tot: 5_000_000, retrn_tot: 25_000, rej_tot: 1050 },
      ...states.slice(1).map((abbr, i) => ({
        eavs_row_id: `2024|${abbr}|${String(i + 2).padStart(2, '0')}00100000|COUNTY|1`,
        Year: 2024, State_Abbr: abbr, FIPSCode: `${String(i + 2).padStart(2, '0')}00100000`,
        county_fips: `${String(i + 2).padStart(2, '0')}001`, Jurisdiction_Name: 'COUNTY',
        regist_tot: 1_000_000, retrn_tot: 10_000, rej_tot: 350 + i * 15,
      })),
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const noCmp: PeerComparison = { status: 'no_comparison', label: 'No comparison', value: null, peerMedian: null, peerP25: null, peerP75: null, peerCount: 0, ratio: null, zScore: null, diff: null };
  const missingNone: Metric = { value: null, numerator: null, denominator: null, coverage: 0, missing: 'none_to_count' };
  const missingSmall: Metric = { value: null, numerator: null, denominator: null, coverage: 0, missing: 'too_small' };

  const milwaukeeLine = measureLine(store, 'mail_rejection_rate', 2024, missingNone, noCmp, 'town', 'City of Milwaukee');
  assert.match(milwaukeeLine.plainSentence, /^The City of Milwaukee reported no mail ballots sent back for 2024,/);
  const abramsLine = measureLine(store, 'mail_rejection_rate', 2024, missingSmall, noCmp, 'town', 'Town of Abrams - Oconto County');
  assert.match(abramsLine.plainSentence, /^The Town of Abrams reported this for 2024,/);

  const wiMetric = computeStateMetric(store, 'WI', 2024, 'uocava_rejection_rate');
  const wiLine: StateMeasureCompare = {
    key: 'uocava_rejection_rate', topicSlug: 'votes', label: 'Military and overseas ballots rejected', source: 'EAVS', unit: 'percent',
    value: wiMetric.value, formattedValue: '8.82%', peerMedian: 0.0425, peerP25: 0.038, peerP75: 0.047, formattedPeerMedian: '4.25%',
    status: 'higher', statusLabel: 'Higher than most', plainSentence: 'About 8.8 in every 100 returned ballots were rejected.',
    numerator: wiMetric.numerator, denominator: wiMetric.denominator, wilsonCI: null, zScore: 4.5,
  };
  const singleUnusual = indexUnusual([
    { Year: 2024, level: 'office', eavs_row_id: '2024|WI|5507953000|CITY OF MILWAUKEE|1', State_Abbr: 'WI', place_id: '55079', question: 'rej_tot', number: 1200, lowest_other: 50, highest_other: 120, other_surveys: 4, reason: 'far_from_other_surveys', evidence: 'Far above prior surveys.' },
  ]);
  const single = stateUnusualSensitivity(store, 'WI', 2024, 'uocava_rejection_rate', wiLine, singleUnusual);
  assert.ok(single?.flips);
  assert.deepEqual(single.flaggedNames, ['City of Milwaukee']);
  assert.match(single.note, /an unusual number from the City of Milwaukee\. Without the City of Milwaukee, /);

  const multiUnusual = indexUnusual([
    { Year: 2024, level: 'office', eavs_row_id: '2024|WI|5507953000|CITY OF MILWAUKEE|1', State_Abbr: 'WI', place_id: '55079', question: 'rej_tot', number: 1200, lowest_other: 50, highest_other: 120, other_surveys: 4, reason: 'far_from_other_surveys', evidence: 'Far above prior surveys.' },
    { Year: 2024, level: 'office', eavs_row_id: '2024|WI|5502548000|CITY OF MADISON|1', State_Abbr: 'WI', place_id: '55025', question: 'rej_tot', number: 200, lowest_other: 40, highest_other: 90, other_surveys: 4, reason: 'far_from_other_surveys', evidence: 'Far above prior surveys.' },
  ]);
  const multi = stateUnusualSensitivity(store, 'WI', 2024, 'uocava_rejection_rate', wiLine, multiUnusual);
  assert.ok(multi?.flips);
  assert.deepEqual(multi.flaggedNames, ['City of Madison', 'City of Milwaukee']);
  assert.match(multi.note, /unusual numbers from 2 offices: City of Madison and City of Milwaukee\. Without them, /);
});

test('townSummarySentence and county blank-office unknowns use withArticle and shortPlaceName consistently', async () => {
  const usable = [{ ...measure('mail_rejection_rate', 'Mail ballots rejected', 'no_comparison'), value: 0.02 } as StateMeasureCompare];
  const empty = [{ ...measure('mail_rejection_rate', 'Mail ballots rejected', 'no_comparison'), value: null } as StateMeasureCompare];
  assert.match(
    townSummarySentence('City of Milwaukee', 2024, 'Wisconsin', 2, false, usable, new Set(), ''),
    /^The City of Milwaukee reports to the federal survey on its own, apart from its county\./,
  );
  assert.equal(
    townSummarySentence('Town of Abrams - Oconto County', 2024, 'Wisconsin', 1, true, empty, new Set(), ''),
    'We have no usable rates for the Town of Abrams in 2024. It is the only election we have for the Town of Abrams as a whole.',
  );

  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'WI', state_fips: '55', state_full: 'Wisconsin', is_territory: false },
      { State_Abbr: 'MA', state_fips: '25', state_full: 'Massachusetts', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '55139', State_Abbr: 'WI', county_name: 'WINNEBAGO COUNTY' },
      { county_fips_2022: '25025', State_Abbr: 'MA', county_name: 'SUFFOLK COUNTY' },
    ],
    timeseries: [
      { eavs_row_id: '2024|WI|5513955750|CITY OF NEENAH|1', Year: 2024, State_Abbr: 'WI', FIPSCode: '5513955750', county_fips: '55139', Jurisdiction_Name: 'CITY OF NEENAH', regist_tot: null, turnout_tot: 15_000 },
      { eavs_row_id: '2024|WI|5513960500|CITY OF OSHKOSH|1', Year: 2024, State_Abbr: 'WI', FIPSCode: '5513960500', county_fips: '55139', Jurisdiction_Name: 'CITY OF OSHKOSH', regist_tot: 40_000, turnout_tot: 30_000 },
      { eavs_row_id: '2024|MA|2502507000|BOSTON CITY|1', Year: 2024, State_Abbr: 'MA', FIPSCode: '2502507000', county_fips: '25025', Jurisdiction_Name: 'BOSTON CITY', regist_tot: null, turnout_tot: 250_000 },
      { eavs_row_id: '2024|MA|2502513205|CHELSEA CITY|1', Year: 2024, State_Abbr: 'MA', FIPSCode: '2502513205', county_fips: '25025', Jurisdiction_Name: 'CHELSEA CITY', regist_tot: 20_000, turnout_tot: 12_000 },
    ],
    mart3: [
      { Year: 2024, State_Abbr: 'WI', county_fips_2022: '55139', eavs_regist_tot: 40_000, eavs_turnout_tot: 45_000 },
      { Year: 2024, State_Abbr: 'MA', county_fips_2022: '25025', eavs_regist_tot: 20_000, eavs_turnout_tot: 262_000 },
    ],
    errataRows: [],
    ericTimeline: [],
  });
  await withCoreStoreForTest(store, async () => {
    const winnebago = await getCountyDetail('55139', 2024);
    assert.ok(winnebago?.unknowns?.includes("The county's total of registered voters leaves out the City of Neenah, which sent no usable number."));
    const suffolk = await getCountyDetail('25025', 2024);
    assert.ok(suffolk?.unknowns?.includes("The county's total of registered voters leaves out Boston, which sent no usable number."));
  });
});
