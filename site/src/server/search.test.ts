import assert from 'node:assert/strict';
import fs from 'node:fs';
import { isBuiltin } from 'node:module';
import path from 'node:path';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { StaticRouter } from 'react-router-dom';
import ts from 'typescript';
import { buildCoreStoreFromTables } from './data-service.js';
import { CITY_BY_ZIP, parseDistrictQuery, searchIndex, type SearchIndex } from './search.js';
import { buildSearchIndex } from './search-index.js';
import { townPath } from '../places.js';
import { TOPICS } from './topics.js';
import type { DistrictSummary, QuestionOverview } from './types.js';
import { SearchResultsView } from '../client/components/SearchResultsView.js';

function renderInRouter(element: React.ReactElement): string {
  return renderToStaticMarkup(React.createElement(StaticRouter, { location: '/' }, element));
}

const SAMPLE_QUESTIONS: QuestionOverview[] = [
  {
    slug: 'mail',
    title: 'Did mail ballots count?',
    topic: 'Mail voting',
    shortDesc: 'How many mail ballots were sent back and rejected.',
    yearSpan: '2004 to 2024',
    findingCount: 2,
    headlineStat: '1.2%',
    sourceLabel: 'EAVS',
  },
  {
    slug: 'equipment',
    title: 'Were there enough poll workers and machines?',
    topic: 'Machines and poll workers',
    shortDesc: 'Voting equipment, paperless machines, and staffing.',
    yearSpan: '2004 to 2024',
    findingCount: 1,
    headlineStat: '4',
    sourceLabel: 'Verified Voting',
  },
  {
    slug: 'removals',
    title: 'Who gets taken off the voter list?',
    topic: 'Voter rolls',
    shortDesc: 'Removals and ERIC departures.',
    yearSpan: '2004 to 2024',
    findingCount: 1,
    headlineStat: '3.1%',
    sourceLabel: 'EAVS',
  },
  {
    slug: 'missing',
    title: 'What did election offices leave out?',
    topic: 'Missing data',
    shortDesc: 'Blank answers and reporting scores.',
    yearSpan: '2004 to 2024',
    findingCount: 1,
    headlineStat: '89%',
    sourceLabel: 'EAVS',
  },
];

const SAMPLE_DISTRICTS: NonNullable<SearchIndex['districts']> = [
  { code: '1', stateAbbr: 'CA', name: "California's 1st Congressional District", path: '/places/ca/districts/1' },
  { code: '12', stateAbbr: 'CA', name: "California's 12th Congressional District", path: '/places/ca/districts/12' },
  { code: '7', stateAbbr: 'TX', name: "Texas's 7th Congressional District", path: '/places/tx/districts/7' },
  { code: '1', stateAbbr: 'OH', name: "Ohio's 1st Congressional District", path: '/places/oh/districts/1' },
  { code: '14', stateAbbr: 'NY', name: "New York's 14th Congressional District", path: '/places/ny/districts/14' },
  { code: 'at-large', stateAbbr: 'AK', name: "Alaska's At-Large Congressional District", path: '/places/ak/districts/at-large' },
  { code: 'at-large', stateAbbr: 'DC', name: 'District of Columbia Delegate District', path: '/places/dc/districts/at-large' },
];

const SAMPLE_TOPICS: NonNullable<SearchIndex['topics']> = TOPICS.map((t) => ({
  slug: t.slug,
  name: t.name,
  title: t.title,
  shortDesc: t.shortDesc,
  sources: t.sources,
  path: `/topics/${t.slug}`,
}));

const TRICKY_STATES: SearchIndex['states'] = [
  { name: 'Alabama', abbr: 'AL' },
  { name: 'Arkansas', abbr: 'AR' },
  { name: 'California', abbr: 'CA' },
  { name: 'Colorado', abbr: 'CO' },
  { name: 'Connecticut', abbr: 'CT' },
  { name: 'Delaware', abbr: 'DE' },
  { name: 'District of Columbia', abbr: 'DC' },
  { name: 'Florida', abbr: 'FL' },
  { name: 'Georgia', abbr: 'GA' },
  { name: 'Idaho', abbr: 'ID' },
  { name: 'Illinois', abbr: 'IL' },
  { name: 'Indiana', abbr: 'IN' },
  { name: 'Iowa', abbr: 'IA' },
  { name: 'Kansas', abbr: 'KS' },
  { name: 'Louisiana', abbr: 'LA' },
  { name: 'Maine', abbr: 'ME' },
  { name: 'Maryland', abbr: 'MD' },
  { name: 'Massachusetts', abbr: 'MA' },
  { name: 'Nebraska', abbr: 'NE' },
  { name: 'New York', abbr: 'NY' },
  { name: 'North Carolina', abbr: 'NC' },
  { name: 'Ohio', abbr: 'OH' },
  { name: 'Oregon', abbr: 'OR' },
  { name: 'Texas', abbr: 'TX' },
  { name: 'Utah', abbr: 'UT' },
  { name: 'Virginia', abbr: 'VA' },
  { name: 'Washington', abbr: 'WA' },
];

function makeBaseIndex(overrides: Partial<SearchIndex> = {}): SearchIndex {
  return {
    yearSpan: '2004 to 2024',
    states: TRICKY_STATES,
    counties: [
      { name: 'Arkansas County', stateAbbr: 'AR', fips: '05001' },
      ...Array.from({ length: 16 }, (_, i) => ({
        name: `North Fulton Filler ${i + 1} County`,
        stateAbbr: 'IL',
        fips: `17${String(500 + i).padStart(3, '0')}`,
      })),
      { name: 'Fulton County', stateAbbr: 'OH', fips: '39051', voters: 30_000 },
      { name: 'Fulton County', stateAbbr: 'GA', fips: '13121', voters: 850_000 },
      { name: 'Orleans Parish', stateAbbr: 'LA', fips: '22071' },
      { name: 'St. Louis County', stateAbbr: 'MO', fips: '29189' },
      { name: 'Los Angeles County', stateAbbr: 'CA', fips: '06037' },
      { name: 'Fairfax city', stateAbbr: 'VA', fips: '51600' },
      { name: 'Fairfax County', stateAbbr: 'VA', fips: '51059' },
      { name: 'Ada County', stateAbbr: 'ID', fips: '16001' },
      { name: "Prince George's County", stateAbbr: 'MD', fips: '24033' },
      { name: 'Prince George County', stateAbbr: 'VA', fips: '51149' },
      { name: "St. Mary's County", stateAbbr: 'MD', fips: '24037' },
      { name: 'Dorchester County', stateAbbr: 'MD', fips: '24019' },
      { name: 'Capitol Planning Region', stateAbbr: 'CT', fips: '09110' },
      { name: 'San Juan Municipio', stateAbbr: 'PR', fips: '72127' },
      { name: 'St. Thomas Island', stateAbbr: 'VI', fips: '78030' },
      { name: 'District of Columbia', stateAbbr: 'DC', fips: '11001' },
      ...Array.from({ length: 10 }, (_, i) => ({
        name: `Hartford ${i + 1} County`,
        stateAbbr: 'CT',
        fips: `09${String(900 + i).padStart(3, '0')}`,
      })),
      ...Array.from({ length: 10 }, (_, i) => ({
        name: 'Hartford County',
        stateAbbr: 'CT',
        fips: `09${String(800 + i).padStart(3, '0')}`,
      })),
    ],
    vcus: [
      {
        name: 'Hartford',
        surveyName: 'Hartford Town',
        base: 'hartford',
        stateAbbr: 'CT',
        geoId: 'CT_37000',
        grain: 'town',
        parentCounty: 'Hartford County',
        isMultiCounty: false,
        voters: 65000,
      },
      {
        name: 'St. Louis City',
        base: 'st. louis',
        stateAbbr: 'MO',
        geoId: 'MO_65000',
        grain: 'city',
        parentCounty: null,
        isMultiCounty: false,
        voters: 200000,
      },
    ],
    districts: SAMPLE_DISTRICTS,
    topics: SAMPLE_TOPICS,
    findings: [],
    questions: SAMPLE_QUESTIONS,
    datasets: [
      ...Array.from({ length: 13 }, (_, i) => ({
        alias: `policy-survey-extra-${i + 1}`,
        name: `Policy survey companion ${i + 1}`,
        layer: 'source',
        rows: 50 + i,
        description: `Companion table referencing policy_survey, timeseries, county_election_budgets_harmonized, and courtlistener-purcell-citations (${i + 1}).`,
      })),
      {
        alias: 'policy-survey',
        name: 'State policy survey',
        layer: 'source',
        rows: 51,
        description: 'Official EAVS Policy Survey responses.',
      },
      {
        alias: 'timeseries',
        name: 'Federal election survey over time',
        layer: 'linked',
        rows: 50000,
        description: '2004–2024 federal survey timeseries.',
      },
      {
        alias: 'county-election-budgets-harmonized',
        name: 'What counties spend on elections',
        layer: 'linked',
        rows: 37723,
        description: 'Harmonized county election spending.',
      },
      {
        alias: 'courtlistener-purcell-citations',
        name: 'Court opinions citing Purcell',
        layer: 'source',
        rows: 410,
        description: 'Federal court opinions referencing the Purcell principle.',
      },
    ],
    ...overrides,
  };
}

test('search.ts stays browser-safe with zero node: or server-only imports', () => {
  const src = fs.readFileSync(path.resolve('src/server/search.ts'), 'utf-8');
  assert.doesNotMatch(src, /from\s+['"]node:/);
  assert.doesNotMatch(src, /from\s+['"]\.\/(?:districts|sources|data-service)\.js['"]/);
});

test('Exact state names and tricky 2-letter codes (incl. D.C.) pin #1 ahead of substrings', () => {
  const index = makeBaseIndex();

  const kansas = searchIndex(index, 'Kansas');
  assert.equal(kansas.bestMatch?.to, '/places/ks');
  assert.equal(kansas.groups.places[0]?.to, '/places/ks');
  assert.equal(kansas.groups.places[0]?.title, 'Kansas');

  for (const [query, abbr] of [
    ['AL', 'al'],
    ['OR', 'or'],
    ['LA', 'la'],
    ['MA', 'ma'],
    ['AR', 'ar'],
    ['IA', 'ia'],
    ['ID', 'id'],
    ['NE', 'ne'],
    ['UT', 'ut'],
    ['VA', 'va'],
    ['WA', 'wa'],
    ['D.C.', 'dc'],
    ['DC', 'dc'],
  ] as const) {
    const res = searchIndex(index, query);
    assert.equal(res.bestMatch?.to, `/places/${abbr}`, `${query} should pin /places/${abbr} as bestMatch`);
    assert.equal(res.groups.places[0]?.to, `/places/${abbr}`, `${query} should rank /places/${abbr} first`);
  }
});

test('Exact county names and 5-digit FIPS win bestMatch even after >15 substring counties', () => {
  const index = makeBaseIndex();

  for (const [query, expectedTo] of [
    ['Fulton County, GA', '/places/ga/13121'],
    ['Fulton, Georgia', '/places/ga/13121'],
    ['13121', '/places/ga/13121'],
    ['06037', '/places/ca/06037'],
    ['Orleans Parish', '/places/la/22071'],
    ['Orleans', '/places/la/22071'],
    ['St Louis County', '/places/mo/29189'],
    ['St. Louis County', '/places/mo/29189'],
    ['Fairfax County', '/places/va/51059'],
    ['Fairfax city', '/places/va/51600'],
    ['Prince George\u2019s County', '/places/md/24033'],
    ['St. Mary\u2019s County', '/places/md/24037'],
    ['Capitol, CT', '/places/ct/09110'],
    ['San Juan, PR', '/places/pr/72127'],
    ['St. Thomas, VI', '/places/vi/78030'],
  ] as const) {
    const res = searchIndex(index, query);
    assert.equal(res.bestMatch?.to, expectedTo, `${query} should win bestMatch`);
    assert.equal(res.groups.places[0]?.to, expectedTo, `${query} should rank #1`);
  }

  // Ada County, ID must NOT trigger the Section 203 / ADA disability jargon banner or inject Equal access topic
  for (const adaQuery of ['Ada County', 'Ada, ID', 'Ada County, Idaho']) {
    const adaRes = searchIndex(index, adaQuery);
    assert.equal(adaRes.bestMatch?.to, '/places/id/16001', adaQuery);
    assert.equal(adaRes.jargonNote, null, `${adaQuery} must not show ADA jargon note`);
    assert.equal(adaRes.groups.topics.length, 0, `${adaQuery} must not inject Equal access topic`);
  }

  // Exact VCU is not starved when >8 exact counties share the same name (e.g. Hartford)
  const hartford = searchIndex(index, 'Hartford');
  assert.ok(hartford.groups.places.some((p) => p.to === '/places/ct/towns/CT_37000'));

  // Exact VCU matches with punctuation normalized (St Louis === St. Louis) and full state name
  const stLouisCity = searchIndex(index, 'St Louis City');
  assert.equal(stLouisCity.bestMatch?.to, '/places/mo/towns/MO_65000');
  const hartfordCt = searchIndex(index, 'Hartford Town, Connecticut');
  assert.equal(hartfordCt.bestMatch?.to, '/places/ct/towns/CT_37000');
  assert.equal(hartfordCt.bestMatch?.title, 'Hartford, CT');
});

test('Places that share a name go by size, none is called the best match, and the page says how to find a city', () => {
  const town = (name: string, stateAbbr: string, voters: number) =>
    ({ name, base: name, stateAbbr, geoId: `${stateAbbr}_1`, grain: 'town', parentCounty: null, isMultiCounty: false, voters });
  const index = makeBaseIndex({
    counties: [
      { name: 'Dallas County', stateAbbr: 'AL', fips: '01047', voters: 28_000 },
      { name: 'Dallas County', stateAbbr: 'TX', fips: '48113', voters: 1_400_000 },
      { name: 'Dallas County', stateAbbr: 'MO', fips: '29059' },
      { name: 'Denver County', stateAbbr: 'CO', fips: '08031', voters: 480_000 },
    ],
    vcus: [town('Dallas', 'WI', 357), town('Atlanta', 'WI', 415), town('Boston', 'MA', 438_498)],
  });
  const dallas = searchIndex(index, 'Dallas');
  assert.equal(dallas.bestMatch, null);
  assert.equal(dallas.placesNote, CITY_BY_ZIP);
  assert.deepEqual(dallas.groups.places.slice(0, 4).map((p) => p.to), ['/places/tx/48113', '/places/al/01047', townPath('WI', 'WI_1'), '/places/mo/29059'], 'a county without a size goes last');
  // A small town that only shares a big city's name isn't an answer to it. A city, a county or a full name is.
  const atlanta = searchIndex(index, 'atlanta');
  assert.deepEqual([atlanta.bestMatch, atlanta.placesNote, atlanta.groups.places.length], [null, CITY_BY_ZIP, 1]);
  for (const query of ['Boston', 'Denver', 'Dallas, TX', 'Atlanta, WI']) {
    const res = searchIndex(index, query);
    assert.ok(res.bestMatch, query);
    assert.equal(res.placesNote, null, query);
  }
  assert.equal(searchIndex(makeBaseIndex(), 'Fulton County').groups.places[0]?.to, '/places/ga/13121');
  assert.equal(searchIndex(makeBaseIndex(), 'Fulton').groups.places[0]?.to, '/places/ga/13121');
});

test('Exact dataset aliases (hyphen and underscore) beat >12 preceding substring datasets', () => {
  const index = makeBaseIndex();
  for (const [query, alias] of [
    ['policy_survey', 'policy-survey'],
    ['policy-survey', 'policy-survey'],
    ['timeseries', 'timeseries'],
    ['county_election_budgets_harmonized', 'county-election-budgets-harmonized'],
    ['courtlistener-purcell-citations', 'courtlistener-purcell-citations'],
    ['What counties spend on elections', 'county-election-budgets-harmonized'],
  ] as const) {
    const res = searchIndex(index, query);
    assert.equal(res.groups.datasets[0]?.alias, alias, `${query} should rank ${alias} first`);
    assert.equal(res.bestMatch?.to, `/data/${alias}`, `${query} should win bestMatch`);
  }
});

test('parseDistrictQuery and searchIndex pin exact congressional districts and reject invalid/false hits', () => {
  const index = makeBaseIndex();

  for (const [query, expectedTo] of [
    ['CA-12', '/places/ca/districts/12'],
    ['CA/12', '/places/ca/districts/12'],
    ['ca 12', '/places/ca/districts/12'],
    ['CA12', '/places/ca/districts/12'],
    ['TX-07', '/places/tx/districts/7'],
    ['TX-7', '/places/tx/districts/7'],
    ['tx 7', '/places/tx/districts/7'],
    ['TX07', '/places/tx/districts/7'],
    ['OH-01', '/places/oh/districts/1'],
    ['OH 1st', '/places/oh/districts/1'],
    ['CA District 12', '/places/ca/districts/12'],
    ['Ohio 1st', '/places/oh/districts/1'],
    ["Ohio's 1st", '/places/oh/districts/1'],
    ['Ohio 1st congressional district', '/places/oh/districts/1'],
    ['California District 12', '/places/ca/districts/12'],
    ['Texas 7th', '/places/tx/districts/7'],
    ['New York 14th', '/places/ny/districts/14'],
    ['AK-AL', '/places/ak/districts/at-large'],
    ['AK-00', '/places/ak/districts/at-large'],
    ['AK-0', '/places/ak/districts/at-large'],
    ['AK at large', '/places/ak/districts/at-large'],
    ['Alaska, at large', '/places/ak/districts/at-large'],
    ['Alaska at large', '/places/ak/districts/at-large'],
    ['DC-AL', '/places/dc/districts/at-large'],
    ['DC at-large', '/places/dc/districts/at-large'],
    ['District of Columbia at large', '/places/dc/districts/at-large'],
  ] as const) {
    const res = searchIndex(index, query);
    assert.equal(res.bestMatch?.to, expectedTo, `${query} should pin ${expectedTo}`);
    assert.equal(res.groups.places[0]?.to, expectedTo, `${query} should rank ${expectedTo} #1`);
    assert.equal(res.groups.places[0]?.badge, 'Congressional district');
  }

  // CA-1 pins strictly ahead of CA-12 and exposes crisp shortCode badge in bestMatch
  const ca1 = searchIndex(index, 'CA-1');
  assert.equal(ca1.bestMatch?.to, '/places/ca/districts/1');
  assert.equal(ca1.bestMatch?.badge, 'CA-01');
  assert.equal(ca1.groups.places[0]?.to, '/places/ca/districts/1');
  assert.equal(ca1.groups.places[0]?.subtitle, 'Congressional district · CA-01');

  // Guard: never match compact `al` without a separator
  for (const word of ['oral', 'coal', 'deal', 'meal']) {
    assert.equal(parseDistrictQuery(word), null, `${word} must not parse as a district`);
    const res = searchIndex(index, word);
    assert.equal(
      res.groups.places.filter((p) => p.badge === 'Congressional district').length,
      0,
      `${word} must produce 0 district hits`,
    );
  }

  // Fail closed on nonexistent / impossible districts (including FIPS/alias substring traps)
  for (const invalid of ['CA-99', 'ZZ-12', 'TX-0', 'DC 11', 'DC 1', 'DE 1', 'CA 0', 'CT-20', 'ID-5', 'NC-20', 'RI-20']) {
    const res = searchIndex(index, invalid);
    assert.equal(
      res.groups.places.filter((p) => p.badge === 'Congressional district').length,
      0,
      `${invalid} must produce 0 district hits`,
    );
    assert.equal(res.totalCount, 0, `${invalid} must have totalCount 0`);
    assert.equal(res.bestMatch, null, `${invalid} must have bestMatch null`);
    assert.equal(res.jargonNote, null, `${invalid} must have jargonNote null`);
  }
});

test('buildSearchIndex indexes all 9 topics and injected districts without parquet I/O', async () => {
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'CA', state_fips: '06', state_full: 'California', is_territory: false }],
    dimCounties: [{ county_fips_2022: '06037', State_Abbr: 'CA', county_name: 'LOS ANGELES COUNTY' }],
    errataRows: [],
    ericTimeline: [],
  });
  const fakeDistricts: DistrictSummary[] = [
    { geoid: '0612', stateAbbr: 'CA', stateName: 'California', name: "California's 12th Congressional District", code: '12' },
    { geoid: '0200', stateAbbr: 'AK', stateName: 'Alaska', name: "Alaska's At-Large Congressional District", code: 'at-large' },
  ];
  const idx = await buildSearchIndex(store, async () => fakeDistricts);
  assert.equal(idx.topics?.length, 9);
  assert.deepEqual(
    idx.topics?.map((t) => t.path),
    TOPICS.map((t) => `/topics/${t.slug}`),
  );
  assert.deepEqual(idx.districts, [
    { code: '12', stateAbbr: 'CA', name: "California's 12th Congressional District", path: '/places/ca/districts/12' },
    { code: 'at-large', stateAbbr: 'AK', name: "Alaska's At-Large Congressional District", path: '/places/ak/districts/at-large' },
  ]);
});

test('buildSearchIndex -> searchIndex round-trips shortened MA Boston on both short and survey queries', async () => {
  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'MA', state_fips: '25', state_full: 'Massachusetts', is_territory: false, eavs_reporting_grain: 'municipality', admin_authority_grain: 'municipality', has_county_election_admin: false },
    ],
    dimCounties: [{ county_fips_2022: '25025', State_Abbr: 'MA', county_name: 'SUFFOLK COUNTY', is_statistical_county_rollup: true }],
    mart9: [
      { Year: 2024, State_Abbr: 'MA', canonical_geo_id: '2502507000', fips_10_digit: '2502507000', Jurisdiction_Name: 'BOSTON CITY', county_fips_2022: '25025', vcu_admin_grain: 'city', is_multi_county_vcu: false, eavs_regist_tot: 438_498 },
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const idx = await buildSearchIndex(store, async () => []);
  for (const query of ['Boston', 'Boston City', 'Boston, MA', 'Boston City, MA']) {
    const res = searchIndex(idx, query);
    assert.equal(res.bestMatch?.to, '/places/ma/towns/2502507000', `${query} should resolve to Boston`);
    assert.equal(res.bestMatch?.title, 'Boston, MA', `${query} should display shortened title Boston, MA`);
  }
});

test('Topics search cleanly, route jargon without leadQuestion duplication, and render in SearchResultsView', () => {
  const index = makeBaseIndex();

  for (const [query, expectedSlug] of [
    ['money', 'money'],
    ['election spending', 'money'],
    ['equal access', 'equal-access'],
    ['Purcell', 'laws'],
    ['polling places', 'polling-places'],
    ['votes', 'votes'],
    ['disability', 'equal-access'],
    ['VRA', 'equal-access'],
  ] as const) {
    const res = searchIndex(index, query);
    assert.ok(
      res.groups.topics.some((t) => t.to === `/topics/${expectedSlug}`),
      `${query} should include /topics/${expectedSlug} in groups.topics`,
    );
    const html = renderInRouter(React.createElement(SearchResultsView, { data: res }));
    assert.match(html, new RegExp(`Topics \\(${res.groups.topics.length}\\)`));
    assert.match(html, new RegExp(`/topics/${expectedSlug}`));
  }

  assert.equal(searchIndex(index, 'Purcell').bestMatch?.to, '/topics/laws');
  assert.equal(searchIndex(index, 'Purcell').bestMatch?.title, 'Laws and courts');
  assert.equal(searchIndex(index, 'disability').bestMatch?.to, '/topics/equal-access');
  assert.equal(searchIndex(index, 'disability').bestMatch?.title, 'Equal access');
  assert.equal(searchIndex(index, 'VRA').bestMatch?.to, '/topics/equal-access');

  // leadQuestion dedup: 'mail', 'DRE', and empty query '' never duplicate leadQuestion topics
  const mail = searchIndex(index, 'mail');
  assert.ok(mail.groups.questions.some((q) => q.slug === 'mail'));
  assert.ok(!mail.groups.topics.some((t) => t.to === '/topics/mail-voting'));

  const dre = searchIndex(index, 'DRE');
  assert.equal(dre.bestMatch?.to, '/topics/machines');
  assert.match(dre.bestMatch?.title ?? '', /poll workers and machines/i);
  assert.ok(!dre.groups.topics.some((t) => t.to === '/topics/machines'));

  const empty = searchIndex(index, '');
  assert.equal(empty.totalCount, 0);
  assert.equal(empty.bestMatch, null);
  assert.ok(!empty.groups.topics.some((t) => t.to === '/topics/mail-voting'));
  assert.ok(!empty.groups.topics.some((t) => t.to === '/topics/machines'));
  assert.ok(!empty.groups.topics.some((t) => t.to === '/topics/voter-rolls'));
  assert.ok(!empty.groups.topics.some((t) => t.to === '/topics/records'));
  assert.ok(empty.groups.topics.some((t) => t.to === '/topics/money'));

  // Removals & missing leadQuestion dedup
  const removals = searchIndex(index, 'removals');
  assert.ok(removals.groups.questions.some((q) => q.slug === 'removals'));
  assert.ok(!removals.groups.topics.some((t) => t.to === '/topics/voter-rolls'));
  const missing = searchIndex(index, 'blank answers');
  assert.ok(missing.groups.questions.some((q) => q.slug === 'missing'));
  assert.ok(!missing.groups.topics.some((t) => t.to === '/topics/records'));
});

test('Unknown questionSlug and stale SearchIndex without optional fields fail closed cleanly', () => {
  const unknownQuestion: QuestionOverview = {
    slug: 'future-unknown-question',
    title: 'Future unknown question?',
    topic: 'Future',
    shortDesc: 'Added in a newer static build.',
    yearSpan: '2004 to 2026',
    findingCount: 0,
    headlineStat: '0%',
    sourceLabel: 'EAVS',
  };
  const staleIndex: SearchIndex = {
    yearSpan: '2004 to 2024',
    states: [{ name: 'Kansas', abbr: 'KS' }],
    counties: [],
    findings: [],
    questions: [unknownQuestion],
    datasets: [],
  };
  const emptyRes = searchIndex(staleIndex, '');
  assert.equal(emptyRes.groups.questions.length, 0);
  const queryRes = searchIndex(staleIndex, 'future unknown');
  assert.equal(queryRes.groups.questions.length, 0);
  assert.equal(queryRes.totalCount, 0);
  const viewHtml = renderInRouter(
    React.createElement(SearchResultsView, {
      data: { ...queryRes, groups: { ...queryRes.groups, questions: [unknownQuestion] } },
    }),
  );
  assert.doesNotMatch(viewHtml, /future-unknown-question/);
});

test('Nonsense queries return totalCount 0 and bestMatch null', () => {
  const index = makeBaseIndex();
  for (const nonsense of ['nonexistent-xyz-token', 'qwertyuiop999', 'zxqvbnm', 'foo-99', 'qux-88']) {
    const res = searchIndex(index, nonsense);
    assert.equal(res.totalCount, 0, nonsense);
    assert.equal(res.bestMatch, null, nonsense);
    assert.equal(res.jargonNote, null, nonsense);
  }

  // Standalone EAVS sentinel codes (-99 / -88) still route to missing-data jargon note
  const sentinel = searchIndex(index, '-99');
  assert.ok(sentinel.jargonNote && /EAVS errata/i.test(sentinel.jargonNote));

  // Topic title exact match works without trailing question mark, and topic-only jargon surfaces matching findings
  const costNoQ = searchIndex(index, 'What do elections cost and who gets paid');
  assert.equal(costNoQ.bestMatch?.to, '/topics/money');
  const indexWithLawFinding = makeBaseIndex({
    findings: [
      {
        card: {
          id: 'law-finding-1',
          kind: 'pattern',
          kindLabel: 'Pattern',
          questionSlug: 'laws',
          questionTitle: 'Laws and courts',
          topicSlug: 'laws',
          topicName: 'Laws and courts',
          title: 'Late rule changes',
          plainSentence: 'Emergency orders shifted deadlines.',
          placeName: 'National',
          stateAbbr: null,
          countyFips: null,
          year: 2024,
          checksAgree: 2,
          checksTotal: 2,
          checksNoData: 0,
          outsideAgree: 0,
          statesNamed: [],
          status: 'higher',
          statusLabel: 'Higher',
          headlineNumber: '12',
          technicalStat: '12 cases',
        },
        text: 'Late rule changes Emergency orders shifted deadlines',
      },
    ],
  });
  const purcellFindings = searchIndex(indexWithLawFinding, 'Purcell');
  assert.ok(purcellFindings.groups.findings.some((f) => f.id === 'law-finding-1'));
});

test('sesw4dd-iqwt: underscore-delimited EAVS columns and erratum IDs match jargon while exact datasets and Ada_County guards hold', () => {
  const index = makeBaseIndex({
    datasets: [
      ...makeBaseIndex().datasets,
      {
        alias: 'usps-rto-county-exposure-2026',
        name: 'Counties affected by later mail pickup',
        layer: 'linked',
        rows: 3235,
        description: 'Share of each county more than 50 miles from a mail plant.',
      },
      {
        alias: 'mail-lifecycle-funnel-7state',
        name: 'Mail lifecycle funnel',
        layer: 'linked',
        rows: 1348,
        description: 'Tracks requested, sent, returned, rejected, and counted mail ballots.',
      },
    ],
  });

  for (const [query, expectedPattern] of [
    ['fpca_tot', /UOCAVA/i],
    ['fwab_count_tot', /UOCAVA/i],
    ['mail_cure_tot', /mail ballots/i],
    ['prov_rej_tot', /provisional ballots/i],
    ['bmd_count1', /voting equipment/i],
    ['epb_count1', /voting equipment/i],
    ['AL_2024_UOCAVA_MAIL_DUPLICATION', /UOCAVA/i],
  ] as const) {
    const res = searchIndex(index, query);
    assert.ok(
      res.jargonNote && expectedPattern.test(res.jargonNote),
      `${query} expected jargonNote matching ${expectedPattern}, got ${JSON.stringify(res.jargonNote)}`,
    );
  }

  // Exact dataset aliases still beat jargon banners in Stage-0 vs Stage-1 Best Match cascade
  for (const [query, alias] of [
    ['usps_rto_county_exposure_2026', 'usps-rto-county-exposure-2026'],
    ['mail_lifecycle_funnel_7state', 'mail-lifecycle-funnel-7state'],
    ['county_election_budgets_harmonized', 'county-election-budgets-harmonized'],
  ] as const) {
    const res = searchIndex(index, query);
    assert.equal(res.bestMatch?.to, `/data/${alias}`, `${query} should resolve to /data/${alias}`);
  }

  // Underscore Ada_County must NOT trigger ADA disability jargon banner
  const adaUnderscore = searchIndex(index, 'Ada_County');
  assert.equal(adaUnderscore.jargonNote, null);
  assert.equal(adaUnderscore.groups.topics.length, 0);

  // Partial word negative controls stay unmatched
  for (const partial of ['cureall', 'providence', 'dresden']) {
    const res = searchIndex(index, partial);
    assert.equal(res.jargonNote, null, partial);
    assert.equal(res.totalCount, 0, partial);
    assert.equal(res.bestMatch, null, partial);
  }
});

function runtimeImportSpecifiers(code: string, filePath: string): string[] {
  const scriptKind = filePath.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  const sf = ts.createSourceFile(filePath, code, ts.ScriptTarget.Latest, false, scriptKind);
  const specifiers: string[] = [];
  const visit = (node: ts.Node) => {
    if (ts.isImportDeclaration(node) && ts.isStringLiteralLike(node.moduleSpecifier)) {
      const clause = node.importClause;
      const typeOnly =
        clause !== undefined &&
        (clause.isTypeOnly ||
          (!clause.name &&
            clause.namedBindings !== undefined &&
            ts.isNamedImports(clause.namedBindings) &&
            clause.namedBindings.elements.length > 0 &&
            clause.namedBindings.elements.every((el) => el.isTypeOnly)));
      if (!typeOnly) specifiers.push(node.moduleSpecifier.text);
    } else if (ts.isExportDeclaration(node) && node.moduleSpecifier && ts.isStringLiteralLike(node.moduleSpecifier)) {
      const clause = node.exportClause;
      const typeOnly =
        node.isTypeOnly ||
        (clause !== undefined &&
          ts.isNamedExports(clause) &&
          clause.elements.length > 0 &&
          clause.elements.every((el) => el.isTypeOnly));
      if (!typeOnly) specifiers.push(node.moduleSpecifier.text);
    } else if (
      ts.isImportEqualsDeclaration(node) &&
      !node.isTypeOnly &&
      ts.isExternalModuleReference(node.moduleReference) &&
      ts.isStringLiteralLike(node.moduleReference.expression)
    ) {
      specifiers.push(node.moduleReference.expression.text);
    } else if (
      ts.isCallExpression(node) &&
      node.expression.kind === ts.SyntaxKind.ImportKeyword &&
      node.arguments.length >= 1 &&
      ts.isStringLiteralLike(node.arguments[0]!)
    ) {
      specifiers.push(node.arguments[0]!.text);
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  return specifiers;
}

const isExistingFile = (p: string): boolean => fs.statSync(p, { throwIfNoEntry: false })?.isFile() === true;

function resolveRelativeRuntimeImport(fromFile: string, specifier: string): string | undefined {
  const clean = specifier.replace(/[?#].*$/, '');
  const base = path.resolve(path.dirname(fromFile), clean);
  const candidates = /\.jsx?$/.test(base)
    ? [base.replace(/\.jsx?$/, '.ts'), base.replace(/\.jsx?$/, '.tsx'), base]
    : [base, `${base}.ts`, `${base}.tsx`, `${base}.json`];
  candidates.push(path.join(base, 'index.ts'), path.join(base, 'index.tsx'));
  return candidates.find(isExistingFile);
}

test('Search downloads its own code only, not the data and lists of corrections behind the numbers', () => {
  assert.deepEqual(
    runtimeImportSpecifiers(
      [
        "import { type Foo } from './core-store.js';",
        "import type { Bar } from './sources.js';",
        "export { type Baz } from './core-store.js';",
        'export type * from "./sources.js";',
        "import x from '../data/big.json' with { type: 'json' };",
        'import "./side-effect.js";',
        'export * from "./re-export.js";',
        "const f = () => import('node:fs');",
        'void x; void f;',
      ].join('\n'),
      'synthetic.ts',
    ),
    ['../data/big.json', './side-effect.js', './re-export.js', 'node:fs'],
  );

  const from = path.resolve(import.meta.dirname, 'search.ts');
  const reachedFrom = new Map<string, string | null>([[from, null]]);
  const bareImports: Array<{ specifier: string; fromFile: string }> = [];
  for (const file of reachedFrom.keys()) {
    if (!/\.tsx?$/.test(file)) continue;
    for (const specifier of runtimeImportSpecifiers(fs.readFileSync(file, 'utf-8'), file)) {
      if (!specifier.startsWith('.')) {
        bareImports.push({ specifier, fromFile: file });
        continue;
      }
      const found = resolveRelativeRuntimeImport(file, specifier);
      assert.ok(found, `${specifier} in ${file}`);
      if (!reachedFrom.has(found)) reachedFrom.set(found, file);
    }
  }
  const chain = (file: string, seen = new Set<string>()): string => {
    if (seen.has(file)) return path.basename(file);
    seen.add(file);
    const parent = reachedFrom.get(file);
    return [parent && chain(parent, seen), path.basename(file)].filter(Boolean).join(' > ');
  };
  const files = [...reachedFrom.keys()];
  assert.ok(files.some((f) => f.endsWith('measure-specs.ts')), 'the imports were followed');
  assert.ok(files.some((f) => f.endsWith('search_words.json')), 'import attributes (with { type: "json" }) were followed');

  const nodeImport = bareImports.find(({ specifier }) => specifier.startsWith('node:') || isBuiltin(specifier));
  assert.equal(
    nodeImport && `${chain(nodeImport.fromFile)} > ${nodeImport.specifier}`,
    undefined,
    'browser search must not import Node built-ins',
  );

  const banned = files.find((f) => {
    const base = path.basename(f);
    return base === 'sources.ts' || base === 'core-store.ts' || base.endsWith('.csv');
  });
  assert.equal(banned && chain(banned), undefined, 'this import brings server data or corrections into search');

  const largeAsset = files.find((f) => !/\.tsx?$/.test(f) && fs.statSync(f).size > 100_000);
  assert.equal(largeAsset && chain(largeAsset), undefined, 'this import brings a >100 KB data asset into search');

  const size = files.reduce((sum, f) => sum + fs.statSync(f).size, 0);
  assert.ok(size < 400_000, `the source files that search needs add up to ${size} bytes`);
});
