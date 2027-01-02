/**
 * Unit & SSR tests for mounted topic essays, Vendor Ledger, and ZipPage CountyBroadsheet (`dd-nw0l` / `dd-fiqc`):
 * - `buildTopicMailEssayInput` (`law-in-force-elections` postmark/receipt alignment + `store.lawEvents` `policy`/`value` fallback + ZIP prefix enrichment + NC 2024 alignment)
 * - `buildTopicVoterRollEssayInput` (`corrections.csv` blanking, strict paired `regist_tot`/`confnotc_tot` denominators, impossible county exclusion from state unreturned totals)
 * - `buildTopicVendorLedgerPayload` (strict Cash-vs-Ceiling separation, Dominion pre/post-Oct 2025 rebrand separation, grant EIN links, verified court URLs without broken non-CourtListener entity links)
 * - SSR mount checks on `TopicPage` (`/topics/mail-voting`, `/topics/voter-rolls`, `/topics/money`) and `ZipPage` (multi-district disclosure)
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import type { ZipLookup } from '../client/api.js';
import { TopicPage } from '../client/pages/TopicPage.js';
import { ZipPage } from '../client/pages/ZipPage.js';
import type { DdkCatalogState } from './catalog.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { BANNED_ESSAY_JARGON_RE, buildAct1MailEssay, buildAct2VoterRollEssay, lookupZipMailExposure, withoutCounties } from './mail-roll-essay.js';
import { unansweredNotices } from './notice-pairs.js';
import {
  buildTopicMailEssayInput,
  buildTopicVendorLedgerPayload,
  buildTopicVoterRollEssayInput,
} from './topic-essays.js';
import { buildVendorLedger } from './county-press-kit.js';
import { indexRepeats } from './repeat-ballots.js';
import { MailEssayAct1 } from '../client/components/MailVoterRollEssay.js';
import { VendorLedger } from '../client/components/CountyPressKit.js';
import type { MoneyTables } from './topic-panels.js';
import type { TopicDetailResponse } from './types.js';

function emptyCatalog(): DdkCatalogState {
  return {
    fetchedAt: Date.now(),
    catalogVersion: 'test-v1',
    activeReleaseId: 'test-release-1',
    releaseManifestUrl: 'https://dad.spicygov.ai/release.manifest.json',
    datasets: [],
    tableMap: new Map(),
  };
}

function makeTestStore() {
  return buildCoreStoreFromTables({
    catalog: emptyCatalog(),
    dimStates: [
      { State_Abbr: 'NC', state_fips: '37', state_full: 'North Carolina', is_territory: false },
      { State_Abbr: 'CA', state_fips: '06', state_full: 'California', is_territory: false },
      { State_Abbr: 'OH', state_fips: '39', state_full: 'Ohio', is_territory: false },
      { State_Abbr: 'FL', state_fips: '12', state_full: 'Florida', is_territory: false },
      { State_Abbr: 'CO', state_fips: '08', state_full: 'Colorado', is_territory: false },
      { State_Abbr: 'NY', state_fips: '36', state_full: 'New York', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '37183', State_Abbr: 'NC', county_name: 'Wake County' },
      { county_fips_2022: '06037', State_Abbr: 'CA', county_name: 'Los Angeles County' },
      { county_fips_2022: '39113', State_Abbr: 'OH', county_name: 'Montgomery County' },
      { county_fips_2022: '12011', State_Abbr: 'FL', county_name: 'Broward County' },
    ],
    errataRows: [],
    ericTimeline: [
      { state_abbr: 'OH', join_date: '2016-01-01', exit_effective_date: '2023-03-17', exit_announced_date: '2023-03-17' },
      { state_abbr: 'FL', join_date: '2020-01-01', exit_effective_date: '2023-03-06', exit_announced_date: '2023-03-06' },
      { state_abbr: 'CO', join_date: '2012-01-01', exit_effective_date: '', exit_announced_date: '' },
    ],
    lawEvents: [
      // Real live schema uses `policy` and `value` (never `policy_key` / `policy_value`)
      { State_Abbr: 'CA', policy: 'mail_receipt_deadline', value: 'postmark_grace', effective_date: '2020-01-01', end_date: null },
      // Future 2026 change must NOT override 2024 deadline rule
      { State_Abbr: 'OH', policy: 'mail_receipt_deadline', value: 'postmark_grace', effective_date: '2020-01-01', end_date: '2026-03-20' },
      { State_Abbr: 'OH', policy: 'mail_receipt_deadline', value: 'election_day', effective_date: '2026-03-20', end_date: null },
    ],
    purcellCases: [
      {
        case_uid: 'courtlistener:987654',
        case_name: 'Civic Voters v. State Election Funding Board',
        court_name: 'U.S. District Court',
        topics: 'private grant funding election',
      },
      {
        case_uid: 'healthy_elections_2020:276:138',
        case_name: 'Wisconsin Voters Alliance v. Racine',
        court_name: 'S. Ct.',
        topics: 'private grant funding election',
        source_url: 'https://healthyelections-case-tracker.stanford.edu/',
      },
      // Duplicate case title should deduplicate cleanly
      {
        case_uid: 'healthy_elections_2020:276:154',
        case_name: 'Wisconsin Voters Alliance v. Racine',
        court_name: '7th Cir.',
        topics: 'private grant funding election',
        source_url: 'https://healthyelections-case-tracker.stanford.edu/',
      },
      // Planted negative control: non-CourtListener case with invalid http:// URL must be omitted
      {
        case_uid: 'democracy_docket:999',
        case_name: 'Bad URL Funding Case',
        court_name: 'State Court',
        topics: 'private grant funding election',
        source_url: 'http://insecure.example.org/case',
      },
      {
        case_uid: 'courtlistener:111111',
        case_name: 'Unrelated Redistricting Case',
        court_name: 'State Supreme Court',
        topics: 'redistricting',
      },
    ],
  });
}

function makeBaseTopic(slug: string, title: string): TopicDetailResponse {
  return {
    slug,
    name: title,
    topic: title,
    title,
    plainIntro: `Plain intro for ${slug}.`,
    whyItMatters: ['Plain reason why this topic matters.'],
    yearSpan: '2016–2024',
    latestYear: 2024,
    sources: 'Public election records',
    kpis: [],
    findings: [],
    notListed: [],
    measures: [],
    tileMap: null,
    lawsAndCourts: { lawEvents: [], courtCases: [], lawEventTotal: 0, courtCaseTotal: 0 },
    about: { methodNote: 'Direct counts.', sources: ['EAC EAVS'], limitations: ['Some offices left items blank.'] },
    panels: [],
    reportingBars: [],
    narrower: [],
    tables: [],
    companionTables: [],
    showElectionResults: false,
  };
}

test('buildTopicMailEssayInput resolves postmark vs receipt deadlines from law-in-force-elections + lawEvents fallback and aligns NC to latestYear', async () => {
  const store = makeTestStore();
  const loadOptional = (async (table: string) => {
    if (table === 'law-in-force-elections') {
      return [
        { State_Abbr: 'CA', Year: 2024, mail_receipt_deadline: 'postmark_grace' },
        { State_Abbr: 'NC', Year: 2024, mail_receipt_deadline: 'election_day' },
        { State_Abbr: 'FL', Year: 2024, mail_receipt_deadline: 'election_day' },
      ];
    }
    if (table === 'usps-rto-county-exposure-2026') {
      return [
        { county_fips_2022: '37183', State_Abbr: 'NC', county_name: 'Wake County', res_weighted_dist_to_hub_miles: 64.2, rto_gt50mi_res_share: 0.72 },
        { county_fips_2022: '06037', State_Abbr: 'CA', county_name: 'Los Angeles County', res_weighted_dist_to_hub_miles: 61.0, rto_gt50mi_res_share: 0.55 },
        { county_fips_2022: '12011', State_Abbr: 'FL', county_name: 'Broward County', res_weighted_dist_to_hub_miles: 18.4, rto_gt50mi_res_share: 0.05 },
      ];
    }
    if (table === 'nc-mail-arrival-county-race-k11') {
      return [
        // 2024 rows (must be selected to align with store.latestYear = 2024, NOT 2026!)
        {
          Year: 2024, county_fips_2022: '37183', county_name: 'Wake County', mail_channel: 'domestic_mail',
          race: 'WHITE', ethnicity: 'NOT HISPANIC', k_suppressed: false,
          ballots_sent: 1000, ballots_returned: 900, ballots_accepted: 860, ballots_cured: 40,
          ballots_rejected_total: 40, rej_postal_late: 15, rej_signature_witness_envelope: 25,
        },
        {
          Year: 2024, county_fips_2022: '37183', county_name: 'Wake County', mail_channel: 'domestic_mail',
          race: 'BLACK or AFRICAN AMERICAN', ethnicity: 'NOT HISPANIC', k_suppressed: false,
          ballots_sent: 500, ballots_returned: 440, ballots_accepted: 410, ballots_cured: 20,
          ballots_rejected_total: 30, rej_postal_late: 12, rej_signature_witness_envelope: 18,
        },
        // 2026 partial row must NOT replace 2024 when 2024 exists
        {
          Year: 2026, county_fips_2022: '37183', county_name: 'Wake County', mail_channel: 'domestic_mail',
          race: 'WHITE', ethnicity: 'NOT HISPANIC', k_suppressed: false,
          ballots_sent: 100, ballots_returned: 90, ballots_accepted: 80, ballots_cured: 12,
          ballots_rejected_total: 10, rej_postal_late: 0, rej_signature_witness_envelope: 0,
        },
        // Upstream collapsed stratum (separate county, matching real suppression.py) & dirty negative controls
        {
          Year: 2024, county_fips_2022: '37005', county_name: 'Alleghany County', mail_channel: 'domestic_mail',
          race: 'ALL_SUPPRESSED', ethnicity: 'ALL', k_suppressed: true,
          ballots_sent: null, ballots_returned: null, ballots_accepted: null, ballots_cured: null,
          ballots_rejected_total: null, rej_postal_late: null, rej_signature_witness_envelope: null,
        },
        {
          Year: 2024, county_fips_2022: '37183', county_name: 'Wake County', mail_channel: 'domestic_mail',
          race: 'DIRTY_ROW', ethnicity: 'ALL', k_suppressed: false,
          ballots_sent: 100, ballots_returned: 250, ballots_accepted: 100, ballots_cured: 10,
          ballots_rejected_total: 20, rej_postal_late: 5, rej_signature_witness_envelope: 5,
        },
      ];
    }
    return [];
  }) as unknown as Parameters<typeof buildTopicMailEssayInput>[1];

  const loadZips = async () => [
    { zip5: '27601', counties: '37183:1' },
    { zip5: '27511', counties: '37183:0.95 37037:0.05' },
    { zip5: '90001', counties: '06037:1' },
    { zip5: '33301', counties: '12011:1' },
  ];

  const input = await buildTopicMailEssayInput(store, loadOptional, loadZips);
  assert.ok(input);
  assert.equal(input.counties.length, 3);
  assert.equal(input.ncElectionYear, 2024);
  assert.equal(input.ncRaceRows.length, 2);
  assert.equal(input.upstreamSuppressedGroupCount, 1);

  const ca = input.counties.find((c) => c.countyFips === '06037')!;
  const nc = input.counties.find((c) => c.countyFips === '37183')!;
  assert.equal(ca.deadlineRule, 'postmark');
  assert.equal(nc.deadlineRule, 'receipt');
  assert.deepEqual(nc.zipPrefixes, ['275', '276']);

  // Fallback to store.lawEvents (real `policy`/`value` fields + 2024 cutoff) when law-in-force-elections is absent
  const fallbackInput = await buildTopicMailEssayInput(
    store,
    (async (table: string) =>
      table === 'usps-rto-county-exposure-2026'
        ? [
            { county_fips_2022: '06037', State_Abbr: 'CA', county_name: 'Los Angeles County', res_weighted_dist_to_hub_miles: 61, rto_gt50mi_res_share: 0.55 },
            { county_fips_2022: '39113', State_Abbr: 'OH', county_name: 'Montgomery County', res_weighted_dist_to_hub_miles: 20, rto_gt50mi_res_share: 0.1 },
          ]
        : []) as unknown as Parameters<typeof buildTopicMailEssayInput>[1],
    async () => [],
  );
  assert.ok(fallbackInput);
  assert.equal(fallbackInput.counties.find((c) => c.stateAbbr === 'CA')?.deadlineRule, 'postmark');
  // OH was postmark_grace in 2024 before S.B. 293 took effect 2026-03-20
  assert.equal(fallbackInput.counties.find((c) => c.stateAbbr === 'OH')?.deadlineRule, 'postmark');

  // Verify 5-digit ZIP lookup works directly on the built Act 1 model
  const model = buildAct1MailEssay(input);
  const zipHits = lookupZipMailExposure(model.countiesByName, '27601');
  assert.equal(zipHits.length, 1);
  assert.equal(zipHits[0]!.countyFips, '37183');
  assert.ok(model.cells.find((c) => c.id === 'postmark_over_50mi')!.countyCount > 0);
});

test('the mail essay works nothing out from mail counts that contradict each other or are missing', async () => {
  // Each office's voters, half of whom cast a ballot, and its mail ballots: how many came back, counted and were rejected.
  type Offices = Array<[voters: number, returned: number | null, counted: number | null, rejected: number | null]>;
  const essay = async (counties: Record<string, Offices>) => {
    const places = Object.entries(counties).map(([county_fips_2022, offices]) => ({ State_Abbr: { 12: 'FL', 20: 'KS', 50: 'VT' }[county_fips_2022.slice(0, 2)]!, county_fips_2022, offices }));
    const total = (offices: Offices, i: 0 | 1 | 3) => (offices.some((o) => o[i] !== null) ? offices.reduce((sum, o) => sum + (o[i] ?? 0), 0) : null);
    const store = buildCoreStoreFromTables({
      dimStates: [['FL', '12'], ['KS', '20'], ['VT', '50']].map(([State_Abbr, state_fips]) => ({ State_Abbr, state_fips, state_full: State_Abbr, is_territory: false })),
      dimCounties: places.map(({ State_Abbr, county_fips_2022 }) => ({ State_Abbr, county_fips_2022, county_name: `COUNTY ${Number(county_fips_2022.slice(2))}` })),
      timeseries: places.flatMap(({ State_Abbr, county_fips_2022: county_fips, offices }) => offices.map(([regist_tot, mail_ret, mail_count, mail_rej_tot], i) => {
        const [FIPSCode, Jurisdiction_Name] = [`${county_fips}0000${i}`, `OFFICE ${i} OF ${county_fips}`];
        return { eavs_row_id: `2024|${State_Abbr}|${FIPSCode}|${Jurisdiction_Name}|1`, Year: 2024, State_Abbr, FIPSCode, county_fips, Jurisdiction_Name, regist_tot, turnout_tot: regist_tot / 2, mail_ret, mail_count, mail_rej_tot };
      })),
      mart2: places.map(({ offices, ...place }) => ({
        Year: 2024, ...place,
        eavs_mail_ret: total(offices, 1), eavs_mail_rej_tot: total(offices, 3),
        eavs_mail_rej_late: place.county_fips_2022 === '50905' ? 4 : 20,
        eavs_mail_rej_nomatchsign: place.county_fips_2022 === '50905' ? 2 : 10,
        eavs_mail_rej_novotersign: place.county_fips_2022 === '12901' || place.county_fips_2022 === '50905' ? 5 : 400,
        eavs_mail_rejection_rate: 0.05,
      })),
      mart4: places.map(({ offices, ...place }) => ({ Year: 2024, ...place, eavs_turnout_tot: total(offices, 0)! / 2 })),
      errataRows: [],
      ericTimeline: [],
    });
    const loadOptional = (async (table: string) =>
      table === 'usps-rto-county-exposure-2026'
        ? places.map(({ offices: _, ...place }) => ({ ...place, res_weighted_dist_to_hub_miles: 64, rto_gt50mi_res_share: 0.7 }))
        : table === 'law-in-force-elections'
          ? ['FL', 'KS', 'VT'].map((State_Abbr) => ({
            Year: 2024, State_Abbr, mail_receipt_deadline: 'election_day',
            mail_cure: State_Abbr === 'VT' ? 'notice_and_cure' : 'no_notice',
          }))
          : []) as unknown as Parameters<typeof buildTopicMailEssayInput>[1];
    return { store, input: (await buildTopicMailEssayInput(store, loadOptional, async () => []))! };
  };
  const [sound12, sound50, nothing] = [[0.19, 0.02, 0.01], [0.1976, 0.004, 0.002], [null, null, null]];
  const cases: Array<[fips: string, offices: Offices, missing: string | null, shares: Array<number | null>]> = [
    // Of 1,000 ballots that came back, 950 counted and 50 rejected fit (M9: mail share = 950 / 5000 = 0.19). With all 1,000 counted, 50 can't have been rejected.
    ['12901', [[10_000, 1000, 950, 50]], null, sound12],
    ['12903', [[10_000, 1000, 1000, 50]], 'mismatch', nothing],
    ['12905', [[10_000, null, null, null]], 'not_reported', nothing],
    // More ballots counted than came back, and no number of rejected ones.
    ['12907', [[10_000, 1000, 1100, null]], 'not_reported', nothing],
    // What Rice County, Kansas filed. The list of corrections leaves its 0 rejected ballots out.
    ['20159', [[8030, 231, 236, 0]], 'inconsistent', nothing],
    // A town whose counts contradict each other has 30% of the voters, so the county has no rate. With 10% it has one.
    ['50901', [[7000, 700, 690, 10], [3000, 300, 310, 6]], 'few_offices', nothing],
    ['50903', [[9000, 900, 890, 10], [1000, 100, 110, 2]], null, nothing],
    ['50905', [[9000, 900, 890, 10], [1000, 100, 98, 2]], null, sound50],
  ];
  const filed = Object.fromEntries(cases);
  const { store, input } = await essay(filed);
  assert.deepEqual(cases.map(([fips]) => store.countyYearMap.get(`2024:${fips}`)!.rates.mail_rejection_rate!.missing), cases.map(([, , missing]) => missing));
  assert.deepEqual(input.counties.map((c) => [c.countyFips, [c.mailBallotShare, c.lateRejectionRate, c.signatureMismatchRate]]), cases.map(([fips, , , shares]) => [fips, shares]));
  // More ballots back in the town that is left out move nothing.
  assert.deepEqual((await essay({ ...filed, 50903: [[9000, 900, 890, 10], [1000, 400, 410, 2]] })).input, input);
  // A missing share isn't one of 0%.
  const model = buildAct1MailEssay(input);
  assert.deepEqual(model.countiesByName.map((c) => [c.countyFips, c.mailBallotShare]).sort(), cases.map(([fips, , , [share]]) => [fips, share]).sort());
  assert.equal(model.cells.find((c) => c.id === 'receipt_over_50mi')!.weightedLateRejectionRate, 0.012);
  // Headline cure-vs-no-cure totals exclude contradicted (incl. small-town 50903) and few_offices (50901) counties
  // while keeping each group's full county count and using paired office numerator/denominator counts.
  const summary = input.nationalNoCureSummary!;
  assert.equal(summary.withoutFix.totalCount, 5);
  assert.equal(summary.withoutFix.matchedCount, 1);
  assert.equal(summary.withoutFix.numerator, 50);
  assert.equal(summary.withoutFix.denominator, 1000);
  assert.equal(summary.withoutFix.rate, 0.05);
  assert.equal(summary.withoutFix.unsignedRate, 0.005);
  assert.equal(summary.withFix.totalCount, 3);
  assert.equal(summary.withFix.matchedCount, 1);
  assert.equal(summary.withFix.numerator, 12);
  assert.equal(summary.withFix.denominator, 1000);
  assert.equal(summary.withFix.rate, 0.012);
  assert.equal(summary.withFix.unsignedRate, 0.005);
});

test('buildTopicVoterRollEssayInput applies corrections.csv blanking, pairs regist_tot strictly with confnotc_tot, and isolates impossible unret counts', async () => {
  const store = makeTestStore();
  const loadOptional = (async (_table: string, _cols?: string[], opts?: { year?: number }) => {
    if (opts?.year === 2020) {
      return [
        { Year: 2020, State_Abbr: 'OH', FIPSCode: '3911300000', Jurisdiction_Name: 'Montgomery County', regist_tot: 350_000, confnotc_tot: 40_000, confnotc_unret: 20_000, confnotc_udeliv: 0, remov_moved: 10_000 },
        // Unpaired county (confnotc_tot is null, <= 15% of state voters so OH still meets M9 >= 80% floor) must NOT inflate Ohio's denominator!
        { Year: 2020, State_Abbr: 'OH', FIPSCode: '3904900000', Jurisdiction_Name: 'Franklin County', regist_tot: 50_000, confnotc_tot: null, confnotc_unret: null, remov_moved: 5_000 },
        { Year: 2020, State_Abbr: 'FL', FIPSCode: '1201100000', Jurisdiction_Name: 'Broward County', regist_tot: 1_000_000, confnotc_tot: 100_000, confnotc_unret: 50_000, confnotc_udeliv: 0, remov_moved: 9_999_999 },
        { Year: 2020, State_Abbr: 'CO', FIPSCode: '0803100000', Jurisdiction_Name: 'Denver County', regist_tot: 500_000, confnotc_tot: 60_000, confnotc_unret: 20_000, confnotc_udeliv: 0, remov_moved: 15_000 },
        { Year: 2020, State_Abbr: 'NY', FIPSCode: '3606100000', Jurisdiction_Name: 'New York County', regist_tot: 900_000, confnotc_tot: 90_000, confnotc_unret: 40_000, confnotc_udeliv: 0, remov_moved: 25_000 },
      ];
    }
    if (opts?.year === 2024) {
      return [
        // Impossible Montgomery County OH (unret > tot) + clean sibling county
        { Year: 2024, State_Abbr: 'OH', FIPSCode: '3911300000', Jurisdiction_Name: 'Montgomery County', regist_tot: 360_000, confnotc_tot: 114_322, confnotc_unret: 219_845, confnotc_udeliv: 0, remov_moved: 12_000 },
        { Year: 2024, State_Abbr: 'OH', FIPSCode: '3904900000', Jurisdiction_Name: 'Franklin County', regist_tot: 840_000, confnotc_tot: 200_000, confnotc_unret: 80_000, confnotc_udeliv: 0, remov_moved: 20_000 },
        { Year: 2024, State_Abbr: 'FL', FIPSCode: '1201100000', Jurisdiction_Name: 'Broward County', regist_tot: 1_050_000, confnotc_tot: 260_000, confnotc_unret: 120_000, confnotc_udeliv: 0, remov_moved: 12_000 },
        { Year: 2024, State_Abbr: 'CO', FIPSCode: '0803100000', Jurisdiction_Name: 'Denver County', regist_tot: 520_000, confnotc_tot: 62_000, confnotc_unret: 21_000, confnotc_udeliv: 0, remov_moved: 16_000 },
        { Year: 2024, State_Abbr: 'NY', FIPSCode: '3606100000', Jurisdiction_Name: 'New York County', regist_tot: 920_000, confnotc_tot: 95_000, confnotc_unret: 41_000, confnotc_udeliv: 0, remov_moved: 24_000 },
      ];
    }
    return [];
  }) as unknown as Parameters<typeof buildTopicVoterRollEssayInput>[1];

  const stubCorrections = () => [
    // Blank FL 2020 corrupt remov_moved (via wildcard remov_*)
    { Year: '2020', State_Abbr: 'FL', level: 'row', FIPSCode: '1201100000', Jurisdiction_Name: 'Broward County', canonical_geo_id: '12011', action: 'blank', columns: 'remov_*' },
    // Blank Montgomery OH 2024 impossible confnotc_unret (matches live OH_2024_NOTICES_ABOVE_TOTAL):
    // must STILL surface Montgomery's as-filed 219,845 > 114,322 in impossibleCounties while excluding it from totals!
    { Year: '2024', State_Abbr: 'OH', level: 'row', FIPSCode: '3911300000', Jurisdiction_Name: 'Montgomery County', canonical_geo_id: '39113', action: 'blank', columns: 'confnotc_unret' },
    // Blank NY 2024 state_total regist_tot so NY is excluded from paired 2020/2024 cohort
    { Year: '2024', State_Abbr: 'NY', level: 'state_total', FIPSCode: '', Jurisdiction_Name: '', canonical_geo_id: 'NY', action: 'blank', columns: 'regist_tot' },
  ];

  const input = await buildTopicVoterRollEssayInput(store, loadOptional, stubCorrections);
  assert.ok(input);
  // NY excluded because state_total regist_tot was blanked in corrections.csv
  assert.equal(input.rows.some((r) => r.stateAbbr === 'NY'), false);
  assert.equal(input.rows.length, 6);

  const oh20 = input.rows.find((r) => r.stateAbbr === 'OH' && r.year === 2020)!;
  // Franklin OH had null confnotc_tot in 2020 so its 900,000 voters MUST NOT enter paired denominator
  assert.equal(oh20.registeredVoters, 350_000);

  const oh24 = input.rows.find((r) => r.stateAbbr === 'OH' && r.year === 2024)!;
  assert.equal(oh24.ericGroup, 'eric_exit');
  assert.equal(oh24.impossibleCounties?.length, 1);
  assert.equal(oh24.impossibleCounties?.[0]?.countyFips, '39113');
  assert.equal(oh24.impossibleCounties?.[0]?.filedUnreturned, 219_845);
  // Impossible Montgomery unreturned count (219,845) must NOT be added into OH's clean confnotcUnret (only Franklin's 80,000)
  assert.equal(oh24.confnotcUnret, 80_000);
  assert.equal(oh24.pairedUnretDen, 200_000);
  assert.equal(buildAct2VoterRollEssay(input).slopeGroups[0]!.unreturnedShare2024, 200_000 / 460_000);

  const fl20 = input.rows.find((r) => r.stateAbbr === 'FL' && r.year === 2020)!;
  // Blanked FL 2020 remov_moved must be null, never 9,999,999
  assert.equal(fl20.movedRemovals, null);
});

test('buildTopicVendorLedgerPayload keeps Cash vs Ceiling and Dominion pre/post-Oct 2025 separate, and validates court URLs', () => {
  const store = makeTestStore();
  const money: MoneyTables = {
    payments: [
      { Year: 2024, State_Abbr: 'IL', jurisdiction_name: 'City of Chicago', vendor_raw: 'DOMINION VOTING SYSTEMS, INC.', source_portal: 'City ledger', vendor_canonical: 'DOMINION', vendor_parent_lineage: 'Dominion / Liberty Vote', rebrand_post_oct2025_flag: false, award_or_paid_basis: 'cash_disbursement', award_or_paid_usd: 1_000_000 },
      { Year: 2024, State_Abbr: 'IL', jurisdiction_name: 'City of Chicago', vendor_raw: 'Liberty Vote LLC', source_portal: 'City ledger', vendor_canonical: 'DOMINION', vendor_parent_lineage: 'Dominion / Liberty Vote', rebrand_post_oct2025_flag: true, award_or_paid_basis: 'cash_disbursement', award_or_paid_usd: 250_000 },
    ],
    ceilings: [
      { Year: 2024, State_Abbr: 'IL', jurisdiction_name: 'Cook County', vendor_canonical: 'ES&S', vendor_parent_lineage: 'ES&S', rebrand_post_oct2025_flag: false, award_or_paid_basis: 'contract_ceiling_award', award_or_paid_usd: 9_000_000 },
    ],
    allVendorRows: [
      { Year: 2024, State_Abbr: 'IL', jurisdiction_name: 'City of Chicago', vendor_raw: 'DOMINION VOTING SYSTEMS, INC.', source_portal: 'City ledger', vendor_canonical: 'DOMINION', vendor_parent_lineage: 'Dominion / Liberty Vote', rebrand_post_oct2025_flag: false, award_or_paid_basis: 'cash_disbursement', award_or_paid_usd: 1_000_000 },
      { Year: 2024, State_Abbr: 'IL', jurisdiction_name: 'City of Chicago', vendor_raw: 'Liberty Vote LLC', source_portal: 'City ledger', vendor_canonical: 'DOMINION', vendor_parent_lineage: 'Dominion / Liberty Vote', rebrand_post_oct2025_flag: true, award_or_paid_basis: 'cash_disbursement', award_or_paid_usd: 250_000 },
      { Year: 2024, State_Abbr: 'IL', jurisdiction_name: 'Cook County', vendor_canonical: 'ES&S', vendor_parent_lineage: 'ES&S', rebrand_post_oct2025_flag: false, award_or_paid_basis: 'contract_ceiling_award', award_or_paid_usd: 9_000_000 },
      { Year: 2024, State_Abbr: 'IL', jurisdiction_name: 'Cook County', vendor_canonical: 'ES&S', vendor_parent_lineage: 'ES&S', award_or_paid_basis: 'unknown_basis', award_or_paid_usd: 500_000 },
    ],
    grants: [
      { funder_name: 'Center for Tech and Civic Life', funder_ein: '47-2158694', recipient_name: 'Wake County Board of Elections', recipient_ein: '56-6000347' },
    ],
  };

  const payload = buildTopicVendorLedgerPayload(store, money);
  assert.ok(payload);
  // Dominion pre- and post-Oct 2025 MUST stay two distinct rows (never merged!)
  assert.equal(payload.rows.length, 3);
  assert.equal(payload.portalCount, 1); // A payer without a portal is not another portal.
  const preDom = payload.rows.find((r) => r.vendorName === 'DOMINION VOTING SYSTEMS, INC.')!;
  const postDom = payload.rows.find((r) => r.vendorName === 'Liberty Vote LLC')!;
  assert.equal(preDom.amountUsd, 1_000_000);
  assert.equal(postDom.amountUsd, 250_000);
  assert.equal(postDom.isLibertyVoteRebrand, true);

  // Grant EIN links target SE2
  assert.equal(payload.grantLinks.length, 1);
  assert.equal(payload.grantLinks[0]!.funderUrl, 'https://spicygov.ai/#/entity/nonprofit/472158694');

  // No fabricated opinion or docket links. The case name is searchable when the source is missing or unsafe.
  assert.equal(payload.courtCases.length, 3);
  assert.equal(payload.courtCases[0]!.href, 'https://spicygov.ai/#/search?q=Civic%20Voters%20v.%20State%20Election%20Funding%20Board');
  assert.equal(payload.courtCases[1]!.href, 'https://healthyelections-case-tracker.stanford.edu/');
  assert.equal(payload.courtCases.some((c) => c.href.includes('healthy_elections_2020')), false);
  assert.equal(payload.courtCases[2]!.href, 'https://spicygov.ai/#/search?q=Bad%20URL%20Funding%20Case');
  assert.ok(payload.courtCases.every((c) => !c.href.includes('court-opinion') && !c.href.includes('insecure.example')));
});

test('TopicPage SSR mounts MailEssayAct1 (2024, no inert toggle), EricEssayAct2, and paginated VendorLedger cleanly', async () => {
  const store = makeTestStore();
  const TopicComp = TopicPage as React.ComponentType<{ kind?: 'topic' | 'question'; initialData?: TopicDetailResponse | null }>;

  // 1. /topics/mail-voting -> MailEssayAct1 (shows 2024 year, and no toggle)
  const mailEssay = await buildTopicMailEssayInput(
    store,
    (async (table: string) => {
      if (table === 'law-in-force-elections') return [{ State_Abbr: 'NC', Year: 2024, mail_receipt_deadline: 'election_day' }];
      if (table === 'usps-rto-county-exposure-2026') {
        return [{ county_fips_2022: '37183', State_Abbr: 'NC', county_name: 'Wake County', res_weighted_dist_to_hub_miles: 64, rto_gt50mi_res_share: 0.72 }];
      }
      return [
        {
          Year: 2024, county_fips_2022: '37183', county_name: 'Wake County', mail_channel: 'domestic_mail',
          race: 'WHITE', ethnicity: 'NOT HISPANIC', k_suppressed: false,
          ballots_sent: 1000, ballots_returned: 900, ballots_accepted: 860, ballots_cured: 40,
          ballots_rejected_total: 40, rej_postal_late: 15, rej_signature_witness_envelope: 25,
        },
      ];
    }) as unknown as Parameters<typeof buildTopicMailEssayInput>[1],
    async () => [{ zip5: '27601', counties: '37183:1' }],
  );
  const mailHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ['/topics/mail-voting'] },
      React.createElement(
        Routes,
        null,
        React.createElement(Route, {
          path: '/topics/:slug',
          element: React.createElement(TopicComp, {
            kind: 'topic',
            initialData: { ...makeBaseTopic('mail-voting', 'Mail voting'), mailEssay },
          }),
        }),
      ),
    ),
  );
  assert.match(mailHtml, /data-testid="mail-essay-act1"/);
  assert.match(mailHtml, /Who gets a flagged mail ballot fixed in time\? \(2024\)/);
  assert.match(mailHtml, /No county has two groups large enough to show/);
  assert.equal(BANNED_ESSAY_JARGON_RE.test(mailHtml), false);

  // 2. /topics/voter-rolls -> EricEssayAct2
  const voterRollEssay = {
    rows: [
      { year: 2020 as const, stateAbbr: 'OH', stateName: 'Ohio', ericGroup: 'eric_exit' as const, registeredVoters: 8_000_000, confnotcTot: 500_000, confnotcUnret: 250_000, movedRemovals: 100_000 },
      {
        year: 2024 as const, stateAbbr: 'OH', stateName: 'Ohio', ericGroup: 'eric_exit' as const,
        registeredVoters: 8_100_000, confnotcTot: 3_260_000, confnotcUnret: 1_500_000, movedRemovals: 90_000,
        impossibleCounties: [{ countyFips: '39113', countyName: 'Montgomery County', filedUnreturned: 219_845, filedTotalSent: 114_322 }],
      },
      { year: 2020 as const, stateAbbr: 'FL', stateName: 'Florida', ericGroup: 'eric_exit' as const, registeredVoters: 14_000_000, confnotcTot: 1_000_000, confnotcUnret: 400_000, movedRemovals: 300_000 },
      { year: 2024 as const, stateAbbr: 'FL', stateName: 'Florida', ericGroup: 'eric_exit' as const, registeredVoters: 14_200_000, confnotcTot: 2_800_000, confnotcUnret: 1_100_000, movedRemovals: 150_000 },
    ],
    hideOhio: false,
  };
  const rollsHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ['/topics/voter-rolls'] },
      React.createElement(
        Routes,
        null,
        React.createElement(Route, {
          path: '/topics/:slug',
          element: React.createElement(TopicComp, {
            kind: 'topic',
            initialData: { ...makeBaseTopic('voter-rolls', 'Voter rolls'), voterRollEssay },
          }),
        }),
      ),
    ),
  );
  assert.match(rollsHtml, /data-testid="voter-roll-essay-act2"/);
  assert.match(rollsHtml, /aria-label="Exclude Ohio"/);
  assert.match(rollsHtml, /Montgomery County, Ohio reported 219,845 unanswered notices out of 114,322/);
  assert.equal(BANNED_ESSAY_JARGON_RE.test(rollsHtml), false);

  // 3. /topics/money -> VendorLedger with >15 rows renders pagination button
  const manyCashRows = Array.from({ length: 18 }, (_, i) => ({
    Year: 2024, State_Abbr: 'IL', jurisdiction_name: `County ${i + 1}`, vendor_canonical: 'ES&S',
    vendor_parent_lineage: 'ES&S', award_or_paid_basis: 'cash_disbursement', award_or_paid_usd: 100_000 + i * 1000,
  }));
  const vendorLedger = buildTopicVendorLedgerPayload(store, {
    payments: manyCashRows,
    ceilings: [{ Year: 2024, State_Abbr: 'IL', jurisdiction_name: 'Cook County', vendor_canonical: 'ES&S', vendor_parent_lineage: 'ES&S', award_or_paid_basis: 'contract_ceiling_award', award_or_paid_usd: 9_000_000 }],
    allVendorRows: [
      ...manyCashRows,
      { Year: 2024, State_Abbr: 'IL', jurisdiction_name: 'Cook County', vendor_canonical: 'ES&S', vendor_parent_lineage: 'ES&S', award_or_paid_basis: 'contract_ceiling_award', award_or_paid_usd: 9_000_000 },
    ],
    grants: [],
  });
  const moneyHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ['/topics/money'] },
      React.createElement(
        Routes,
        null,
        React.createElement(Route, {
          path: '/topics/:slug',
          element: React.createElement(TopicComp, {
            kind: 'topic',
            initialData: { ...makeBaseTopic('money', 'Money'), vendorLedger },
          }),
        }),
      ),
    ),
  );
  assert.match(moneyHtml, /data-testid="vendor-ledger"/);
  assert.match(moneyHtml, /Show all 18/);
  assert.match(moneyHtml, /aria-sort="descending"/);
  assert.match(moneyHtml, /Money actually paid/);
  assert.doesNotMatch(moneyHtml, /15-portal sample/);
  assert.match(moneyHtml, /Number of websites unavailable/);
  assert.match(moneyHtml, /odd year.*next federal election cycle/);
  assert.match(moneyHtml, /Connecticut, Delaware and New Jersey.*left out of county totals/);
  assert.match(moneyHtml, /Maximum contract value \(not actual spending\)/);
  assert.equal(BANNED_ESSAY_JARGON_RE.test(moneyHtml), false);
});

test('ZipPage SSR mounts CountyBroadsheet, discloses multi-district split ZIP coverage, and includes mail-hub context', () => {
  const splitPlace: ZipLookup = {
    zip: '27511',
    city: 'Cary',
    stateAbbr: 'NC',
    counties: [
      {
        fips: '37183',
        name: 'Wake County',
        stateAbbr: 'NC',
        share: 0.92,
        districts: [{ code: '04', name: "North Carolina's 4th congressional district" }],
        hasDistricts: true,
      },
      {
        fips: '37037',
        name: 'Chatham County',
        stateAbbr: 'NC',
        share: 0.08,
        districts: [{ code: '09', name: "North Carolina's 9th congressional district" }],
        hasDistricts: true,
      },
    ],
    mail: { city: 'Raleigh', stateAbbr: 'NC', miles: 61.4 },
    electionMail: { from: '2026-09-01', to: '2026-10-27', weeks: 8, lowPct: 91.2, highPct: 98.4 },
  };

  const ZipComp = ZipPage as React.ComponentType<{ initialPlace?: ZipLookup | null; initialZip?: string }>;
  const html = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ['/places/zip?code=27511'] },
      React.createElement(ZipComp, { initialPlace: splitPlace, initialZip: '27511' }),
    ),
  );

  assert.match(html, /Which county do you live in\?/);
  assert.equal((html.match(/href="\/places\/nc\/37183\?zip=27511"/g) ?? []).length, 1);
  assert.equal((html.match(/href="\/places\/nc\/37037\?zip=27511"/g) ?? []).length, 1);
  assert.match(html, /data-testid="split-zip-districts-note"/);
  assert.match(html, /crosses 2 congressional districts/);
  assert.match(html, /Federal representatives covering parts of ZIP 27511/);
  assert.match(html, /ZIP-level postal data/);
  assert.match(html, /ZIP codes starting with 275/);
  assert.doesNotMatch(html, /estimated district range|your federal representative|district-counties-heading|largest share|role="tabpanel"/i);
  assert.equal((html.match(/href="https:\/\/congress\.spicygov\.ai\/lawmakers\/\?state=NC"/g) ?? []).length, 1);
  assert.match(html, /entity\/place-district\/NC-09/);
  const oneCounty = renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(ZipComp, {
    initialPlace: { ...splitPlace, counties: [{ ...splitPlace.counties[0]!, share: 1, districts: splitPlace.counties.flatMap((c) => c.districts) }] },
    initialZip: splitPlace.zip,
  })));
  assert.match(oneCounty, /Federal representatives covering parts of ZIP 27511/);
  assert.doesNotMatch(oneCounty, /crosses county lines|Which county do you live in/);
  const manyCounties = renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(ZipComp, {
    initialPlace: { ...splitPlace, counties: Array.from({ length: 7 }, (_, i) => ({ ...splitPlace.counties[0]!, fips: String(37001 + i), share: 1 / 7 })) },
    initialZip: splitPlace.zip,
  })));
  assert.doesNotMatch(manyCounties, /district-counties-heading|estimated district range|Federal representatives covering parts/i);
  assert.match(manyCounties, /Your federal representative in Congress/);
  assert.match(html, /\/places\/nc\/districts\/04/);
  assert.match(html, /\/places\/nc\/districts\/09/);
  assert.match(html, /data-testid="county-broadsheet"/);
  assert.match(html, /61 miles to Raleigh, NC/);
  assert.match(html, /https:\/\/spicygov\.ai\/#\/entity\/place-district\/NC-04/);
  assert.doesNotMatch(html, /\bNaN\b/);
  assert.doesNotMatch(html, /\/Users\//);
  assert.equal(BANNED_ESSAY_JARGON_RE.test(html), false);
});

test('Ledger keeps portal, as-filed payee and vendor identifiers through grouping and rendering', () => {
  const store = makeTestStore();
  const row = {
    Year: 2025, State_Abbr: 'IL', jurisdiction_name: 'City of Chicago',
    vendor_parent_lineage: 'Dominion / Liberty Vote', vendor_canonical: 'DOMINION',
    vendor_raw: 'DOMINION, Inc.', source_portal: 'Checks', source_url: 'https://example.org/ledger',
    award_or_paid_basis: 'cash_disbursement', award_or_paid_usd: 500, vendor_entity_id: 'org/1',
  };
  const allVendorRows = [
    row, { ...row, award_or_paid_usd: 200 },
    { ...row, vendor_raw: 'Dominion Inc', vendor_entity_id: null, vendor_ein: '01-2345678' },
    { ...row, vendor_entity_id: null, vendor_uei: 'ABC123', source_portal: 'Awards', source_url: 'http://insecure.example.org/' },
    { ...row, vendor_entity_id: null, source_portal: '', source_url: 'javascript:void(0)' },
    { ...row, source_portal: 'Spurious', award_or_paid_basis: 'unknown' },
    { ...row, source_portal: 'Spurious', award_or_paid_usd: -99 },
  ];
  const payload = buildTopicVendorLedgerPayload(store, { payments: allVendorRows, ceilings: [], allVendorRows, grants: [] })!;
  assert.equal(payload.portalCount, 2);
  assert.equal(payload.rows.length, 4);
  const model = buildVendorLedger(payload.rows, payload.portalCount);
  assert.equal(model.actualPayments.rows[0]!.amountUsd, 700);
  assert.equal(model.actualPayments.rows[0]!.sourcePortal, 'Checks');
  assert.equal(model.actualPayments.rows[0]!.sourcePortalUrl, 'https://example.org/ledger');
  const html = renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(VendorLedger, payload)));
  for (const text of ['2 public spending websites', 'Checks', 'Awards', 'https://example.org/ledger',
    'DOMINION, Inc.', 'Dominion Inc', 'October 2025', '#/entities/org%2F1', '#/entity/nonprofit/012345678', '#/search?q=ABC123']) {
    assert.ok(html.includes(text), text);
  }
  assert.doesNotMatch(html, /15-portal|insecure\.example|javascript:|Spurious|post-Oct/);
  assert.equal((html.match(/target="_blank"/g) ?? []).length, (html.match(/aria-hidden="true">↗/g) ?? []).length);
  assert.equal((html.match(/target="_blank"/g) ?? []).length, (html.match(/\(opens in new tab\)/g) ?? []).length);
});

test('The checkbook summary stays available only when the full ledger is absent', async () => {
  const { visibleTopicPanels } = await import('./topic-pages.js');
  const panels = ['vendors', 'grants', 'empty'].map((id) => ({
    id, heading: id, eyebrow: '', text: '', bars: id === 'empty' ? [] : [{ label: 'Test', value: 1, formatted: '1' }],
  }));
  assert.deepEqual(visibleTopicPanels(panels, true).map((p) => p.id), ['grants']);
  assert.deepEqual(visibleTopicPanels(panels, false).map((p) => p.id), ['vendors', 'grants']);
});

test('A notice the post office sent back counts as unanswered, however the office splits the two', () => {
  const count = (filed: Record<string, number>) => unansweredNotices((name) => filed[name] ?? null);
  assert.equal(count({ confnotc_tot: 100, confnotc_nochange: 5, confnotc_unret: 60, confnotc_udeliv: 35 }), 95);
  // Maryland files no number for those sent back and wrote that it is inside the other one. Its answers add up.
  assert.equal(count({ confnotc_tot: 691_613, confnotc_nochange: 7_882, confnotc_update: 2_949, confnotc_invalid: 28_109, confnotc_unret: 652_673 }), 652_673);
  // Iowa's answers in 2020 leave some notices out, so nobody can tell where those sent back are.
  assert.equal(count({ confnotc_tot: 17_625, confnotc_unret: 9_677 }), null);
  assert.equal(count({ confnotc_tot: 100, confnotc_udeliv: 100 }), null);
  assert.equal(count({ confnotc_unret: 100 }), null);
});

test('A blanked unreturned count loses its own denominator, and changes compare the same counties', async () => {
  const store = makeTestStore();
  const office = (year: number, fips: string, sent: number, unreturned: number, moved: number, registered = 1000) => ({
    Year: year, State_Abbr: 'OH', FIPSCode: fips + '00000', county_fips: fips, Jurisdiction_Name: fips,
    regist_tot: registered, confnotc_tot: sent, confnotc_unret: unreturned, confnotc_udeliv: 0, remov_moved: moved,
  });
  const source = [
    office(2020, '39113', 100, 50, 120), office(2024, '39113', 500, 125, 60),
    office(2020, '39171', 90, 40, 900), office(2024, '39171', 250, 100, -99),
    office(2020, '39049', 50, 10, -77), office(2024, '39049', 120, 150, 850),
    office(2024, '39001', 200, 150, 1200, 0), office(2024, '39005', 0, 0, 0),
  ];
  const load = (async (_table: string, _cols: string[], opts: {year: number}) =>
    source.filter((r) => r.Year === opts.year)) as Parameters<typeof buildTopicVoterRollEssayInput>[1];
  const input = await buildTopicVoterRollEssayInput(store, load, () => [
    { action: 'blank', level: 'row', Year: '2024', State_Abbr: 'OH', FIPSCode: '3917100000', Jurisdiction_Name: '39171', columns: 'confnotc_unret' },
  ]);
  assert.ok(input);
  const row = input.rows.find((r) => r.year === 2024)!;
  assert.equal(row.confnotcTot, 870);
  assert.equal(row.pairedUnretNum, 125);
  assert.equal(row.pairedUnretDen, 500);
  const model = buildAct2VoterRollEssay(input);
  assert.equal(model.slopeGroups[0]!.unreturnedShare2024, 0.25);
  assert.equal(model.exitStateSparklines[0]!.movedRemovalChangePct, -50);
  assert.equal(model.exitStateSparklines[0]!.movedMatchedCountyCount, 1);
  assert.equal(model.exitStateSparklines[0]!.movedTotalCountyCount, 5);
  assert.deepEqual(model.excludedExitStates, ['Florida']);
  assert.equal(model.anomalies.length, 1);
  assert.ok(!model.anomalies[0]!.plainExplanation.includes('Montgomery'));
});

test('Mail receipts use the election rules and county counts, distinguish missing drop boxes, and filter unsafe public rows', async () => {
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'NC', state_full: 'North Carolina' }, { State_Abbr: 'FL', state_full: 'Florida' }],
    timeseries: [
      { eavs_row_id: '2024|NC|3718300000|WAKE COUNTY|1', Year: 2024, State_Abbr: 'NC', FIPSCode: '3718300000', county_fips: '37183', Jurisdiction_Name: 'WAKE COUNTY', regist_tot: 10_000, turnout_tot: 5000, mail_ret: 1000, mail_count: 980, mail_rej_tot: 20 },
      { eavs_row_id: '2024|FL|1201100000|BROWARD COUNTY|1', Year: 2024, State_Abbr: 'FL', FIPSCode: '1201100000', county_fips: '12011', Jurisdiction_Name: 'BROWARD COUNTY', regist_tot: 20_000, turnout_tot: 10_000, mail_ret: 4000, mail_count: 3960, mail_rej_tot: 40 },
    ],
    mart2: [
      { Year: 2024, State_Abbr: 'NC', county_fips_2022: '37183', eavs_mail_ret: 1000, eavs_mail_rej_tot: 20,
        eavs_mail_rej_late: 12, eavs_mail_rej_nomatchsign: 5, eavs_mail_rej_novotersign: 3,
        eavs_mail_rejection_rate: 0.02, eavs_mail_cure_tot: 60, eavs_mail_cure_count: 45 },
      { Year: 2024, State_Abbr: 'FL', county_fips_2022: '12011', eavs_mail_ret: 4000, eavs_mail_rej_tot: 40,
        eavs_mail_rej_late: -88, eavs_mail_rej_nomatchsign: 0, eavs_mail_rej_novotersign: 2,
        eavs_mail_rejection_rate: 0.01, eavs_mail_cure_tot: 300, eavs_mail_cure_count: null },
    ],
    mart4: [{ Year: 2024, State_Abbr: 'FL', county_fips_2022: '12011', eavs_dropbox_tot: 0 }],
    errataRows: [], ericTimeline: [],
  });
  const rules = [
    { Year: 2024, State_Abbr: 'NC', mail_cure: 'no_notice', mail_receipt_deadline: 'election_day' },
    { Year: 2024, State_Abbr: 'FL', mail_cure: 'notice_and_cure', mail_receipt_deadline: 'postmark_grace' },
  ];
  const loader = (async (table: string) => {
    if (table === 'law-in-force-elections') return rules;
    if (table === 'usps-rto-county-exposure-2026') return rules.map((r) => ({
      ...r, county_fips_2022: r.State_Abbr === 'NC' ? '37183' : '12011', res_weighted_dist_to_hub_miles: 61,
      rto_gt50mi_res_share: 0.6, county_name: r.State_Abbr === 'NC' ? 'Wake County' : 'Broward County',
    }));
    if (table === 'nc-mail-arrival-county-race-k11') return [{
      Year: 2024, State_Abbr: 'NC', county_fips_2022: '37183', race: 'Group', k_suppressed: false,
      ballots_sent: 120, ballots_returned: 100, ballots_accepted: 75, ballots_cured: 12,
      ballots_rejected_total: 20, rej_postal_late: 0, rej_signature_witness_envelope: 20,
    }];
    return [];
  }) as Parameters<typeof buildTopicMailEssayInput>[1];
  const data = await buildTopicMailEssayInput(store, loader, async () => []);
  assert.ok(data);
  assert.equal(data.counties[0]!.hasDropboxAccess, null);
  assert.equal(data.counties[1]!.hasDropboxAccess, false);
  assert.equal(data.counties[0]!.mailReturnedCount, 1000);
  assert.equal(data.counties[0]!.mailLateRejectedCount, 12);
  assert.equal(data.counties[0]!.mailSignatureRejectedCount, 5);
  assert.equal(data.counties[1]!.mailLateRejectedCount, null);
  assert.equal(data.ncRaceRows.length, 0);
  assert.equal(data.nationalNoCureSummary?.noCureRatio, 2);
  assert.equal(data.nationalNoCureSummary?.missingSignatureRatio, 6);
  assert.equal(data.nationalNoCureSummary?.offeredCures, 60);
  assert.equal(data.nationalNoCureSummary?.uncuredShare, 0.25);
  // Half of Broward's rejected ballots came from voters who already had another ballot accepted (>= MIN_REPEATS).
  const repeats = indexRepeats([{ eavs_row_id: '2024|FL|1201100000|BROWARD COUNTY|1', mail_rej_othcounted: 20 }]);
  const fairer = buildAct1MailEssay((await buildTopicMailEssayInput(store, loader, async () => [], async () => repeats))!);
  assert.match(fairer.leadInsight, /they rejected 1\.0\. Some of these ballots came from voters who already had another ballot accepted\. Without the ones that offices reported, it was 2\.0 and 0\.5\.$/);
  assert.doesNotMatch(buildAct1MailEssay(data).leadInsight, /another ballot/, 'nothing to say where nobody reported them');
  const html = renderToStaticMarkup(React.createElement(MemoryRouter, null,
    React.createElement(MailEssayAct1, { input: data, initialZipQuery: 'Wake County' })));
  assert.match(html, /data-lead-insight="mail-essay-act1"[^>]*>[^<]*offices rejected [\d.]+ of every 100 returned mail ballots in the \d+ states? without a rule[^<]*they rejected [\d.]+\. [^<]*Oklahoma, South Carolina and Alaska[^<]*<\/p>/);
  assert.doesNotMatch(html, /That is a small difference/, 'twice as often is not small');
  assert.match(html, /<details[^>]* open=""/, 'a county asked for in the address is shown at once');
  assert.match(html, /href="\/places\/nc\/37183"/);
  // The page comes without its counties, and looks the same until a reader opens them.
  const closed = (input: typeof data) => renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(MailEssayAct1, { input }))).split('<details')[0];
  assert.equal(withoutCounties(data).counties.length, 0);
  assert.equal(closed(withoutCounties(data)), closed(data));
  assert.match(renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(MailEssayAct1, { input: withoutCounties(data) }))), /Look up your county[\s\S]*Loading the counties/);
  assert.match(html, /Drop-box access not reported/);
  assert.doesNotMatch(html, /no drop box|1\.83×|>Group<|ALL_SUPPRESSED/i);
  rules[0]!.mail_cure = 'notice_and_cure';
  assert.equal((await buildTopicMailEssayInput(store, loader, async () => []))!.nationalNoCureSummary, null);
});

test('Shared FIPS codes with different jurisdiction names never collide during blanking or county lookup', async () => {
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'OH', state_fips: '39', state_full: 'Ohio', is_territory: false }],
    dimCounties: [
      { county_fips_2022: '39049', State_Abbr: 'OH', county_name: 'Franklin County' },
      { county_fips_2022: '39113', State_Abbr: 'OH', county_name: 'Montgomery County' },
    ],
    timeseries: [
      { eavs_row_id: '2024|OH|NA|TOWN A|1', Year: 2024, State_Abbr: 'OH', FIPSCode: 'NA', county_fips: '39049', Jurisdiction_Name: 'TOWN A', regist_tot: 1000 },
      { eavs_row_id: '2024|OH|NA|TOWN B|1', Year: 2024, State_Abbr: 'OH', FIPSCode: 'NA', county_fips: '39113', Jurisdiction_Name: 'TOWN B', regist_tot: 1000 },
    ],
    errataRows: [],
    ericTimeline: [{ state_abbr: 'OH', event: 'exit', date: '2023-03-17' }],
  });
  const rows = [
    { Year: 2020, State_Abbr: 'OH', FIPSCode: 'NA', county_fips: '39049', Jurisdiction_Name: 'TOWN A', regist_tot: 1000, confnotc_tot: 100, confnotc_unret: 40, confnotc_udeliv: 0, remov_moved: 10 },
    { Year: 2020, State_Abbr: 'OH', FIPSCode: 'NA', county_fips: '39113', Jurisdiction_Name: 'TOWN B', regist_tot: 1000, confnotc_tot: 100, confnotc_unret: 20, confnotc_udeliv: 0, remov_moved: 30 },
    { Year: 2024, State_Abbr: 'OH', FIPSCode: 'NA', county_fips: '', Jurisdiction_Name: 'TOWN A', regist_tot: 1000, confnotc_tot: 100, confnotc_unret: 90, confnotc_udeliv: 0, remov_moved: 20 },
    { Year: 2024, State_Abbr: 'OH', FIPSCode: 'NA', county_fips: '', Jurisdiction_Name: 'TOWN B', regist_tot: 1000, confnotc_tot: 100, confnotc_unret: 30, confnotc_udeliv: 0, remov_moved: 60 },
  ];
  const load = (async (_table: string, _cols: string[], { year }: { year: number }) =>
    rows.filter((r) => r.Year === year)) as Parameters<typeof buildTopicVoterRollEssayInput>[1];
  const input = await buildTopicVoterRollEssayInput(store, load, () => [
    { action: 'blank', level: 'row', Year: '2024', State_Abbr: 'OH', FIPSCode: 'NA', Jurisdiction_Name: 'TOWN A', canonical_geo_id: '39049', columns: 'confnotc_unret' },
  ]);
  assert.ok(input);
  const y24 = input.rows.find((r) => r.year === 2024)!;
  assert.equal(y24.pairedUnretNum, 30);
  assert.equal(y24.pairedUnretDen, 100);
  assert.equal(y24.movedMatchedCountyCount, 2);
  assert.equal(y24.movedRemovals, 80);
});

test('State corrections, incomplete office rolls and a real zero remain distinct across elections', async () => {
  const store = makeTestStore();
  const load = (async (_table: string, _cols: string[], { year }: { year: number }) => [
    { Year: year, State_Abbr: 'OH', county_fips: '39113', FIPSCode: '3911300000',
      regist_tot: 500, confnotc_tot: 60, confnotc_unret: 0, confnotc_udeliv: 0, remov_moved: 100 },
    { Year: year, State_Abbr: 'OH', county_fips: '39113', FIPSCode: '3911300001',
      regist_tot: 500, confnotc_tot: 30, confnotc_unret: -66, confnotc_udeliv: 0, remov_moved: year === 2024 ? -88 : 25 },
    { Year: year, State_Abbr: 'OH', county_fips: '39049', FIPSCode: '3904900000',
      regist_tot: 1000, confnotc_tot: 200, confnotc_unret: -77, confnotc_udeliv: 0, remov_moved: year === 2024 ? 0 : 20 },
  ]) as Parameters<typeof buildTopicVoterRollEssayInput>[1];
  const data = await buildTopicVoterRollEssayInput(store, load, () => [
    { action: 'blank', level: 'state_total', Year: '2024', State_Abbr: 'OH', canonical_geo_id: 'OH', columns: 'confnotc_unret' },
  ]);
  assert.ok(data);
  const model = buildAct2VoterRollEssay(data);
  const state = model.exitStateSparklines[0]!;
  assert.equal(state.before.pairedUnretDen, 60);
  assert.equal(state.after.pairedUnretDen, null);
  assert.equal(state.before.pairedUnretNum, 0); // The reported zero stays in the table.
  assert.equal(model.slopeGroups[0]!.unreturnedShare2020, null);
  assert.equal(model.slopeGroups[0]!.unreturnedStateCount, 0);
  assert.equal(model.slopeGroups[0]!.unreturnedDeltaPp, null);
  assert.equal(model.slopeGroups[0]!.unreturnedShare2024, null);
  assert.equal(state.movedMatchedCountyCount, 1);
  assert.equal(state.movedTotalCountyCount, 2);
  assert.equal(state.before.movedRemovals, 20);
  assert.equal(state.movedRemovalChangePct, -100);
});

test('NC cell-level null suppression counts honestly, closes residual siblings, and leaves clean strata visible', async () => {
  const store = makeTestStore();
  const ncRows = [
    // County 37183 (Wake): 1 upstream cell-suppressed row (k_suppressed=false, ballots_cured=null)
    // + 1 visible row -> sole residual sibling must NOT be published!
    {
      Year: 2024, county_fips_2022: '37183', county_name: 'Wake County', mail_channel: 'domestic_mail',
      race: 'ASIAN', ethnicity: 'NOT HISPANIC', k_suppressed: false,
      ballots_sent: 500, ballots_returned: 400, ballots_accepted: 380, ballots_cured: null,
      ballots_rejected_total: 20, rej_postal_late: 10, rej_signature_witness_envelope: 10,
    },
    {
      Year: 2024, county_fips_2022: '37183', county_name: 'Wake County', mail_channel: 'domestic_mail',
      race: 'WHITE', ethnicity: 'NOT HISPANIC', k_suppressed: false,
      ballots_sent: 1000, ballots_returned: 900, ballots_accepted: 860, ballots_cured: 40,
      ballots_rejected_total: 40, rej_postal_late: 15, rej_signature_witness_envelope: 25,
    },
    // County 37037 (Chatham): 1 upstream cell-suppressed + 1 site-suppressed (cured=3) + 2 healthy
    // -> site slack hides BLACK, leaving only WHITE -> residual guard closes WHITE too!
    {
      Year: 2024, county_fips_2022: '37037', county_name: 'Chatham County', mail_channel: 'domestic_mail',
      race: 'OTHER', ethnicity: 'NOT HISPANIC', k_suppressed: false,
      ballots_sent: 400, ballots_returned: 300, ballots_accepted: 280, ballots_cured: null,
      ballots_rejected_total: 20, rej_postal_late: 10, rej_signature_witness_envelope: 10,
    },
    {
      Year: 2024, county_fips_2022: '37037', county_name: 'Chatham County', mail_channel: 'domestic_mail',
      race: 'ASIAN', ethnicity: 'NOT HISPANIC', k_suppressed: false,
      ballots_sent: 300, ballots_returned: 200, ballots_accepted: 180, ballots_cured: 3,
      ballots_rejected_total: 20, rej_postal_late: 10, rej_signature_witness_envelope: 10,
    },
    {
      Year: 2024, county_fips_2022: '37037', county_name: 'Chatham County', mail_channel: 'domestic_mail',
      race: 'BLACK', ethnicity: 'NOT HISPANIC', k_suppressed: false,
      ballots_sent: 600, ballots_returned: 500, ballots_accepted: 470, ballots_cured: 20,
      ballots_rejected_total: 30, rej_postal_late: 15, rej_signature_witness_envelope: 15,
    },
    {
      Year: 2024, county_fips_2022: '37037', county_name: 'Chatham County', mail_channel: 'domestic_mail',
      race: 'WHITE', ethnicity: 'NOT HISPANIC', k_suppressed: false,
      ballots_sent: 1200, ballots_returned: 1000, ballots_accepted: 950, ballots_cured: 50,
      ballots_rejected_total: 50, rej_postal_late: 20, rej_signature_witness_envelope: 30,
    },
    // County 37063 (Durham): clean unaffected stratum stays completely visible!
    {
      Year: 2024, county_fips_2022: '37063', county_name: 'Durham County', mail_channel: 'domestic_mail',
      race: 'WHITE', ethnicity: 'NOT HISPANIC', k_suppressed: false,
      ballots_sent: 1000, ballots_returned: 900, ballots_accepted: 860, ballots_cured: 40,
      ballots_rejected_total: 40, rej_postal_late: 15, rej_signature_witness_envelope: 25,
    },
    {
      Year: 2024, county_fips_2022: '37063', county_name: 'Durham County', mail_channel: 'domestic_mail',
      race: 'BLACK', ethnicity: 'NOT HISPANIC', k_suppressed: false,
      ballots_sent: 800, ballots_returned: 700, ballots_accepted: 660, ballots_cured: 30,
      ballots_rejected_total: 40, rej_postal_late: 15, rej_signature_witness_envelope: 25,
    },
    // Malformed rows (bad text, bad FIPS, missing race): skipped, NOT counted as suppressed!
    {
      Year: 2024, county_fips_2022: '37063', county_name: 'Durham County', mail_channel: 'domestic_mail',
      race: 'BAD_TEXT', ethnicity: 'ALL', k_suppressed: false,
      ballots_sent: 500, ballots_returned: 400, ballots_accepted: 380, ballots_cured: 'corrupt',
      ballots_rejected_total: 20, rej_postal_late: 10, rej_signature_witness_envelope: 10,
    },
    {
      Year: 2024, county_fips_2022: 'BAD', county_name: 'Unknown', mail_channel: 'domestic_mail',
      race: 'WHITE', ethnicity: 'ALL', k_suppressed: false,
      ballots_sent: 500, ballots_returned: 400, ballots_accepted: 380, ballots_cured: null,
      ballots_rejected_total: 20, rej_postal_late: 10, rej_signature_witness_envelope: 10,
    },
  ];
  const loadOptional = (async (table: string) =>
    table === 'nc-mail-arrival-county-race-k11' ? ncRows : []) as Parameters<typeof buildTopicMailEssayInput>[1];
  const input = await buildTopicMailEssayInput(store, loadOptional, async () => []);
  assert.ok(input);
  assert.deepEqual(input.ncRaceRows.map((r) => `${r.countyFips}:${r.race}`).sort(), ['37063:BLACK', '37063:WHITE']);
  // 2 from Wake (1 cell-suppressed + 1 residual) + 4 from Chatham (1 cell-suppressed + 1 site-suppressed + 1 slack + 1 residual)
  assert.equal(input.upstreamSuppressedGroupCount, 6);
});

test('waysPeopleVoted excludes blanked ways of voting across row/county/state corrections and missing office rows', async () => {
  const { waysPeopleVoted } = await import('./topic-pages.js');
  const mkRow = (
    state: string,
    county: string,
    fips10: string,
    name: string,
    counts: Partial<Record<string, number>>,
  ) => ({
    eavs_row_id: `2024|${state}|${fips10}|${name}|1`,
    Year: 2024,
    State_Abbr: state,
    FIPSCode: fips10,
    Jurisdiction_Name: name,
    county_fips: county,
    turnout_tot: 1000,
    turnout_ed: 0,
    turnout_ev: 0,
    turnout_mail: 0,
    turnout_allmail: 0,
    turnout_prov: 0,
    turnout_uocava: 0,
    turnout_oth: 0,
    ...counts,
  });
  const tsRows = [
    mkRow('CO', '08031', '0803100000', 'DENVER', { turnout_ed: 600, turnout_ev: 400 }),
    mkRow('CO', '08001', '0800100000', 'ADAMS', { turnout_allmail: 1000 }),
    mkRow('CO', '08005', '0800500000', 'ARAPAHOE', { turnout_prov: 1000 }),
    mkRow('CO', '08013', '0801300000', 'BOULDER', { turnout_ed: 1000 }),
    mkRow('CO', '08041', '0804100000', 'EL PASO', { turnout_mail: 1000 }),
    mkRow('CA', '06037', '0603700000', 'LOS ANGELES', { turnout_oth: 1000 }),
    // Traced (row + state_total) erratum: Comanche is excluded, clean sibling Harris stays included!
    mkRow('TX', '48093', '4809300000', 'COMANCHE COUNTY', { turnout_prov: 1000 }),
    mkRow('TX', '48201', '4820100000', 'HARRIS COUNTY', { turnout_ed: 200, turnout_ev: 800 }),
    mkRow('CO', '08999', '0899900000', 'MISSING OFFICE', { turnout_mail: 1000 }),
  ];
  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'CO', state_fips: '08', state_full: 'Colorado', is_territory: false },
      { State_Abbr: 'CA', state_fips: '06', state_full: 'California', is_territory: false },
      { State_Abbr: 'TX', state_fips: '48', state_full: 'Texas', is_territory: false },
    ],
    timeseries: tsRows.slice(0, 8), // Omit MISSING OFFICE so officeByRow lookup fails closed!
    errataRows: [],
    ericTimeline: [],
  });
  const corrections = [
    { erratum_id: 'CO_ADAMS', action: 'blank', level: 'row', Year: '2024', State_Abbr: 'CO', FIPSCode: '0800100000', Jurisdiction_Name: 'ADAMS', canonical_geo_id: '08001', columns: 'turnout_allmail' },
    { erratum_id: 'CO_ARAP', action: 'blank', level: 'row', Year: '2024', State_Abbr: 'CO', FIPSCode: '0800500000', Jurisdiction_Name: 'ARAPAHOE', canonical_geo_id: '08005', columns: 'turnout_prov' },
    { erratum_id: 'CO_BOUL', action: 'blank', level: 'row', Year: '2024', State_Abbr: 'CO', FIPSCode: '0801300000', Jurisdiction_Name: 'BOULDER', canonical_geo_id: '08013', columns: 'turnout_ed' },
    // Unexplained county_total and state_total blanks (no matching level='row' entry)
    { erratum_id: 'CO_ELPASO_UNEXP', action: 'blank', level: 'county_total', Year: '2024', State_Abbr: 'CO', FIPSCode: '', Jurisdiction_Name: '', canonical_geo_id: '08041', columns: 'turnout_tot' },
    { erratum_id: 'CA_UNEXP', action: 'blank', level: 'state_total', Year: '2024', State_Abbr: 'CA', FIPSCode: '', Jurisdiction_Name: '', canonical_geo_id: 'CA', columns: 'turnout_oth' },
    // Traced TX_2024_COMANCHE-style erratum: row + state_total share erratum_id and column
    { erratum_id: 'TX_2024_COMANCHE_EARLY_AS_PROVISIONAL', action: 'blank', level: 'row', Year: '2024', State_Abbr: 'TX', FIPSCode: '4809300000', Jurisdiction_Name: 'COMANCHE COUNTY', canonical_geo_id: '48093', columns: 'turnout_prov' },
    { erratum_id: 'TX_2024_COMANCHE_EARLY_AS_PROVISIONAL', action: 'blank', level: 'state_total', Year: '2024', State_Abbr: 'TX', FIPSCode: '', Jurisdiction_Name: '', canonical_geo_id: 'TX', columns: 'turnout_prov' },
  ];
  const loadRows = (async () => tsRows) as Parameters<typeof waysPeopleVoted>[2];
  const got = await waysPeopleVoted(store, 2024, loadRows, () => corrections);
  // 2 complete (DENVER + HARRIS = 2,000) out of 7 valid-total offices (excludes EL PASO blanked turnout_tot & MISSING OFFICE = 7,000)
  assert.equal(got.covered, 2000 / 7000);
  assert.deepEqual(got.leftOut, ['California']);
  // Denver alone gives Colorado early votes. Without Harris's, Texas is a state that reports none.
  assert.deepEqual(got.noEarly, []);
  const lateTexas = tsRows.map((r) => (r.State_Abbr === 'TX' ? { ...r, turnout_ed: 1000, turnout_ev: 0 } : r));
  assert.deepEqual((await waysPeopleVoted(store, 2024, async () => lateTexas as any, () => corrections)).noEarly, ['Texas']);
  assert.deepEqual(
    got.bars.map((b) => [b.label, b.formatted]),
    [
      ['In person before Election Day', '60%'],
      ['In person on Election Day', '40%'],
    ],
  );
});
