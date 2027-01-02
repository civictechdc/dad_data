// Wave 2 verification suite: SQL<->TS parity, Decisions A2/A3/A5, B8/B9/B11/B12,
// M6/M9/M10/M12/T4/T5/N1/N3/N4, and /wife-lens credibility overhaul.

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { UNUSUAL } from '../inconsistent.js';
import { aiMessage, countyFacts } from '../client/ai-question.js';
import { CompareTable } from '../client/components/CompareTable.js';
import { UnusualBox } from '../client/components/Inconsistent.js';
import { MeasureList } from '../client/components/PlaceSections.js';
import { MethodPage } from '../client/pages/MethodPage.js';
import type { MethodPayload } from '../client/api.js';
import { mergeChanges } from './changed-numbers.js';
import { computeStateMetric, nationalRate, townCounts } from './core-store.js';
import { buildCountyPressKit } from './county-press-kit.js';
import { buildCoreStoreFromTables, readOffices } from './data-service.js';
import { matchingNotes, parseDoubtful } from './doubtful-numbers.js';
import { evidenceSignal } from './epistemic-signals.js';
import { erratumMatchesPlace } from './errata-match.js';
import { exploreData } from './explore.js';
import { buildFindings } from './findings.js';
import { activeErrata } from './known-errors.js';
import { nationalMailComparison } from './national-mail-comparison.js';
import { mailReasonsByCounty } from './mail-reasons.js';
import { whyMissing } from './missing.js';
import { readCounts, whyUnusable, type Office } from './offices.js';
import {
  addStateSensitiveUnusual,
  applyStateSensitivity,
  describeMeasure,
  measureLine,
  selectFurthestCounties,
  stateUnusualSensitivity,
} from './place-measures.js';
import { stateSummary } from './place-words.js';
import {
  buildPostReleaseReviewsPayload,
  diffPostReleaseReviews,
  formatPostReleaseReviewsCsv,
  loadPostReleaseReviewKeys,
} from './post-release-reviews.js';
import { nationalTotals, questionPageSpec } from './question-pages.js';
import {
  isEligibleMailReasonCounty,
  isGenuineSubsetMeasure,
  mismatchArithmeticSentence,
  UNUSUAL_RATE_QUALIFICATION,
} from './site-integrity.js';
import { isAdjustable } from './small-counties.js';
import { loadErrata } from './sources.js';
import { impossibleMail, officeCoverageSize, provisionalOutcomes } from './state-rate-math.js';
import { finishTown } from './town-corrections.js';
import { buildTopicMailEssayInput, buildTopicVoterRollEssayInput } from './topic-essays.js';
import { buildTopicDetail, mailReasonShares } from './topic-pages.js';
import { darkGoldMailPanels } from './topic-panels.js';
import { indexUnusual, notInSummary, tellUnusual } from './unusual-numbers.js';
import { buildStateTileMap } from './views.js';
import { placeNotes } from '../static/place-notes.js';
import type { CountyGridTile, StateMeasureCompare, VcuJurisdictionRow } from './types.js';

const render = (el: React.ReactElement) =>
  renderToStaticMarkup(React.createElement(MemoryRouter, null, el));

test('B8: shared mail-reasons predicate blocks Butler KS (7/12) and inconsistent counties from chart, KPI, and findings', () => {
  const rows = [
    // Butler County KS: 7 rejected total, 12 late (reason > total -> blocked!)
    { Year: 2024, State_Abbr: 'KS', county_fips: '20015', mail_trans_tot: 1000, mail_ret: 500, mail_count: 493, mail_rej_tot: 7, mail_rej_late: 12 },
    // Contradictory mail county: 1000 returned, 995 counted + 15 rejected = 1010, 1% too many -> blocked!
    { Year: 2024, State_Abbr: 'KS', county_fips: '20017', mail_trans_tot: 1200, mail_ret: 1000, mail_count: 995, mail_rej_tot: 15, mail_rej_late: 6 },
    // Clean county: 1000 returned, 950 counted + 50 rejected = 1000, 30 late + 10 unsigned = 40 <= 50 -> included!
    { Year: 2024, State_Abbr: 'KS', county_fips: '20019', mail_trans_tot: 1200, mail_ret: 1000, mail_count: 950, mail_rej_tot: 50, mail_rej_late: 30, mail_rej_novotersign: 10 },
  ];
  const byCounty = mailReasonsByCounty(rows);
  assert.equal(byCounty.has('20015'), false, 'Butler KS (12 > 7) must be excluded');
  assert.equal(byCounty.has('20017'), false, 'contradictory mail county (995+15 is 1% more than 1000) must be excluded');
  assert.equal(byCounty.has('20019'), true, 'clean county must remain');

  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'KS', state_fips: '20', state_full: 'Kansas', is_territory: false }],
    dimCounties: [
      { county_fips_2022: '20015', State_Abbr: 'KS', county_name: 'Butler County' },
      { county_fips_2022: '20017', State_Abbr: 'KS', county_name: 'Chase County' },
      { county_fips_2022: '20019', State_Abbr: 'KS', county_name: 'Chautauqua County' },
    ],
    timeseries: rows.map((r) => ({
      ...r,
      eavs_row_id: `2024|KS|${r.county_fips}00000|C|1`,
      FIPSCode: `${r.county_fips}00000`,
      Jurisdiction_Name: `County ${r.county_fips}`,
      regist_tot: 10_000,
      turnout_tot: 6000,
    })),
    mart2: rows.map((r) => ({
      Year: 2024, State_Abbr: 'KS', county_fips_2022: r.county_fips,
      eavs_mail_trans_tot: r.mail_trans_tot, eavs_mail_ret: r.mail_ret, eavs_mail_rej_tot: r.mail_rej_tot,
      eavs_mail_rej_late: r.mail_rej_late, eavs_mail_rejection_rate: r.mail_rej_tot / r.mail_ret,
    })),
    mailReasonRows: rows,
    errataRows: [],
    ericTimeline: [],
  });

  const ksCounties = store.countiesByYear.get(2024)!;
  const chart = mailReasonShares(ksCounties);
  const totals = nationalTotals(store);
  // Both chart and KPI operate over the exact same clean county (20019: 30/50 = 60% late).
  assert.equal(totals.late.matchedCount, 1);
  assert.equal(totals.late.numerator, 30);
  assert.equal(totals.late.denominator, 50);
  assert.equal(chart.find((b) => b.label === 'Arrived too late')?.value, 0.6);

  // Negative control: manually poisoned county with reason > total is still blocked by shared predicate.
  const poisoned = {
    rates: { mail_rejection_rate: { value: 0.01 } },
    mailRet: 500,
    mailRej: 7,
    mailRejReasons: [{ key: 'late', item: 'C9b', label: 'Arrived too late', clause: 'arrived too late', specific: true, count: 12 }],
  };
  assert.equal(isEligibleMailReasonCounty(poisoned), false);
});

test('B9: prov_rej > prov_tot rejects Clayton County IA (8/10) while held-back prov_tot preserves Macon County IL 2008 parity', () => {
  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'IA', state_fips: '19', state_full: 'Iowa', is_territory: false },
      { State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '19043', State_Abbr: 'IA', county_name: 'Clayton County' },
      { county_fips_2022: '19999', State_Abbr: 'IA', county_name: 'Synthetic Bad County' },
      { county_fips_2022: '19153', State_Abbr: 'IA', county_name: 'Polk County' },
    ],
    timeseries: [
      // Clayton County IA (prov_tot=8 blanked in corrections.csv; prov_rej=10 confirmed by 10 rejection reasons + 3 counted full)
      { eavs_row_id: '2024|IA|1904300000|CLAYTON COUNTY|1', Year: 2024, State_Abbr: 'IA', FIPSCode: '1904300000', county_fips: '19043', Jurisdiction_Name: 'CLAYTON COUNTY', regist_tot: 12_000, turnout_tot: 8000, prov_tot: 8, prov_countfull: 3, prov_countpart: 0, prov_rej: 10, prov_oth: 0 },
      // Unlisted synthetic county with prov_rej > prov_tot (proves TS mismatch guard catches it independently of corrections.csv)
      { eavs_row_id: '2024|IA|1999900000|SYNTHETIC BAD COUNTY|1', Year: 2024, State_Abbr: 'IA', FIPSCode: '1999900000', county_fips: '19999', Jurisdiction_Name: 'SYNTHETIC BAD COUNTY', regist_tot: 12_000, turnout_tot: 8000, prov_tot: 8, prov_countfull: 0, prov_rej: 10 },
      // Clean Polk County IA: 100 cast, 80 counted, 20 rejected
      { eavs_row_id: '2024|IA|1915300000|POLK COUNTY|1', Year: 2024, State_Abbr: 'IA', FIPSCode: '1915300000', county_fips: '19153', Jurisdiction_Name: 'POLK COUNTY', regist_tot: 300_000, turnout_tot: 200_000, prov_tot: 100, prov_countfull: 80, prov_rej: 20 },
    ],
    mart7: [
      { Year: 2024, State_Abbr: 'IA', county_fips_2022: '19043', eavs_turnout_tot: 8000, eavs_prov_rej: 10 },
      { Year: 2024, State_Abbr: 'IA', county_fips_2022: '19999', eavs_turnout_tot: 8000, eavs_prov_rej: 10 },
      { Year: 2024, State_Abbr: 'IA', county_fips_2022: '19153', eavs_turnout_tot: 200_000, eavs_prov_rej: 20 },
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const clayton = store.countyYearMap.get('2024:19043')!;
  // Clayton IA's prov_tot=8 is blanked in corrections.csv while prov_rej=10 is confirmed by its 10 rejection reasons:
  // both provisional rates remain usable (Macon parity), whereas unlisted prov_rej > prov_tot is rejected as mismatch.
  assert.equal(clayton.rates.provisional_rejection_per_1k?.value, 1.25);
  assert.ok(Math.abs((clayton.rates.provisional_share_rejected?.value ?? 0) - 10 / 13) < 1e-9);
  const synthBad = store.countyYearMap.get('2024:19999')!;
  assert.equal(synthBad.rates.provisional_rejection_per_1k?.value, null);
  assert.equal(synthBad.rates.provisional_rejection_per_1k?.missing, 'mismatch');
  // National rate excludes Synthetic Bad (numerator is Polk's 20 + Clayton's confirmed 10 = 30, not 40).
  const nat = nationalRate(store, 2024, 'provisional_rejection_per_1k');
  assert.equal(nat.numerator, 30);
  assert.equal(nat.counties, 2);

  // Macon County IL 2008 parity: when prov_tot is held back (provisional_cast), whyUnusable ignores prov_tot.
  const maconCounts = { ballots: 50_000, provisionalCast: 5, provisionalRejected: 12, provisionalCounted: 30 };
  assert.equal(whyUnusable(maconCounts, 'provisional_rejection_per_1k'), 'mismatch');
  assert.equal(whyUnusable(maconCounts, 'provisional_rejection_per_1k', new Set(['provisional_cast'] as const)), null);
});

test('A3: impossibleMail from 1% too many on & state mail coverage display + county cross-link', () => {
  assert.equal(impossibleMail({ sent: 1200, returned: 979, counted: 979, rejected: 7, voters: 979 }), false, 'Hardee FL');
  assert.equal(impossibleMail({ sent: 1200, returned: 1000, counted: 995, rejected: 15, voters: 995 }), true, '1% too many');
  assert.equal(impossibleMail({ sent: 1200, returned: 1000, counted: 950, rejected: 50, voters: 950 }), false, 'clean');

  const flMail: StateMeasureCompare = {
    key: 'mail_rejection_rate', topicSlug: 'mail-voting', label: 'Mail ballots rejected', source: 'EAVS', unit: 'percent',
    value: 0.012, formattedValue: '1.2%', peerMedian: 0.01, peerP25: 0.005, peerP75: 0.015, formattedPeerMedian: '1.0%',
    status: 'typical', statusLabel: 'Typical', plainSentence: 'About 1.2 in every 100 returned mail ballots were rejected.',
    numerator: 1200, denominator: 100_000, wilsonCI: null, zScore: 0.2, voterCoverage: 0.897,
  };
  const sdMail: StateMeasureCompare = {
    ...flMail, value: null, formattedValue: 'Not enough counties reported to show a state rate',
    status: 'not_reported', statusLabel: 'Not enough counties reported to show a state rate',
    missing: 'few_counties', voterCoverage: null,
  };
  const html = render(React.createElement(MeasureList, {
    measures: [flMail, sdMail],
    showNumbers: true,
    typicalLabel: 'Typical state',
    view: { level: 'state', year: 2024 },
  }));
  assert.match(html, /Covers 89\.7% of voters/);
  assert.match(html, /href="#county-grid-heading"[^>]*>See county-by-county numbers below<\/a>/);
});

test('A2: Clark County qualification, TX Henderson exclusion from furthest/Explore, and CA 2024 Santa Clara sensitivity check', () => {
  // 1. County qualification + non-contradictory summary + Wilson CI caveat + #unusual-numbers link
  const clarkRate: StateMeasureCompare = {
    key: 'purge_rate', topicSlug: 'voter-rolls', label: 'Taken off the voter list', source: 'EAVS', unit: 'percent',
    value: 0.256, formattedValue: '25.6%', peerMedian: 0.08, peerP25: 0.05, peerP75: 0.11, formattedPeerMedian: '8.0%',
    status: 'higher', statusLabel: 'Higher than most', plainSentence: 'About 26 in every 100 registered voters were taken off the list.',
    numerator: 256_000, denominator: 1_000_000, wilsonCI: { rate: 0.256, low: 0.255, high: 0.257, n: 1_000_000 }, zScore: 4.1,
  };
  const { measures, doubtful, stoodOut } = tellUnusual([clarkRate], {
    note: 'Two numbers are unusual.', counts: ['removed'], numbers: [], reasons: [], places: [], files: [],
  });
  assert.ok(doubtful.has('purge_rate'));
  assert.ok(stoodOut.has('purge_rate'));
  assert.equal(measures[0]!.status, 'no_comparison');
  assert.equal(measures[0]!.statusLabel, UNUSUAL);
  assert.ok(measures[0]!.plainSentence.includes(UNUSUAL_RATE_QUALIFICATION));
  const intro = notInSummary(measures, stoodOut);
  assert.doesNotMatch(intro, /Here we leave out/);
  assert.match(intro, /We also show .* below\. We don't call/);

  const listHtml = render(React.createElement(MeasureList, {
    measures, showNumbers: true, typicalLabel: 'Typical similar county', view: { level: 'county', state: 'NV', year: 2024 },
  }));
  assert.match(listHtml, /href="#unusual-numbers"[^>]*>See why\.<\/a>/);
  assert.match(listHtml, /by chance alone; these are full counts, not a sample, and mistakes in the report aren’t covered/);

  // 2. selectFurthestCounties excludes usesUnusual (TX Henderson)
  const tiles: CountyGridTile[] = [
    { fips: '48213', countyName: 'Henderson County', value: 0.4, formattedValue: '40%', status: 'higher', statusLabel: 'Higher than most', registeredVoters: 50_000, reportingPct: 0.9, hasErrata: false, usesUnusual: true },
    { fips: '48201', countyName: 'Harris County', value: 0.15, formattedValue: '15%', status: 'higher', statusLabel: 'Higher than most', registeredVoters: 2_000_000, reportingPct: 0.95, hasErrata: false, usesUnusual: false },
  ];
  const furthest = selectFurthestCounties([{ cmp: { zScore: 9.0 } as any }, { cmp: { zScore: 3.0 } as any }], tiles);
  assert.deepEqual(furthest.map((t) => t.fips), ['48201']);

  // 3. State leave-flagged-out sensitivity check (CA 2024 overseas rejections + Santa Clara)
  const states = ['CA', 'TX', 'FL', 'NY', 'PA', 'OH', 'IL', 'GA', 'NC', 'MI', 'VA', 'WA'];
  const store = buildCoreStoreFromTables({
    dimStates: states.map((abbr, i) => ({ State_Abbr: abbr, state_fips: String(i + 1).padStart(2, '0'), state_full: abbr, is_territory: false })),
    dimCounties: [
      { county_fips_2022: '01085', State_Abbr: 'CA', county_name: 'Santa Clara County' },
      { county_fips_2022: '01037', State_Abbr: 'CA', county_name: 'Los Angeles County' },
    ],
    timeseries: [
      // Santa Clara: realistic ~4.76% of CA registered voters (1M of 21M), 5,000 returned, 1,200 rejected (24% — flagged unusual!)
      { eavs_row_id: '2024|CA|0608500000|SANTA CLARA COUNTY|1', Year: 2024, State_Abbr: 'CA', FIPSCode: '0608500000', county_fips: '01085', Jurisdiction_Name: 'SANTA CLARA COUNTY', regist_tot: 1_000_000, retrn_tot: 5000, rej_tot: 1200 },
      // Rest of CA: 20M registered voters (95.24% remaining >= 80% coverage & hole 4.76% <= 15%), 25,000 returned, 1,100 rejected (4.4% — typical!)
      { eavs_row_id: '2024|CA|0603700000|LOS ANGELES COUNTY|1', Year: 2024, State_Abbr: 'CA', FIPSCode: '0603700000', county_fips: '01037', Jurisdiction_Name: 'LOS ANGELES COUNTY', regist_tot: 20_000_000, retrn_tot: 25_000, rej_tot: 1100 },
      // 11 peer states around 3.5%–5.0%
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
  const caMetric = computeStateMetric(store, 'CA', 2024, 'uocava_rejection_rate');
  assert.ok(caMetric.value !== null && caMetric.value > 0.07);
  const caLine: StateMeasureCompare = {
    key: 'uocava_rejection_rate', topicSlug: 'votes', label: 'Military and overseas ballots rejected', source: 'EAVS', unit: 'percent',
    value: caMetric.value, formattedValue: '7.67%', peerMedian: 0.0425, peerP25: 0.038, peerP75: 0.047, formattedPeerMedian: '4.25%',
    status: 'higher', statusLabel: 'Higher than most', plainSentence: 'About 7.7 in every 100 returned ballots were rejected.',
    numerator: caMetric.numerator, denominator: caMetric.denominator, wilsonCI: null, zScore: 4.5,
  };
  const allUnusual = indexUnusual([
    { Year: 2024, level: 'office', eavs_row_id: '2024|CA|0608500000|SANTA CLARA COUNTY|1', State_Abbr: 'CA', place_id: '06085', question: 'rej_tot', number: 1200, lowest_other: 50, highest_other: 120, other_surveys: 4, reason: 'far_from_other_surveys', evidence: 'Far above prior surveys.' },
  ]);
  const sensitivity = stateUnusualSensitivity(store, 'CA', 2024, 'uocava_rejection_rate', caLine, allUnusual);
  assert.ok(sensitivity?.flips, 'removing Santa Clara should flip CA from higher to typical');
  const qualifiedCa = applyStateSensitivity(caLine, sensitivity);
  assert.equal(qualifiedCa.status, 'no_comparison');
  assert.equal(qualifiedCa.statusLabel, UNUSUAL);
  assert.match(qualifiedCa.plainSentence, /depends on an unusual number from Santa Clara County\. Without Santa Clara County, /);
  assert.match(qualifiedCa.plainSentence, /4\.40%/);

  // 4. Explore demotes usesUnusual rows below clean rows on default extreme sort
  const exp = exploreData(store, { measure: 'uocava_rejection_rate', level: 'state', year: 2024 }, new Set(['CA']));
  const caRow = exp.rows.find((r) => r.id === 'CA')!;
  assert.equal(caRow.usesUnusual, true);
  assert.equal(caRow.statusLabel, UNUSUAL);
  assert.notEqual(exp.rows[0]!.id, 'CA', 'flagged unusual state must not top default extreme ranking');
});

test('M6, M9, M10, M12, T4, N3, N4: active-only propagation, mail_count share, voter-roll floor, non-subset CI, valid 0s, 4-code, IL boards, Alaska', async () => {
  // M10: genuine subset CIs & EB adjustment
  assert.equal(isGenuineSubsetMeasure('mail_rejection_rate'), true);
  assert.equal(isGenuineSubsetMeasure('purge_rate'), false);
  assert.equal(isGenuineSubsetMeasure('provisional_rejection_per_1k'), false);
  assert.equal(isAdjustable('mail_rejection_rate'), true);
  assert.equal(isAdjustable('purge_rate'), false);
  assert.equal(isAdjustable('provisional_rejection_per_1k'), false);

  // M10: valid 0 preserved in NH/ME towns while denominators require > 0
  const townZero = readCounts({ regist_tot: 0, turnout_tot: 0, mail_ret: 0, mail_rej_tot: 0, prov_tot: -66 });
  assert.equal(townZero.registered, 0);
  assert.equal(townZero.ballots, 0);
  assert.ok(townZero.notAsked?.has('provisionalCast'), 'M12: -66 decoded as notAsked');
  assert.equal(whyUnusable(townZero, 'mail_rejection_rate'), 'none_to_count');
  assert.equal(whyMissing('not_asked', 'provisional_rejection_per_1k', 2024, 'Town').label, 'Not asked');

  // T4: held registration excluded from officeCoverageSize
  assert.equal(officeCoverageSize({ registered: 50_000, ballots: 20_000, held: new Set(['registered']) }), 20_000);
  assert.equal(officeCoverageSize({ registered: 50_000, ballots: 20_000, held: new Set(['registered', 'ballots']) }), 0);

  // M12: non-county-prefix IL boards bridged cleanly (Rockford 1765000000 -> 17201, Galesburg 1728326000 -> 17095)
  assert.equal(erratumMatchesPlace(
    { state_abbr: 'IL', scope: 'jurisdiction', places: '1765000000', years: '2024', affected_columns: 'mail_rej_tot' },
    { stateAbbr: 'IL', fips: '17201', year: 2024, measureKey: 'mail_rejection_rate' },
  ), true);
  assert.equal(erratumMatchesPlace(
    { state_abbr: 'IL', scope: 'jurisdiction', places: '1728326000', years: '2024', affected_columns: 'mail_rej_tot' },
    { stateAbbr: 'IL', fips: '17095', year: 2024, measureKey: 'mail_rejection_rate' },
  ), true);

  // M12: ordered correction chain raw -> moved -> final preserved
  const changes = mergeChanges(
    [{ eavs_row_id: '2024|MI|2600100000|TOWN|1', question: 'mail_ret', filed_number: 500, number: 450, reason: 'moved_row', evidence: 'Moved.' }],
    [{ eavs_row_id: '2024|MI|2600100000|TOWN|1', question: 'mail_ret', filed_number: 450, reason: 'whole_state', evidence: 'Zeroed.' }],
  );
  const entry = changes.get('2024|MI|2600100000|TOWN|1')?.get('mailReturned');
  assert.equal(entry?.filed, 500);
  assert.equal(entry?.moved, 450);
  assert.equal(entry?.number, null);

  // M3: spending headline says "per active registered voter"
  const spendText = describeMeasure(
    { key: 'spending_per_voter', label: 'Spending', shortLabel: 'Spending', unit: 'dollars', source: 'Budgets', eavsItems: '', formula: '', topicSlug: 'money', description: '', levelSupport: 'both', nounPlural: 'voters', said: '' },
    42, { status: 'typical', label: 'Typical', value: 42, peerMedian: 40, peerP25: 30, peerP75: 50, peerCount: 10, ratio: null, zScore: 0.1, diff: 2 }, 'county',
  );
  assert.match(spendText, /per active registered voter/);

  // M6: activeOnly & usesUnusual in press kit, CompareTable, and aiMessage
  const kit = buildCountyPressKit({
    countyFips: '06001', countyName: 'Alameda County', stateAbbr: 'CA', stateName: 'California', year: 2012,
    peerGroupLabel: 'large counties', peerCount: 20, datasetAlias: 'timeseries', datasetSha256: 'a'.repeat(64),
    errata: [], wordingLimitations: [],
    measures: [{
      key: 'purge_rate', label: 'Taken off the voter list', unit: 'percent', value: 0.1, formattedValue: '10.0%',
      numerator: 10_000, denominator: 100_000, peerMedian: 0.08, formattedPeerMedian: '8.0%', statusLabel: 'Typical', source: 'EAVS', activeOnly: true,
    }],
  });
  assert.match(kit.measures[0]!.filingStatus, /Active voters only/);
  assert.equal(kit.measures[0]!.wilsonCI, null, 'M10: purge_rate omits binomial Wilson CI in press kit');

  const cmpHtml = render(React.createElement(CompareTable, {
    places: [{
      id: '06001', name: 'Alameda County, CA', to: '/places/ca/06001', year: 2012, comparedWith: 'similar counties',
      measures: [{ key: 'purge_rate', topicSlug: 'voter-rolls', label: 'Taken off the voter list', value: 0.1, formattedValue: '10.0%', status: 'typical', statusLabel: 'Typical', zScore: 0.1, activeOnly: true }],
      turnouts: [],
    }],
    groups: [{ topic: null, rows: [['purge_rate', 'Taken off the voter list']] }],
    sort: null, onSort: () => {}, onRemove: () => {},
  }));
  assert.match(cmpHtml, /of active registered voters/);

  const aiText = aiMessage(countyFacts({
    fips: '06001', countyName: 'Alameda County', stateAbbr: 'CA', stateName: 'California', year: 2012,
    availableYears: [2012], yearToCome: null, missingYear: null, waitYear: 2024, peerGroupLabel: null, peerCount: 0,
    similarCounties: [], districts: [], districtCongress: 119, registeredVoters: 100_000, turnoutTotal: 80_000,
    ruralPct: 0.01, formattedRuralPct: '1%', heldBack: null, inconsistent: null, changed: null,
    unusual: { note: 'One number is unusual.', counts: ['removed'], numbers: [{ label: 'Removed', filed: '10,000', others: [] }], reasons: [], places: [], files: [] },
    shown: { registered: '100,000', activeOnly: 'Active voters only.', ballots: '80,000' },
    crossingCity: null, reportingPct: 0.9, reportingTier: 'high', hasLiveWaitFeed: false, liveWaitFeedId: null,
    summarySentence: '', localContext: [], findings: [], rules: [], changeLog: [], courtCaseTotal: 0,
    companionTables: [], errata: [], registryPollingSiteCount: null, registryDropboxCount: null,
    registryEarlyVoteSiteCount: null, registryAdaAccessibleShare: null, registryIsPartialCountyFeed: false, registryCoveredJurisdictionName: null,
    measures: [{ key: 'purge_rate', topicSlug: 'voter-rolls', label: 'Taken off the voter list', source: 'EAVS', unit: 'percent', value: 0.1, formattedValue: '10.0%', peerMedian: 0.08, peerP25: 0.05, peerP75: 0.11, formattedPeerMedian: '8.0%', status: 'no_comparison', statusLabel: UNUSUAL, plainSentence: 'Note.', numerator: 10_000, denominator: 100_000, wilsonCI: null, zScore: 0.1, activeOnly: true, usesUnusual: true }],
    history: [{ year: 2012, mailRejectionRate: null, purgeRate: 0.1, mailReturnRate: null, turnoutTotal: 80_000, shown: { purge_rate: '10.0%' }, activeOnly: true, unusualMeasures: ['purge_rate'] }],
  }), 'What happened?', 'https://vote.civictechdc.org');
  assert.match(aiText, /active registered voters only/);
  assert.match(aiText, /2012 \(active voters only; unusual, not proven wrong count in Taken off the voter list\)/);

  // M9: Wayne County MI mail_count share (36.93% vs 38.60%) + UT 0.08% voter-roll floor blocked
  const wayneStore = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'MI', state_fips: '26', state_full: 'Michigan', is_territory: false },
      { State_Abbr: 'UT', state_fips: '49', state_full: 'Utah', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '26163', State_Abbr: 'MI', county_name: 'Wayne County' },
      { county_fips_2022: '49035', State_Abbr: 'UT', county_name: 'Salt Lake County' },
      { county_fips_2022: '49009', State_Abbr: 'UT', county_name: 'Daggett County' },
    ],
    timeseries: [
      { eavs_row_id: '2024|MI|2616300000|WAYNE COUNTY|1', Year: 2024, State_Abbr: 'MI', FIPSCode: '2616300000', county_fips: '26163', Jurisdiction_Name: 'WAYNE COUNTY', regist_tot: 1_400_000, turnout_tot: 1_000_000, mail_trans_tot: 420_000, mail_ret: 386_000, mail_count: 369_300, mail_rej_tot: 16_700 },
    ],
    mart2: [{ Year: 2024, State_Abbr: 'MI', county_fips_2022: '26163', eavs_mail_trans_tot: 420_000, eavs_mail_ret: 386_000, eavs_mail_rej_tot: 16_700, eavs_mail_return_rate: 386_000 / 420_000, eavs_mail_rejection_rate: 16_700 / 386_000 }],
    mart4: [{ Year: 2024, State_Abbr: 'MI', county_fips_2022: '26163', eavs_turnout_tot: 1_000_000 }],
    errataRows: [],
    ericTimeline: [{ state_abbr: 'UT', join_date: '2012-01-01', exit_effective_date: '' }],
  });
  const mailEssay = await buildTopicMailEssayInput(
    wayneStore,
    (async (table: string) => table === 'usps-rto-county-exposure-2026'
      ? [{ State_Abbr: 'MI', county_fips_2022: '26163', county_name: 'Wayne County', res_weighted_dist_to_hub_miles: 12, rto_gt50mi_res_share: 0 }]
      : []) as any,
    async () => [],
  );
  assert.equal(mailEssay!.counties[0]!.mailBallotShare, 0.3693, 'Wayne MI uses mail_count (36.93%), not mail_ret (38.60%)');

  const rollEssay = await buildTopicVoterRollEssayInput(
    wayneStore,
    (async (_t: string, _c?: string[], opts?: { year?: number }) => opts?.year === 2020
      ? [
          { Year: 2020, State_Abbr: 'UT', FIPSCode: '4903500000', county_fips: '49035', Jurisdiction_Name: 'Salt Lake County', regist_tot: 999_200, confnotc_tot: 100_000, confnotc_unret: 40_000, confnotc_udeliv: 0 },
          { Year: 2020, State_Abbr: 'UT', FIPSCode: '4900900000', county_fips: '49009', Jurisdiction_Name: 'Daggett County', regist_tot: 800, confnotc_tot: 100, confnotc_unret: 40, confnotc_udeliv: 0 },
        ]
      : [
          // UT 2024: only 0.08% of voters reported notices -> must be blocked by M9 coverage floor!
          { Year: 2024, State_Abbr: 'UT', FIPSCode: '4903500000', county_fips: '49035', Jurisdiction_Name: 'Salt Lake County', regist_tot: 999_200, confnotc_tot: null, confnotc_unret: null, confnotc_udeliv: null },
          { Year: 2024, State_Abbr: 'UT', FIPSCode: '4900900000', county_fips: '49009', Jurisdiction_Name: 'Daggett County', regist_tot: 800, confnotc_tot: 120, confnotc_unret: 50, confnotc_udeliv: 0 },
        ]) as any,
    () => [],
  );
  assert.equal(rollEssay, null, '0.08% UT 2024 sample must be excluded from voter-roll comparative essay');

  // N4: Alaska statewide report named alongside counties in national coverage
  const akStore = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'AK', state_fips: '02', state_full: 'Alaska', is_territory: false },
      { State_Abbr: 'AL', state_fips: '01', state_full: 'Alabama', is_territory: false },
    ],
    dimCounties: [{ county_fips_2022: '01001', State_Abbr: 'AL', county_name: 'Autauga County' }],
    timeseries: [
      { eavs_row_id: '2024|AK|0200000000|ALASKA|1', Year: 2024, State_Abbr: 'AK', FIPSCode: '0200000000', county_fips: '', Jurisdiction_Name: 'ALASKA', regist_tot: 500_000, turnout_tot: 300_000, mail_trans_tot: 100_000, mail_ret: 80_000, mail_count: 78_000, mail_rej_tot: 2000 },
      { eavs_row_id: '2024|AL|0100100000|AUTAUGA COUNTY|1', Year: 2024, State_Abbr: 'AL', FIPSCode: '0100100000', county_fips: '01001', Jurisdiction_Name: 'AUTAUGA COUNTY', regist_tot: 40_000, turnout_tot: 25_000, mail_trans_tot: 5000, mail_ret: 4000, mail_count: 3900, mail_rej_tot: 100 },
    ],
    mart2: [{ Year: 2024, State_Abbr: 'AL', county_fips_2022: '01001', eavs_mail_ret: 4000, eavs_mail_rej_tot: 100, eavs_mail_rejection_rate: 0.025 }],
    errataRows: [],
    ericTimeline: [],
  });
  const mailSpec = questionPageSpec(akStore, 'mail')!;
  assert.match(mailSpec.intro, /1 county with usable numbers, plus Alaska's statewide report/);
  assert.match(mailSpec.kpis[0]!.detail, /1 county with usable numbers, plus Alaska's statewide report/);
});

test('A5, B12, and /wife-lens: post-release supplement, mismatch arithmetic, AboutPage, MethodPage, SD summary, mail table key', async () => {
  // Post-release manual review diff + CSV + UnusualBox badge
  const diff = diffPostReleaseReviews(
    [{ Year: 2024, State_Abbr: 'NV', level: 'office', eavs_row_id: '2024|NV|32003|CLARK|1', question: 'remov_tot', evidence: 'Old note' }],
    [
      { Year: 2024, State_Abbr: 'NV', level: 'office', eavs_row_id: '2024|NV|32003|CLARK|1', question: 'remov_tot', number: 256_000, reason: 'checked_one_by_one', evidence: 'Updated Clark review.' },
      { Year: 2024, State_Abbr: 'NV', level: 'office', eavs_row_id: '2024|NV|32003|CLARK|1', question: 'remov_novote', number: 120_000, reason: 'checked_one_by_one', evidence: 'Second Clark review.' },
    ],
  );
  assert.equal(diff.length, 2);
  const csv = formatPostReleaseReviewsCsv(diff);
  assert.match(csv, /^Year,State_Abbr,level,eavs_row_id,question,number,reason,evidence/);
  assert.match(csv, /Updated Clark review/);

  const unusualHtml = render(React.createElement(UnusualBox, {
    year: 2024,
    data: {
      note: 'Two numbers are unusual.', counts: ['removed'], numbers: [], reasons: [], places: [], files: [],
      postReleaseReviews: { count: 2, jsonPath: '/api/post-release-reviews.json', csvPath: '/api/post-release-reviews.csv' },
    },
  }));
  assert.match(unusualHtml, /id="unusual-numbers"/);
  assert.match(unusualHtml, /On this page, 2 explanations are newer than the published list:/);
  assert.match(unusualHtml, /href="\/api\/post-release-reviews\.json"/);
  assert.match(unusualHtml, /href="\/api\/post-release-reviews\.csv"/);

  // Mismatch arithmetic shown verbatim on "Doesn't add up"
  const [badMailOffice] = readOffices(
    [{ eavs_row_id: '2024|OH|39001|X|1', Year: 2024, State_Abbr: 'OH', FIPSCode: '3900100000', county_fips: '39001', Jurisdiction_Name: 'Adams', regist_tot: 10_000, mail_ret: 8841, mail_count: 8855, mail_rej_tot: 10 }],
    new Map(), [],
  );
  const arith = mismatchArithmeticSentence('mail_rejection_rate', 2024, 'Adams County', [badMailOffice!]);
  assert.match(arith!, /8,841 returned mail ballots and 8,855 counted/);
  // Counts that are off by under 1% aren't why a rate is missing. Here the county gave more reasons than rejected ballots.
  assert.equal(mismatchArithmeticSentence('mail_rejection_rate', 2024, 'Butler County', [{ ...badMailOffice!, mailReturned: 2760, mailCounted: 2760, mailRejected: 7 }]), null);
  assert.match(mismatchArithmeticSentence('mail_rejection_rate', 2024, 'Butler County', [{ ...badMailOffice!, mailReturned: 2760, mailCounted: 2760, mailRejected: 28 }])!, /2,760 counted, and 28 rejected \(2,788 together\)/);

  // AboutPage honest definitions + list_does_not_balance epistemic signal
  const aboutSrc = fs.readFileSync(path.resolve(import.meta.dirname, '../client/pages/AboutPage.tsx'), 'utf8');
  assert.doesNotMatch(aboutSrc, /we found nothing that contradicts it/);
  assert.match(aboutSrc, /without enough outside proof to declare it wrong/);
  assert.equal(evidenceSignal({ reason: 'list_does_not_balance' })?.anchor, 'eavs_internal_ratio');

  // Active errata filters out the 2 superseded rows both in synthetic input and in live upstream_errata.csv
  const filtered = activeErrata([
    { erratum_id: 'IL_2024_FAR_BELOW_USUAL', state_abbr: 'IL', pipeline_handling: 'Kept as filed. Superseded by IL_2024_ROCKFORD_REMOVALS_TOO_LOW.' },
    { erratum_id: 'IL_2024_ROCKFORD_REMOVALS_TOO_LOW', state_abbr: 'IL', pipeline_handling: 'Kept as filed.' },
    { erratum_id: 'OH_2022_FAR_BELOW_USUAL', state_abbr: 'OH', pipeline_handling: 'Kept as filed. Superseded by OH_2022_HIGHLAND_NOTICES_ZERO.' },
    { erratum_id: 'OH_2022_HIGHLAND_NOTICES_ZERO', state_abbr: 'OH', pipeline_handling: 'Kept as filed.' },
  ]);
  assert.deepEqual(filtered.map((e) => e.erratum_id), ['IL_2024_ROCKFORD_REMOVALS_TOO_LOW', 'OH_2022_HIGHLAND_NOTICES_ZERO']);
  const liveErrata = loadErrata();
  const liveActive = activeErrata(liveErrata);
  assert.ok(liveActive.length <= liveErrata.length);
  assert.equal(liveActive.some((e) => e.erratum_id === 'IL_2024_FAR_BELOW_USUAL' || e.erratum_id === 'OH_2022_FAR_BELOW_USUAL'), false);

  // South Dakota stateSummary discloses 55 of 66 counties (78% of voters) instead of "no usable number"
  const sdIntro = stateSummary('South Dakota', 2024, [], new Set(), '', {
    answered: 'South Dakota answered 90 in every 100.',
    moreBallotsThanVoters: false,
    mailCoverage: { reportingCounties: 55, totalCounties: 66, voterCoverage: 0.78 },
  });
  assert.match(sdIntro, /55 of 66 counties reported usable numbers \(78% of voters\), below our 80% statewide threshold\./);
  assert.doesNotMatch(sdIntro, /We have no usable number of rejected mail ballots/);

  // Mail lifecycle panel: honest heading, 4-row key, no "understate lost votes"
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'GA', state_fips: '13', state_full: 'Georgia', is_territory: false }],
    dimCounties: [{ county_fips_2022: '13001', State_Abbr: 'GA', county_name: 'Appling County' }],
    errataRows: [], ericTimeline: [],
  });
  const [mailPanel] = await darkGoldMailPanels(store, async (alias) =>
    alias === 'mail-lifecycle-funnel-7state'
      ? [{ Year: 2026, election_id: '2026_general', State_Abbr: 'GA', county_fips_2022: '13001', mail_channel: 'electronic_accessible_other', stage_4_returned: 400, stage_7_counted: 396, stage_8_rejected_total: 4, funnel_identity_ok: true }]
      : [],
  );
  assert.equal(mailPanel!.heading, 'What do the states’ own files say about mail ballots?');
  assert.doesNotMatch(mailPanel!.note!, /understate lost votes/);
  assert.match(mailPanel!.note!, /Key: Hidden = hidden for privacy/);
  assert.match(mailPanel!.table!.rows[0]![5]!.text, /statutory subset, not all mail/);

  // MethodPage renders errata filter controls and post-release supplement badge
  const methodPayload: MethodPayload = {
    checkTest: { date: '2026-12-26', planted: '50', caught: '39' },
    stateFiles: { date: '2026-12-27', states: '12 states', first_year: '2004', last_year: '2024', compared: '17236', fit: '16696', reviewed_kept: '159', newly_marked: '381', retracted_to_clean: '94', blank_to_set: '52', reattributed_erratum_id: '65' },
    postReleaseReviews: { releaseId: 'r1', count: 2, jsonPath: '/api/post-release-reviews.json', csvPath: '/api/post-release-reviews.csv', rows: diff },
    catalogVersion: 'v1', activeReleaseId: 'r1', releaseManifestUrl: 'https://example.invalid/m.json',
    datasetCount: 1, layerCounts: [], datasets: [], errata: [], ericTimeline: [], measures: [],
    yearSpan: '2004–2024', latestYear: 2024, equipmentYear: 2024, waitYear: 2024,
    rules: { historyElections: 4, minYearCoverage: 0.8, minPatternChecks: 2, maxPlacesPerQuestion: 2, placeMinimums: { mailBallots: 100, registeredVoters: 1000, votesCast: 1000, pollingPlaces: 2 }, lowReportingPct: 80, minWaitAnswers: 10, minCases: 30, placesNow: 1, patternsNow: 1 },
  };
  const methodHtml = render(<MethodPage initialData={methodPayload} />);
  assert.match(methodHtml, /id="errata-filter-place"/);
  assert.match(methodHtml, /id="errata-filter-year"/);
  assert.match(methodHtml, /id="errata-filter-item"/);
  assert.match(methodHtml, /2 explanations are newer than the published list:/);
});

test('N3 & M6 findings: polling headline says "On average, polling places..." and ownPast excludes active-only mismatch years', () => {
  // Build 12 clean counties with 1 outlier on polling places AND 1 outlier on purge_rate with an incomparable 2012 active-only year.
  const fipsList = Array.from({ length: 12 }, (_, i) => `06${String(2 * i + 1).padStart(3, '0')}`);
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'CA', state_fips: '06', state_full: 'California', is_territory: false }],
    dimCounties: fipsList.map((f, i) => ({ county_fips_2022: f, State_Abbr: 'CA', county_name: i === 0 ? 'San Mateo County' : `County ${i}` })),
    timeseries: [
      // 2024: San Mateo reports total registered (active + inactive), 20% purge_rate vs peers 5%
      ...fipsList.map((f, i) => ({
        eavs_row_id: `2024|CA|${f}00000|C${i}|1`, Year: 2024, State_Abbr: 'CA', FIPSCode: `${f}00000`, county_fips: f,
        Jurisdiction_Name: i === 0 ? 'SAN MATEO COUNTY' : `COUNTY ${i}`,
        regist_tot: 100_000, regist_actv: 80_000, regist_inctv: 20_000,
        remov_tot: i === 0 ? 22_000 : 5000 + i * 100, turnout_tot: 70_000, turnout_ed: i === 0 ? 40_000 : 10_000 + i * 200, pollplace_ed_tot: 10, pworker_tot: i === 0 ? 50 : 500 + i * 10,
      })),
      // 2020: San Mateo reports total registered, 10% purge_rate (comparable!), and 1,500 voters/polling place
      { eavs_row_id: '2020|CA|0600100000|C0|1', Year: 2020, State_Abbr: 'CA', FIPSCode: '0600100000', county_fips: '06001', Jurisdiction_Name: 'SAN MATEO COUNTY', regist_tot: 100_000, regist_actv: 80_000, regist_inctv: 20_000, remov_tot: 10_000, turnout_tot: 70_000, turnout_ed: 15_000, pollplace_ed_tot: 10 },
      { eavs_row_id: '2016|CA|0600100000|C0|1', Year: 2016, State_Abbr: 'CA', FIPSCode: '0600100000', county_fips: '06001', Jurisdiction_Name: 'SAN MATEO COUNTY', regist_tot: 100_000, regist_actv: 80_000, regist_inctv: 20_000, remov_tot: 9000, turnout_tot: 70_000 },
      // 2012: San Mateo reports ACTIVE ONLY (regist_tot === regist_actv with 20,000 inactive) -> 35% inflated purge_rate MUST be excluded from ownPast!
      { eavs_row_id: '2012|CA|0600100000|C0|1', Year: 2012, State_Abbr: 'CA', FIPSCode: '0600100000', county_fips: '06001', Jurisdiction_Name: 'SAN MATEO COUNTY', regist_tot: 80_000, regist_actv: 80_000, regist_inctv: 20_000, remov_tot: 28_000, turnout_tot: 60_000 },
    ],
    mart3: [
      ...fipsList.map((f, i) => ({ Year: 2024, State_Abbr: 'CA', county_fips_2022: f, eavs_regist_tot: 100_000, eavs_remov_tot: i === 0 ? 22_000 : 5000 + i * 100, eavs_purge_rate_tot: i === 0 ? 0.22 : (5000 + i * 100) / 100_000, purge_vs_expected_churn_ratio: i === 0 ? 3.5 : 1.0 })),
      { Year: 2020, State_Abbr: 'CA', county_fips_2022: '06001', eavs_regist_tot: 100_000, eavs_remov_tot: 10_000, eavs_purge_rate_tot: 0.1 },
      { Year: 2016, State_Abbr: 'CA', county_fips_2022: '06001', eavs_regist_tot: 100_000, eavs_remov_tot: 9000, eavs_purge_rate_tot: 0.09 },
      { Year: 2012, State_Abbr: 'CA', county_fips_2022: '06001', eavs_regist_tot: 80_000, eavs_remov_tot: 28_000, eavs_purge_rate_tot: 0.35 },
    ],
    mart4: [
      ...fipsList.map((f, i) => ({
        Year: 2024, State_Abbr: 'CA', county_fips_2022: f,
        eavs_turnout_tot: 70_000, eavs_turnout_ed: i === 0 ? 40_000 : 10_000 + i * 200,
        eavs_pworker_tot: i === 0 ? 50 : 500 + i * 10,
        eavs_voters_per_pollworker: i === 0 ? 800 : (10_000 + i * 200) / (500 + i * 10),
      })),
      { Year: 2020, State_Abbr: 'CA', county_fips_2022: '06001', eavs_turnout_tot: 70_000, eavs_turnout_ed: 15_000 },
    ],
    pollShocks: fipsList.map((f) => ({ county_fips_2022: f, eavs_pollplace_ed_2020: 10, eavs_pollplace_ed_2024: 10 })),
    errataRows: [],
    ericTimeline: [],
  });
  const findings = buildFindings(store);
  const pollFinding = findings.find((f) => f.measureKey === 'voters_per_polling_place');
  assert.ok(pollFinding, 'San Mateo polling-place finding should build');
  assert.match(pollFinding.title, /^On average, polling places in /);
  assert.doesNotMatch(pollFinding.title, /^Each polling place/);
  const purgeFinding = findings.find((f) => f.measureKey === 'purge_rate');
  assert.ok(purgeFinding, 'San Mateo purge finding should build');
  const ownPastCheck = purgeFinding.checks.find((ch) => ch.id === 'own-past')!;
  assert.equal(ownPastCheck.agrees, true, '2012 active-only 35% must be excluded, so 22% is above 2016 and 2020');
  assert.doesNotMatch(ownPastCheck.source, /2012/);
  assert.equal(purgeFinding.wilsonCI, null, 'M10: purge_rate finding omits binomial Wilson CI');
});

test('R1 HIGH-1..4 & MEDIUM-5..9 & LOW-13 regressions', async () => {
  // HIGH-1: Butler KS (7 rejected, 12 late, 493 counted / 500 returned) blocked in buildTopicMailEssayInput & nationalMailComparison
  const butlerStore = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'KS', state_fips: '20', state_full: 'Kansas', is_territory: false },
      { State_Abbr: 'CO', state_fips: '08', state_full: 'Colorado', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '20015', State_Abbr: 'KS', county_name: 'Butler County' },
      { county_fips_2022: '20019', State_Abbr: 'KS', county_name: 'Chautauqua County' },
      { county_fips_2022: '08031', State_Abbr: 'CO', county_name: 'Denver County' },
    ],
    timeseries: [
      { eavs_row_id: '2024|KS|2001500000|BUTLER COUNTY|1', Year: 2024, State_Abbr: 'KS', FIPSCode: '2001500000', county_fips: '20015', Jurisdiction_Name: 'BUTLER COUNTY', regist_tot: 40_000, turnout_tot: 25_000, mail_trans_tot: 1000, mail_ret: 500, mail_count: 493, mail_rej_tot: 7 },
      { eavs_row_id: '2024|KS|2001900000|CHAUTAUQUA COUNTY|1', Year: 2024, State_Abbr: 'KS', FIPSCode: '2001900000', county_fips: '20019', Jurisdiction_Name: 'CHAUTAUQUA COUNTY', regist_tot: 5000, turnout_tot: 3000, mail_trans_tot: 1200, mail_ret: 1000, mail_count: 950, mail_rej_tot: 50 },
      { eavs_row_id: '2024|CO|0803100000|DENVER COUNTY|1', Year: 2024, State_Abbr: 'CO', FIPSCode: '0803100000', county_fips: '08031', Jurisdiction_Name: 'DENVER COUNTY', regist_tot: 400_000, turnout_tot: 300_000, mail_trans_tot: 350_000, mail_ret: 300_000, mail_count: 297_000, mail_rej_tot: 3000 },
    ],
    mart2: [
      { Year: 2024, State_Abbr: 'KS', county_fips_2022: '20015', eavs_mail_trans_tot: 1000, eavs_mail_ret: 500, eavs_mail_rej_tot: 7, eavs_mail_rej_late: 12, eavs_mail_rej_novotersign: 9, eavs_mail_rej_nomatchsign: 10, eavs_mail_return_rate: 500 / 1000, eavs_mail_rejection_rate: 7 / 500 },
      { Year: 2024, State_Abbr: 'KS', county_fips_2022: '20019', eavs_mail_trans_tot: 1200, eavs_mail_ret: 1000, eavs_mail_rej_tot: 50, eavs_mail_rej_late: 20, eavs_mail_rej_novotersign: 10, eavs_mail_rej_nomatchsign: 5, eavs_mail_return_rate: 1000 / 1200, eavs_mail_rejection_rate: 50 / 1000 },
      { Year: 2024, State_Abbr: 'CO', county_fips_2022: '08031', eavs_mail_trans_tot: 350_000, eavs_mail_ret: 300_000, eavs_mail_rej_tot: 3000, eavs_mail_rej_late: 1000, eavs_mail_rej_novotersign: 300, eavs_mail_rej_nomatchsign: 600, eavs_mail_return_rate: 300_000 / 350_000, eavs_mail_rejection_rate: 3000 / 300_000 },
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const butlerRec = butlerStore.countyYearMap.get('2024:20015')!;
  assert.equal(butlerRec.mailRejLate, null, 'HIGH-1: Butler KS reason > total scrubbed at store build');
  const essay = await buildTopicMailEssayInput(butlerStore, (async (alias: string) => {
    if (alias === 'usps-rto-county-exposure-2026') {
      return [
        { State_Abbr: 'KS', county_fips_2022: '20015', county_name: 'Butler County', res_weighted_dist_to_hub_miles: 25, rto_gt50mi_res_share: 0.1 },
        { State_Abbr: 'KS', county_fips_2022: '20019', county_name: 'Chautauqua County', res_weighted_dist_to_hub_miles: 40, rto_gt50mi_res_share: 0.2 },
      ];
    }
    return [];
  }) as any, async () => []);
  assert.ok(essay);
  const butlerRow = essay.counties.find((c) => c.countyFips === '20015')!;
  assert.equal(butlerRow.mailLateRejectedCount, null, 'HIGH-1: Butler KS late count must be withheld');
  assert.equal(butlerRow.mailSignatureRejectedCount, null, 'HIGH-1: Butler KS signature count must be withheld');
  assert.equal(butlerRow.lateRejectionRate, null);
  const chautauquaRow = essay.counties.find((c) => c.countyFips === '20019')!;
  assert.equal(chautauquaRow.mailLateRejectedCount, 20);
  const natCmp = nationalMailComparison(
    2024,
    butlerStore.countiesByYear.get(2024)!,
    new Map([['KS', false], ['CO', true]]),
  );
  assert.ok(natCmp);
  // Only Chautauqua (10/1000 = 0.01) contributes to KS unsignedRate, not Butler (9/500).
  assert.equal(natCmp.withoutFix.unsignedRate, 10 / 1000);

  // HIGH-2: Published row outside UNUSUAL_QUESTIONS is NOT badged _postRelease; mismatched/blanked row excluded
  const pubWithExtra = [
    { Year: 2024, State_Abbr: 'TX', level: 'office', eavs_row_id: '2024|TX|4800100000|ANDERSON COUNTY|1', question: 'confnotc_tot', evidence: 'Already published.' },
  ];
  const rawDoubtful = parseDoubtful([
    { Year: '2024', State_Abbr: 'TX', FIPSCode: '4800100000', Jurisdiction_Name: 'ANDERSON COUNTY', eavs_row_id: '2024|TX|4800100000|ANDERSON COUNTY|1', question: 'confnotc_tot', number: '900', unusual: 'Already published.' },
    { Year: '2024', State_Abbr: 'NV', FIPSCode: '3200300000', Jurisdiction_Name: 'CLARK COUNTY', eavs_row_id: '2024|NV|3200300000|CLARK COUNTY|1', question: 'confnotc_tot', number: '500', unusual: 'Mismatched count in survey.' },
    { Year: '2024', State_Abbr: 'NV', FIPSCode: '3200300000', Jurisdiction_Name: 'CLARK COUNTY', eavs_row_id: '2024|NV|3200300000|CLARK COUNTY|1', question: 'remov_tot', number: '250000', unusual: 'Post-release manual review.' },
  ]);
  const verified = matchingNotes(
    rawDoubtful,
    [
      { Year: 2024, State_Abbr: 'TX', FIPSCode: '4800100000', Jurisdiction_Name: 'ANDERSON COUNTY', eavs_row_id: '2024|TX|4800100000|ANDERSON COUNTY|1', confnotc_tot: 900 },
      { Year: 2024, State_Abbr: 'NV', FIPSCode: '3200300000', Jurisdiction_Name: 'CLARK COUNTY', eavs_row_id: '2024|NV|3200300000|CLARK COUNTY|1', confnotc_tot: 123 },
    ],
    [],
  );
  assert.equal(verified.some((v) => v.question === 'confnotc_tot' && v.State_Abbr === 'NV'), false, 'HIGH-2: mismatched row dropped by matchingNotes');
  const keys = await loadPostReleaseReviewKeys((async () => pubWithExtra) as any, async () => verified);
  assert.equal(keys.has('2024|TX|office|2024|TX|4800100000|ANDERSON COUNTY|1|confnotc_tot'), false, 'HIGH-2: already-published row outside UNUSUAL_QUESTIONS is NOT post-release');
  assert.equal(keys.has('2024|NV|office|2024|NV|3200300000|CLARK COUNTY|1|remov_tot'), true, 'HIGH-2: genuine post-release review IS flagged');
  const payload = await buildPostReleaseReviewsPayload(
    (async () => pubWithExtra) as any,
    () => [
      { Year: '2024', State_Abbr: 'NV', FIPSCode: '3200300000', Jurisdiction_Name: 'CLARK COUNTY', eavs_row_id: '2024|NV|3200300000|CLARK COUNTY|1', question: 'remov_tot', number: '250000', unusual: 'Post-release manual review.' },
    ],
  );
  assert.equal(payload.count, 1);

  // HIGH-3: Dominant flagged county (>20% of state voters) triggers coverage qualification ("too few voters remain")
  const states = ['CA', 'TX', 'FL', 'NY', 'PA', 'OH', 'IL', 'GA', 'NC', 'MI', 'VA', 'WA'];
  const domStore = buildCoreStoreFromTables({
    dimStates: states.map((abbr, i) => ({ State_Abbr: abbr, state_fips: String(i + 1).padStart(2, '0'), state_full: abbr, is_territory: false })),
    dimCounties: [
      { county_fips_2022: '01037', State_Abbr: 'CA', county_name: 'Los Angeles County' },
      { county_fips_2022: '01073', State_Abbr: 'CA', county_name: 'San Diego County' },
    ],
    timeseries: [
      // Dominant county: 3M of 10M (30% > 15% hole & drops remaining coverage to 70% < 80%)
      { eavs_row_id: '2024|CA|0603700000|LOS ANGELES COUNTY|1', Year: 2024, State_Abbr: 'CA', FIPSCode: '0603700000', county_fips: '01037', Jurisdiction_Name: 'LOS ANGELES COUNTY', regist_tot: 3_000_000, retrn_tot: 20_000, rej_tot: 3000 },
      // Remaining county: 7M of 10M (also 10% -> even though rest is high, coverage drops < 80%!)
      { eavs_row_id: '2024|CA|0607300000|SAN DIEGO COUNTY|1', Year: 2024, State_Abbr: 'CA', FIPSCode: '0607300000', county_fips: '01073', Jurisdiction_Name: 'SAN DIEGO COUNTY', regist_tot: 7_000_000, retrn_tot: 10_000, rej_tot: 1000 },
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
  const domMetric = computeStateMetric(domStore, 'CA', 2024, 'uocava_rejection_rate');
  const domLine: StateMeasureCompare = {
    key: 'uocava_rejection_rate', topicSlug: 'votes', label: 'Military and overseas ballots rejected', source: 'EAVS', unit: 'percent',
    value: domMetric.value, formattedValue: '13.3%', peerMedian: 0.0425, peerP25: 0.038, peerP75: 0.047, formattedPeerMedian: '4.25%',
    status: 'higher', statusLabel: 'Higher than most', plainSentence: 'About 13 in every 100 returned ballots were rejected.',
    numerator: domMetric.numerator, denominator: domMetric.denominator, wilsonCI: null, zScore: 8.0,
  };
  const domUnusual = indexUnusual([
    { Year: 2024, level: 'office', eavs_row_id: '2024|CA|0603700000|LOS ANGELES COUNTY|1', State_Abbr: 'CA', place_id: '06037', question: 'rej_tot', number: 3000, lowest_other: 100, highest_other: 200, other_surveys: 4, reason: 'far_from_other_surveys', evidence: 'Far above prior surveys.' },
  ]);
  const domSens = stateUnusualSensitivity(domStore, 'CA', 2024, 'uocava_rejection_rate', domLine, domUnusual);
  assert.ok(domSens?.flips, 'HIGH-3: dropping a 30% county fails 80%/15% gate and flips comparison');
  assert.equal(domSens.withoutFormatted, null);
  assert.match(domSens.note, /too few voters remain to keep a statewide comparison/);

  // LOW-13: buildStateTileMap reflects stateUnusualSensitivity (CA is not shaded level 4)
  const sensitiveStates = addStateSensitiveUnusual(domStore, 'uocava_rejection_rate', 2024, domUnusual, new Set());
  assert.ok(sensitiveStates.has('CA'));
  const tileMap = buildStateTileMap(domStore, 2024, 'uocava_rejection_rate', sensitiveStates);
  const caTile = tileMap.states.find((s) => s.stateAbbr === 'CA')!;
  assert.equal(caTile.level, 0, 'LOW-13: sensitive state must not be shaded level 4');
  assert.equal(caTile.statusLabel, UNUSUAL);
  assert.equal(caTile.usesUnusual, true);

  // HIGH-4: ExplorePage never shows "Likely range" for non-subset percent measures; active-voter labels are unit-aware
  const exploreSrc = fs.readFileSync(path.join(process.cwd(), 'src/client/pages/ExplorePage.tsx'), 'utf8');
  assert.doesNotMatch(exploreSrc, /measureUnit === 'percent'/);
  const activeMeasures: StateMeasureCompare[] = [
    { key: 'spending_per_voter', topicSlug: 'money', label: 'Spending', source: 'Budgets', unit: 'dollars', value: 42, formattedValue: '$42.00', peerMedian: 40, peerP25: 30, peerP75: 50, formattedPeerMedian: '$40.00', status: 'typical', statusLabel: 'Typical', plainSentence: 'Spent $42.00 per active registered voter.', numerator: 4200, denominator: 100, wilsonCI: null, zScore: 0.1, activeOnly: true },
    { key: 'dropboxes_per_100k', topicSlug: 'mail-voting', label: 'Drop boxes', source: 'EAVS', unit: 'per100k', value: 12, formattedValue: '12.0 per 100,000', peerMedian: 10, peerP25: 5, peerP75: 15, formattedPeerMedian: '10.0', status: 'typical', statusLabel: 'Typical', plainSentence: '12 drop boxes per 100,000 active voters.', numerator: 12, denominator: 100_000, wilsonCI: null, zScore: 0.2, activeOnly: true },
  ];
  const measureHtml = render(<MeasureList measures={activeMeasures} showNumbers={false} typicalLabel="Typical" view={{ level: 'county', state: 'CA', year: 2024 }} />);
  assert.match(measureHtml, /per active registered voter/);
  assert.match(measureHtml, /12\.0 per 100,000<[^>]*>active voters</);
  assert.doesNotMatch(measureHtml, /\$42\.00[\s\S]*of active registered voters/);
  const cmpHtml = render(
    <CompareTable
      places={[{ id: '06001', name: 'Alameda', to: '/places/ca/06001', year: 2024, comparedWith: 'similar counties', measures: activeMeasures, turnouts: [] }]}
      groups={[{ topic: null, rows: [['spending_per_voter', 'Spending'], ['dropboxes_per_100k', 'Drop boxes']] }]}
      sort={null}
      onSort={() => {}}
      onRemove={() => {}}
      year={2024}
    />,
  );
  assert.match(cmpHtml, /per active registered voter/);
  assert.match(cmpHtml, /12\.0 per 100,000<\/span><[^>]*>active voters</);
  assert.doesNotMatch(cmpHtml, /of active registered voters/);

  // MEDIUM-5: KPI "Arrived too late" and chart bar share exact same denominator even when one eligible county omits `late`
  const parityRows = [
    { Year: 2024, State_Abbr: 'KS', county_fips: '20019', mail_trans_tot: 1200, mail_ret: 1000, mail_count: 950, mail_rej_tot: 50, mail_rej_late: 30, mail_rej_novotersign: 10 },
    { Year: 2024, State_Abbr: 'KS', county_fips: '20021', mail_trans_tot: 600, mail_ret: 500, mail_count: 480, mail_rej_tot: 20, mail_rej_late: null, mail_rej_novotersign: 10 },
  ];
  const parityStore = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'KS', state_fips: '20', state_full: 'Kansas', is_territory: false }],
    dimCounties: [
      { county_fips_2022: '20019', State_Abbr: 'KS', county_name: 'Chautauqua County' },
      { county_fips_2022: '20021', State_Abbr: 'KS', county_name: 'Cherokee County' },
    ],
    timeseries: parityRows.map((r) => ({
      ...r, eavs_row_id: `2024|KS|${r.county_fips}00000|C|1`, FIPSCode: `${r.county_fips}00000`,
      Jurisdiction_Name: `County ${r.county_fips}`, regist_tot: 10_000, turnout_tot: 6000,
    })),
    mart2: parityRows.map((r) => ({
      Year: 2024, State_Abbr: 'KS', county_fips_2022: r.county_fips,
      eavs_mail_trans_tot: r.mail_trans_tot, eavs_mail_ret: r.mail_ret, eavs_mail_rej_tot: r.mail_rej_tot,
      eavs_mail_rej_late: r.mail_rej_late, eavs_mail_rejection_rate: r.mail_rej_tot / r.mail_ret,
    })),
    mailReasonRows: parityRows,
    errataRows: [],
    ericTimeline: [],
  });
  const pTotals = nationalTotals(parityStore);
  const pChart = mailReasonShares(parityStore.countiesByYear.get(2024)!);
  assert.equal(pTotals.late.numerator, 30);
  assert.equal(pTotals.late.denominator, 70);
  assert.equal(pChart.find((b) => b.label === 'Arrived too late')?.value, 30 / 70);

  // MEDIUM-6: unique UnusualBox id, no #county-grid-heading when hasCountyGrid=false, "town-by-town" for few_towns
  const uBoxHtml = render(
    <UnusualBox id="unusual-state-numbers" data={{ note: 'Note.', counts: [], numbers: [], reasons: [], places: [], files: [] }} year={2024} />,
  );
  assert.match(uBoxHtml, /id="unusual-state-numbers"/);
  const dcMeasure: StateMeasureCompare = {
    key: 'mail_rejection_rate', topicSlug: 'mail-voting', label: 'Mail', source: 'EAVS', unit: 'percent',
    value: null, formattedValue: 'No number', peerMedian: null, peerP25: null, peerP75: null, formattedPeerMedian: '—',
    status: 'not_reported', statusLabel: 'No number', plainSentence: 'Missing.', missing: 'few_counties',
    numerator: null, denominator: null, wilsonCI: null, zScore: null,
  };
  assert.doesNotMatch(
    render(<MeasureList measures={[dcMeasure]} showNumbers={false} typicalLabel="Typical" view={{ level: 'state', year: 2024 }} hasCountyGrid={false} />),
    /#county-grid-heading/,
  );
  assert.match(
    render(<MeasureList measures={[{ ...dcMeasure, missing: 'few_towns' }]} showNumbers={false} typicalLabel="Typical" view={{ level: 'state', year: 2024 }} hasCountyGrid={true} />),
    /See town-by-town numbers below/,
  );

  // MEDIUM-8: prov_tot = 0 parity and town-level prov_rej > prov_tot rejection
  assert.equal(provisionalOutcomes({ provisionalCast: 0, provisionalCounted: 0, provisionalRejected: 3 }), null);
  assert.equal(whyUnusable({ ballots: 1000, provisionalCast: 0, provisionalCounted: 0, provisionalRejected: 3 }, 'provisional_rejection_per_1k'), 'mismatch');
  assert.equal(provisionalOutcomes({ provisionalCast: 0, provisionalCounted: 10, provisionalRejected: 3 }), 13);
  assert.equal(whyUnusable({ ballots: 1000, provisionalCast: 0, provisionalCounted: 10, provisionalRejected: 3 }, 'provisional_rejection_per_1k'), null);
  const badTown: VcuJurisdictionRow = {
    year: 2024, stateAbbr: 'WI', canonicalGeoId: 'WI_5500100001', jurisdictionName: 'Bad Town',
    countyFips: '55001', vcuAdminGrain: 'municipality', isMultiCountyVcu: false,
    registeredVoters: 1000, turnoutTotal: 500, mailTrans: null, mailRet: null, mailRej: null,
    mailRejectionRate: null, mailReturnRate: null, purgeRate: null, nonvotingRemovalRate: null,
    votersPerPollworker: null, pollWorkers: null, provTot: 4, provRej: 9, provRejPer1k: null,
    heldBack: null, smallNSuppressedFlag: false, pworkerStatutoryFloorFlag: false, pollWorkersMissing: null,
  };
  assert.equal(townCounts(badTown).provisionalCast, 4);
  finishTown(badTown, {});
  assert.equal(badTown.provRejPer1k, null, 'MEDIUM-8: town with prov_rej > prov_tot must have null provRejPer1k');

  // LOW-13: Kansas City MO (2938000000 -> 29095) errata bridge
  assert.equal(
    erratumMatchesPlace(
      { state_abbr: 'MO', scope: 'jurisdiction', places: '2938000000', years: '2024', affected_columns: 'mail_rej_tot' },
      { stateAbbr: 'MO', fips: '29095', year: 2024, measureKey: 'mail_rejection_rate' },
    ),
    true,
  );
});

test('R2 FINDING 1..5 regressions: 0-rejection counties, full-reason scrubbing, topic/explore map sensitivity, post-release parity, nits', async () => {
  // FINDING 1 (Blocker): clean 0-rejection county stays included in CountyLookup, DeadlineComparison, and unsignedRate
  const zeroStore = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'KS', state_fips: '20', state_full: 'Kansas', is_territory: false },
      { State_Abbr: 'CO', state_fips: '08', state_full: 'Colorado', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '20019', State_Abbr: 'KS', county_name: 'Chautauqua County' },
      { county_fips_2022: '20021', State_Abbr: 'KS', county_name: 'Cherokee County' },
      { county_fips_2022: '08031', State_Abbr: 'CO', county_name: 'Denver County' },
    ],
    timeseries: [
      // Clean 0-rejection county: 500 returned, 500 counted, 0 rejected, 0 late/unsigned/mismatch
      { eavs_row_id: '2024|KS|2002100000|CHEROKEE COUNTY|1', Year: 2024, State_Abbr: 'KS', FIPSCode: '2002100000', county_fips: '20021', Jurisdiction_Name: 'CHEROKEE COUNTY', regist_tot: 8000, turnout_tot: 5000, mail_trans_tot: 600, mail_ret: 500, mail_count: 500, mail_rej_tot: 0 },
      { eavs_row_id: '2024|KS|2001900000|CHAUTAUQUA COUNTY|1', Year: 2024, State_Abbr: 'KS', FIPSCode: '2001900000', county_fips: '20019', Jurisdiction_Name: 'CHAUTAUQUA COUNTY', regist_tot: 5000, turnout_tot: 3000, mail_trans_tot: 1200, mail_ret: 1000, mail_count: 950, mail_rej_tot: 50 },
      { eavs_row_id: '2024|CO|0803100000|DENVER COUNTY|1', Year: 2024, State_Abbr: 'CO', FIPSCode: '0803100000', county_fips: '08031', Jurisdiction_Name: 'DENVER COUNTY', regist_tot: 400_000, turnout_tot: 300_000, mail_trans_tot: 350_000, mail_ret: 300_000, mail_count: 297_000, mail_rej_tot: 3000 },
    ],
    mart2: [
      { Year: 2024, State_Abbr: 'KS', county_fips_2022: '20021', eavs_mail_trans_tot: 600, eavs_mail_ret: 500, eavs_mail_rej_tot: 0, eavs_mail_rej_late: 0, eavs_mail_rej_novotersign: 0, eavs_mail_rej_nomatchsign: 0, eavs_mail_return_rate: 500 / 600, eavs_mail_rejection_rate: 0 },
      { Year: 2024, State_Abbr: 'KS', county_fips_2022: '20019', eavs_mail_trans_tot: 1200, eavs_mail_ret: 1000, eavs_mail_rej_tot: 50, eavs_mail_rej_late: 20, eavs_mail_rej_novotersign: 15, eavs_mail_rej_nomatchsign: 5, eavs_mail_return_rate: 1000 / 1200, eavs_mail_rejection_rate: 50 / 1000 },
      { Year: 2024, State_Abbr: 'CO', county_fips_2022: '08031', eavs_mail_trans_tot: 350_000, eavs_mail_ret: 300_000, eavs_mail_rej_tot: 3000, eavs_mail_rej_late: 1000, eavs_mail_rej_novotersign: 300, eavs_mail_rej_nomatchsign: 600, eavs_mail_return_rate: 300_000 / 350_000, eavs_mail_rejection_rate: 3000 / 300_000 },
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const zeroEssay = await buildTopicMailEssayInput(
    zeroStore,
    (async (a: string) =>
      a === 'usps-rto-county-exposure-2026'
        ? [
            { State_Abbr: 'KS', county_fips_2022: '20021', county_name: 'Cherokee County', res_weighted_dist_to_hub_miles: 20, rto_gt50mi_res_share: 0.1 },
            { State_Abbr: 'KS', county_fips_2022: '20019', county_name: 'Chautauqua County', res_weighted_dist_to_hub_miles: 40, rto_gt50mi_res_share: 0.2 },
          ]
        : []) as any,
    async () => [],
  );
  assert.ok(zeroEssay);
  const zeroCounty = zeroEssay.counties.find((c) => c.countyFips === '20021')!;
  assert.equal(zeroCounty.mailLateRejectedCount, 0, 'FINDING 1: clean 0-rejection county retains 0 late count');
  assert.equal(zeroCounty.mailSignatureRejectedCount, 0, 'FINDING 1: clean 0-rejection county retains 0 signature count');
  assert.equal(zeroCounty.lateRejectionRate, 0);
  const zeroNat = nationalMailComparison(2024, zeroStore.countiesByYear.get(2024)!, new Map([['KS', false], ['CO', true]]));
  assert.ok(zeroNat);
  // Both Cherokee (0/500) and Chautauqua (15/1000) contribute -> 15 / 1500 = 0.01 (not biased up to 15/1000 = 0.015!).
  assert.equal(zeroNat.withoutFix.unsignedRate, 15 / 1500);

  // FINDING 2 (Warning): non-mart2 full-reason sum > mail_rej_tot scrubs mart2 reason columns too
  const scrubbedStore = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'KS', state_fips: '20', state_full: 'Kansas', is_territory: false }],
    dimCounties: [{ county_fips_2022: '20019', State_Abbr: 'KS', county_name: 'Chautauqua County' }],
    timeseries: [
      { eavs_row_id: '2024|KS|2001900000|CHAUTAUQUA COUNTY|1', Year: 2024, State_Abbr: 'KS', FIPSCode: '2001900000', county_fips: '20019', Jurisdiction_Name: 'CHAUTAUQUA COUNTY', regist_tot: 5000, turnout_tot: 3000, mail_trans_tot: 1200, mail_ret: 1000, mail_count: 950, mail_rej_tot: 50 },
    ],
    mart2: [
      { Year: 2024, State_Abbr: 'KS', county_fips_2022: '20019', eavs_mail_trans_tot: 1200, eavs_mail_ret: 1000, eavs_mail_rej_tot: 50, eavs_mail_rej_late: 10, eavs_mail_rej_novotersign: 5, eavs_mail_rej_nomatchsign: 5, eavs_mail_return_rate: 1000 / 1200, eavs_mail_rejection_rate: 50 / 1000 },
    ],
    mailReasonRows: [
      // mart2's 3 columns sum to 20 <= 50, but full reasons add mail_rej_oth1=40 -> 60 > 50!
      { Year: 2024, State_Abbr: 'KS', county_fips: '20019', mail_trans_tot: 1200, mail_ret: 1000, mail_count: 950, mail_rej_tot: 50, mail_rej_late: 10, mail_rej_novotersign: 5, mail_rej_nomatchsign: 5, mail_rej_oth1: 40, mail_rej_oth1_str: 'Other' },
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const scrubbedRec = scrubbedStore.countyYearMap.get('2024:20019')!;
  assert.equal(scrubbedRec.mailRejReasons, null);
  assert.equal(scrubbedRec.mailRejLate, null, 'FINDING 2: full-reason overflow must scrub mart2 late count');
  assert.equal(scrubbedRec.mailRejNoSig, null);
  assert.equal(scrubbedRec.mailRejMismatch, null);

  // FINDING 3 (Warning): buildTopicDetail (with >= MIN_PEERS states so tileMap is non-null) & exploreData (county level)
  const expCounty = exploreData(zeroStore, { measure: 'mail_rejection_rate', level: 'county', year: 2024 }, new Set(), new Set(['KS']));
  const ksTile = expCounty.stateMap.find((s) => s.stateAbbr === 'KS')!;
  assert.equal(ksTile.level, 0, 'FINDING 3: county-level explore stateMap respects stateUnusual');
  assert.equal(ksTile.statusLabel, UNUSUAL);
  const mapWithUnusual = buildStateTileMap(zeroStore, 2024, 'mail_rejection_rate', new Set(['KS']));
  assert.equal(mapWithUnusual.legend.at(-1)?.label, 'No usable number or unusual', 'FINDING 5d: legend distinguishes unusual');
  const tenStates = ['CA', 'CO', 'FL', 'GA', 'IL', 'KS', 'MI', 'NC', 'OH', 'TX'];
  const topicMapStore = buildCoreStoreFromTables({
    dimStates: tenStates.map((abbr, i) => ({ State_Abbr: abbr, state_fips: String(i + 1).padStart(2, '0'), state_full: abbr, is_territory: false })),
    dimCounties: tenStates.map((abbr, i) => ({ county_fips_2022: `${String(i + 1).padStart(2, '0')}001`, State_Abbr: abbr, county_name: `County ${abbr}` })),
    timeseries: tenStates.map((abbr, i) => ({
      eavs_row_id: `2024|${abbr}|${String(i + 1).padStart(2, '0')}00100000|COUNTY ${abbr}|1`,
      Year: 2024, State_Abbr: abbr, FIPSCode: `${String(i + 1).padStart(2, '0')}00100000`,
      county_fips: `${String(i + 1).padStart(2, '0')}001`, Jurisdiction_Name: `COUNTY ${abbr}`,
      regist_tot: 100_000, turnout_tot: 70_000, mail_trans_tot: 10_000, mail_ret: 8000, mail_count: 7600 - i * 20, mail_rej_tot: 100 + i * 20,
    })),
    errataRows: [],
    ericTimeline: [],
  });
  const topicPage = await buildTopicDetail(topicMapStore, 'mail-voting', async () => new Set(['TX']));
  assert.ok(topicPage?.tileMap, 'R3: buildTopicDetail with 10 reporting states must produce a non-null tileMap');
  const txTopicTile = topicPage.tileMap.states.find((s) => s.stateAbbr === 'TX')!;
  assert.equal(txTopicTile.level, 0);
  assert.equal(txTopicTile.statusLabel, UNUSUAL);
  assert.equal(topicPage.tileMap.legend.at(-1)?.label, 'No usable number or unusual');

  // FINDING 4 & R3 Blocker: diffPostReleaseReviews skips number-mismatch rows; matchingNotes applies row-only blanking to office rows
  const notes = parseDoubtful([
    { Year: '2024', State_Abbr: 'NV', FIPSCode: '3200300000', Jurisdiction_Name: 'CLARK COUNTY', eavs_row_id: '2024|NV|3200300000|CLARK COUNTY|1', question: 'remov_tot', number: '250000', unusual: 'Updated note.' },
    { Year: '2024', State_Abbr: 'NV', FIPSCode: '3200300000', Jurisdiction_Name: 'CLARK COUNTY', eavs_row_id: '2024|NV|3200300000|CLARK COUNTY|1', question: 'confnotc_tot', number: '9000', unusual: 'Needs-survey note.' },
  ]);
  const clarkSurvey = [{ Year: 2024, State_Abbr: 'NV', FIPSCode: '3200300000', Jurisdiction_Name: 'CLARK COUNTY', eavs_row_id: '2024|NV|3200300000|CLARK COUNTY|1', confnotc_tot: 9000 }];
  const skippedMismatch = diffPostReleaseReviews(
    [{ Year: 2024, State_Abbr: 'NV', level: 'office', eavs_row_id: '2024|NV|3200300000|CLARK COUNTY|1', question: 'remov_tot', number: 123456, evidence: 'Old note.' }],
    [notes[0]!],
  );
  assert.equal(skippedMismatch.length, 0, 'FINDING 4: mismatched published number skipped like mergeDoubtful');
  // state_total / county_total blanks from another office must NOT drop an unblanked office review (R3 Blocker).
  const keptDespiteTotalBlanks = matchingNotes(notes, clarkSurvey, [
    { Year: '2024', State_Abbr: 'NV', level: 'state_total', canonical_geo_id: 'NV', action: 'blank', columns: 'remov_tot;confnotc_tot' },
    { Year: '2024', State_Abbr: 'NV', level: 'county_total', canonical_geo_id: '32003', action: 'blank', columns: 'remov_tot;confnotc_tot' },
  ]);
  assert.equal(keptDespiteTotalBlanks.length, 2, 'R3: state_total and county_total blanks must NOT drop office-level reviews');
  // Matching level='row' blanks DO drop both COUNT_OF and needsSurvey office rows.
  const droppedByRowBlank = matchingNotes(notes, clarkSurvey, [
    { Year: '2024', State_Abbr: 'NV', level: 'row', FIPSCode: '3200300000', Jurisdiction_Name: 'CLARK COUNTY', action: 'blank', columns: 'remov_tot;confnotc_tot' },
  ]);
  assert.equal(droppedByRowBlank.length, 0, 'FINDING 4: matching level=row blank drops both COUNT_OF and needsSurvey office rows');

  // FINDING 5 (Nits): placeNotes unique IDs, MeasureList #unusual-state-numbers link, townCounts provisionalCounted
  const notesHtml = placeNotes({
    year: 2024,
    stateName: 'California',
    unusualTotal: { note: 'State total note.', counts: [], numbers: [], reasons: [], places: [], files: [] },
    unusual: { note: 'Office note.', counts: [], numbers: [], reasons: [], places: [{ name: 'Santa Clara County', path: null, numbers: '1,200' }], files: [] },
  });
  assert.match(notesHtml, /id="unusual-state-numbers"/);
  assert.match(notesHtml, /id="unusual-numbers"/);
  const stateMeasureWithTotal: StateMeasureCompare = {
    key: 'purge_rate', topicSlug: 'voter-rolls', label: 'Taken off the voter list', source: 'EAVS', unit: 'percent',
    value: 0.2, formattedValue: '20%', peerMedian: 0.08, peerP25: 0.05, peerP75: 0.11, formattedPeerMedian: '8%',
    status: 'no_comparison', statusLabel: UNUSUAL, plainSentence: 'Based on an unusual total. See why.',
    numerator: 200, denominator: 1000, wilsonCI: null, zScore: 3, usesUnusual: true,
  };
  const stateListHtml = render(
    <MeasureList
      measures={[stateMeasureWithTotal]}
      showNumbers={false}
      typicalLabel="Typical state"
      view={{ level: 'state', year: 2024 }}
      hasStateUnusualTotal={true}
    />,
  );
  assert.match(stateListHtml, /href="#unusual-state-numbers"/);
  const townWithOutcomes: VcuJurisdictionRow = {
    year: 2024, stateAbbr: 'WI', canonicalGeoId: 'WI_5500100002', jurisdictionName: 'Good Town',
    countyFips: '55001', vcuAdminGrain: 'municipality', isMultiCountyVcu: false,
    registeredVoters: 1000, turnoutTotal: 500, mailTrans: null, mailRet: null, mailRej: null,
    mailRejectionRate: null, mailReturnRate: null, purgeRate: null, nonvotingRemovalRate: null,
    votersPerPollworker: null, pollWorkers: null, provTot: 0, provCounted: 10, provRej: 3, provRejPer1k: null,
    heldBack: null, smallNSuppressedFlag: false, pworkerStatutoryFloorFlag: false, pollWorkersMissing: null,
  };
  assert.equal(townCounts(townWithOutcomes).provisionalCounted, 10);
  finishTown(townWithOutcomes, {});
  assert.equal(townWithOutcomes.provRejPer1k, (3 / 500) * 1000, 'FINDING 5c: town prov_tot=0 with provCounted=10 matches offices.ts parity');
});
