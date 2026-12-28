// The looks at the survey across years with different questions: a longer survey must never read as offices that stopped
// answering, and one survey's new way to count registrations must never read as a fall.
import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { DataPanels } from '../client/components/DataPanels.js';
import { buildCoreStoreFromTables, type CoreStoreTableInputs } from './data-service.js';
import { buildMissingFinding } from './reporting.js';
import { motorVehiclePanels, reportingTrendPanels } from './survey-series.js';

const NAMES = { AL: 'Alabama', GA: 'Georgia', IA: 'Iowa', OH: 'Ohio', PR: 'Puerto Rico' };
type State = keyof typeof NAMES;
const fipsOf: Record<State, string> = { AL: '01', GA: '13', IA: '19', OH: '39', PR: '72' };
const storeWith = (inputs: Partial<CoreStoreTableInputs> = {}) =>
  buildCoreStoreFromTables({
    dimStates: Object.entries(NAMES).map(([State_Abbr, state_full]) => ({ State_Abbr, state_full, state_fips: fipsOf[State_Abbr as State], is_territory: State_Abbr === 'PR' })),
    dimCounties: [],
    errataRows: [],
    ericTimeline: [],
    ...inputs,
  });

/** The questions of the reporting table's groups: which surveys asked them, how many there are, and how many are main ones. */
const SETS = {
  every_survey: { asked_in: '2020, 2022, 2024', questions: 268, main_questions: 31 },
  newer: { asked_in: '2024', questions: 85, main_questions: 7 },
  dropped: { asked_in: '2020', questions: 3, main_questions: 0 },
};
/** One row of the reporting table. `stopped` is the share of answers that went from a number to "not available". */
const trendRow = (question_group: keyof typeof SETS, Year: number, State_Abbr: State, answered: number | null, stopped = 0, main = answered) => ({
  question_group, Year, State_Abbr, ...SETS[question_group],
  reported_of_applicable_share: answered,
  main_reported_of_applicable_share: main,
  not_available_after_number: stopped * 1000,
  not_available_after_number_share: stopped,
});
/** The same for the questions that the 2022 survey added. */
const addedIn2022 = (...row: [Year: number, State_Abbr: State, answered: number]) => ({ ...trendRow('newer', ...row), asked_in: '2022, 2024', questions: 36, main_questions: 4 });
const TREND = [
  trendRow('every_survey', 2020, 'AL', 0.9), trendRow('every_survey', 2020, 'GA', 0.8), trendRow('every_survey', 2020, 'OH', 0.7),
  trendRow('every_survey', 2024, 'AL', 0.6, 0.3), trendRow('every_survey', 2024, 'GA', 0.7, 0), trendRow('every_survey', 2024, 'OH', 0.9, 0.1),
  trendRow('newer', 2024, 'AL', 0.2), trendRow('newer', 2024, 'GA', 0.4), trendRow('newer', 2024, 'OH', 0.6),
  // Planted: each of these would move the typical state. A territory, no share, an impossible share, and questions that ended.
  trendRow('every_survey', 2020, 'PR', 0.01), trendRow('every_survey', 2024, 'PR', 0.01, 0.9), trendRow('every_survey', 2024, 'IA', null),
  trendRow('newer', 2024, 'IA', 1.4), trendRow('dropped', 2020, 'AL', 0.05), trendRow('dropped', 2020, 'GA', 0.05),
];

test('questions asked in every survey stay apart from newer ones', () => {
  const [panel] = reportingTrendPanels(storeWith({ reportingTrend: TREND }));
  const [all, lost] = panel!.trend!;
  assert.deepEqual(all!.lines, [
    { label: 'Questions asked every cycle', points: [{ year: 2020, value: 0.8, detail: '268 questions, 1 state below 80%' }, { year: 2024, value: 0.7, detail: '268 questions, 2 states below 80%' }] },
    { label: 'Newly added questions, in their first survey', open: true, points: [{ year: 2024, value: 0.4, detail: '85 new questions, 3 states below 80%' }] },
  ]);
  assert.equal(all!.reference!.value, 0.8);
  assert.match(panel!.text, /typical state answered 80 in every 100 in 2020 and 70 in 2024\. Of the ones added in 2024, it answered 40\./);
  assert.match(panel!.note!, /all 268 questions .* 85 newer ones in 2024\. The reporting score counts only the 38 main ones/);

  // The other way to count sees only answers that were numbers before, so the first survey has nothing to show.
  assert.deepEqual(lost!.lines, [{ label: 'Questions asked every cycle', points: [{ year: 2024, value: 0.9, detail: '400 numbers stopped' }] }]);
  assert.deepEqual(lost!.ranked!.bars.map((b) => [b.label, b.formatted, b.to]), [['Alabama', '30% of answers (300)', '/places/al'], ['Ohio', '10% of answers (100)', '/places/oh']]);
});

test('the questions that one survey added are never joined to those of another', () => {
  const states = ['AL', 'GA', 'OH'] as const;
  // All 36 questions of 2022 were answered in both years, and none of the 85 that came in 2024. As one line that is a fall from 100% to 29.8%.
  const panels = reportingTrendPanels(storeWith({
    reportingTrend: states.flatMap((abbr) => [
      ...[2020, 2022, 2024].map((year) => trendRow('every_survey', year, abbr, 0.9)),
      addedIn2022(2022, abbr, 1), addedIn2022(2024, abbr, 1), trendRow('newer', 2024, abbr, 0),
    ]),
  }));
  const [, added] = panels[0]!.trend![0]!.lines;
  assert.deepEqual(added, {
    label: 'Newly added questions, in their first survey', open: true,
    points: [{ year: 2022, value: 1, detail: '36 new questions, 0 states below 80%' }, { year: 2024, value: 0, detail: '85 new questions, 3 states below 80%' }],
  });
  assert.match(panels[0]!.trend![0]!.note!, /Of the 36 questions added in 2022, the typical state answered 100 in every 100 in 2022 and 100 in every 100 in 2024\./);
  assert.match(panels[0]!.text, /Of the ones added in 2024, it answered 0\./);
  assert.match(panels[0]!.note!, /and 121 newer ones in 2024\. The reporting score counts only the 42 main ones/);
  // On the page only the questions of every survey have a line.
  const page = renderToStaticMarkup(<MemoryRouter><DataPanels panels={panels} /></MemoryRouter>);
  assert.equal(page.match(/<polyline/g)?.length, 1);
});

test('without the table, or with one survey only, there is no chart', () => {
  assert.deepEqual(reportingTrendPanels(storeWith()), []);
  assert.deepEqual(reportingTrendPanels(storeWith({ reportingTrend: TREND.filter((r) => r.Year === 2024) })), []);
});

test('the page draws both lines, the 80% line and the switch, and lists the numbers when asked', () => {
  const panels = reportingTrendPanels(storeWith({ reportingTrend: TREND }));
  const page = (showNumbers: boolean) => renderToStaticMarkup(<MemoryRouter><DataPanels panels={panels} showNumbers={showNumbers} /></MemoryRouter>);
  const closed = page(false);
  assert.match(closed, /<button[^>]*aria-pressed="true"[^>]*>All missing \(−99\)<\/button><button[^>]*aria-pressed="false"[^>]*>True tracking loss only<\/button>/);
  assert.match(closed, /aria-label="Do offices answer less than they used to\? All missing \(−99\)\. Questions asked every cycle: 80\.0% in 2020, 70\.0% in 2024\. Newly added questions, in their first survey: 40\.0% in 2024\."/);
  // One line, because the newer questions have one year only, and the dashed one, on the chart and in its key.
  assert.equal(closed.match(/<polyline/g)?.length, 1);
  assert.equal(closed.match(/stroke-dasharray/g)?.length, 2);
  assert.ok(closed.includes('80%: a state below this counts as low') && !closed.includes('<table'));
  assert.match(page(true), /<table.*268 questions, 2 states below 80%.*<\/table>/s);
});

const SCORES: Array<[state: State, before: number, now: number, sameBefore: number, sameNow: number]> = [
  // Georgia answers as fully as before. Only the questions that came later pull its score down.
  ['GA', 0.95, 0.75, 0.99, 0.985],
  ['AL', 0.78, 0.6, 0.83, 0.67],
  ['IA', 0.7, 0.5, 0.71, 0.56],
  ['OH', 0.95, 0.95, 0.95, 0.95],
];
const scored = {
  timeseries: SCORES.map(([State_Abbr]) => ({ Year: 2024, State_Abbr, FIPSCode: `${fipsOf[State_Abbr]}00100000`, county_fips: `${fipsOf[State_Abbr]}001`, regist_tot: 1000 })),
  scoreState: SCORES.flatMap(([State_Abbr, before, now]) => [{ Year: 2022, State_Abbr, reported_of_applicable_share: before }, { Year: 2024, State_Abbr, reported_of_applicable_share: now }]),
};

test('a longer survey never reads as a fall in the finding about missing answers', () => {
  const finding = buildMissingFinding(storeWith({
    ...scored,
    // The share on all questions is planted far off, because the score's own questions are the ones to compare.
    reportingTrend: SCORES.flatMap(([abbr, , , before, now]) => [trendRow('every_survey', 2022, abbr, 0.1, 0, before), trendRow('every_survey', 2024, abbr, 0.1, 0, now)]),
  }))!;
  const { items, description } = finding.stateMultiples!;
  assert.deepEqual(items.map((i) => [i.stateAbbr, i.tag, i.beforeValue, i.afterValue]), [
    ['IA', 'STAYED BELOW 80%', 0.71, 0.56],
    ['AL', 'FELL BELOW 80%', 0.83, 0.67],
    ['GA', 'LOW ON NEWER QUESTIONS', 0.99, 0.985],
  ]);
  assert.deepEqual(finding.series.map((p) => p.value!.toFixed(2)), ['0.89', '0.81']);
  assert.match(description, /on the 31 questions that every survey asked/);
  assert.match(finding.seriesDescription!, /We leave newer ones out/);
  // The score itself still counts every main question of its year.
  assert.match(finding.title, /^3 states left more than a fifth of the federal election survey's main questions unanswered in 2024$/);
});

test('a state without a score on the same questions is not compared by its score on all of them', () => {
  const sameNow = { IA: 0.56, GA: 0.985, OH: 0.95 };
  const findingWith = (without: State) => buildMissingFinding(storeWith({
    ...scored,
    scoreState: scored.scoreState.map((r) => (r.State_Abbr === 'AL' && r.Year === 2024 ? { ...r, reported_of_applicable_share: 0.65 } : r)),
    reportingTrend: SCORES.flatMap(([abbr]) => [
      trendRow('every_survey', 2022, abbr, 0.86),
      ...(abbr === without ? [] : [trendRow('every_survey', 2024, abbr, sameNow[abbr as keyof typeof sameNow] ?? 0.6)]),
    ]),
  }))!.stateMultiples!;
  // Alabama had 86% on the questions of every survey and no such score now. Its 65% on all questions isn't a fall from that.
  const alabama = findingWith('AL').items.find((i) => i.stateAbbr === 'AL')!;
  assert.deepEqual(
    [alabama.tag, alabama.tone, alabama.beforeValue, alabama.afterValue, alabama.formattedAfter, alabama.points.map((p) => p.value)],
    ['NO SCORE ON THE SAME QUESTIONS', 'neutral', 0.86, null, 'No score', [0.86, null]],
  );
  // The same where it is the state with the lowest score. The others are still compared on the same questions.
  const { items, description } = findingWith('IA');
  assert.deepEqual(items.map((i) => [i.stateAbbr, i.tag, i.afterValue]), [
    ['IA', 'NO SCORE ON THE SAME QUESTIONS', null], ['AL', 'FELL BELOW 80%', 0.6], ['GA', 'LOW ON NEWER QUESTIONS', 0.985],
  ]);
  assert.match(description, /on the 31 questions that every survey asked/);
});

test('until the table is out, the finding says that the survey also got longer', () => {
  const finding = buildMissingFinding(storeWith(scored))!;
  for (const text of [finding.seriesDescription!, finding.stateMultiples!.description]) {
    assert.match(text, /Later surveys have more questions, so a lower score can also come from that\./);
  }
  assert.equal(finding.seriesLabel, 'Median state reporting score');
});

/** The offices that gave both parts: their voters, all their registrations, the ones of both parts, and the automatic ones. */
type Split = [voters: number, total: number, combined: number, apart: number];
/** One row of the registration table: 1,000 registrations, and offices with `covered` of 1,000 voters that gave numbers. */
const seriesRow = (Year: number, combined: number, covered: number, split?: Split, State_Abbr: State = 'OH', series = 'motor_vehicle_registrations') => ({
  Year, State_Abbr, series, combined, voters: 1000, voters_counted: covered, total_counted: 1000, offices_with_one_number: split ? 7 : 0,
  voters_split: split?.[0] ?? null, total_split: split?.[1] ?? null, combined_split: split?.[2] ?? null, asked_apart: split?.[3] ?? null,
});

test('registrations of a year that asked for automatic ones apart are added up before years are compared', async () => {
  const rows = [
    seriesRow(2012, 900, 500), seriesRow(2014, 300, 900), seriesRow(2016, 900, 790), seriesRow(2018, 500, 800),
    seriesRow(2024, 700, 1000, [600, 400, 300, 200]), seriesRow(2024, 500, 900, [500, 600, 300, 100], 'GA'),
    // Planted: another series and a territory, which would each move the share.
    seriesRow(2024, 10, 1000, [1000, 1000, 10, 5], 'OH', 'answered_notices'), seriesRow(2024, 0, 1000, [1000, 1000, 0, 0], 'PR'),
  ];
  const [panel] = await motorVehiclePanels(storeWith(), async () => rows);
  const [together, ...others] = panel!.trend![0]!.lines;
  // Fewer than 80% of voters had an office that answered in 2012 and 2016. The line starts later, and breaks in between.
  assert.deepEqual(together!.points.map((p) => [p.year, p.value]), [[2014, 0.3], [2016, null], [2018, 0.5], [2024, 0.6]]);
  assert.deepEqual(others, [], 'a part of the number is no line of its own');
  assert.match(panel!.trend![0]!.text, /They serve 80% to 95% of registered voters/);
  assert.match(panel!.eyebrow, /2014–2024$/);

  // Only offices that gave both numbers can say what the automatic ones add: 600 of their 1,000 with them, and 300 without. The
  // other 14 offices gave one number. Counting those too would give (1,200 − 300) of 2,000, or 45%.
  assert.match(panel!.trend![0]!.note!, /gave both numbers, which serve 55% of registered voters, the share is 60% with them and 30% without them\. Another 14 offices gave one number for both\./);
  assert.doesNotMatch(panel!.trend![0]!.note!, /45%/);

  // The line joins 2018 and 2024 only: it doesn't cross the gap back to 2014.
  const page = renderToStaticMarkup(<MemoryRouter><DataPanels panels={[panel!]} showNumbers /></MemoryRouter>);
  assert.deepEqual([...page.matchAll(/<polyline points="([^"]*)"/g)].map((m) => m[1]!.split(' ').length), [2]);
  assert.match(page, /No usable number/);
  assert.doesNotMatch(page, /Ways to count/, 'one way to count needs no switch');

  // Where no office gave both, there is nothing to compare.
  const [noSplit] = await motorVehiclePanels(storeWith(), async () => [seriesRow(2018, 500, 800), { ...seriesRow(2024, 700, 1000), offices_with_one_number: 7 }]);
  assert.equal(noSplit!.trend![0]!.note, undefined);
});

test('without the table, or with one usable year, there is no registration chart', async () => {
  assert.deepEqual(await motorVehiclePanels(storeWith(), async () => []), []);
  assert.deepEqual(await motorVehiclePanels(storeWith(), async () => [seriesRow(2012, 900, 500), seriesRow(2024, 700, 1000)]), []);
});
