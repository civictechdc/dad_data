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
import { CENSUS_MARGIN_COLUMNS, censusFacts, censusShares } from './census-shares.js';
import { MIN_TOWN_BASE } from './core-store.js';
import { timesAs } from './narrative.js';
import type { Metric } from './offices.js';
import { answeredWords, areaOfStatewideReport, perMany, sayYears, summaryOf, tooFewToCompare } from './place-words.js';
import { provisionalSentence, type Totals } from './question-pages.js';
import type { StateMeasureCompare } from './types.js';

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
  assert.match(summaryOf('Test County', 2024, 'similar counties', [], new Set(), ''), /looked typical next to similar counties on everything we could compare\.$/);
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
    'In 2024, Test County looked typical next to other counties in its state on everything we could compare.',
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

const censusLines = (row: Record<string, unknown>) => censusFacts(censusShares(row)).map((f) => [f.label, f.value, f.detail]);

test('a Census share says how far off it can be', () => {
  assert.deepEqual(
    censusLines({
      acs_b18101_adult_disability_rate: 0.0958,
      acs_b18101_adult_disability_rate_moe: 0.015,
      acs_adult_18plus_lep_share: 0.009,
      acs_adult_18plus_lep_share_moe: 0.012,
    }),
    [
      ['Adults with a disability', '9.6%', 'Census estimate. Likely between 8.1% and 11.1%.'],
      ['Adults who speak limited English', '0.9%', 'Census estimate. Likely between 0% and 2.1%.'],
    ],
  );
});

test('where few people were asked, the share stands with its whole range', () => {
  // Loving County, Texas: an estimate of 24 of 33 adults.
  assert.deepEqual(censusLines({ acs_b18101_adult_disability_rate: 0.7273, acs_b18101_adult_disability_rate_moe: 0.994 }), [
    ['Adults with a disability', '73%', 'Census estimate. Few people were asked here, so it could be anywhere between 0% and 100%.'],
  ]);
});

test('a release without the margins shows the share alone, and no share shows nothing', () => {
  assert.deepEqual(censusLines({ acs_no_internet_share: 0.0577, acs_b18101_adult_disability_rate: null }), [
    ['Homes without internet', '5.8%', 'Census estimate'],
  ]);
  assert.equal(CENSUS_MARGIN_COLUMNS.length, 3);
});
