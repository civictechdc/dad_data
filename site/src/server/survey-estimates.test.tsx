import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { MeasureRangeBar } from '../client/components/Charts.js';
import { HomeMap, homeMapHeadline } from '../client/components/HomeMap.js';
import { ExplorePage } from '../client/pages/ExplorePage.js';
import { buildCoreStoreFromTables, getStateDetail, withCoreStoreForTest } from './data-service.js';
import { exploreData } from './explore.js';
import {
  behindEstimate,
  earlierGapYears,
  FEW_WAIT_ANSWERS_LABEL,
  formatEarlierGap,
  gapMargin,
  howRoughTheGapIs,
  isRoughMeasure,
  mayHaveNoGap,
  ROUGH_STATUS_LABEL,
  turnoutGaps,
} from './survey-estimates.js';
import { buildTopicDetail } from './topic-pages.js';
import { buildStateTileMap } from './views.js';

/** `margins`: the 95% margin and the number of people for some states in 2024, as the tables have them since January 2027. */
function makeSurveyStore(
  margins: Record<string, [number | null | undefined, number | null | undefined]> = {},
  opts: { gaps2024?: Record<string, number>; includeAlaskaStatewide?: boolean; stateTable?: boolean } = {},
) {
  const abbrs = ['AL', 'AZ', 'CA', 'CO', 'DC', 'FL', 'GA', 'ID', 'IL', 'MA', 'MI', 'ND', 'NE', 'OH', 'TX', 'UT', 'VT', 'WA'];
  const names: Record<string, string> = {
    AL: 'Alabama', AZ: 'Arizona', CA: 'California', CO: 'Colorado', DC: 'District of Columbia',
    FL: 'Florida', GA: 'Georgia', ID: 'Idaho', IL: 'Illinois', MA: 'Massachusetts',
    MI: 'Michigan', ND: 'North Dakota', NE: 'Nebraska', OH: 'Ohio', TX: 'Texas', UT: 'Utah', VT: 'Vermont', WA: 'Washington',
  };
  const fipsOf = (i: number) => `${String(i + 1).padStart(2, '0')}001`;
  const dimStates = [
    ...abbrs.map((abbr, i) => ({
      State_Abbr: abbr,
      state_fips: String(i + 1).padStart(2, '0'),
      state_full: names[abbr],
      is_territory: false,
    })),
    ...(opts.includeAlaskaStatewide
      ? [{ State_Abbr: 'AK', state_fips: '02', state_full: 'Alaska', is_territory: false, eavs_reporting_grain: 'statewide' }]
      : []),
  ];
  const dimCounties = abbrs.map((abbr, i) => ({
    county_fips_2022: fipsOf(i),
    State_Abbr: abbr,
    county_name: `${names[abbr]} County`,
  }));
  const row7 = (yr: number, abbr: string, i: number, gap: number) => ({
    Year: yr,
    State_Abbr: abbr,
    county_fips_2022: fipsOf(i),
    cps_raked_nondisability_turnout_rate: 0.65,
    cps_raked_disability_turnout_rate: 0.65 - gap,
    ...(yr === 2024 && margins[abbr]
      ? { cps_raked_disability_turnout_gap_margin: margins[abbr][0], cps_disability_people: margins[abbr][1] }
      : {}),
  });
  const mart7 = [
    ...abbrs.map((abbr, i) =>
      row7(
        2024,
        abbr,
        i,
        opts.gaps2024?.[abbr] ??
          (abbr === 'DC' ? 0.344 : abbr === 'VT' ? 0.305 : abbr === 'GA' ? 0.14 : abbr === 'ND' ? 0.106451 : abbr === 'AZ' ? -0.049 : 0.04 + i * 0.005),
      ),
    ),
    ...abbrs.map((abbr, i) =>
      row7(2020, abbr, i, abbr === 'VT' ? 0.0002 : abbr === 'DC' ? -0.072 : 0.02 + i * 0.004),
    ),
    ...abbrs.map((abbr, i) => row7(2016, abbr, i, abbr === 'VT' ? 0.078 : 0.08)),
  ];
  const waitAnswers: Record<string, [number, number]> = {
    UT: [30, 24.1], WA: [33, 21.8], CO: [43, 17.0], AZ: [58, 14.0], VT: [72, 5.5], CA: [73, 16.7], DC: [82, 11.1],
    MI: [100, 11.2], FL: [109, 13.5], MA: [116, 6.8], ND: [117, 9.2], NE: [118, 9.4], ID: [121, 11.4],
    IL: [130, 10.5], OH: [140, 12.1], GA: [150, 14.8], TX: [160, 13.9], AL: [177, 15.1],
  };
  const waits = abbrs.map((abbr, i) => ({
    Year: 2024,
    State_Abbr: abbr,
    county_fips_2022: fipsOf(i),
    spae_state_wait_mean_minutes: waitAnswers[abbr]![1],
    spae_state_wait_over_30m_share: 0.1,
    spae_state_wait_valid_n: waitAnswers[abbr]![0],
  }));
  const mart1 = [2016, 2020, 2024].flatMap((yr) =>
    abbrs.map((abbr) => ({ Year: yr, State_Abbr: abbr, uf_vep_turnout_rate: 0.65, uf_total_ballots_counted: 100_000, uf_vep: 150_000 })),
  );
  const turnoutGapRows = opts.stateTable
    ? [...mart7, { Year: 2024, State_Abbr: 'AK', cps_raked_nondisability_turnout_rate: 0.654, cps_raked_disability_turnout_rate: 0.518, cps_raked_disability_turnout_gap_margin: 0.117, cps_disability_people: 92 }]
    : [];
  return buildCoreStoreFromTables({ dimStates, dimCounties, mart7, waits, mart1, turnoutGapRows, errataRows: [], ericTimeline: [] });
}

test('Alaska, which has no county rows, gets its turnout gap from the table by state', async () => {
  const noteAndStates = async (stateTable: boolean) => {
    const store = makeSurveyStore({ AL: [0.08, 300] }, { includeAlaskaStatewide: true, stateTable });
    const panel = (await buildTopicDetail(store, 'equal-access'))!.panels.find((p) => p.id === 'disability-gap')!;
    return { store, note: panel.note!, rows: panel.table!.rows.map((r) => r.map((c) => c.text)) };
  };
  const before = await noteAndStates(false);
  assert.match(before.note, /Alaska isn't listed/);
  assert.ok(!before.rows.some(([name]) => name === 'Alaska'));
  const after = await noteAndStates(true);
  assert.doesNotMatch(after.note, /Alaska/);
  assert.deepEqual(after.rows.find(([name]) => name === 'Alaska')?.slice(1, 5), ['51.8%', '65.4%', '13.6 points', '11.7 points']);
  assert.deepEqual(after.rows.filter(([name]) => name !== 'Alaska'), before.rows, 'the other states keep their numbers');
  assert.match(behindEstimate(after.store, 'AK', 2024, 'disability_turnout_gap'), /about 92 people with disabilities/);
});

test('turnoutGaps ignores sentinel/blank Year or blank State_Abbr and trims state codes', () => {
  const valid = {
    cps_raked_disability_turnout_rate: 0.52,
    cps_raked_nondisability_turnout_rate: 0.65,
    cps_raked_disability_turnout_gap_margin: 0.11,
    cps_disability_people: 92,
  };
  const gaps = turnoutGaps([], [
    { Year: -99, State_Abbr: 'AK', ...valid },
    { Year: '', State_Abbr: 'AK', ...valid },
    { Year: '   ', State_Abbr: 'AK', ...valid },
    { Year: 0, State_Abbr: 'AK', ...valid },
    { Year: 2024, State_Abbr: '   ', ...valid },
    { Year: 2024, State_Abbr: null, ...valid },
    { Year: '2024', State_Abbr: ' ak ', ...valid },
  ]);
  assert.deepEqual([...gaps.keys()], ['2024:AK']);
  assert.equal(gaps.get('2024:AK')?.people, 92);
});

test('buildStateTileMap neutralizes rough measures and small-sample wait_minutes states', () => {
  const store = makeSurveyStore();
  assert.equal(isRoughMeasure('disability_turnout_gap'), true);
  assert.equal(isRoughMeasure('mail_rejection_rate'), false);

  const gapMap = buildStateTileMap(store, 2024, 'disability_turnout_gap');
  for (const s of gapMap.states) {
    assert.equal(s.level, 0, `${s.stateAbbr} must not be quartile-colored on disability_turnout_gap`);
    assert.equal(s.statusLabel, ROUGH_STATUS_LABEL);
  }
  assert.equal(gapMap.legend.length, 1);
  assert.match(gapMap.legend[0]!.label, /not ranked/i);

  const waitMap = buildStateTileMap(store, 2024, 'wait_minutes');
  for (const small of ['UT', 'WA', 'CO', 'AZ', 'VT', 'CA', 'DC']) {
    const tile = waitMap.states.find((s) => s.stateAbbr === small)!;
    assert.equal(tile.level, 0, `${small} (n < 100) must be neutral on wait_minutes tile map`);
    assert.equal(tile.statusLabel, FEW_WAIT_ANSWERS_LABEL);
  }
  const alTile = waitMap.states.find((s) => s.stateAbbr === 'AL')!;
  const maTile = waitMap.states.find((s) => s.stateAbbr === 'MA')!;
  assert.equal(alTile.level, 4, 'AL (n = 177, highest comparable wait) stays quartile-binned');
  assert.equal(maTile.level, 1, 'MA (n = 116, lowest comparable wait) stays quartile-binned');
  assert.equal(waitMap.legend.at(-1)?.label, 'No usable number or too few answers');
});

test('Equal Access topic page omits ranked choropleth and replaces widest-gap leaderboard with alphabetical state table', async () => {
  const store = makeSurveyStore();
  const page = (await buildTopicDetail(store, 'equal-access'))!;
  assert.equal(page.tileMap, null);
  assert.match(page.plainIntro, /states with a number, counting D\.C\./);
  assert.doesNotMatch(page.plainIntro, /states we can compare/);

  const panel = page.panels.find((p) => p.id === 'disability-gap')!;
  assert.equal(panel.heading, 'How large is the turnout gap for people with disabilities in each state?');
  assert.doesNotMatch(panel.heading, /widest/i);
  assert.deepEqual(panel.table!.columns, ['State', 'With a disability', 'Without one', '2024 gap', '2020 gap']);
  const stateNames = panel.table!.rows.map((r) => r[0]!.text);
  assert.deepEqual(stateNames, [...stateNames].sort((a, b) => a.localeCompare(b)));
  assert.equal(stateNames.length, 18, 'includes every state with a number, not top 10');
});

test('A state’s turnout gap comes with its margin, and says when there may be no gap', async () => {
  const store = makeSurveyStore(
    { DC: [0.1047, 109], AZ: [0.0986, 1132], ND: [0.106266, 114] },
    { includeAlaskaStatewide: true },
  );
  // Displayed-precision rounding tie: ND 2024 is 0.106451 vs 0.106266 (both 10.6 points).
  assert.equal(mayHaveNoGap(0.106451, 0.106266), true);
  assert.equal(mayHaveNoGap(-0.106451, 0.106266), true);
  assert.equal(mayHaveNoGap(0.1066, 0.106266), false);

  assert.match(
    behindEstimate(store, 'DC', 2024, 'disability_turnout_gap'),
    /^This state's estimate rests on survey answers about 109 people with disabilities\. Our 95% margin is 10\.5 points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\), so the real gap is likely between 23\.9 and 44\.9 points lower\. In earlier/,
  );
  assert.match(
    behindEstimate(store, 'AZ', 2024, 'disability_turnout_gap'),
    /^This state's estimate rests on survey answers about 1,132 people with disabilities\. Our 95% margin is 9\.9 points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\), so there may be no gap: turnout could be between 14\.8 points higher and 5\.0 points lower\./,
  );
  assert.match(
    behindEstimate(store, 'ND', 2024, 'disability_turnout_gap'),
    /^This state's estimate rests on survey answers about 114 people with disabilities\. Our 95% margin is 10\.6 points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\), so there may be no gap: turnout could be up to 21\.2 points lower\./,
  );

  const panel = (await buildTopicDetail(store, 'equal-access'))!.panels.find((p) => p.id === 'disability-gap')!;
  assert.deepEqual(panel.table!.columns, ['State', 'With a disability', 'Without one', '2024 gap', 'Give or take', '2020 gap']);
  const shown = (name: string) => panel.table!.rows.find((r) => r[0]!.text === name)!.map((c) => c.text);
  assert.deepEqual(shown('Arizona').slice(3, 5), ['-4.9 points', '9.9 points']);
  assert.deepEqual(shown('North Dakota').slice(3, 5), ['10.6 points', '10.6 points']);
  assert.equal(shown('Vermont')[4], 'No number');
  assert.match(
    panel.note!,
    /“Give or take” is a 95% margin worked out from the survey’s sample: the real gap is likely that close to the number\. In 2 of the 3 states with a margin, counting D\.C\., the margin is as large as the gap or larger, so there may be no gap\. The survey picks whole households in sampled neighborhoods, which makes the real margin a little wider\. Alaska isn't listed\. The survey covers it, but our table goes by county, and elections there aren't run by county\./,
  );
  assert.doesNotMatch(panel.note!, /the survey’s 95% margin/);
});

test('gapMargin rejects zero/non-positive values, accepts MOE > 1, and handles partial columns cleanly', async () => {
  assert.deepEqual(gapMargin({ cps_raked_disability_turnout_gap_margin: 0, cps_disability_people: 200 }), { margin: null, people: 200 });
  assert.deepEqual(gapMargin({ cps_raked_disability_turnout_gap_margin: 0.08, cps_disability_people: 0 }), { margin: 0.08, people: null });
  assert.deepEqual(gapMargin({ cps_raked_disability_turnout_gap_margin: -0.05, cps_disability_people: -99 }), { margin: null, people: null });
  assert.deepEqual(gapMargin({ cps_raked_disability_turnout_gap_margin: 1.05, cps_disability_people: 12 }), { margin: 1.05, people: 12 });

  const store = makeSurveyStore({
    AL: [0, 180], // margin = 0 -> rejected
    CA: [0.09, 0], // people = 0 -> rejected
    FL: [0.08, null], // margin without people
    MI: [null, 220], // people without margin
    GA: [0.084, 198], // valid, no DC among margined states
  });
  for (const abbr of ['AL', 'CA', 'FL', 'MI']) {
    assert.match(
      behindEstimate(store, abbr, 2024, 'disability_turnout_gap'),
      /^This is a rough estimate, because the survey asks few people in each state\./,
      `${abbr} must fall back to rough estimate when margin or people is missing/zero`,
    );
  }
  const panel = (await buildTopicDetail(store, 'equal-access'))!.panels.find((p) => p.id === 'disability-gap')!;
  const shown = (name: string) => panel.table!.rows.find((r) => r[0]!.text === name)!.map((c) => c.text);
  assert.equal(shown('Alabama')[4], 'No number');
  assert.equal(shown('Michigan')[4], 'No number');
  assert.equal(shown('California')[4], '9.0 points');
  assert.equal(shown('Florida')[4], '8.0 points');
  assert.match(panel.note!, /In 2 of the 3 states with a margin, the margin is as large as the gap or larger/);
  assert.doesNotMatch(panel.note!, /counting D\.C\./);
});

test('getStateDetail assembles full disability_turnout_gap plainSentence for clear gap, sign reversal, tie, and zero gap', async () => {
  const store = makeSurveyStore(
    { GA: [0.084, 198], AZ: [0.0986, 132], ND: [0.106266, 114], AL: [0.08, 200] },
    { gaps2024: { GA: 0.14, AZ: -0.049, ND: 0.106451, AL: 0 } },
  );
  await withCoreStoreForTest(store, async () => {
    const [ga, az, nd, al] = await Promise.all([
      getStateDetail('GA', 2024),
      getStateDetail('AZ', 2024),
      getStateDetail('ND', 2024),
      getStateDetail('AL', 2024),
    ]);
    const gapLine = (s: NonNullable<typeof ga>) => s.measures.find((m) => m.key === 'disability_turnout_gap')!.plainSentence;

    assert.match(
      gapLine(ga!),
      /^Turnout was 14\.0 points lower for people with disabilities\. The typical state: [\d.]+ points, from 17 with a number\. This state's estimate rests on survey answers about 198 people with disabilities\. Our 95% margin is 8\.4 points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\), so the real gap is likely between 5\.6 and 22\.4 points lower\. In earlier presidential elections,/,
    );
    assert.match(
      gapLine(az!),
      /^Turnout was 4\.9 points higher for people with disabilities\. The typical state: [\d.]+ points, from 17 with a number\. This state's estimate rests on survey answers about 132 people with disabilities\. Our 95% margin is 9\.9 points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\), so there may be no gap: turnout could be between 14\.8 points higher and 5\.0 points lower\. In earlier presidential elections,/,
    );
    assert.match(
      gapLine(nd!),
      /^Turnout was 10\.6 points lower for people with disabilities\. The typical state: [\d.]+ points, from 17 with a number\. This state's estimate rests on survey answers about 114 people with disabilities\. Our 95% margin is 10\.6 points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\), so there may be no gap: turnout could be up to 21\.2 points lower\. In earlier presidential elections,/,
    );
    assert.match(
      gapLine(al!),
      /^Turnout was 0\.0 points lower for people with disabilities\. The typical state: [\d.]+ points, from 17 with a number\. This state's estimate rests on survey answers about 200 people with disabilities\. Our 95% margin is 8\.0 points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\), so there may be no gap: turnout could be between 8\.0 points lower and 8\.0 points higher\. In earlier presidential elections,/,
    );
    for (const s of [ga!, az!, nd!, al!]) {
      assert.doesNotMatch(gapLine(s), /this number/);
    }
  });
});

test('Explore defaults to alphabetical sort and renders rough-estimate note for disability_turnout_gap', () => {
  const store = makeSurveyStore();
  const exp = exploreData(store, { measure: 'disability_turnout_gap', level: 'state', year: 2024 });
  assert.equal(exp.sortBy, 'name');
  assert.equal(exp.sortDir, 'asc');
  assert.equal(exp.rows[0]!.stateName, 'Alabama');
  assert.equal(exp.rows[1]!.stateName, 'Arizona');
  assert.ok(exp.stateMap.every((t) => t.level === 0 && t.statusLabel === ROUGH_STATUS_LABEL));

  const explicit = exploreData(store, { measure: 'disability_turnout_gap', level: 'state', year: 2024, sortBy: 'value', sortDir: 'desc' });
  assert.equal(explicit.sortBy, 'value');
  assert.equal(explicit.rows[0]!.stateAbbr, 'DC');

  const html = renderToStaticMarkup(
    <MemoryRouter initialEntries={['/explore?measure=disability_turnout_gap&level=state']}>
      <ExplorePage initialData={exp} />
    </MemoryRouter>,
  );
  assert.match(html, /rough survey estimate from a small sample, so states are listed alphabetically rather than ranked/);
});

test('HomeMap never headlines Highest: Utah on wait_minutes and skips level-0 states on other measures', () => {
  const store = makeSurveyStore();
  const waitMap = buildStateTileMap(store, 2024, 'wait_minutes');
  const waitHeadline = homeMapHeadline('wait_minutes', waitMap);
  assert.ok(waitHeadline && !/Highest:|Utah/i.test(waitHeadline));
  assert.match(waitHeadline!, /fewer than 100 voted in person are not ranked/);

  const html = renderToStaticMarkup(
    <MemoryRouter>
      <HomeMap
        initialMeasure="wait_minutes"
        initialData={{
          year: 2024,
          availableYears: [2024], yearToCome: null,
          measureKey: 'wait_minutes',
          measureOptions: [
            { key: 'wait_minutes', label: 'Average wait to vote in person', description: '', unit: 'minutes', topicSlug: 'polling-places', levelSupport: 'both', years: [2024] },
          ],
          yearSpan: '2024',
          countyCount: 17,
          turnoutLabel: 'Turnout',
          tileMap: waitMap,
          states: [],
        }}
      />
    </MemoryRouter>,
  );
  assert.doesNotMatch(html, /Highest:\s*Utah/i);
  assert.doesNotMatch(html, /Highest:/);
  assert.match(html, /fewer than 100 voted in person are not ranked/);

  // Non-survey measure with an unusual state (level 0) must not crown that level-0 state as Highest
  const normalMap = {
    ...waitMap,
    measureKey: 'mail_rejection_rate',
    states: [
      { stateAbbr: 'CA', stateName: 'California', value: 0.9, formattedValue: '90.0%', level: 0 as const, statusLabel: 'Unusual, not proven wrong', usesUnusual: true },
      { stateAbbr: 'GA', stateName: 'Georgia', value: 0.05, formattedValue: '5.0%', level: 4 as const, statusLabel: 'Highest quarter of states' },
      { stateAbbr: 'AL', stateName: 'Alabama', value: 0.01, formattedValue: '1.0%', level: 1 as const, statusLabel: 'Lowest quarter of states' },
    ],
  };
  assert.equal(homeMapHeadline('mail_rejection_rate', normalMap), 'Highest: Georgia, 5.0%. Lowest: Alabama, 1.0%.');
});

test('survey-estimates phrasing handles near-zero gaps, repeats points with explicit subject, and skips years lacking CPS data', () => {
  assert.equal(formatEarlierGap(2020, 0.0002), 'about the same in 2020');
  assert.equal(formatEarlierGap(2020, -0.0004), 'about the same in 2020');
  assert.equal(formatEarlierGap(2016, 0.078), '7.8 points lower in 2016');
  assert.equal(formatEarlierGap(2012, -0.072), '7.2 points higher in 2012');

  const store = makeSurveyStore();
  assert.equal(
    behindEstimate(store, 'UT', 2024, 'wait_minutes'),
    'This rests on the answers of 30 people who voted in person.',
  );
  assert.equal(
    behindEstimate(store, 'VT', 2024, 'disability_turnout_gap'),
    'This is a rough estimate, because the survey asks few people in each state. In earlier presidential elections, turnout for people with disabilities was 7.8 points lower in 2016 and about the same in 2020.',
  );
  assert.equal(
    behindEstimate(store, 'DC', 2024, 'disability_turnout_gap'),
    'This is a rough estimate, because the survey asks few people in each state. In earlier presidential elections, turnout for people with disabilities was 8.0 points lower in 2016 and 7.2 points higher in 2020.',
  );

  // Future EAVS year (2028) where 2024 lacked CPS data still finds 2020 via getAvailableYearsForMeasure
  const gapYearStore = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'AL', state_fips: '01', state_full: 'Alabama', is_territory: false },
      { State_Abbr: 'VT', state_fips: '50', state_full: 'Vermont', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '01001', State_Abbr: 'AL', county_name: 'Autauga' },
      { county_fips_2022: '50001', State_Abbr: 'VT', county_name: 'Addison' },
    ],
    mart1: [2020, 2024, 2028].flatMap((yr) => [
      { Year: yr, State_Abbr: 'AL', uf_vep_turnout_rate: 0.65 },
      { Year: yr, State_Abbr: 'VT', uf_vep_turnout_rate: 0.7 },
    ]),
    mart7: [
      { Year: 2020, State_Abbr: 'AL', county_fips_2022: '01001', cps_raked_nondisability_turnout_rate: 0.65, cps_raked_disability_turnout_rate: 0.60 },
      { Year: 2020, State_Abbr: 'VT', county_fips_2022: '50001', cps_raked_nondisability_turnout_rate: 0.65, cps_raked_disability_turnout_rate: 0.61 },
      { Year: 2028, State_Abbr: 'AL', county_fips_2022: '01001', cps_raked_nondisability_turnout_rate: 0.65, cps_raked_disability_turnout_rate: 0.54 },
      { Year: 2028, State_Abbr: 'VT', county_fips_2022: '50001', cps_raked_nondisability_turnout_rate: 0.65, cps_raked_disability_turnout_rate: 0.51 },
    ],
    errataRows: [],
    ericTimeline: [],
  });
  assert.deepEqual(earlierGapYears(gapYearStore, 2028), [2020]);
  assert.match(howRoughTheGapIs(gapYearStore, 2028), /moved by 8\.0 points or more from 2020 to 2028\./);
});

test('MeasureRangeBar suppresses comparison dot for uncompared rough/small-sample rows and plots negative values without clamping to zero', () => {
  const roughBar = renderToStaticMarkup(
    <MeasureRangeBar value={0.344} peerMedian={0.112} peerP25={null} peerP75={null} status="no_comparison" />,
  );
  assert.match(roughBar, /border-dashed/, 'rough/small-n no_comparison row renders dashed neutral bar instead of outlier dot');
  assert.doesNotMatch(roughBar, /rounded-full/);

  const negBar = renderToStaticMarkup(
    <MeasureRangeBar value={-0.049} peerMedian={0.1} peerP25={0.05} peerP75={0.15} status="lower" />,
  );
  const lefts = [...negBar.matchAll(/left:([\d.]+)%/g)].map((m) => Number(m[1]));
  assert.ok(lefts.length >= 3, 'renders band, median, and dot');
  const dotLeft = lefts.at(-1)!;
  const medianLeft = lefts[1]!;
  assert.ok(dotLeft > 2 && dotLeft < medianLeft, `negative dot (${dotLeft}%) sits left of median (${medianLeft}%) without clamping at 2%`);
});
