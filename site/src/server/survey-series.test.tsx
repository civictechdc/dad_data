// The looks at the survey across years with different questions: a longer survey must never read as offices that stopped
// answering, and one survey's new way to count registrations must never read as a fall.
import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { StateMultiplesGrid } from '../client/components/Charts.js';
import { DataPanels } from '../client/components/DataPanels.js';
import { buildCoreStoreFromTables, type CoreStoreTableInputs } from './data-service.js';
import { isListed } from './finding-rules.js';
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
    { label: 'Questions in every survey', points: [{ year: 2020, value: 0.8, detail: '268 questions, 1 state below 80%' }, { year: 2024, value: 0.7, detail: '268 questions, 2 states below 80%' }] },
    { label: 'New questions, in their first survey', open: true, points: [{ year: 2024, value: 0.4, detail: '85 new questions, 3 states below 80%' }] },
  ]);
  assert.equal(all!.reference!.value, 0.8);
  assert.match(panel!.text, /typical state answered 80 in every 100 in 2020 and 70 in 2024\. Of the ones added in 2024, it answered 40\./);
  assert.match(panel!.note!, /all 268 questions .* 85 newer ones in 2024\. The reporting score counts only the 38 main ones/);
  assert.match(panel!.note!, /An empty row for “other” kinds isn't missing here or in the score, because most offices have nothing to put in it\./);

  // The other way to count sees only answers that were numbers before, so the first survey has nothing to show.
  assert.deepEqual(lost!.lines, [{ label: 'Questions in every survey', points: [{ year: 2024, value: 0.9, detail: '400 numbers stopped' }] }]);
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
    label: 'New questions, in their first survey', open: true,
    points: [{ year: 2022, value: 1, detail: '36 new questions, 0 states below 80%' }, { year: 2024, value: 0, detail: '85 new questions, 3 states below 80%' }],
  });
  assert.match(panels[0]!.trend![0]!.note!, /Of the 36 questions added in 2022, the typical state answered all in 2022 and all in 2024\./);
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
  assert.match(closed, /<button[^>]*aria-pressed="true"[^>]*>Count every missing answer<\/button><button[^>]*aria-pressed="false"[^>]*>Count only numbers that stopped<\/button>/);
  assert.match(closed, /aria-label="Do offices answer less than they used to\? Count every missing answer\. Questions in every survey: 80\.0% in 2020, 70\.0% in 2024\. New questions, in their first survey: 40\.0% in 2024\."/);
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
/** Each state has one county, with the state's score. */
const countyOf = (State_Abbr: State) => ({ State_Abbr, county_fips_2022: `${fipsOf[State_Abbr]}001` });
const scored = {
  dimCounties: SCORES.map(([abbr]) => ({ ...countyOf(abbr), county_name: `${NAMES[abbr]} County` })),
  mart3: SCORES.map(([abbr]) => ({ ...countyOf(abbr), Year: 2024 })),
  scoreJuris: SCORES.map(([abbr, , now]) => ({ ...countyOf(abbr), Year: 2024, reported_of_applicable_share: now })),
  // Planted: a territory with the lowest score, which no list or typical state has.
  scoreState: [...SCORES, ['PR', 0.1, 0.1] as const].flatMap(([State_Abbr, before, now]) => [{ Year: 2022, State_Abbr, reported_of_applicable_share: before }, { Year: 2024, State_Abbr, reported_of_applicable_share: now }]),
};

/** What each state's card on the finding's page says. */
const cardsOf = (finding: NonNullable<ReturnType<typeof buildMissingFinding>>) =>
  renderToStaticMarkup(<MemoryRouter><StateMultiplesGrid section={finding.stateMultiples!} /></MemoryRouter>)
    .split('<a ').slice(1).map((card) => card.replace(/^[^>]*>|<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim());

test('a longer survey never reads as a fall in the finding about missing answers', () => {
  const finding = buildMissingFinding(storeWith({
    ...scored,
    // The share on all questions is planted far off, because the score's own questions are the ones to compare.
    reportingTrend: SCORES.flatMap(([abbr, , , before, now]) => [trendRow('every_survey', 2022, abbr, 0.1, 0, before), trendRow('every_survey', 2024, abbr, 0.1, 0, now)]),
  }))!;
  const { items, description } = finding.stateMultiples!;
  assert.deepEqual(items.map((i) => [i.stateAbbr, i.headline, i.tag, i.beforeValue, i.afterValue]), [
    ['IA', '50%', 'STAYED BELOW 80%', 0.71, 0.56],
    ['AL', '60%', 'FELL BELOW 80%', 0.83, 0.67],
    ['GA', '75%', 'LOW ON NEWER QUESTIONS', 0.99, 0.985],
  ]);
  // Two of the three had a score below 80 in 2022, but only Iowa on the questions of every survey.
  const before = finding.checks.find((c) => c.id === 'election-before')!;
  assert.deepEqual([before.verdict, before.plainSummary], ['differs', '1 of these 3 states was below 80 in both 2022 and 2024, on the questions that every survey asked.']);
  assert.deepEqual(finding.series.map((p) => p.value!.toFixed(2)), ['0.89', '0.81']);
  assert.match(description, /on the 31 main questions that every survey asked/);
  assert.match(finding.seriesDescription!, /We leave newer ones out/);
  // The score itself still counts every main question of its year.
  assert.match(finding.title, /^3 states left more than a fifth of the 2024 federal election survey's main questions unanswered$/);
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
  assert.match(description, /on the 31 main questions that every survey asked/);
});

test('a missing score on the same questions never counts as a check that agrees', () => {
  // The states' own scores are what the title counts, so only the election before can agree or not.
  const findingWith = (...states: Array<[state: State, before: number | null, now: number | null]>) => buildMissingFinding(storeWith({
    scoreState: states.flatMap(([State_Abbr]) => [2022, 2024].map((Year) => ({ Year, State_Abbr, reported_of_applicable_share: 0.6 }))),
    reportingTrend: states.flatMap(([abbr, before, now]) => [trendRow('every_survey', 2022, abbr, 0.6, 0, before), trendRow('every_survey', 2024, abbr, 0.6, 0, now)]),
  }));
  const [iowa, alabama, georgia]: Array<Parameters<typeof findingWith>[0]> = [['IA', 0.7, 0.6], ['AL', 0.7, 0.6], ['GA', 0.9, 0.6]];
  const published = findingWith(iowa!, alabama!, georgia!)!;
  assert.deepEqual([published.checksAgree, published.checks.map((c) => c.verdict), published.basis.map((b) => b.id)], [1, ['agrees'], ['state-score']]);
  assert.equal(published.checks[0]!.plainSummary, '2 of these 3 states were below 80 in both 2022 and 2024, on the questions that every survey asked.');
  // Without Alabama's score of now, or with one that isn't low on those questions, Iowa alone agrees. The same with no other state, or without Iowa.
  for (const now of [null, 0.85]) {
    for (const states of [[iowa!, georgia!], [iowa!], []]) assert.equal(findingWith(...states, ['AL', 0.7, now])?.checksAgree ?? 0, 0, `${now} next to ${states.length}`);
  }
  assert.equal(findingWith(iowa!, ['AL', null, 0.6])!.checksAgree, 0, 'no score of the election before');
  // One check is never enough to list a pattern.
  assert.equal(isListed(published), false);
});

test("a state's comparison comes from its own scores on the same questions, whatever other states have", () => {
  const rows = (abbr: State, ...scores: Array<[year: number, share: number]>) => scores.map(([year, share]) => trendRow('every_survey', year, abbr, share));
  const findingWith = (reportingTrend: ReturnType<typeof rows>) => buildMissingFinding(storeWith({
    ...scored,
    scoreState: [...scored.scoreState.filter((r) => r.State_Abbr !== 'AL'), ...[[2022, 0.92], [2024, 0.65]].map(([Year, share]) => ({ Year: Year!, State_Abbr: 'AL' as const, reported_of_applicable_share: share! }))],
    reportingTrend,
  }))!;
  const alabama = rows('AL', [2022, 0.86]);
  // Its score on all questions fell from 92% to 65%, and this year's survey was longer. That is never shown as a fall.
  for (const others of [[], rows('GA', [2024, 0.985]), rows('GA', [2022, 0.99], [2024, 0.985]), [...rows('IA', [2022, 0.71], [2024, 0.56]), ...rows('OH', [2022, 0.95], [2024, 0.95])]]) {
    const finding = findingWith([...alabama, ...others]);
    const { headline, tag, tone, formattedBefore, formattedAfter, points } = finding.stateMultiples!.items.find((i) => i.stateAbbr === 'AL')!;
    assert.deepEqual([headline, tag, tone, formattedBefore, formattedAfter, points.map((p) => p.value)], ['65%', 'NO SCORE ON THE SAME QUESTIONS', 'neutral', '86%', 'No score', [0.86, null]]);
    assert.ok(cardsOf(finding).includes('Alabama 65% NO SCORE ON THE SAME QUESTIONS 2022 2024 Before: 86% Latest: No score'), cardsOf(finding).join('\n'));
  }
  // A state without a score in any year has no chart to show.
  assert.equal(cardsOf(findingWith(alabama))[0], 'Iowa 50% NO SCORE ON THE SAME QUESTIONS');

  // The typical state is of the same states in every year, and of most states: one state alone isn't typical.
  const line = (trend: ReturnType<typeof rows>) => findingWith(trend).series.map((p) => [p.year, p.value]);
  assert.deepEqual(line(alabama), []);
  assert.deepEqual(line([...alabama, ...rows('GA', [2022, 0.99], [2024, 0.985])]), []);
  const both = [...rows('GA', [2022, 0.9], [2024, 0.8]), ...rows('OH', [2022, 0.7], [2024, 0.6]), ...rows('PR', [2022, 0.1], [2024, 0.1])];
  assert.deepEqual(line(both), [[2022, 0.8], [2024, 0.7]]);
  assert.deepEqual(line([...alabama, ...both, ...rows('IA', [2024, 0.1])]), [[2022, 0.8], [2024, 0.7]]);
});

test('without the table, the finding lists the states with their scores and compares no years', () => {
  const finding = buildMissingFinding(storeWith(scored))!;
  const { description, items } = finding.stateMultiples!;
  assert.deepEqual(items.map((i) => [i.stateAbbr, i.headline, i.beforeValue, i.afterValue]), [['IA', '50%', null, null], ['AL', '60%', null, null], ['GA', '75%', null, null]]);
  // The text above the cards says once why no years are compared, so the cards don't repeat it.
  assert.deepEqual(cardsOf(finding), ['Iowa 50%', 'Alabama 60%', 'Georgia 75%']);
  assert.deepEqual(finding.series, []);
  for (const text of [finding.seriesDescription!, description]) {
    assert.match(text, /Later surveys have more questions, so years can be compared only on the ones that every survey asked/);
  }
  assert.equal(finding.checks.find((c) => c.id === 'election-before')!.verdict, 'no_data');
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
  assert.match(panel!.trend![0]!.note!, /The share never includes Alaska's automatic registrations/);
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
