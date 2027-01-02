import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import type { MethodPayload } from './api';
import type { CountyDetailResponse, DistrictDetailResponse, ExploreResponse, FindingDetail, StateDetailResponse, StateMeasureCompare, TableDetailResponse } from '../server/types';
import { MethodPage } from './pages/MethodPage';
import { ExplorePage } from './pages/ExplorePage';
import { StatePage } from './pages/StatePage';
import { CountyPage } from './pages/CountyPage';
import { FindingDetailPage } from './pages/FindingDetailPage';
import { DistrictPage } from './pages/DistrictPage';
import { DataTablePage } from './pages/DataTablePage';
import { StateTileMap } from './components/Charts';
import { CompareTable } from './components/CompareTable';
import { DataPanels, PanelQuestions, TableCards } from './components/DataPanels';
import { ChangesCard, MeasureList } from './components/PlaceSections';
import { buildCoreStoreFromTables } from '../server/data-service';
import { MEASURE_SPECS } from '../server/core-store';
import { exploreCsv, exploreData } from '../server/explore';
import { buildTopicDetail } from '../server/topic-pages';
import { buildStateTileMap } from '../server/views';
import { MeasureLink } from './components/PlaceText';
import { RecordLink } from './components/RecordLink';
import { Breadcrumb } from './components/UiPrimitives';
import { EricEssayAct2 } from './components/MailVoterRollEssay';
import { CountyLink, ExitNumbers } from './components/EssayNumbers';
import { countyIn, countyOfFinding, OffTheList } from './components/OffTheList';
import { compareSortValues } from './sort';
import { formatVcuAdminGrain } from '../places';

function renderAt(element: React.ReactElement, initialEntry = '/', path = '*') {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path={path} element={element} />
      </Routes>
    </MemoryRouter>,
  );
}

test('MethodPage renders reconciled pre-marking counts, the newest test of the checks, Basis column, and zero NaN', () => {
  const payload: MethodPayload = {
    checkTest: { date: '2026-12-26', planted: '50', caught: '39' },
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
      blank_to_set: '52',
      reattributed_erratum_id: '65',
    },
    example: { path: '/places/ca/06017', place: 'El Dorado County, California', year: 2024, filed: 2269, official: 864 },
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
    surveyToCome: {
      year: 2026,
      text: 'Looking for the 2026 election? It is due.',
      sources: [
        { label: 'The law', href: 'https://example.test/law' },
        { label: 'The survey’s schedule for 2026', href: 'https://example.test/schedule' },
      ],
    },
    equipmentYear: 2024,
    waitYear: 2024,
    rules: {
      historyElections: 4,
      minYearCoverage: 0.8,
      minPatternChecks: 2,
      maxPlacesPerQuestion: 2,
      placeMinimums: { mailBallots: 100, registeredVoters: 1000, votesCast: 1000, pollingPlaces: 2 },
      lowReportingPct: 80,
      minWaitAnswers: 10,
      minCases: 30,
      placesNow: 1,
      patternsNow: 1,
    },
  };
  const html = renderAt(<MethodPage initialData={payload} />, '/how-we-know', '/how-we-know');
  assert.match(html, /href="\/places\/ca\/06017"[^>]*>El Dorado County, California/);
  assert.match(html, /2,269/);
  assert.match(html, /864/);
  assert.match(html, /17,236/);
  assert.match(html, /16,696/);
  assert.match(html, /159/);
  assert.match(html, /381/);
  assert.match(html, /remove 94 of our own marks/);
  assert.match(html, /replace 52 with official counts/);
  assert.match(html, /update 65 others with clearer explanations while keeping them out of rates/);
  assert.match(html, /we put 50 made-up mistakes into a copy of the survey on December 26, 2026\. The checks caught 39\. That says how good the checks are/);
  assert.match(html, /Our checks miss some mistakes\.<\/strong> To test our checks, we put 50 made-up mistakes into a copy of the survey on December 26, 2026\. The checks caught 39\. That says how good the checks are, not how many numbers/);
  assert.match(html, /Documented issues in the records/);
  assert.match(html, /Looking for the 2026 election\? It is due\. <a[^>]*href="\/topics\/laws"[^>]*>2026 voting rules<\/a> and some state and postal records are already on the topic pages\./);
  assert.match(html, /<p class="m-0 mb-4 flex flex-wrap gap-x-4"><a href="https:\/\/example\.test\/law"[^>]*min-h-\[44px\][^>]*>The law[\s\S]*?<\/a><a href="https:\/\/example\.test\/schedule"[^>]*min-h-\[44px\][^>]*>The survey’s schedule for 2026[\s\S]*?<\/a><\/p>/);
  assert.match(html, /Have another record or an explanation\? Send it to us\./);
  assert.match(html, /Why it is marked/);
  assert.match(html, />Basis</);
  assert.match(html, /Contradiction/);
  assert.match(html, /Judgment call/);
  assert.match(html, /kept separate from both zero/);
  assert.match(html, /don(?:'|&#x27;)t fit how the voter list grew or shrank/);
  assert.match(html, /An empty row for “other” kinds doesn’t/);
  assert.match(html, /not modeled estimates/);
  assert.doesNotMatch(html, /What is wrong|correct 117 others using official counts/);
  assert.doesNotMatch(html, /\bNaN\b/);

  // Reproducible Wave 3A checkTest fields render voter-weighted recall, shock FP calibration, and provenance cleanly.
  const upgraded: MethodPayload = {
    ...payload,
    checkTest: {
      date: '2027-01-01',
      planted: '60',
      caught: '47',
      unweighted_recall: '0.7833',
      voter_weighted_recall: '0.8420',
      shock_cases: '6',
      shock_false_positives: '1',
      shock_fp_rate: '0.1667',
      rules_checked: '37',
      rule_tables: '28',
      seed: '20270101',
      git_sha: 'eb3383e2',
      corpus_mode: 'real_eavs_survey',
    },
  };
  const upgradedHtml = renderAt(<MethodPage initialData={upgraded} />, '/how-we-know', '/how-we-know');
  assert.match(
    upgradedHtml,
    /we put 60 made-up mistakes into a copy of the survey on January 1, 2027\. The checks caught 47 \(78\.3% of the mistakes, covering 84\.2% of the registered voters at those offices\)\. We also made up 6 changes that can really happen, such as a state(?:'|&#x27;)s switch to voting by mail\. The checks took 1 of them for a mistake\. That says how good the checks are/,
  );
  assert.match(
    upgradedHtml,
    /run_check_tests\.py"[^>]*>our script<\/a>, its starting number 20270101 \(the “seed”\) and <a href="[^"]*\/tree\/eb3383e2\/sources"[^>]*>the 37 rules of that day<\/a>\./,
  );
  assert.doesNotMatch(upgradedHtml, /If each made-up mistake counts|16\.7%|\bNaN\b/);

  // Partial provenance fields render cleanly without requiring both seed and git_sha.
  const rulesOnlyHtml = renderAt(
    <MethodPage initialData={{ ...payload, checkTest: { date: '2027-01-01', planted: '60', caught: '47', rules_checked: '37' } }} />,
    '/how-we-know',
    '/how-we-know',
  );
  assert.match(rulesOnlyHtml, /You can repeat the test with <a [^>]*run_check_tests\.py"[^>]*>our script<\/a> and the 37 rules\./);

  const shaOnlyHtml = renderAt(
    <MethodPage initialData={{ ...payload, checkTest: { date: '2027-01-01', planted: '60', caught: '47', rules_checked: '37', git_sha: 'eb3383e2' } }} />,
    '/how-we-know',
    '/how-we-know',
  );
  assert.match(shaOnlyHtml, /run_check_tests\.py"[^>]*>our script<\/a> and <a href="[^"]*\/tree\/eb3383e2\/sources"[^>]*>the 37 rules of that day<\/a>\./);

  const seedOnlyHtml = renderAt(
    <MethodPage initialData={{ ...payload, checkTest: { date: '2027-01-01', planted: '60', caught: '47', seed: '20270101' } }} />,
    '/how-we-know',
    '/how-we-know',
  );
  assert.match(seedOnlyHtml, /run_check_tests\.py"[^>]*>our script<\/a> and its starting number 20270101 \(the “seed”\)\./);
});

test('ExplorePage heads the range column by what it holds, and shows adjusted and raw rates together', () => {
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
    adjustment: null,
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
        adjusted: null,
        formattedAdjusted: null,
        wilsonLow: null,
        wilsonHigh: null,
        formattedRange: null,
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
  assert.doesNotMatch(zHtml, /how wide the likely range is|Adjusted for small county size|Rank by/, 'voters per polling place is no share of anything');

  const shares: ExploreResponse = {
    ...base,
    measureKey: 'mail_rejection_rate',
    measureLabel: 'Mail ballots rejected',
    measureUnit: 'percent',
    adjustment: { rate: '1.21%', weight: 119.1, cases: 'returned mail ballots' },
    rows: [
      { ...base.rows[0]!, value: 0.125, formattedValue: '12.5%', adjusted: 0.0405, formattedAdjusted: '4.05%', wilsonLow: 0.0546, wilsonHigh: 0.2611, formattedRange: '5.46% – 26.11%', numerator: 5, denominator: 40 },
    ],
  };
  const words = (page: string) => page.replace(/<svg.*?<\/svg>/gs, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
  const html = renderAt(<ExplorePage initialData={shares} />, '/explore?view=table', '/explore');
  const text = words(html);
  assert.match(text, /Raw rate → Adjusted for small county size/);
  assert.match(text, /with 119 more returned mail ballots, at the rate of all counties together \(1\.21%\)/);
  assert.match(text, /4\.05% adjusted Raw rate 12\.5% \(5 of 40\)/, 'the official count stays next to the estimate');
  const byRaw = renderAt(<ExplorePage initialData={{ ...shares, sortBy: 'raw' }} />, '/explore?view=table&sortBy=raw', '/explore');
  assert.match(words(byRaw), /12\.5% raw rate \(5 of 40\) Adjusted 4\.05%/, 'the rate that ranks comes first');
  assert.match(html, /how wide the likely range is/);
  assert.match(text, /5\.46% – 26\.11%/);
  assert.match(html, /aria-pressed="true"[^>]*>Adjusted rate</);
  assert.match(html, /aria-pressed="false"[^>]*>Raw rate</);
  assert.doesNotMatch(text, /Margin of error|Distance from typical|corrected/i);
  // One row, so its chart ends at 1.5 times its raw rate: the likely range runs off, and both dots with the arrow fit.
  const chart = /<svg[^>]*viewBox="0 0 168 16".*?<\/svg>/s.exec(html)![0];
  const [ghost, solid] = [...chart.matchAll(/<circle cx="([\d.]+)"/g)].map((m) => Number(m[1]));
  assert.ok(solid! < ghost! && ghost! < 168, 'the arrow points from the raw rate down to the adjusted one');
  assert.match(chart, /<path d="M/);

  // Two rates that round alike on the chart are two dots without an arrow.
  const close = { ...shares, rows: [{ ...shares.rows[0]!, value: 0.2, adjusted: 0.199, wilsonLow: 0.19, wilsonHigh: 0.21 }] };
  assert.doesNotMatch(renderAt(<ExplorePage initialData={close} />, '/explore?view=table', '/explore'), /<path d="M[\d.]+ 8l/);
});

test('FindingDetailPage formats non-percent units and omits 95% Wilson interval when wilsonCI is null', () => {
  const finding: FindingDetail = {
    id: 'f1',
    secondSource: null,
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
    checksNoData: 0,
    outsideAgree: 1,
    statesNamed: ["TX"],
    basis: [],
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
    <DataTablePage initialData={detail} initialRows={{ end: 'last', rows: initialRows }} />,
    '/data/sample-int64',
    '/data/:alias',
  );
  assert.match(html, /The last 6 of 6 rows\./);
  assert.match(html, /-99/);
  assert.match(html, /-88/);
  assert.match(html, /10/);

  const multiFileDetail: TableDetailResponse = {
    ...detail,
    rows: 8_279_632,
    fileCount: 2,
    parquetUrl: null,
    files: [
      { name: 'part-0.parquet', url: 'https://example.invalid/part-0.parquet', rows: 4_100_000, sizeBytes: 1000 },
      { name: 'part-1.parquet', url: 'https://example.invalid/part-1.parquet', rows: 4_179_632, sizeBytes: 1000 },
    ],
  };
  const multiHtml = renderAt(
    <DataTablePage initialData={multiFileDetail} initialRows={{ end: 'first', rows: initialRows.slice(0, 5) }} />,
    '/data/sample-int64',
    '/data/:alias',
  );
  assert.match(multiHtml, /The first 5 of 4,100,000 rows in the first file \(8,279,632 in the whole table\)\./);
  assert.doesNotMatch(multiHtml, /The last 5 of 8,279,632 rows\./);

  const toSortable = (v: unknown) =>
    typeof v === 'bigint' && v >= BigInt(Number.MIN_SAFE_INTEGER) && v <= BigInt(Number.MAX_SAFE_INTEGER)
      ? Number(v)
      : String(v);
  const sorted = [...rawBigInts].sort((a, b) => compareSortValues(toSortable(a), toSortable(b), 'asc'));
  assert.deepEqual(sorted, [-99n, -88n, -1n, 0n, 2n, 10n]);
});

test('The address of a finding that left the list leads to its county, and only to that county', () => {
  assert.equal(countyOfFinding('provisional-37051-2024'), '37051');
  assert.equal(countyOfFinding('pattern-eric-removals-2024'), null);
  assert.equal(countyOfFinding('mail-370-2024'), null);

  const bestMatch = { kind: 'county', title: 'Cumberland County, NC', subtitle: '', to: '/places/nc/37051', badge: '' };
  const county = countyIn({ bestMatch }, '37051');
  assert.deepEqual(county, { title: 'Cumberland County, NC', to: '/places/nc/37051' });
  assert.equal(countyIn({ bestMatch }, '37053'), null);
  assert.equal(countyIn({ bestMatch: null }, '37051'), null);

  const html = renderAt(<OffTheList fips="37051" initialCounty={county} />);
  assert.match(html, /on our list now/);
  assert.match(html, /href="\/places\/nc\/37051"/);
  // A code that is no county's gets the plain message.
  assert.match(renderAt(<OffTheList fips="99999" initialCounty={null} />), /find that page/);
});

test('StateTileMap aria-label begins with normalized visible tile text and includes state name (WCAG 2.5.3)', () => {
  const html = renderAt(
    <StateTileMap
      measureLabel="Mail ballots rejected"
      states={[
        { stateAbbr: 'AK', stateName: 'Alaska', value: 0.0176, formattedValue: '1.76%', level: 2, statusLabel: 'Typical', partialCoverage: null },
        { stateAbbr: 'VT', stateName: 'Vermont', value: 0.042, formattedValue: '4.2%', level: 3, statusLabel: 'Higher', partialCoverage: 0.8 },
        { stateAbbr: 'CA', stateName: 'California', value: 12.3, formattedValue: '12.3 per 1,000', level: 1, statusLabel: 'Lower', partialCoverage: null },
        { stateAbbr: 'SD', stateName: 'South Dakota', value: null, formattedValue: 'No usable number', level: 0, statusLabel: 'No data', partialCoverage: null },
      ]}
    />,
  );
  const anchorFor = (markup: string, href: string) => {
    const escaped = href.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const match = [...markup.matchAll(/<a\b([^>]*)>/g)].find((m) => new RegExp(`href="${escaped}"`).test(m[1]!));
    assert.ok(match, `missing link for ${href}`);
    return match[1]!;
  };
  const labelFor = (abbr: string) => {
    const attrs = anchorFor(html, `/places/${abbr.toLowerCase()}`);
    const match = attrs.match(/aria-label="([^"]+)"/);
    assert.ok(match, `missing aria-label for ${abbr}`);
    return match[1]!;
  };
  const visibleTextFor = (abbr: string) => {
    const escaped = `/places/${abbr.toLowerCase()}`.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const match = [...html.matchAll(/<a\b([^>]*)>([\s\S]*?)<\/a>/g)].find((m) => new RegExp(`href="${escaped}"`).test(m[1]!));
    assert.ok(match, `missing link body for ${abbr}`);
    return match[2]!.replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim();
  };
  assert.match(labelFor('AK'), /^AK 1\.76% — Alaska$/);
  assert.equal(visibleTextFor('AK'), 'AK 1.76%');
  assert.ok(labelFor('AK').startsWith(visibleTextFor('AK')));
  assert.match(labelFor('VT'), /^VT\* 4\.2% — Vermont, from offices with 80% of its voters$/);
  assert.equal(visibleTextFor('VT'), 'VT* 4.2%');
  assert.ok(labelFor('VT').startsWith(visibleTextFor('VT')));
  assert.match(labelFor('CA'), /^CA 12\.3 — California, 12\.3 per 1,000$/);
  assert.equal(visibleTextFor('CA'), 'CA 12.3');
  assert.ok(labelFor('CA').startsWith(visibleTextFor('CA')));
  assert.match(labelFor('SD'), /^SD — South Dakota: No usable number$/);
  assert.equal(visibleTextFor('SD'), 'SD —');
  assert.ok(labelFor('SD').startsWith(visibleTextFor('SD')));
});

test('Inline links inside muted text blocks carry default underlines (WCAG 1.4.1)', () => {
  const anchorClass = (markup: string, href: string) => {
    const escaped = href.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const match = [...markup.matchAll(/<a\b([^>]*)>/g)].find((m) => new RegExp(`href="${escaped}"`).test(m[1]!));
    assert.ok(match, `missing link for ${href}`);
    return match[1]!.match(/class="([^"]+)"/)?.[1] ?? '';
  };
  const tableCardsHtml = renderAt(
    <TableCards
      showTopics
      tables={[{
        alias: 'sample-tbl',
        name: 'Sample Table',
        layer: 'source',
        layerName: 'Original records',
        description: 'Description.',
        topics: [{ slug: 'mail-voting', name: 'Mail voting' }, { slug: 'places', name: 'Places' }],
        rows: 10,
        sizeBytes: 1024,
        columnCount: 2,
        publishers: ['EAC'],
        rowMeaning: 'One row.',
        warnings: ['First note.', 'Second note.', 'Third note.'],
        geography: 'US',
        years: '2024',
        origin: 'publisher',
        fileCount: 1,
        parquetUrl: 'https://example.invalid/sample.parquet',
        ddkViewerUrl: 'https://ddk.spicygov.ai/dataset?dataset=sample-tbl',
      }]}
    />,
  );
  assert.match(anchorClass(tableCardsHtml, '/data/sample-tbl#limits-heading'), /\bunderline\b/);
  assert.match(anchorClass(tableCardsHtml, '/topics/mail-voting'), /\bunderline\b/);
  assert.match(anchorClass(tableCardsHtml, '/data?topic=places'), /\bunderline\b/);

  const changesHtml = renderAt(
    <ChangesCard
      stateName="Ohio"
      courtCaseTotal={0}
      changes={[{ date: '2024-01-01', category: 'law', title: 'Rule change', detail: '', source: { name: 'Act 1 of 2024', url: 'https://example.invalid/act-1' } }]}
    />,
  );
  assert.match(changesHtml, /<a [^>]*class="[^"]*\bunderline\b[^"]*"[^>]*>[^<]+<\/a>/);
  assert.match(anchorClass(changesHtml, 'https://example.invalid/act-1'), /\bunderline\b/);
  assert.match(changesHtml, />Act 1 of 2024 /);

  const measureHtml = renderAt(<MeasureLink measure="mail_rejection_rate" view={{ level: 'county' }}>Mail rejected</MeasureLink>);
  assert.match(measureHtml, /class="[^"]*\bunderline\b/);

  const recordHtml = renderAt(<RecordLink href="https://example.invalid/r">Source</RecordLink>);
  assert.match(recordHtml, /class="[^"]*\bunderline\b/);

  const crumbHtml = renderAt(<Breadcrumb current="Current" />);
  assert.match(anchorClass(crumbHtml, '/'), /\bunderline\b/);

  const act2Html = renderAt(
    <EricEssayAct2
      input={{
        rows: [
          {
            year: 2020, stateAbbr: 'OH', stateName: 'Ohio', ericGroup: 'eric_exit',
            registeredVoters: 1000, confnotcTot: 100, confnotcUnret: 50,
            pairedUnretNum: 50, pairedUnretDen: 100, movedRemovals: 20,
          },
          {
            year: 2024, stateAbbr: 'OH', stateName: 'Ohio', ericGroup: 'eric_exit',
            registeredVoters: 1000, confnotcTot: 100, confnotcUnret: 200,
            pairedUnretNum: null, pairedUnretDen: null, movedRemovals: 10,
            impossibleCounties: [{ countyFips: '39113', countyName: 'Montgomery County', filedUnreturned: 200, filedTotalSent: 100 }],
          },
        ],
      }}
    />,
  );
  assert.match(anchorClass(act2Html, '/places/oh/39113'), /\bunderline\b/);
  assert.match(anchorClass(act2Html, '/how-we-know#errata'), /\bunderline\b/);
  assert.match(anchorClass(act2Html, '/places/oh'), /\bunderline\b/);

  const countyLinkHtml = renderAt(
    <CountyLink
      row={{
        countyFips: '39113', countyName: 'Montgomery County', stateAbbr: 'OH', zipPrefixes: [],
        distanceMiles: 10, rtoGt50MiShare: 0.1, mailBallotShare: 0.2, hasDropboxAccess: true,
        deadlineRule: 'receipt', mailReturnedCount: 100, mailLateRejectedCount: 1,
        mailSignatureRejectedCount: 1, lateRejectionRate: 0.01, signatureMismatchRate: 0.01,
        isOver50Miles: false,
      }}
    />,
  );
  assert.match(anchorClass(countyLinkHtml, '/places/oh/39113'), /\bunderline\b/);

  const exitNumbersHtml = renderAt(
    <ExitNumbers
      rows={[{
        stateAbbr: 'OH', stateName: 'Ohio', noticeRate2020: 0.1, noticeRate2024: 0.2, likeForLikeRate2024: null, deltaPp: 10,
        movedRemovalChangePct: -10, movedMatchedCountyCount: 1, movedTotalCountyCount: 1,
        hasImpossibleFiling: false,
        before: { year: 2020, stateAbbr: 'OH', stateName: 'Ohio', ericGroup: 'eric_exit', registeredVoters: 1000, confnotcTot: 100, confnotcUnret: 50, movedRemovals: 20 },
        after: { year: 2024, stateAbbr: 'OH', stateName: 'Ohio', ericGroup: 'eric_exit', registeredVoters: 1000, confnotcTot: 100, confnotcUnret: 50, movedRemovals: 18 },
      }]}
    />,
  );
  assert.match(anchorClass(exitNumbersHtml, '/places/oh'), /\bunderline\b/);
});

test('spending_per_voter within-state labels hold across StatePage, CountyPage, CompareTable, ExplorePage, StateTileMap, topic KPI, and MethodPage', async () => {
  const spendingMeasure: StateMeasureCompare = {
    key: 'spending_per_voter',
    topicSlug: 'money',
    label: 'Election spending per voter, per year',
    source: 'State-published county budgets',
    unit: 'dollars',
    value: 12.09,
    formattedValue: '$12.09',
    peerMedian: 8.02,
    peerP25: 6.5,
    peerP75: 10.1,
    formattedPeerMedian: '$8.02',
    status: 'higher',
    statusLabel: 'Higher than most',
    plainSentence: '$12.09 a year per active registered voter. The typical county in the state: $8.02, from 73 with a number.',
    numerator: 120_900,
    denominator: 10_000,
    wilsonCI: null,
    zScore: 2.1,
    activeOnly: true,
  };
  const mailMeasure: StateMeasureCompare = {
    key: 'mail_rejection_rate',
    topicSlug: 'mail-voting',
    label: 'Mail ballots rejected',
    source: 'Federal election survey (EAVS)',
    unit: 'percent',
    value: 0.015,
    formattedValue: '1.5%',
    peerMedian: 0.012,
    peerP25: 0.008,
    peerP75: 0.02,
    formattedPeerMedian: '1.2%',
    status: 'typical',
    statusLabel: 'Typical',
    plainSentence: 'About 1.5 in every 100 returned mail ballots were rejected. The typical similar county: 1.2 in 100, from 50 with a number.',
    numerator: 15,
    denominator: 1000,
    wilsonCI: null,
    zScore: 0.2,
  };

  // 1) StatePage county grid legend + furthest heading use in-state phrasing for spending_per_voter.
  const stateDetail = {
    stateAbbr: 'MI',
    stateName: 'Michigan',
    stateFips: '26',
    year: 2024,
    availableYears: [2024],
    measureKey: 'spending_per_voter',
    measureLabel: 'Election spending per voter, per year',
    measureOptions: [{ key: 'spending_per_voter', label: 'Election spending per voter, per year', unit: 'dollars', topicSlug: 'money', levelSupport: 'both', years: [2024] }],
    gridSentence: 'Compared with the other counties in the state, 1 of the 2 with a number was higher than most.',
    summarySentence: 'Michigan summary.',
    eavsReportingGrain: 'county',
    adminAuthorityGrain: 'municipality',
    hasCountyElectionAdmin: true,
    isStatisticalCountyRollupState: false,
    governanceBanner: null,
    vcuAvailable: false,
    vcuCount: 0,
    kpis: { registeredVoters: 100000, turnoutTotal: 70000, turnoutRate: 0.7, turnoutOf: 'eligible citizens', countyCount: 2, reportingPct: 0.95, reportingTier: 'high', shown: { registered: '100,000', ballots: '70,000' } },
    heldBack: null,
    inconsistent: null,
    changed: null,
    unusual: null,
    unusualTotal: null,
    auditability: null,
    findings: [],
    findingsNote: null,
    measures: [{ ...spendingMeasure, peerMedian: null, formattedPeerMedian: 'Not compared across states', status: 'no_comparison', statusLabel: 'Not compared across states' }],
    countyGrid: [
      { fips: '26079', countyName: 'Kalkaska County', value: 12.09, formattedValue: '$12.09', peerMedian: 8.02, status: 'higher', statusLabel: 'Higher than most', numerator: null, denominator: null, zScore: 2.1, registeredVoters: 10000, reportingPct: 0.95, hasErrata: false },
      { fips: '26081', countyName: 'Kent County', value: 8.02, formattedValue: '$8.02', peerMedian: 8.02, status: 'typical', statusLabel: 'Typical', numerator: null, denominator: null, zScore: 0, registeredVoters: 500000, reportingPct: 0.98, hasErrata: false },
    ],
    furthestCounties: [
      { fips: '26079', countyName: 'Kalkaska County', value: 12.09, formattedValue: '$12.09', peerMedian: 8.02, status: 'higher', statusLabel: 'Higher than most', numerator: null, denominator: null, zScore: 2.1, registeredVoters: 10000, reportingPct: 0.95, hasErrata: false },
    ],
    districts: [],
    districtCongress: 119,
    rules: [],
    changeLog: [],
    courtCaseTotal: 0,
    companionTables: [],
    errata: [],
    turnouts: [],
  } as unknown as StateDetailResponse;
  const stateHtml = renderAt(<StatePage initialData={stateDetail} />, '/places/mi?measure=spending_per_voter', '/places/:state');
  assert.match(stateHtml, /↑ Higher than most in the state/);
  assert.match(stateHtml, /↓ Lower than most in the state/);
  assert.match(stateHtml, /Furthest from other counties in the state/);
  assert.match(stateHtml, /Election spending is not compared across states\./);
  assert.doesNotMatch(stateHtml, /↑ Higher than most similar counties|Furthest from similar counties/);

  // 2) CountyPage + MeasureList: per-measure typical label, conditional spending note, withArticle, and peerCount=0.
  const countyBase = {
    fips: '11001',
    countyName: 'District of Columbia',
    stateAbbr: 'DC',
    stateName: 'District of Columbia',
    year: 2024,
    availableYears: [2024],
    missingYear: null,
    waitYear: 2024,
    peerGroupLabel: 'large counties',
    peerCount: 25,
    similarCounties: [],
    districts: [],
    districtCongress: 119,
    registeredVoters: 500_000,
    heldBack: null,
    inconsistent: null,
    changed: null,
    unusual: null,
    auditability: null,
    shown: { registered: '500,000', ballots: '300,000', mail_rejection_rate: '1.5%', mail_return_rate: '80%', purge_rate: '5%' },
    turnoutTotal: 300_000,
    ruralPct: 0,
    formattedRuralPct: '0%',
    statewideEavsOnly: false,
    geoReportingGrain: 'county',
    isStatisticalCountyRollup: false,
    droppedMuniVoterShare: null,
    countyRollupCompletenessTier: null,
    eavsJurisdictionCount: 1,
    alfinHasCountyGov: false,
    alfinUnitScope: null,
    registryPollingSiteCount: null,
    registryDropboxCount: null,
    registryEarlyVoteSiteCount: null,
    registryAdaAccessibleShare: null,
    registryIsPartialCountyFeed: false,
    registryCoveredJurisdictionName: null,
    pworkerStatutoryFloorFlag: false,
    unknowns: [],
    crossingCity: null,
    constituentVcus: [],
    reportingPct: 0.98,
    reportingTier: 'high',
    hasLiveWaitFeed: false,
    liveWaitFeedId: null,
    summarySentence: 'Summary.',
    measures: [mailMeasure, spendingMeasure],
    history: [],
    localContext: [],
    findings: [],
    rules: [],
    changeLog: [],
    courtCaseTotal: 0,
    companionTables: [],
    errata: [],
  } as unknown as CountyDetailResponse;
  const countyWithSpendingHtml = renderAt(<CountyPage initialData={countyBase} />, '/places/dc/11001', '/places/:state/:fips');
  assert.match(countyWithSpendingHtml, /Election spending is compared with the other counties in the District of Columbia\./);
  const countyWithoutSpendingHtml = renderAt(
    <CountyPage initialData={{ ...countyBase, measures: [mailMeasure] }} />,
    '/places/dc/11001',
    '/places/:state/:fips',
  );
  assert.doesNotMatch(countyWithoutSpendingHtml, /Election spending is compared with/);
  const countyZeroPeersHtml = renderAt(
    <CountyPage initialData={{ ...countyBase, peerCount: 0, peerGroupLabel: null }} />,
    '/places/dc/11001',
    '/places/:state/:fips',
  );
  assert.match(countyZeroPeersHtml, /we can&#x27;t say which counties are similar\. Election spending is compared with the other counties in the District of Columbia\./);

  const peerRange = '250,000 or more voters, and under 25% of people in rural areas';
  const withRangeHtml = renderAt(
    <CountyPage initialData={{ ...countyBase, peerGroupLabel: 'very large urban counties', peerGroupRange: peerRange, peerCount: 25 }} />,
    '/places/dc/11001',
    '/places/:state/:fips',
  );
  assert.match(withRangeHtml, /compared with 25 similar counties/);
  assert.match(withRangeHtml, /Similar here means very large urban counties: 250,000 or more voters, and under 25% of people in rural areas\./);

  const tooFewPeersHtml = renderAt(
    <CountyPage initialData={{ ...countyBase, peerGroupLabel: 'very large urban counties', peerGroupRange: peerRange, peerCount: 5 }} />,
    '/places/dc/11001',
    '/places/:state/:fips',
  );
  assert.doesNotMatch(tooFewPeersHtml, /compared with 5/);
  assert.match(tooFewPeersHtml, /Only 5 others are like that, too few to compare with\. We can&#x27;t say what is typical\./);
  assert.match(tooFewPeersHtml, /250,000 or more voters, and under 25% of people in rural areas/);

  const zeroLabeledPeersHtml = renderAt(
    <CountyPage initialData={{ ...countyBase, peerGroupLabel: 'very large urban counties', peerGroupRange: peerRange, peerCount: 0 }} />,
    '/places/dc/11001',
    '/places/:state/:fips',
  );
  assert.doesNotMatch(zeroLabeledPeersHtml, /compared with 0/);
  assert.match(zeroLabeledPeersHtml, /No other one is like that, so we can&#x27;t say what is typical\./);

  const singleSimilarHtml = renderAt(
    <CountyPage
      initialData={{
        ...countyBase,
        peerGroupLabel: 'very large urban counties',
        peerGroupRange: peerRange,
        peerCount: 1,
        similarCounties: [{ fips: '06075', name: 'San Francisco County', stateAbbr: 'CA' }],
      }}
    />,
    '/places/dc/11001',
    '/places/:state/:fips',
  );
  assert.match(singleSimilarHtml, /Closest in number of voters\./);
  assert.match(singleSimilarHtml, /Compare it side by side/);

  const listHtml = renderAt(
    <MeasureList
      measures={[mailMeasure, spendingMeasure]}
      showNumbers
      typicalLabel={(m) => (m.key === 'spending_per_voter' ? 'Typical county in the state' : 'Typical similar county')}
      view={{ level: 'county', state: 'MI', year: 2024 }}
    />,
  );
  assert.match(listHtml, /Typical similar county: 1\.2%/);
  assert.match(listHtml, /Typical county in the state: \$8\.02/);

  // 3) CompareTable clarifies within-state comparison for cross-state counties.
  const compareHtml = renderAt(
    <CompareTable
      places={[
        { id: '26079', name: 'Kalkaska County, MI', to: '/places/mi/26079', year: 2024, comparedWith: 'similar counties', measures: [spendingMeasure], turnouts: [] },
        { id: '06059', name: 'Orange County, CA', to: '/places/ca/06059', year: 2024, comparedWith: 'similar counties', measures: [{ ...spendingMeasure, value: 13.45, formattedValue: '$13.45', status: 'lower', statusLabel: 'Lower than most' }], turnouts: [] },
      ]}
      groups={[{ topic: null, rows: [['spending_per_voter', 'Election spending per voter, per year']] }]}
      sort={null}
      onSort={() => {}}
      onRemove={() => {}}
      year={2024}
    />,
  );
  assert.match(compareHtml, /\(spending: own state\)/);
  assert.match(compareHtml, /Compared within each county&#x27;s own state \(not across states\)/);
  assert.match(compareHtml, /in its own state/);

  // 4) Explore summary withholding, CSV comparison_group, ExplorePage notice, StateTileMap unranked, and money topic KPI.
  const miCounties = Array.from({ length: 11 }, (_, i) => ({
    fips: `26${String(i * 2 + 1).padStart(3, '0')}`,
    state: 'MI',
    name: `MI County ${i}`,
    spend: 8 + i,
  }));
  const deCounties = Array.from({ length: 3 }, (_, i) => ({
    fips: `10${String(i * 2 + 1).padStart(3, '0')}`,
    state: 'DE',
    name: `DE County ${i}`,
    spend: 20 + i,
  }));
  const allRows = [...miCounties, ...deCounties];
  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'MI', state_fips: '26', state_full: 'Michigan', is_territory: false },
      { State_Abbr: 'DE', state_fips: '10', state_full: 'Delaware', is_territory: false },
    ],
    dimCounties: allRows.map((r) => ({ county_fips_2022: r.fips, State_Abbr: r.state, county_name: r.name })),
    timeseries: allRows.map((r) => ({
      eavs_row_id: `2024|${r.state}|${r.fips}00000|${r.name}|1`,
      Year: 2024, State_Abbr: r.state, FIPSCode: `${r.fips}00000`, county_fips: r.fips, Jurisdiction_Name: r.name,
      regist_tot: 10_000, regist_actv: 10_000, turnout_tot: 7_000,
    })),
    mart3: allRows.map((r) => ({
      Year: 2024, State_Abbr: r.state, county_fips_2022: r.fips,
      eavs_regist_tot: 10_000, eavs_regist_actv: 10_000,
    })),
    mart6: allRows.map((r) => ({
      Year: 2024, State_Abbr: r.state, county_fips_2022: r.fips,
      cycle4_total_spend_per_active_voter: r.spend, is_headline_comparable: true,
    })),
    errataRows: [],
    ericTimeline: [],
  });

  const expAll = exploreData(store, { measure: 'spending_per_voter', level: 'county', year: 2024 });
  assert.deepEqual([expAll.summary.median, expAll.summary.p25, expAll.summary.p75], [null, null, null]);
  const expMi = exploreData(store, { measure: 'spending_per_voter', level: 'county', year: 2024, state: 'MI' });
  assert.equal(expMi.summary.median, 13);

  const csvCounty = exploreCsv(store, { measure: 'spending_per_voter', level: 'county', year: 2024 }).csv;
  assert.match(csvCounty, /comparison_group/);
  assert.match(csvCounty, /other counties in state/);
  const csvState = exploreCsv(store, { measure: 'spending_per_voter', level: 'state', year: 2024 }).csv;
  assert.match(csvState, /not compared across states/);

  const exploreHtml = renderAt(<ExplorePage initialData={expAll} />, '/explore?measure=spending_per_voter&view=table', '/explore');
  assert.match(exploreHtml, /compare each county only with other counties in its own state/);

  const spendingTileMap = buildStateTileMap(store, 2024, 'spending_per_voter');
  const reportedTiles = spendingTileMap.states.filter((s) => s.value !== null);
  assert.equal(reportedTiles.length, 2);
  assert.ok(reportedTiles.every((s) => s.level === 1 && s.statusLabel === 'Reported (not ranked across states)'));
  assert.doesNotMatch(JSON.stringify(spendingTileMap), /Lowest quarter of states|Highest quarter of states/);
  assert.match(spendingTileMap.note ?? '', /states are not ranked against each other/i);

  // Money topic KPI counts only states with >= MIN_PEERS + 1 (11) reporting counties (MI = 11, DE = 3 excluded).
  const moneyTopic = (await buildTopicDetail(store, 'money'))!;
  assert.equal(moneyTopic.tileMap, null);
  const comparableKpi = moneyTopic.kpis.find((k) => k.label === 'Counties we can compare')!;
  assert.equal(comparableKpi.value, '11');
  assert.equal(comparableKpi.technical, 'Michigan');
  assert.ok(moneyTopic.about.limitations.some((l) => /Smaller counties typically spend more per voter/i.test(l)));
  assert.match(MEASURE_SPECS.spending_per_voter!.description, /Smaller counties often spend more per voter/i);

  // 5) MethodPage documents the spending_per_voter within-state exception.
  const methodHtml = renderAt(
    <MethodPage
      initialData={{
        checkTest: { date: '2026-12-26', planted: '50', caught: '39' },
        stateFiles: { date: '2026-12-27', states: 'Alabama', first_year: '2004', last_year: '2024', rows: '10', checked: '10', match: '10', close: '0', far: '0', only_state: '0', only_survey: '0', matched_numbers: '10', matched_offices: '10' },
        catalogVersion: 'test',
        yearSpan: '2004–2024',
        measures: [],
        datasets: [],
        glossary: [],
        errata: [],
        rules: {
          minYearCoverage: 0.8,
          historyElections: 4,
          minPatternChecks: 2,
          maxPlacesPerQuestion: 2,
          placeMinimums: { mailBallots: 100, registeredVoters: 1000, votesCast: 1000, pollingPlaces: 2 },
          lowReportingPct: 80,
          minWaitAnswers: 10,
          minCases: 30,
          placesNow: 1,
          findingsPerCounty: 1,
        },
        postReleaseReviews: null,
      } as unknown as MethodPayload}
    />,
    '/how-we-know',
    '/how-we-know',
  );
  assert.match(methodHtml, /For election spending per voter, each state counts different costs, so counties are compared only with the other counties in the same state/);
});

test('DC place pages note that most listed court cases are against the federal government', () => {
  const filedIn = (stateName: string) =>
    renderAt(<ChangesCard stateName={stateName} courtCaseTotal={230} changes={[{ date: '2024-01-01', category: 'court', title: 'Case', detail: 'Filed' }]} />);
  assert.match(filedIn('District of Columbia'), /of 230 court cases\..*aren’t about D\.C\.’s own elections/, 'a court in D.C. hears suits about the whole country');
  assert.doesNotMatch(filedIn('Ohio'), /own elections/);
});

test('CountyPage formats vcuAdminGrain cleanly without raw underscores', () => {
  assert.equal(formatVcuAdminGrain('unincorporated_place'), 'unincorporated place');
  assert.equal(formatVcuAdminGrain('voting_district'), 'voting district');
  assert.equal(formatVcuAdminGrain('municipal_board'), 'city election board');
  assert.equal(formatVcuAdminGrain(null), 'municipality');

  const mkVcu = (id: string, name: string, grain: string | null) => ({
    year: 2024, stateAbbr: 'ME', canonicalGeoId: id, jurisdictionName: name, countyFips: '23029',
    vcuAdminGrain: grain, isMultiCountyVcu: false, registeredVoters: 100, turnoutTotal: 80,
    mailTrans: null, mailRet: null, mailRej: null, mailRejectionRate: null, mailReturnRate: null,
    purgeRate: null, nonvotingRemovalRate: null, votersPerPollworker: null, pollWorkers: null,
    provRej: null, provRejPer1k: null, heldBack: null, smallNSuppressedFlag: false,
    pworkerStatutoryFloorFlag: false, pollWorkersMissing: null,
    shown: { registered: '100', ballots: '80', mail_rejection_rate: '—', purge_rate: '—' },
  });
  const html = renderAt(
    <CountyPage
      initialData={{
        fips: '23029', countyName: 'Washington County', stateAbbr: 'ME', stateName: 'Maine',
        year: 2024, availableYears: [2024], missingYear: null, waitYear: 2024, reportingPct: 95,
        reportingTier: 'High', peerGroupLabel: null, peerGroupRange: null, peerCount: 0,
        formattedRuralPct: '80%', shown: { registered: '100', ballots: '80' }, similarCounties: [],
        districts: [], districtCongress: 119, summarySentence: 'Summary.', measures: [], history: [],
        localContext: [], findings: [], rules: [], changeLog: [], courtCaseTotal: 0, companionTables: [],
        errata: [], constituentVcus: [
          mkVcu('ME_UT', 'Central Hancock UT', 'unincorporated_place'),
          mkVcu('ME_VD', 'Pleasant Point Voting District', 'voting_district'),
          mkVcu('IL_BD', 'City of Chicago', 'municipal_board'),
        ],
      } as unknown as CountyDetailResponse}
    />,
    '/places/me/23029',
    '/places/:state/:fips',
  );
  assert.match(html, />unincorporated place</);
  assert.match(html, />voting district</);
  assert.match(html, />city election board</);
  assert.doesNotMatch(html, /unincorporated_place|voting_district|municipal_board/);
});

test('a topic page with many panels lists their questions first, in the order of the page', () => {
  const bars = [{ label: 'One', value: 1, formatted: '1' }];
  const table = { columns: ['State'], rows: [[{ text: 'Ohio' }]] };
  const panel = (id: string, wide: boolean) => ({ id, eyebrow: 'Survey', heading: `Question ${id}?`, text: 'Text.', ...(wide ? { table } : { bars }) });
  const groups = [[panel('a', false)], [panel('b', true), panel('c', false), panel('d', true), panel('e', false)]];
  const list = renderToStaticMarkup(<PanelQuestions groups={groups} />);
  const links = [...list.matchAll(/href="#([^"]+)"/g)].map((m) => m[1]);
  // Panels with bars come before the wide ones, so the list has them first too.
  const page = renderToStaticMarkup(<MemoryRouter>{groups.map((g, i) => <DataPanels key={i} panels={g} />)}</MemoryRouter>);
  assert.deepEqual(links, [...page.matchAll(/<h2 id="([^"]+)"/g)].map((m) => m[1]));
  assert.deepEqual(links, ['a', 'c', 'e', 'b', 'd'].map((id) => `panel-${id}-heading`));
  assert.equal(renderToStaticMarkup(<PanelQuestions groups={[groups[1]!]} />), '');
});
