import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { createApp } from '../server.js';
import { mockStore } from '../mock-storage.js';
import { classifyEavsSentinel, cleanNumeric } from './analytics.js';
import { MEASURE_SPECS } from './core-store.js';
import { isOfficeStatewide, readOffices } from './data-service.js';
import { plainErratum } from './errata-text.js';
import { MISSING_LABEL, partialNote, whyMissing } from './missing.js';
import { addUp, isStatewideForRate, MIN_COVERAGE, readCounts, whyUnusable, type Office } from './offices.js';
import { correctTable } from './table-corrections.js';
import { compareSortValues } from '../client/sort.js';
import { BandChart, MeasureRangeBar, ScatterPlot } from '../client/components/Charts.js';

function makeOffice(overrides: Partial<Office> = {}): Office {
  return {
    year: 2024,
    stateAbbr: 'WI',
    code: '01001',
    surveyRow: '2024|WI|01001|TEST|1',
    name: 'Test Town',
    countyFips: '55001',
    statewide: false,
    held: new Set(),
    heldInCounty: new Set(),
    heldInState: new Set(),
    official: new Set(),
    replaced: {},
    rejected: new Set(),
    zeros: new Set(),
    size: 1000,
    registered: 1000,
    active: 900,
    removed: 10,
    removedNotVoting: 2,
    ballots: 700,
    electionDay: 300,
    earlyVoting: 200,
    mailSent: 200,
    mailReturned: 150,
    mailRejected: 3,
    abroadSent: 10,
    abroadReturned: 8,
    abroadRejected: 1,
    provisionalCast: 5,
    provisionalRejected: 1,
    dropBoxes: 2,
    pollingPlaces: 2,
    pollWorkers: 10,
    ...overrides,
  };
}

test('B-05: WI multi-county cities 53000/33000 are not statewide; AK and ME 23 UOCAVA-only work', () => {
  assert.equal(isOfficeStatewide('WI', '53000', null, false), false);
  assert.equal(isOfficeStatewide('WI', '33000', null, false), false);
  assert.equal(isOfficeStatewide('WI', '53000', null, true), false);
  assert.equal(isOfficeStatewide('AK', '00000', null, false), true);
  assert.equal(isOfficeStatewide('ME', '23', null, false), false);
  assert.equal(isStatewideForRate({ statewide: false, stateAbbr: 'ME', code: '23' }, 'uocava_rejection_rate'), true);
  assert.equal(isStatewideForRate({ statewide: false, stateAbbr: 'ME', code: '23' }, 'mail_rejection_rate'), false);

  const milwaukee = makeOffice({
    stateAbbr: 'WI',
    code: '53000',
    countyFips: null,
    statewide: isOfficeStatewide('WI', '53000', null, false),
    size: 300_000,
    abroadReturned: 1000,
    abroadRejected: 50,
  });
  const missingTown = makeOffice({
    stateAbbr: 'WI',
    code: '01002',
    countyFips: '55001',
    size: 50_000,
    abroadReturned: null,
    abroadRejected: null,
  });
  const wiRes = addUp([milwaukee, missingTown], 'uocava_rejection_rate', 'state');
  assert.ok(wiRes.value !== null);
  assert.ok(Math.abs(wiRes.coverage - 300_000 / 350_000) < 1e-9);
});

test('B-07: -88 and statutory ND/drop-box-prohibited rules map to not_applicable ("Does not apply")', () => {
  assert.equal(classifyEavsSentinel(-88), 'not_applicable');
  assert.equal(classifyEavsSentinel(-99), 'not_available');
  assert.equal(MISSING_LABEL.not_applicable, 'Does not apply');
  assert.equal(MISSING_LABEL.not_available, 'Not available');
  assert.match(whyMissing('not_applicable', 'purge_rate', 2024, 'North Dakota').sentence, /does not apply/i);

  const parsed = readCounts({ regist_tot: -88, remov_tot: -99, turnout_tot: 100 });
  assert.equal(parsed.notApplicable?.has('registered'), true);
  assert.equal(parsed.notAvailable?.has('removed'), true);

  const lawMap = new Map<string, Record<string, any>>([
    ['2024:ND', { tpm_same_day_registration: 'no_registration' }],
    ['2024:TX', { tpm_drop_boxes: 'prohibited' }],
  ]);
  const [ndOffice, txOffice] = readOffices(
    [
      { Year: 2024, State_Abbr: 'ND', FIPSCode: '3801700000', Jurisdiction_Name: 'Cass', county_fips: '38017', dropbox_tot: 63, turnout_tot: 90000 },
      { Year: 2024, State_Abbr: 'TX', FIPSCode: '4845300000', Jurisdiction_Name: 'Travis', county_fips: '48453', regist_actv: 800000, turnout_tot: 500000 },
    ],
    new Map(),
    [],
    lawMap,
  );
  assert.equal(whyUnusable(ndOffice!, 'purge_rate', undefined, undefined, ndOffice), 'not_applicable');
  assert.equal(whyUnusable(ndOffice!, 'dropboxes_per_100k', undefined, undefined, ndOffice), 'not_applicable');
  assert.equal(whyUnusable(txOffice!, 'dropboxes_per_100k', undefined, undefined, txOffice), 'not_applicable');

  // Prohibited drop-box state with mixed 0 and >0 misreported counties must NOT truncate denominator.
  const arLawMap = new Map<string, Record<string, any>>([
    ['2022:AR', { tpm_drop_boxes: 'prohibited' }],
  ]);
  const arOffices = readOffices(
    [
      { Year: 2022, State_Abbr: 'AR', FIPSCode: '0500100000', Jurisdiction_Name: 'Arkansas', county_fips: '05001', regist_actv: 1_000_000, dropbox_tot: 0 },
      { Year: 2022, State_Abbr: 'AR', FIPSCode: '0500300000', Jurisdiction_Name: 'Ashley', county_fips: '05003', regist_actv: 50_000, dropbox_tot: 2 },
    ],
    new Map(),
    [],
    arLawMap,
  );
  const arDropboxes = addUp(arOffices, 'dropboxes_per_100k', 'state');
  assert.equal(arDropboxes.value, null);
  assert.equal(arDropboxes.denominator, null);
  assert.equal(arDropboxes.missing, 'not_applicable');
});

test('M-09: a rate from offices with at least 80% of the voters says how many it covers, and one from fewer is not shown', () => {
  assert.equal(MIN_COVERAGE, 0.8);
  assert.match(whyMissing('few_offices', 'mail_rejection_rate', 2024, 'Cook County').sentence, /less than 80% of the voters in Cook County/i);
  const reporting = makeOffice({ size: 820, mailReturned: 100, mailRejected: 2 });
  const missing = ['55003', '55005'].map((countyFips) => makeOffice({ countyFips, size: 90, mailReturned: null, mailRejected: null }));
  const shown = addUp([reporting, ...missing], 'mail_rejection_rate', 'state');
  assert.equal(shown.value, 0.02);
  assert.match(partialNote(shown, 'Wisconsin', 'state')!, /about 82% of the voters in Wisconsin/);
  const hidden = addUp([{ ...reporting, size: 620 }, ...missing.map((o) => ({ ...o, size: 190 }))], 'mail_rejection_rate', 'state');
  assert.equal(hidden.value, null);
  assert.equal(hidden.missing, 'few_towns');
  assert.ok(Math.abs(hidden.coverage - 0.62) < 1e-9);
});

test('M-16: POST /api/election-calendar requires auth, uses Date.parse, and caps entries', async () => {
  const prevSecret = process.env.MANUAL_CANARY_TOKEN;
  const origKeys = new Set(mockStore.electionCalendar.keys());
  try {
    delete process.env.MANUAL_CANARY_TOKEN;
    const app = await createApp({ attachFrontend: false });
    const server = app.listen(0);
    const addr = server.address();
    assert.ok(addr && typeof addr !== 'string');
    const url = `http://127.0.0.1:${addr.port}/api/election-calendar`;
    try {
      const r503 = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          election_id: 'test-503',
          window_start_utc: '2026-11-01T00:00:00Z',
          window_end_utc: '2026-11-05T00:00:00Z',
        }),
      });
      assert.equal(r503.status, 503);

      process.env.MANUAL_CANARY_TOKEN = 'test-secret-token';
      const r401 = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: 'Bearer wrong' },
        body: JSON.stringify({
          election_id: 'test-401',
          window_start_utc: '2026-11-01T00:00:00Z',
          window_end_utc: '2026-11-05T00:00:00Z',
        }),
      });
      assert.equal(r401.status, 401);

      // Offset comparison: 2026-11-01T05:00:00+05:00 (00:00Z) <= 2026-11-01T01:00:00Z (01:00Z),
      // even though lexicographically '05' > '01'.
      const r201 = await fetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: 'Bearer test-secret-token',
        },
        body: JSON.stringify({
          election_id: 'test-tz-valid',
          window_start_utc: '2026-11-01T05:00:00+05:00',
          window_end_utc: '2026-11-01T01:00:00Z',
        }),
      });
      assert.equal(r201.status, 201);

      while (mockStore.electionCalendar.size < 100) {
        const id = `cap-fill-${mockStore.electionCalendar.size}`;
        mockStore.upsertElectionWindow({
          election_id: id,
          is_active: false,
          window_start_utc: '2026-11-01T00:00:00Z',
          window_end_utc: '2026-11-02T00:00:00Z',
          notes: null,
        });
      }
      const rCap = await fetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: 'Bearer test-secret-token',
        },
        body: JSON.stringify({
          election_id: 'cap-overflow',
          window_start_utc: '2026-11-01T00:00:00Z',
          window_end_utc: '2026-11-02T00:00:00Z',
        }),
      });
      assert.equal(rCap.status, 429);
    } finally {
      server.close();
    }
  } finally {
    if (prevSecret === undefined) delete process.env.MANUAL_CANARY_TOKEN;
    else process.env.MANUAL_CANARY_TOKEN = prevSecret;
    for (const k of [...mockStore.electionCalendar.keys()]) {
      if (!origKeys.has(k)) mockStore.electionCalendar.delete(k);
    }
  }
});

test('M-17, M-18, m-09, m-10, m-11, m-07, N-04, N-06', () => {
  // M-17: NaN sorts last in both directions
  assert.deepEqual(
    [NaN, 2, -5, null, 1].sort((a, b) => compareSortValues(a, b, 'asc')),
    [-5, 1, 2, NaN, null],
  );
  assert.deepEqual(
    [NaN, 2, -5, null, 1].sort((a, b) => compareSortValues(a, b, 'desc')),
    [2, 1, -5, NaN, null],
  );

  // M-18: MeasureRangeBar renders Manski interval when value is null and low/high exist
  const manskiHtml = renderToStaticMarkup(
    React.createElement(MeasureRangeBar, {
      value: null,
      low: 0.02,
      high: 0.08,
      peerMedian: 0.03,
      peerP25: 0.015,
      peerP75: 0.045,
      status: 'typical',
    }),
  );
  assert.match(manskiHtml, /manski-range-bar/);
  assert.doesNotMatch(manskiHtml, /border-dashed/);

  const missingHtml = renderToStaticMarkup(
    React.createElement(MeasureRangeBar, {
      value: null,
      low: null,
      high: null,
      peerMedian: 0.03,
      peerP25: 0.015,
      peerP75: 0.045,
      status: 'not_reported',
    }),
  );
  assert.match(missingHtml, /border-dashed/);

  // m-09: BandChart table uses full formatMeasureValue (e.g. " per 1,000" and tenths >= 10%)
  const bandHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      null,
      React.createElement(BandChart, {
        series: [{ year: 2024, value: 12.3, peerMedian: 4.5, peerP25: 2.1, peerP75: 7.8 }],
        placeLabel: 'Test County',
        peerLabel: 'similar counties',
        unit: 'per1k',
        showTable: true,
      }),
    ),
  );
  assert.match(bandHtml, /12\.3 per 1,000/);

  // m-10: ScatterPlot circles are keyboard focusable with aria-label and role="button"
  const scatterHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      null,
      React.createElement(ScatterPlot, {
        points: [{ id: '01001', name: 'Autauga, AL', stateAbbr: 'AL', countyFips: '01001', x: 4.5, y: 0.023, status: 'higher', size: 30000 }],
        xLabel: 'Registered voters',
        yLabel: 'Mail ballots rejected',
        yUnit: 'percent',
        xUnit: 'log10',
        pagePath: () => '/places/al/01001',
      }),
    ),
  );
  assert.match(scatterHtml, /tabindex="0"/i);
  assert.match(scatterHtml, /role="button"/);
  assert.match(scatterHtml, /aria-label="Autauga, AL: 2\.30%"/);

  // m-11: dead client API wrappers removed
  const apiSrc = fs.readFileSync(path.resolve(import.meta.dirname, '../client/api.ts'), 'utf8');
  assert.doesNotMatch(apiSrc, /\b(getStateVcus|getVcus)\s*\(/);

  // m-07: survey_changed_values translated cleanly
  assert.doesNotMatch(
    plainErratum('The table survey_changed_values lists the numbers moved back.'),
    /survey_changed_values/,
  );

  // N-04: both descriptions say that a state's number adds up its places, and is not the middle one of them
  assert.match(MEASURE_SPECS.voters_per_pollworker!.description, /all its voters in person divided by all its poll workers/i);
  assert.match(MEASURE_SPECS.spending_per_voter!.description, /its counties spent together, divided by all their voters/i);

  // N-06: cleanNumeric bypasses EAVS_SENTINELS under allowNegative: true
  assert.equal(cleanNumeric(-88, { allowNegative: true }), -88);
  assert.equal(cleanNumeric(-99, { allowNegative: true }), -99);
  assert.equal(cleanNumeric(-88), null);
  assert.equal(cleanNumeric(-99), null);

  // B-08: ExplorePage & FindingDetailPage avoid z-score under Margin of error / Wilson label
  const exploreSrc = fs.readFileSync(path.resolve(import.meta.dirname, '../client/pages/ExplorePage.tsx'), 'utf8');
  assert.match(exploreSrc, /Distance from typical \(z\)/);
  const findingSrc = fs.readFileSync(path.resolve(import.meta.dirname, '../client/pages/FindingDetailPage.tsx'), 'utf8');
  assert.match(findingSrc, /formatMeasureValue\(finding\.peerMedian, finding\.measureUnit\)/);
  assert.match(findingSrc, /finding\.wilsonCI\s*\?/);
});

test('m-06: pre-indexed correctTable applies updates and preserves unmatched detection', () => {
  const rows: Array<Record<string, unknown>> = [
    { year: 2020, state_po: 'LA', county_fips: '22001', candidate: 'A', party: 'DEM', candidatevotes: 10, totalvotes: 20 },
  ];
  const unmatched = correctTable('medsl-countypres-clean', rows);
  assert.ok(unmatched.length > 0);
});
