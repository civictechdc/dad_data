import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import type { MethodPayload } from './api';
import type { DistrictDetailResponse, ExploreResponse, FindingDetail, TableDetailResponse } from '../server/types';
import { MethodPage } from './pages/MethodPage';
import { ExplorePage } from './pages/ExplorePage';
import { FindingDetailPage } from './pages/FindingDetailPage';
import { DistrictPage } from './pages/DistrictPage';
import { DataTablePage } from './pages/DataTablePage';
import { compareSortValues } from './sort';

function renderAt(element: React.ReactElement, initialEntry = '/', path = '*') {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path={path} element={element} />
      </Routes>
    </MemoryRouter>,
  );
}

test('MethodPage renders reconciled pre-marking counts, holdout metrics, Basis column, and zero NaN', () => {
  const payload: MethodPayload = {
    checkTest: {
      date: '2026-12-27',
      seed: '20261227',
      planted: '60',
      caught: '51',
      unweighted_recall: '0.85',
      voter_weighted_recall: '0.99',
      small_recall: '0.75',
      medium_recall: '0.8',
      large_recall: '1.0',
      shock_cases: '39',
      shock_false_positives: '0',
      shock_fp_rate: '0.0',
      shock_control_caught: '3',
    },
    stateFiles: {
      date: '2026-12-27',
      states: 'Alabama and Texas',
      first_year: '2004',
      last_year: '2024',
      compared: '17236',
      compared_before: '17236',
      fit: '16696',
      reviewed_kept: '159',
      newly_marked: '381',
      retracted_to_clean: '94',
      reattributed_or_set: '117',
    },
    catalogVersion: 'test12345678',
    activeReleaseId: 'test1234567890',
    releaseManifestUrl: 'https://example.invalid/manifest.json',
    datasetCount: 1,
    layerCounts: [{ layer: 'source', count: 1 }],
    datasets: [],
    errata: [
      { erratum_id: 'E1', years: '2024', state_abbr: 'OH', basis: 'contradiction', evidence_summary: 'Part exceeds total.', affected_columns: 'mail_ret' },
      { erratum_id: 'E2', years: '2024', state_abbr: 'PA', basis: 'judgment', evidence_summary: 'Repeated prior year.', affected_columns: 'turnout_tot' },
    ],
    ericTimeline: [],
    measures: [],
    yearSpan: '2004 to 2024',
    latestYear: 2024,
    equipmentYear: 2024,
    waitYear: 2024,
    rules: {
      historyElections: 4,
      minYearCoverage: 0.8,
      minPatternChecks: 2,
      placeMinimums: { mailBallots: 100, registeredVoters: 1000, votesCast: 1000, pollingPlaces: 2 },
      lowReportingPct: 80,
      minWaitAnswers: 10,
      placesNow: 1,
      patternsNow: 1,
    },
  };
  const html = renderAt(<MethodPage initialData={payload} />, '/how-we-know', '/how-we-know');
  assert.match(html, /17,236/);
  assert.match(html, /16,696/);
  assert.match(html, /159/);
  assert.match(html, /381/);
  assert.match(html, /94 marks cleanly/);
  assert.match(html, /117 marks with official counts/);
  assert.match(html, /99% weighted by voters/);
  assert.match(html, /2020 pandemic mail-surge test \(39 offices\), 0 were falsely marked/);
  assert.match(html, /Why it is marked/);
  assert.match(html, />Basis</);
  assert.match(html, /Contradiction/);
  assert.match(html, /Judgment call/);
  assert.match(html, /kept separate from both zero/);
  assert.match(html, /not modeled estimates/);
  assert.doesNotMatch(html, /What is wrong/);
  assert.doesNotMatch(html, /\bNaN\b/);
});

test('ExplorePage switches header between Distance from typical (z) and Margin of error (95%)', () => {
  const base: ExploreResponse = {
    measureKey: 'voters_per_polling_place',
    measureLabel: 'Voters per polling place',
    measureUnit: 'ratio',
    compareWithKey: null,
    compareWithLabel: null,
    compareWithUnit: null,
    level: 'county',
    otherLevels: [],
    year: 2024,
    availableYears: [2024],
    measureOptions: [],
    minCoveragePct: 80,
    totalMatched: 1,
    reportedCount: 1,
    notReportedCount: 0,
    page: 1,
    pageSize: 50,
    sortBy: 'value',
    sortDir: 'desc',
    summary: { median: 1200, p25: 900, p75: 1500, coveragePct: 95 },
    rows: [
      {
        id: '39049',
        name: 'Franklin County',
        stateAbbr: 'OH',
        stateName: 'Ohio',
        countyFips: '39049',
        year: 2024,
        value: 1400,
        formattedValue: '1,400',
        compareValue: null,
        formattedCompareValue: null,
        peerMedian: 1200,
        zScore: 2.34,
        wilsonLow: null,
        wilsonHigh: null,
        numerator: 1400,
        denominator: 1,
        registeredVoters: 900000,
        reportingPct: 0.96,
        measureCoverage: 0.96,
        status: 'typical',
        statusLabel: 'Typical',
        hasErrata: false,
      },
    ],
    scatterPoints: [],
    stateMap: [],
  };
  const zHtml = renderAt(<ExplorePage initialData={base} />, '/explore?view=table', '/explore');
  assert.match(zHtml, /Distance from typical \(z\)/);
  assert.match(zHtml, /z = 2\.34/);
  assert.doesNotMatch(zHtml, /Margin of error \(95%\)/);

  const ciHtml = renderAt(
    <ExplorePage
      initialData={{
        ...base,
        measureKey: 'mail_rejection_rate',
        measureUnit: 'percent',
        rows: [{ ...base.rows[0]!, wilsonLow: 0.01, wilsonHigh: 0.05 }],
      }}
    />,
    '/explore?view=table',
    '/explore',
  );
  assert.match(ciHtml, /Margin of error \(95%\)/);
});

test('FindingDetailPage formats non-percent units and omits 95% Wilson interval when wilsonCI is null', () => {
  const finding: FindingDetail = {
    id: 'f1',
    title: 'Sample finding',
    subtitle: 'Checking non-percent units.',
    plainSentence: 'Checking non-percent units.',
    kind: 'place',
    kindLabel: 'One place stands out',
    questionSlug: 'provisional-rejections',
    questionTitle: 'Provisional ballots rejected',
    topicSlug: 'polling',
    topicName: 'Polling places',
    placeName: 'Franklin County, OH',
    stateAbbr: 'OH',
    countyFips: '39049',
    year: 2024,
    measureKey: 'provisional_rejection_per_1k',
    measureLabel: 'Rejected provisional ballots per 1,000',
    measureUnit: 'per1k',
    value: 8.5,
    headlineNumber: '8.5 per 1,000',
    technicalStat: '8.5 per 1,000; z = 3.15',
    status: 'higher',
    statusLabel: 'Higher than most',
    checksAgree: 3,
    checksTotal: 4,
    peerMedian: 4.2,
    peerP25: 2.1,
    peerP75: 6.0,
    peerGroupLabel: 'similar counties',
    peerCount: 50,
    wilsonCI: null,
    zScore: 3.15,
    numerator: 85,
    denominator: 10000,
    reportingScore: 0.96,
    series: [{ year: 2024, value: 8.5, peerMedian: 4.2, peerP25: 2.1, peerP75: 6.0 }],
    checks: [],
    context: [],
    unknowns: ['Sample limitation.'],
    action: { heading: 'Ask', body: 'Contact the office.', links: [] },
    glossary: [],
    nextLinks: [],
  };
  const html = renderAt(<FindingDetailPage initialData={finding} initialShowNumbers />, '/findings/f1', '/findings/:id');
  assert.match(html, /4\.2 per 1,000/);
  assert.match(html, /z = 3\.15/);
  assert.doesNotMatch(html, /95% Wilson interval/);
});

test('DistrictPage renders Manski [low, high] range bar instead of missing bar for range-only measures', () => {
  const district: DistrictDetailResponse = {
    geoid: '0601',
    stateAbbr: 'CA',
    stateName: 'California',
    name: 'California District 1',
    code: '01',
    congress: 119,
    year: 2024,
    availableYears: [2024],
    usesLaterLines: false,
    offices: { kind: 'county', count: 2, splitCount: 1 },
    counties: [],
    neighbors: [],
    measures: [
      {
        key: 'mail_rejection_rate',
        topicSlug: 'mail',
        label: 'Mail ballots rejected',
        formattedValue: null,
        formattedRange: '2.0% to 14.0%',
        isExact: false,
        status: 'typical',
        statusLabel: 'Range only',
        formattedMedian: '1.5%',
        value: null,
        low: 0.02,
        high: 0.14,
        median: 0.015,
        p25: 0.01,
        p75: 0.025,
        plainSentence: 'Split counties give a range.',
      },
    ],
  };
  const html = renderAt(
    <DistrictPage initialData={district} />,
    '/places/ca/districts/01',
    '/places/:state/districts/:code',
  );
  assert.match(html, /2\.0% to 14\.0%/);
  assert.match(html, /data-testid="manski-range-bar"/);
  assert.doesNotMatch(html, /stroke-dasharray="3 3"/);
  assert.doesNotMatch(html, /No usable number/);
});

test('DataTablePage renders BigInt cells cleanly and numeric sort preserves negative ordering', () => {
  const detail: TableDetailResponse = {
    alias: 'sample-int64',
    name: 'Sample Int64 Table',
    layer: 'source',
    layerName: 'Original records',
    description: 'Table with BigInt counts.',
    topics: [{ slug: 'mail', name: 'Mail voting' }],
    rows: 6,
    sizeBytes: 1000,
    columnCount: 2,
    publishers: ['Test'],
    releaseId: 'rel1',
    rowMeaning: 'One row.',
    warnings: [],
    technicalNotes: [],
    sources: [],
    madeFrom: [],
    geography: 'US',
    years: '2024',
    citation: 'Test citation.',
    origin: 'publisher',
    columns: [
      { name: 'label', type: 'Utf8', description: 'Row label.' },
      { name: 'delta', type: 'Int64', description: 'Signed integer delta.' },
    ],
    hasLicenseColumn: false,
    files: [{ name: 'sample.parquet', url: 'https://example.invalid/sample.parquet', rows: 6, sizeBytes: 1000 }],
    fileCount: 1,
    parquetUrl: 'https://example.invalid/sample.parquet',
    ddkViewerUrl: 'https://ddk.spicygov.ai/dataset?catalog=eavs-clc&dataset=sample-int64',
  };
  const rawBigInts = [-99n, -88n, -1n, 0n, 2n, 10n];
  const initialRows = rawBigInts.map((delta, i) => ({ label: `R${i}`, delta }));
  const html = renderAt(
    <DataTablePage initialData={detail} initialRows={initialRows} />,
    '/data/sample-int64',
    '/data/:alias',
  );
  assert.match(html, /-99/);
  assert.match(html, /-88/);
  assert.match(html, /10/);

  const toSortable = (v: unknown) =>
    typeof v === 'bigint' && v >= BigInt(Number.MIN_SAFE_INTEGER) && v <= BigInt(Number.MAX_SAFE_INTEGER)
      ? Number(v)
      : String(v);
  const sorted = [...rawBigInts].sort((a, b) => compareSortValues(toSortable(a), toSortable(b), 'asc'));
  assert.deepEqual(sorted, [-99n, -88n, -1n, 0n, 2n, 10n]);
});
