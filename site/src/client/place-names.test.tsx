import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { YearOptions } from './components/YearOptions.js';
import { CountyPage } from './pages/CountyPage.js';
import { HomePage } from './pages/HomePage.js';
import { TownPage } from './pages/TownPage.js';
import type { CountyDetailResponse, HomeSummaryResponse, TownDetailResponse } from '../server/types.js';

function renderAt(element: React.ReactElement, url: string, routePath: string): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path={routePath} element={element} />
      </Routes>
    </MemoryRouter>,
  );
}

const baseCounty: CountyDetailResponse = {
  fips: '55079',
  countyName: 'Milwaukee County',
  stateAbbr: 'WI',
  stateName: 'Wisconsin',
  year: 2024,
  availableYears: [2024],
  missingYear: null,
  waitYear: 2024,
  reportingPct: 0.95,
  reportingTier: 'High',
  peerGroupLabel: null,
  peerGroupRange: null,
  peerCount: 0,
  formattedRuralPct: '0%',
  shown: { registered: '500,000', ballots: '400,000' },
  similarCounties: [],
  districts: [],
  districtCongress: 119,
  summarySentence: 'Summary.',
  measures: [],
  history: [],
  localContext: [],
  findings: [],
  rules: [],
  changeLog: [],
  courtCaseTotal: 0,
  companionTables: [],
  errata: [],
  constituentVcus: [],
} as unknown as CountyDetailResponse;

const baseTown: TownDetailResponse = {
  id: 'WI_53000',
  name: 'City of Milwaukee',
  kind: 'city',
  stateAbbr: 'WI',
  stateName: 'Wisconsin',
  county: { fips: '55079', name: 'Milwaukee County', crossesCountyLines: true },
  year: 2024,
  availableYears: [2024, 2020],
  yearToCome: 2026,
  missingYear: 2022,
  officeCount: 1850,
  canCompare: true,
  registeredVoters: 320_000,
  heldBack: null,
  inconsistent: null,
  changed: null,
  unusual: null,
  errata: [],
  shown: { registered: '320,000', ballots: '250,000', mailReturned: '80,000' },
  turnoutTotal: 250_000,
  mailReturned: 80_000,
  reportingPct: 0.95,
  summarySentence: 'In 2024, the City of Milwaukee looked typical next to other Wisconsin offices.',
  measures: [],
  history: [],
};

test('CountyPage prefixes "the " outside the Link for WI crossingCity "City of Milwaukee" and omits it for bare names', () => {
  const milwaukeeHtml = renderAt(
    <CountyPage
      initialData={{
        ...baseCounty,
        crossingCity: { id: 'WI_53000', name: 'City of Milwaukee', registeredVoters: 320_000, others: 0 },
      }}
    />,
    '/places/wi/55079',
    '/places/:state/:fips',
  );
  assert.match(
    milwaukeeHtml,
    /These numbers include all of the <a[^>]+href="\/places\/wi\/towns\/WI_53000\?year=2024"[^>]*>City of Milwaukee<\/a>, which crosses county lines/,
  );
  assert.doesNotMatch(milwaukeeHtml, />the City of Milwaukee<\/a>/);

  const bareHtml = renderAt(
    <CountyPage
      initialData={{
        ...baseCounty,
        crossingCity: { id: 'WI_02375', name: 'Appleton', registeredVoters: 45_000, others: 0 },
      }}
    />,
    '/places/wi/55079',
    '/places/:state/:fips',
  );
  assert.match(
    bareHtml,
    /These numbers include all of <a[^>]+href="\/places\/wi\/towns\/WI_02375\?year=2024"[^>]*>Appleton<\/a>, which crosses county lines/,
  );
});

test('TownPage uses withArticle in sentences and headings while keeping the H1 bare', () => {
  const wiHtml = renderAt(
    <TownPage initialData={baseTown} />,
    '/places/wi/towns/WI_53000',
    '/places/:state/towns/:id',
  );
  assert.match(wiHtml, /<h1[^>]*>City of Milwaukee, WI<\/h1>/);
  assert.match(wiHtml, /We have no record for the City of Milwaukee in 2022\. This is 2024\./);
  assert.match(wiHtml, /How does the City of Milwaukee compare in 2024\?/);
  assert.match(wiHtml, /<option disabled="">2026: not out yet<\/option><option value="2024"[^>]*>2024 election<\/option>/);
  assert.match(wiHtml, /How has the City of Milwaukee changed over time\?/);

  const maHtml = renderAt(
    <TownPage
      initialData={{
        ...baseTown,
        id: '2502507000',
        name: 'Boston',
        stateAbbr: 'MA',
        stateName: 'Massachusetts',
        county: { fips: '25025', name: 'Suffolk County', crossesCountyLines: false },
        missingYear: null,
      }}
    />,
    '/places/ma/towns/2502507000',
    '/places/:state/towns/:id',
  );
  assert.match(maHtml, /<h1[^>]*>Boston, MA<\/h1>/);
  assert.match(maHtml, /How does Boston compare in 2024\?/);
  assert.match(maHtml, /How has Boston changed over time\?/);
});

test('YearOptions suppresses NaN and non-integer toCome values while rendering valid ones', () => {
  for (const bad of [Number.NaN, Number.POSITIVE_INFINITY, 2026.5, null, undefined]) {
    const html = renderToStaticMarkup(<select><YearOptions years={[2024, 2022]} toCome={bad} /></select>);
    assert.doesNotMatch(html, /not out yet|NaN/);
    assert.match(html, /<option value="2024">2024 election<\/option>/);
  }
  const okHtml = renderToStaticMarkup(<select><YearOptions years={[2024]} toCome={2026} /></select>);
  assert.match(okHtml, /<option disabled="">2026: not out yet<\/option>/);
});

test('HomePage links to /topics/laws for 2026 voting rules alongside surveyToCome', () => {
  const homeData = {
    catalogVersion: 'v1',
    activeReleaseId: 'r1',
    datasetCount: 10,
    sourceCount: 5,
    latestYear: 2024,
    surveyToCome: {
      year: 2026,
      text: 'Looking for the 2026 election? The federal survey’s numbers aren’t out yet.',
      sources: [],
    },
    yearSpan: '2004–2024',
    jurisdictionCount: 3000,
    stateCount: 51,
    findings: [],
    topics: [],
    dataLayers: [],
    questions: [],
    reportingBars: [],
    reportingSummary: { lowThresholdPct: 80, highThresholdPct: 95, lowShareWords: 'one in five', lowestState: null, medianPct: 95 },
    liveWaitStatus: { feedCount: 0, activeElection: false },
  } as unknown as HomeSummaryResponse;
  const html = renderAt(<HomePage initialData={homeData} />, '/', '/');
  assert.match(html, /Looking for the 2026 election\? The federal survey’s numbers aren’t out yet\. <a[^>]*href="\/topics\/laws"[^>]*>2026 voting rules<\/a> and some state and postal records are already on the topic pages\./);
});
