/**
 * Unit & SSR tests for County Broadsheet, County Press Kit, verified sister links,
 * Cash-vs-Ceiling archival Vendor Ledger, and DistrictPage/CountyPage wiring (dd-fiqc).
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { parseCsv } from '../csv-parse.js';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import {
  buildCountyPressKit,
  buildCourtCaseUrl,
  buildDistrictSisterLinks,
  buildGrantEntityLinks,
  buildSe2EntityUrl,
  buildVendorLedger,
  COUNTY_PRESS_KIT_SOURCE_ALIASES,
  countyPressKitFields,
  formatDistrictSlug,
  formatPressKitCsv,
  formatPressKitMarkdown,
  PRESS_KIT_FALLBACK_MANIFEST_NOTE,
  resolveCountyPressKitProvenance,
  type CountyPressKitInput,
  type VendorPaymentInputRow,
} from './county-press-kit.js';
import { buildCoreStoreFromTables, getCountyDetail, withCoreStoreForTest } from './data-service.js';
import { BANNED_ESSAY_JARGON_RE } from './mail-roll-essay.js';
import { CountyBroadsheet } from '../client/components/CountyBroadsheet.js';
import { CountyPressKitDrawer, VendorLedger } from '../client/components/CountyPressKit.js';
import { CountyPage } from '../client/pages/CountyPage.js';
import { DistrictPage } from '../client/pages/DistrictPage.js';
import type { CountyDetailResponse, DistrictDetailResponse } from './types.js';

const SAMPLE_PRESS_KIT_INPUT: CountyPressKitInput = {
  countyFips: '39049',
  countyName: 'Franklin County',
  stateAbbr: 'OH',
  stateName: 'Ohio',
  year: 2024,
  peerGroupLabel: 'large counties (100,000+ voters)',
  peerCount: 142,
  measures: [
    {
      key: 'mail_rejection_rate',
      label: 'Mail ballots rejected',
      unit: 'percent',
      value: 0.015,
      formattedValue: '1.5%',
      numerator: 1_500,
      denominator: 100_000,
      peerMedian: 0.011,
      formattedPeerMedian: '1.1%',
      statusLabel: 'Typical',
      source: 'EAC EAVS 2024',
    },
    {
      key: 'formula_test',
      label: '=SUM(A1:A2) Check `tick` \\ | pipe',
      unit: 'percent',
      value: 0.02,
      formattedValue: '2.0%',
      numerator: 20,
      denominator: 1_000,
      peerMedian: 0.018,
      formattedPeerMedian: '1.8%',
      statusLabel: 'Typical',
      source: 'EAC EAVS 2024',
    },
    {
      key: 'infinity_guard',
      label: 'Non-finite guard',
      unit: 'percent',
      value: null,
      formattedValue: 'Not reported',
      numerator: 10,
      denominator: Number.POSITIVE_INFINITY,
      peerMedian: null,
      formattedPeerMedian: '—',
      statusLabel: 'No number',
      source: 'EAC EAVS 2024',
    },
  ],
  errata: [
    {
      year: '2024',
      item: 'confnotc_unret',
      issue: 'Sample county erratum note\nwith newline and `code`.',
      source: 'answers/assets/upstream_errata.csv',
    },
  ],
  wordingLimitations: ['Counts reflect official filings as reported to the EAC.'],
  datasetAlias: 'mart-1-turnout-residual-votes',
  datasetSha256: 'ad50a8abdff1da0b7984dd04edbd498cefa5661143d05d610ffc78f9580913dc',
  activeReleaseId: '3de84c1f6087f0bd',
};

const SAMPLE_VENDOR_ROWS: readonly VendorPaymentInputRow[] = [
  {
    year: 2024,
    payer: 'Cook County',
    stateAbbr: 'IL',
    countyFips: '17031',
    vendorName: 'Dominion Voting Systems',
    canonicalCompany: 'Dominion Voting Systems',
    amountKind: 'cash_disbursement',
    amountUsd: 1_250_000,
    se2Ref: { scheme: 'ein', identifierValue: '26-3416210' },
  },
  {
    year: 2025,
    payer: 'Chicago Board of Election Commissioners',
    stateAbbr: 'IL',
    countyFips: '17031',
    vendorName: 'Liberty Vote LLC',
    canonicalCompany: 'Liberty Vote',
    amountKind: 'cash_disbursement',
    amountUsd: 450_000,
    se2Ref: { entityId: 'org-liberty-vote' },
    isLibertyVoteRebrand: true,
  },
  {
    year: 2024,
    payer: 'Maricopa County',
    stateAbbr: 'AZ',
    countyFips: '04013',
    vendorName: 'Runbeck Election Services',
    canonicalCompany: 'Runbeck Election Services',
    amountKind: 'contract_ceiling_award',
    amountUsd: 18_500_000,
    se2Ref: { scheme: 'uei', identifierValue: 'RUNBECK12345' },
  },
];

test('Verified SpicyGov, Congress, SE2 entity, IRS 990 funder/recipient EIN, and court links fail closed on invalid IDs', () => {
  assert.equal(formatDistrictSlug('oh', '3'), 'OH-03');
  assert.equal(formatDistrictSlug('AK', 'at-large'), 'AK-00');
  assert.equal(formatDistrictSlug('DC', 'at-large'), 'DC-98');
  assert.equal(formatDistrictSlug('WI', '07'), 'WI-07');
  assert.equal(formatDistrictSlug('ZZ', '01'), null);
  assert.equal(formatDistrictSlug('OH', '99'), null);
  assert.equal(formatDistrictSlug('INVALID', '01'), null);
  assert.equal(formatDistrictSlug('OH', 'abc'), null);

  const links = buildDistrictSisterLinks('OH', '3', 119)!;
  assert.equal(links.spicyGovDistrictUrl, 'https://spicygov.ai/#/entity/place-district/OH-03');
  assert.equal(links.spicyGovCongressUrl, 'https://congress.spicygov.ai/lawmakers/?state=OH');
  assert.ok(links.federationFooterLinks.some((l) => l.href === 'https://ddk.spicygov.ai/find?catalog=eavs-clc'));
  assert.ok(links.federationFooterLinks.every((l) => !l.href.includes('house.gov')));

  const se2IdUrl = buildSe2EntityUrl({ entityId: 'org-runbeck' });
  assert.equal(se2IdUrl, 'https://spicygov.ai/#/entities/org-runbeck');
  const se2SchemeUrl = buildSe2EntityUrl({ scheme: 'ein', identifierValue: '26-3416210' });
  assert.equal(se2SchemeUrl, 'https://spicygov.ai/#/entity/nonprofit/263416210');
  assert.ok(!se2SchemeUrl!.includes('organization-crosswalk'));

  const grant = buildGrantEntityLinks({
    funderName: 'Center for Tech and Civic Life',
    funderEin: '472158694',
    recipientName: 'Example County Elections Fund',
    recipientEin: '36-1234567',
  });
  assert.equal(grant.funderEin, '47-2158694');
  assert.equal(grant.recipientEin, '36-1234567');
  assert.equal(grant.funderUrl, 'https://spicygov.ai/#/entity/nonprofit/472158694');
  assert.equal(grant.recipientUrl, 'https://spicygov.ai/#/entity/nonprofit/361234567');

  assert.equal(buildCourtCaseUrl(998877), 'https://spicygov.ai/#/search?q=998877');
  assert.equal(buildCourtCaseUrl('courtlistener:123', 'https://example.org/ruling'), 'https://example.org/ruling');
  for (const bad of ['http://example.org', 'https://fake@example.org', 'https:broken', 'javascript:void(0)']) {
    assert.equal(buildCourtCaseUrl('Smith & Co.', bad), 'https://spicygov.ai/#/search?q=Smith%20%26%20Co.');
  }
  assert.equal(buildSe2EntityUrl({ entityId: 'org/a?1' }), 'https://spicygov.ai/#/entities/org%2Fa%3F1');
  assert.equal(buildSe2EntityUrl({ scheme: 'ein', identifierValue: '12-3456?' }), 'https://spicygov.ai/#/search?q=12-3456%3F');
  assert.equal(buildSe2EntityUrl({ scheme: 'uei', identifierValue: 'AA & 1' }), 'https://spicygov.ai/#/search?q=AA%20%26%201');
  assert.equal(buildSe2EntityUrl({ scheme: 'ein', identifierValue: ' ' }), null);
  assert.equal(buildCourtCaseUrl('   '), null);
});

test('County Press Kit computes 95% Wilson CI, rejects Infinity counts, escapes Markdown, and exports full CSV receipts', () => {
  const packet = buildCountyPressKit(SAMPLE_PRESS_KIT_INPUT);
  assert.equal(packet.hasVerifiedSha256, true);
  assert.equal(packet.measures.length, 3);
  const mail = packet.measures[0]!;
  assert.equal(mail.exactFraction, '1,500 / 100,000');
  assert.ok(mail.wilsonCI !== null);
  assert.match(mail.formattedWilsonCI!, /1\.43% – 1\.58%/);
  // Infinity denominator must not emit "10 / ∞".
  assert.equal(packet.measures[2]!.exactFraction, 'Not reported');
  assert.equal(packet.measures[2]!.denominator, null);

  // Null SHA-256 must point honestly to the active release manifest (never "unverified-local-snapshot").
  const unpinned = buildCountyPressKit({ ...SAMPLE_PRESS_KIT_INPUT, datasetSha256: null });
  assert.equal(unpinned.hasVerifiedSha256, false);
  assert.match(unpinned.datasetSha256, /dad\.spicygov\.ai\/ddk-catalogs\/eavs-clc\/current\.json/);

  const md = formatPressKitMarkdown(packet);
  assert.match(md, /Franklin County, OH \(2024\)/);
  assert.match(md, /1,500 \/ 100,000/);
  assert.match(md, /\\\| pipe/);
  assert.match(md, /\\`code\\`/);
  assert.doesNotMatch(md, /Sample county erratum note\nwith newline/);
  assert.doesNotMatch(md, /\/Users\//);

  const csv = formatPressKitCsv(packet);
  assert.match(csv, /'=SUM\(A1:A2\) Check/);
  assert.match(csv, /errata_summary,wording_limitations,source_table_alias,source_table_sha256,active_release_id/);
  assert.match(csv, /Counts reflect official filings as reported to the EAC\./);
  assert.match(csv, /3de84c1f6087f0bd/);

  // 'unknown' release ID and malformed SHA-256 fail closed cleanly.
  const badMeta = buildCountyPressKit({
    ...SAMPLE_PRESS_KIT_INPUT,
    activeReleaseId: 'unknown',
    datasetSha256: 'not-a-sha256',
  });
  assert.equal(badMeta.activeReleaseId, null);
  assert.equal(badMeta.hasVerifiedSha256, false);
  assert.equal(badMeta.datasetSha256, PRESS_KIT_FALLBACK_MANIFEST_NOTE);
  assert.doesNotMatch(formatPressKitMarkdown(badMeta), /Release:/);
});

test('Vendor ledger strictly separates actual payments from contract ceilings, validates portalCount, and flags Liberty Vote & Chicago BOEC', () => {
  const ledger = buildVendorLedger(SAMPLE_VENDOR_ROWS, 15);
  assert.equal(ledger.exceptionPill, '15 public spending websites');
  assert.match(ledger.scopeSentence, /cannot show national market share/);
  assert.equal(ledger.actualPayments.label, 'Money actually paid');
  assert.equal(ledger.contractCeilings.label, 'Maximum contract value (not actual spending)');
  // Each checkbook covers its own years, so no total of them is shown, of either kind.
  for (const part of [ledger, ledger.actualPayments, ledger.contractCeilings]) assert.ok(!Object.keys(part).some((k) => /total/i.test(k)));
  assert.equal(ledger.hasLibertyVoteRebrand, true);
  assert.match(ledger.rebrandFootnote!, /October 2025/);
  assert.equal(ledger.hasChicagoBoard, true);
  assert.match(ledger.chicagoBoardFootnote!, /Chicago Board of Election Commissioners/);

  // Pre-2025 Dominion canonicalCompany still surfaces the Oct 2025 Liberty Vote rebrand footnote.
  const dominionOnly = buildVendorLedger([SAMPLE_VENDOR_ROWS[0]!], 15);
  assert.equal(dominionOnly.hasLibertyVoteRebrand, true);

  assert.throws(() => buildVendorLedger(SAMPLE_VENDOR_ROWS, -1), RangeError);
  assert.equal(buildVendorLedger(SAMPLE_VENDOR_ROWS).portalCount, 0);
  assert.doesNotMatch(buildVendorLedger(SAMPLE_VENDOR_ROWS).exceptionPill, /15-portal|0-portal/);
  assert.throws(() => buildVendorLedger(SAMPLE_VENDOR_ROWS, Number.NaN), RangeError);
  assert.throws(
    () => buildVendorLedger([{ ...SAMPLE_VENDOR_ROWS[0]!, amountUsd: -10 }]),
    RangeError,
  );
});

test('CountyBroadsheet, CountyPressKitDrawer, VendorLedger, and DistrictPage render cleanly with valid ARIA and zero jargon/leaks', () => {
  const broadsheetHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      null,
      React.createElement(CountyBroadsheet, {
        stateAbbr: 'OH',
        stateName: 'Ohio',
        districtCode: '3',
        districtName: 'Ohio District 3',
        congress: 119,
        year: 2024,
        hasSplitCounties: true,
        localMetrics: [
          {
            key: 'mail_rejection_rate',
            label: 'Mail ballots rejected',
            formattedValue: '1.5%',
            formattedRange: '1.1% to 2.2%',
            peerMedian: '1.1%',
            isEstimatedRange: true,
          },
        ],
        counties: [{ fips: '39049', name: 'Franklin County', stateAbbr: 'OH', detail: 'All of district' }],
      }),
    ),
  );
  assert.match(broadsheetHtml, /Run by your county &amp; state/);
  assert.match(broadsheetHtml, /Your federal representative in Congress/);
  assert.match(broadsheetHtml, /Estimated district range/);
  assert.doesNotMatch(broadsheetHtml, /My Ballot|My Congress/, 'slogans say nothing about the district');
  assert.match(broadsheetHtml, /https:\/\/spicygov\.ai\/#\/entity\/place-district\/OH-03/);
  assert.match(broadsheetHtml, /https:\/\/congress\.spicygov\.ai\/lawmakers\/\?state=OH/);
  assert.doesNotMatch(broadsheetHtml, /house\.gov/);
  assert.doesNotMatch(broadsheetHtml, /role="tabpanel"|#district-counties-heading/);
  assert.equal((broadsheetHtml.match(/href="https:\/\/congress\.spicygov\.ai/g) ?? []).length, 1);
  assert.equal((broadsheetHtml.match(/href="https:\/\/spicygov\.ai/g) ?? []).length, 1);
  assert.match(broadsheetHtml, /Find .*lawmakers/);
  assert.match(broadsheetHtml, /aria-hidden="true">↗<\/span><span class="sr-only"> \(opens in new tab\)/);
  assert.match(broadsheetHtml, /Local election offices here/);
  assert.match(broadsheetHtml, /min-h-\[44px\][^>]*>Franklin County, OH<\/a>/);

  const pressKitHtml = renderToStaticMarkup(
    React.createElement(CountyPressKitDrawer, {
      input: SAMPLE_PRESS_KIT_INPUT,
      defaultOpen: true,
    }),
  );
  assert.match(pressKitHtml, /Verify &amp; cite this data/);
  assert.match(pressKitHtml, /role="dialog"/);
  assert.match(pressKitHtml, /aria-modal="true"/);
  assert.match(pressKitHtml, /overscroll-contain/);
  assert.match(pressKitHtml, /<caption class="sr-only">Press kit measure receipts for Franklin County, OH \(2024\)<\/caption>/);
  assert.match(pressKitHtml, /<th scope="col">Measure<\/th>/);
  assert.match(pressKitHtml, /1,500 \/ 100,000/);
  assert.match(pressKitHtml, /Count \(out of total\)/);
  assert.match(pressKitHtml, /Range by chance alone \(95%\)/);
  assert.match(pressKitHtml, /full counts, not a sample, so please don’t report it as a margin of error/);
  assert.match(pressKitHtml, /Typical peer/);
  assert.match(pressKitHtml, /What don&#x27;t we know\?/);
  assert.match(pressKitHtml, /<textarea[^>]*border-\[var\(--ink-muted\)\]/);
  assert.doesNotMatch(pressKitHtml, /shadow-2xl/);
  assert.match(pressKitHtml, /Download CSV/);

  const ledgerHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      null,
      React.createElement(VendorLedger, {
        rows: SAMPLE_VENDOR_ROWS,
        portalCount: 15,
        grantLinks: [
          buildGrantEntityLinks({
            funderName: 'CTCL',
            funderEin: '47-2158694',
            recipientName: 'Example Board',
            recipientEin: '36-1234567',
          }),
        ],
        courtCases: [
          { title: 'Sample Purcell Case', court: 'U.S. Supreme Court', href: buildCourtCaseUrl(42)! },
        ],
      }),
    ),
  );
  assert.match(ledgerHtml, /15 public spending websites/);
  assert.match(ledgerHtml, /cannot show national market share\./);
  assert.match(ledgerHtml, /Money actually paid/);
  assert.match(ledgerHtml, /Maximum contract value \(not actual spending\)/);
  assert.match(ledgerHtml, /<caption class="sr-only">Money actually paid<\/caption>/);
  assert.match(ledgerHtml, /<th scope="col"[^>]*>.*Sort by Vendor/);
  assert.match(ledgerHtml, /aria-sort="descending"/);
  assert.match(ledgerHtml, /href="\/places\/il\/17031"[^>]*>Cook County, IL<\/a>/);
  assert.doesNotMatch(ledgerHtml, /role="tabpanel"/);
  assert.match(ledgerHtml, /role="tab"[^>]*min-h-\[44px\][^>]*py-2/);
  assert.match(ledgerHtml, /min-h-\[44px\][^"]*">CTCL <span aria-hidden="true">↗<\/span><span class="sr-only"> \(opens in new tab\)<\/span><\/a>/);
  assert.match(ledgerHtml, /min-h-\[44px\][^"]*">Sample Purcell Case <span aria-hidden="true">↗<\/span>/);
  assert.doesNotMatch(ledgerHtml, /\$1,700,000/);
  assert.doesNotMatch(ledgerHtml, /\$20,200,000/);
  assert.match(ledgerHtml, /Liberty Vote/);

  // DistrictPage integration: missing measure must NOT be tagged "(Estimated district range)",
  // and data.counties must flow into CountyBroadsheet's "Local election offices here".
  const districtData: DistrictDetailResponse = {
    geoid: '3903',
    stateAbbr: 'OH',
    stateName: 'Ohio',
    name: 'Ohio District 3',
    code: '3',
    congress: 119,
    year: 2024,
    availableYears: [2024],
    usesLaterLines: false,
    offices: { kind: 'county', count: 1, splitCount: 1 },
    counties: [
      {
        fips: '39049',
        name: 'Franklin County',
        shareOfDistrict: 1,
        shareOfCounty: 0.58,
        mailRejectionRate: 0.015,
        purgeRate: 0.06,
        shown: { mail_rejection_rate: '1.5%', purge_rate: '6.0%' },
      },
    ],
    neighbors: [],
    measures: [
      {
        key: 'mail_rejection_rate',
        topicSlug: 'mail-voting',
        label: 'Mail ballots rejected',
        formattedValue: null,
        formattedRange: null,
        isExact: false,
        status: 'not_reported',
        statusLabel: 'No number',
        formattedMedian: '1.1%',
        value: null,
        low: null,
        high: null,
        median: 0.011,
        p25: 0.008,
        p75: 0.016,
        plainSentence: 'No usable number.',
      },
    ],
  };
  const districtHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ['/places/oh/districts/3'] },
      React.createElement(
        Routes,
        null,
        React.createElement(Route, {
          path: '/places/:state/districts/:code',
          element: React.createElement(
            DistrictPage as React.ComponentType<{ initialData?: DistrictDetailResponse | null }>,
            { initialData: districtData },
          ),
        }),
      ),
    ),
  );
  assert.doesNotMatch(districtHtml, /\(Estimated district range\)/);
  assert.match(districtHtml, /Local election offices here/);
  assert.match(districtHtml, /Franklin County, OH/);
  assert.match(districtHtml, /All of district/);
  assert.match(districtHtml, /https:\/\/spicygov\.ai\/#\/entity\/place-district\/OH-03/);
  assert.doesNotMatch(districtHtml, /house\.gov/);

  // Real catalog provenance resolver picks the office-count SHA-256, excludes state-only
  // mart-1-turnout-residual-votes, rejects 'unknown'/malformed SHAs, and round-trips through static catalog.json.
  assert.equal((COUNTY_PRESS_KIT_SOURCE_ALIASES as readonly string[]).includes('mart-1-turnout-residual-votes'), false);
  assert.equal((COUNTY_PRESS_KIT_SOURCE_ALIASES as readonly string[]).includes('polling-wait-times-mrp-county'), true);
  assert.equal((COUNTY_PRESS_KIT_SOURCE_ALIASES as readonly string[]).includes('mart-7-equity-disability-tribal-litigation'), false);
  assert.ok(COUNTY_PRESS_KIT_SOURCE_ALIASES.includes('timeseries'));

  const realSha = 'a'.repeat(64);
  const secondSha = 'b'.repeat(64);
  const provenance = resolveCountyPressKitProvenance({
    activeReleaseId: '3de84c1f6087f0bd',
    tableMap: new Map([
      ['timeseries', { url: 'https://dad.spicygov.ai/timeseries.parquet', rows: 100, sizeBytes: 1000, sha256: realSha }],
      ['mart-4-polling-access-voter-exp', { url: 'https://dad.spicygov.ai/m4.parquet', rows: 100, sizeBytes: 1000, sha256: secondSha }],
    ]),
  });
  assert.equal(provenance.activeReleaseId, '3de84c1f6087f0bd');
  assert.equal(provenance.datasetAlias, 'timeseries');
  assert.equal(provenance.datasetSha256, realSha);
  assert.equal(provenance.sourceDatasets.length, 2);

  // Planted negative controls: 'unknown' release -> null; malformed primary SHA falls back to next valid 64-hex table; empty tableMap -> null SHA.
  const fallbackProv = resolveCountyPressKitProvenance({
    activeReleaseId: 'unknown',
    tableMap: new Map([
      ['timeseries', { url: 'https://dad.spicygov.ai/timeseries.parquet', rows: 100, sizeBytes: 1000, sha256: 'short-bad-sha' }],
      ['polling-wait-times-mrp-county', { url: 'https://dad.spicygov.ai/w.parquet', rows: 100, sizeBytes: 1000, sha256: secondSha }],
    ]),
  });
  assert.equal(fallbackProv.activeReleaseId, null);
  assert.equal(fallbackProv.datasetAlias, 'polling-wait-times-mrp-county');
  assert.equal(fallbackProv.datasetSha256, secondSha);
  const emptyFields = countyPressKitFields({ activeReleaseId: 'unknown', tableMap: new Map() });
  assert.equal(emptyFields.activeReleaseId, null);
  assert.equal(emptyFields.pressKitProvenance.datasetSha256, null);
  assert.equal(emptyFields.pressKitProvenance.datasetAlias, 'timeseries');

  // Static-build catalog.json strip + browser tableMap reconstruction preserves verified sha256.
  const strippedCatalog = JSON.parse(
    JSON.stringify({
      activeReleaseId: '3de84c1f6087f0bd',
      datasets: [
        { alias: 'timeseries', url: 'https://dad.spicygov.ai/timeseries.parquet', rows: 100, sizeBytes: 1000, sha256: realSha, columnDetails: [], files: [], fileCount: 1 },
      ],
    }),
  ) as { activeReleaseId: string; datasets: Array<{ alias: string; url: string; rows: number; sizeBytes: number; sha256?: string | null }> };
  const reconstructedMap = new Map(
    strippedCatalog.datasets.map((d) => [d.alias, { url: d.url ?? '', rows: d.rows, sizeBytes: d.sizeBytes, sha256: d.sha256 ?? null }]),
  );
  assert.equal(
    resolveCountyPressKitProvenance({ activeReleaseId: strippedCatalog.activeReleaseId, tableMap: reconstructedMap }).datasetSha256,
    realSha,
  );

  // Markdown includes only the digests for measures in the packet.
  const multiMd = formatPressKitMarkdown(
    buildCountyPressKit({
      ...SAMPLE_PRESS_KIT_INPUT,
      datasetAlias: provenance.datasetAlias,
      datasetSha256: provenance.datasetSha256,
      activeReleaseId: provenance.activeReleaseId,
      sourceDatasets: provenance.sourceDatasets,
    }),
  );
  assert.match(multiMd, /Source table/);
  assert.match(multiMd, new RegExp(realSha));
  assert.doesNotMatch(multiMd, new RegExp(secondSha)); // No polling measure in this packet.

  // CountyBroadsheet with >6 counties displays truncation note and jump link to the full counties table.
  const manyCountiesHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      null,
      React.createElement(CountyBroadsheet, {
        stateAbbr: 'TX',
        stateName: 'Texas',
        districtCode: '13',
        districtName: 'Texas District 13',
        allCountiesHref: '#district-counties-heading',
        congress: 119,
        year: 2024,
        hasSplitCounties: true,
        localMetrics: [],
        counties: Array.from({ length: 8 }, (_, idx) => ({
          fips: `4800${idx + 1}`,
          name: `County ${idx + 1}`,
          stateAbbr: 'TX',
          detail: 'Part of district',
        })),
      }),
    ),
  );
  assert.match(manyCountiesHtml, /Showing 6 of 8 counties\./);
  assert.match(manyCountiesHtml, /href="#district-counties-heading"/);

  // CountyPage integration: wires real release ID + verified dataset SHA-256 (zero phantom 'county-rates').
  const countyData: CountyDetailResponse = {
    fips: '39049',
    countyName: 'Franklin County',
    stateAbbr: 'OH',
    stateName: 'Ohio',
    year: 2024,
    availableYears: [2024],
    yearToCome: null,
    peerGroupLabel: 'large counties',
    peerCount: 100,
    similarCounties: [],
    districts: [],
    districtCongress: 119,
    registeredVoters: 900_000,
    turnoutTotal: 600_000,
    ruralPct: 2,
    formattedRuralPct: '2%',
    heldBack: null,
    inconsistent: null,
    changed: null,
    unusual: null,
    shown: { registered: '900,000', ballots: '600,000' },
    unknowns: ['Sample county caveat.'],
    crossingCity: null,
    missingYear: null,
    waitYear: 2024,
    reportingPct: 0.98,
    reportingTier: 'high',
    hasLiveWaitFeed: false,
    liveWaitFeedId: null,
    summarySentence: 'Franklin County summary.',
    registryPollingSiteCount: null,
    registryDropboxCount: null,
    registryEarlyVoteSiteCount: null,
    registryAdaAccessibleShare: null,
    registryIsPartialCountyFeed: false,
    registryCoveredJurisdictionName: null,
    localContext: [],
    measures: [],
    history: [],
    findings: [],
    rules: [],
    changeLog: [],
    courtCaseTotal: 0,
    companionTables: [],
    activeReleaseId: provenance.activeReleaseId,
    pressKitProvenance: provenance,
    errata: [],
  };
  const countyHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ['/places/oh/39049'] },
      React.createElement(
        Routes,
        null,
        React.createElement(Route, {
          path: '/places/:state/:fips',
          element: React.createElement(
            CountyPage as React.ComponentType<{ initialData?: CountyDetailResponse | null }>,
            { initialData: countyData },
          ),
        }),
      ),
    ),
  );
  assert.match(countyHtml, /Verify &amp; cite this data/);
  assert.doesNotMatch(countyHtml, /county-rates/);
  assert.doesNotMatch(countyHtml, /unverified-local-snapshot/);

  const openCountyDrawerHtml = renderToStaticMarkup(
    React.createElement(CountyPressKitDrawer, {
      defaultOpen: true,
      input: {
        countyFips: countyData.fips,
        countyName: countyData.countyName,
        stateAbbr: countyData.stateAbbr,
        stateName: countyData.stateName,
        year: countyData.year,
        peerGroupLabel: countyData.peerGroupLabel,
        peerCount: countyData.peerCount,
        measures: countyData.measures,
        errata: countyData.errata,
        wordingLimitations: countyData.unknowns ?? [],
        datasetAlias: provenance.datasetAlias,
        datasetSha256: provenance.datasetSha256,
        activeReleaseId: provenance.activeReleaseId,
        sourceDatasets: provenance.sourceDatasets,
      },
    }),
  );
  assert.match(openCountyDrawerHtml, /timeseries/);
  assert.match(openCountyDrawerHtml, new RegExp(realSha));
  assert.match(openCountyDrawerHtml, /3de84c1f6087f0bd/);
  assert.match(openCountyDrawerHtml, /All 2 source table digests/);
  assert.match(openCountyDrawerHtml, /<summary class="[^"]*min-h-\[44px\][^"]*">All 2 source table digests<\/summary>/);
  assert.match(openCountyDrawerHtml, new RegExp(secondSha));
  assert.doesNotMatch(openCountyDrawerHtml, /county-rates/);
  assert.doesNotMatch(openCountyDrawerHtml, /See active release manifest/);

  const combinedText = `${broadsheetHtml} ${pressKitHtml} ${ledgerHtml} ${districtHtml} ${countyHtml}`.replace(/<[^>]+>/g, ' ');
  assert.doesNotMatch(combinedText, BANNED_ESSAY_JARGON_RE);
  assert.doesNotMatch(combinedText, /\bNaN\b/);
  assert.doesNotMatch(combinedText, /\/Users\//);
});

test('County receipts cite the offices that supplied the counts, even when the answer table differs', async () => {
  const office = {
    Year: 2024, State_Abbr: 'MA', county_fips: '25001', regist_actv: 160, remov_tot: 24, remov_novote: 12,
    turnout_tot: 150, turnout_ed: 110, mail_trans_tot: 35, mail_ret: 30, dropbox_tot: 12, pollplace_ed_tot: 15, prov_rej: 12,
  };
  const officeSha = 'a'.repeat(64);
  const martSha = 'b'.repeat(64);
  const table = { url: '', rows: 2, sizeBytes: 1000 };
  const store = buildCoreStoreFromTables({
    catalog: {
      fetchedAt: 0, catalogVersion: 'test', activeReleaseId: 'test', releaseManifestUrl: '', datasets: [],
      tableMap: new Map([
        ['mart-2-mail-rejection-lost-votes', { ...table, sha256: martSha }],
        ['mart-4-polling-access-voter-exp', { ...table, sha256: 'c'.repeat(64) }],
        ['timeseries', { ...table, sha256: officeSha }],
      ]),
    },
    dimStates: [{ State_Abbr: 'MA', state_fips: '25', state_full: 'Massachusetts', eavs_reporting_grain: 'municipality' }],
    dimCounties: [{ county_fips_2022: '25001', State_Abbr: 'MA', county_name: 'BARNSTABLE COUNTY', is_statistical_county_rollup: true }],
    mart2: [{ Year: 2024, State_Abbr: 'MA', county_fips_2022: '25001', eavs_mail_rej_tot: 33, eavs_mail_ret: 300, eavs_mail_rejection_rate: 0.11 }],
    timeseries: [
      { ...office, FIPSCode: '2500100001', regist_tot: 800, mail_rej_tot: 13 },
      { ...office, FIPSCode: '2500100002', regist_tot: 200, mail_rej_tot: -99 },
    ],
    errataRows: [], ericTimeline: [],
  });
  const county = await withCoreStoreForTest(store, () => getCountyDetail('25001', 2024));
  assert.ok(county?.pressKitProvenance);
  const input: CountyPressKitInput = {
    ...county, ...county.pressKitProvenance, countyFips: county.fips, wordingLimitations: county.unknowns ?? [],
  };
  const packet = buildCountyPressKit(input);
  const csv = parseCsv(formatPressKitCsv(packet));
  const md = formatPressKitMarkdown(packet);
  const html = renderToStaticMarkup(React.createElement(CountyPressKitDrawer, { input, defaultOpen: true })).split('<textarea')[0]!;
  assert.equal(csv.length, 11);
  // The second office has returns but no rejection count. Both counts must come from the first office alone.
  const pairs = county.measures.filter((m) => m.numerator !== null && m.denominator !== null);
  assert.deepEqual(pairs.map((m) => [m.numerator, m.denominator]), [
    [13, 30], [60, 70], [48, 1000], [24, 1000], [220, 30], [24, 320], [24, 300],
  ]);
  for (const m of pairs) {
    const row = csv.find((r) => r.measure_key === m.key)!;
    assert.equal(m.sourceTableAlias, 'timeseries', m.key);
    assert.equal(m.sourceTableSha256, officeSha, m.key);
    assert.equal(row.source_table_alias, 'timeseries');
    assert.equal(row.source_table_sha256, officeSha);
    assert.equal(row.numerator_k, String(m.numerator));
    assert.equal(row.denominator_n, String(m.denominator));
    assert.ok(md.split('\n').some((line) => line.startsWith('| ' + m.label + ' |') && line.includes(officeSha)));
  }
  assert.ok(!md.includes(martSha) && !html.includes(martSha));
  const mail = pairs.find((m) => m.key === 'mail_rejection_rate')!;
  assert.equal(mail.partialCoverage, 0.8);
  assert.match(mail.coverageNote!, /about 80% of the voters in Barnstable County/);
  const row = csv.find((r) => r.measure_key === mail.key)!;
  assert.equal(row.filing_status, 'Partial coverage');
  assert.equal(row.publishable_as_fact, 'false');
  assert.equal(row.partial_coverage, '0.8');
  assert.equal(row.coverage_note, mail.coverageNote);
  for (const output of [html, md]) {
    assert.match(output, /Partial coverage/);
    assert.ok(output.includes(mail.coverageNote!));
    assert.doesNotMatch(output, /No notices are recorded/);
  }
  const returns = csv.find((r) => r.measure_key === 'mail_return_rate')!;
  assert.equal(returns.filing_status, 'No notice');
  assert.equal(returns.publishable_as_fact, 'true');
  assert.equal(returns.partial_coverage, '');
  assert.equal(returns.coverage_note, '');
});

test('Partial coverage blocks unqualified claims even if only the share or the note survives', () => {
  const mail = SAMPLE_PRESS_KIT_INPUT.measures[0]!;
  const packet = buildCountyPressKit({
    ...SAMPLE_PRESS_KIT_INPUT, errata: [], sourceDatasets: [{ alias: 'timeseries', sha256: 'a'.repeat(64) }],
    measures: [
      { ...mail, partialCoverage: 0.5 },
      { ...mail, coverageNote: 'One office did not report.', usesChanged: true },
      { ...mail, coverageNote: null, partialCoverage: null },
    ],
  });
  const rows = parseCsv(formatPressKitCsv(packet));
  assert.deepEqual(rows.map((r) => r.publishable_as_fact), ['false', 'false', 'true']);
  assert.match(rows[0]!.filing_status!, /Partial coverage/);
  assert.match(rows[0]!.coverage_note!, /50%/);
  assert.match(rows[1]!.filing_status!, /Changed.*Partial coverage/);
  assert.equal(rows[1]!.coverage_note, 'One office did not report.');
  assert.match(formatPressKitMarkdown(packet), /50%/);
});

test('Direct measures keep their own digests and no measure borrows a missing or malformed digest', () => {
  const direct = [
    ['mart-4-polling-access-voter-exp', 'voters_per_pollworker'],
    ['mart-6-governance-finance-shocks', 'spending_per_voter'],
    ['polling-wait-times-mrp-county', 'wait_minutes'],
    ['transparency-scorecard-jurisdiction', 'reporting_score'],
  ] as const;
  const sourceDatasets = direct.map(([alias], i) => ({ alias, sha256: String(i + 1).repeat(64) }));
  const measures = direct.map(([, key]) => ({ ...SAMPLE_PRESS_KIT_INPUT.measures[0]!, key, label: key }));
  const input = { ...SAMPLE_PRESS_KIT_INPUT, measures, sourceDatasets: [...sourceDatasets].reverse(), errata: [] };
  const packet = buildCountyPressKit(input);
  const csv = parseCsv(formatPressKitCsv(packet));
  const md = formatPressKitMarkdown(packet).split('\n');
  for (const [i, [alias, key]] of direct.entries()) {
    const row = csv.find((r) => r.measure_key === key)!;
    const sha = sourceDatasets[i]!.sha256;
    assert.equal(row.source_table_alias, alias);
    assert.equal(row.source_table_sha256, sha);
    assert.equal(row.publishable_as_fact, 'true');
    assert.ok(md.some((line) => line.startsWith('| ' + key + ' |') && line.includes(alias) && line.includes(sha)));
  }
  const oldMart = { alias: 'mart-2-mail-rejection-lost-votes', sha256: 'd'.repeat(64) };
  const staleRate = { ...SAMPLE_PRESS_KIT_INPUT.measures[0]!, sourceTableAlias: oldMart.alias, sourceTableSha256: oldMart.sha256 };
  for (const sources of [undefined, [oldMart, { alias: 'timeseries', sha256: 'malformed' }]]) {
    const mismatched = buildCountyPressKit({
      ...input, measures: [staleRate, ...measures], datasetAlias: oldMart.alias, datasetSha256: oldMart.sha256, sourceDatasets: sources,
    });
    for (const row of parseCsv(formatPressKitCsv(mismatched))) {
      assert.equal(row.source_table_sha256, '');
      assert.equal(row.publishable_as_fact, 'false');
    }
    assert.doesNotMatch(formatPressKitMarkdown(mismatched), /malformed/);
  }
});

test('Drawer and both exports keep the filed number, correction, anomaly, reasons and basis together', () => {
  const input: CountyPressKitInput = {
    ...SAMPLE_PRESS_KIT_INPUT,
    measures: [{ ...SAMPLE_PRESS_KIT_INPUT.measures[0]!, value: null, statusLabel: 'Inconsistent', formattedValue: 'Inconsistent' }],
    inconsistent: {
      note: 'The records disagree.', files: [], reasons: ['More rejections than returns.'],
      numbers: [{ label: 'Rejected mail ballots', filed: '140', others: [{ label: 'Returned', value: '120' }] }],
    },
    changed: {
      note: 'The filing was corrected.', files: [], reasons: ['The rows were switched.'], places: [], tables: ['survey-changed-values'],
      numbers: [{ label: 'Ballots cast', filed: '238', others: [{ label: 'What we use', value: '283' }] }],
    },
    unusual: {
      note: 'This office reported a large change.', counts: ['registered'], reasons: ['Other surveys were lower.'],
      places: [], files: [], numbers: [{ label: 'Registered voters', filed: '951', others: [] }],
    },
    errata: [
      { year: '2024', item: 'mail_trans_tot;mail_ret;mail_rej_tot;turnout_mail', issue: 'Filed counts conflict.', basis: 'contradiction', source: 'Survey; eavs/aggregate.py; companions/mart.py' },
      { year: '2024', item: 'regist_tot', issue: 'Review the count.', basis: 'judgment', source: 'answers/assets/upstream_errata.csv' },
    ],
  };
  const packet = buildCountyPressKit(input);
  const html = renderToStaticMarkup(React.createElement(CountyPressKitDrawer, { input, defaultOpen: true })).split('<textarea')[0]!;
  const csv = formatPressKitCsv(packet);
  const md = formatPressKitMarkdown(packet);
  for (const output of [html, md, csv]) {
    for (const text of ['Inconsistent', '140', '120', 'More rejections than returns.', 'Changed', '238', '283', 'The rows were switched.',
      'Unusual, not proven wrong', '951', 'Other surveys were lower.', 'judgment', 'contradiction', '/how-we-know#errata']) {
      assert.ok(output.includes(text), text);
    }
    assert.doesNotMatch(output, /\.py\b|upstream_errata\.csv|wording\.json|mail_trans_tot/);
    assert.match(output, /mail ballots sent out, mail ballots sent back, mail ballots rejected/);
  }
  assert.match(md, /## Data integrity notices/);
  assert.match(html, /Data integrity notices/);
  assert.match(html, /href="\/how-we-know#errata"/);
  assert.match(md, /\]\(https:\/\/vote\.civictechdc\.org\/how-we-know#errata\)/);
  const [row] = parseCsv(csv);
  assert.match(row!.filing_status!, /inconsistent/i);
  assert.equal(row!.publishable_as_fact, 'false');
  assert.match(row!.errata_basis!, /contradiction/);
  assert.equal(row!.wilson_ci_95, '');
  assert.doesNotMatch(md, /1\.43%/);
  assert.match(formatPressKitCsv(buildCountyPressKit({ ...input, measures: [] })), /Other surveys were lower/);
});

test('Missing counts never become Wilson intervals or claims of fact', () => {
  const measures = [-66, -77, -88, -99].map((denominator) => ({
    ...SAMPLE_PRESS_KIT_INPUT.measures[0]!, value: null, denominator, numerator: null,
    formattedValue: 'Missing', wilsonCI: { rate: 1, low: 1, high: 1, n: 42 },
  }));
  const packet = buildCountyPressKit({ ...SAMPLE_PRESS_KIT_INPUT, measures, errata: [] });
  const rows = parseCsv(formatPressKitCsv(packet));
  assert.equal(rows.length, 4);
  assert.deepEqual(rows.map((r) => r.formatted_value), ['Not asked', 'Valid skip', 'Does not apply', 'Not available']);
  for (const row of rows) {
    assert.equal(row.denominator_n, '');
    assert.equal(row.wilson_ci_95, '');
    assert.equal(row.publishable_as_fact, 'false');
  }
});

test('A usable value still carries a notice when its filing changed or relied on an unusual count', () => {
  const original = SAMPLE_PRESS_KIT_INPUT.measures[0]!;
  const rows = parseCsv(formatPressKitCsv(buildCountyPressKit({
    ...SAMPLE_PRESS_KIT_INPUT,
    sourceDatasets: COUNTY_PRESS_KIT_SOURCE_ALIASES.map((alias) => ({ alias, sha256: '0'.repeat(64) })),
    measures: [
      { ...original, usesChanged: true },
      { ...original, key: 'purge_rate', usesUnusual: true },
      { ...original, key: 'mail_return_rate' },
      { ...original, key: 'nonvoting_removal_rate' },
      { ...original, key: 'provisional_rejection_per_1k', usesHeldCount: true },
      { ...original, numerator: 12, denominator: 5 },
      { ...original, numerator: 0, denominator: 0 },
    ],
    errata: [{ year: '2024', item: 'mail_trans_tot', issue: 'Sent count disputed.', source: 'Survey', basis: 'judgment' }],
  })));
  assert.deepEqual(rows.map((r) => r.filing_status), [
    'Changed', 'Unusual, not proven wrong', 'Reporting error', 'No notice', 'Inconsistent', 'Inconsistent', 'Inconsistent',
  ]);
  assert.deepEqual(rows.map((r) => r.publishable_as_fact), ['false', 'false', 'false', 'true', 'false', 'false', 'false']);
  assert.equal(rows[0]!.formatted_value, '1.5%');
  assert.equal(rows[1]!.formatted_value, '1.5%');
  for (const row of rows.slice(-2)) {
    assert.equal(row.formatted_value, 'Inconsistent');
    assert.equal(row.wilson_ci_95, '');
  }
});

test('Official state-replaced counts (action=set) are marked Changed, not Inconsistent', async () => {
  // Uses real answers/assets/corrections.csv row IN_2018_EARLY_BALLOTS_TWICE (action=set, turnout_tot=7920).
  const store = buildCoreStoreFromTables({
    catalog: {
      activeReleaseId: 'rel-set-test',
      datasets: [],
      tableMap: new Map([['mart-7-equity-disability-tribal-litigation', { sha256: '0'.repeat(64) }]]),
    } as unknown as Parameters<typeof buildCoreStoreFromTables>[0]['catalog'],
    dimStates: [{ State_Abbr: 'IN', state_fips: '18', state_full: 'Indiana', is_territory: false }],
    dimCounties: [{ county_fips_2022: '18143', State_Abbr: 'IN', county_name: 'Scott County' }],
    timeseries: [
      { eavs_row_id: '2018|IN|1814300000|SCOTT COUNTY|1', Year: 2018, State_Abbr: 'IN', FIPSCode: '1814300000', county_fips: '18143', Jurisdiction_Name: 'SCOTT COUNTY', regist_tot: 15_000, turnout_tot: 7920, prov_cast: 100, prov_rej_tot: 10 },
    ],
    mart4: [{ Year: 2018, State_Abbr: 'IN', county_fips_2022: '18143', eavs_turnout_tot: 7920 }],
    mart7: [{ Year: 2018, State_Abbr: 'IN', county_fips_2022: '18143', eavs_prov_rej_per_1k: 1000 * 10 / 7920 }],
    errataRows: [], ericTimeline: [],
  });
  const county = await withCoreStoreForTest(store, () => getCountyDetail('18143', 2018));
  assert.ok(county?.heldBack?.official?.ballots === 7920);
  const prov = county.measures.find((m) => m.key === 'provisional_rejection_per_1k')!;
  assert.equal(prov.usesHeldCount, false);
  const rows = parseCsv(formatPressKitCsv(buildCountyPressKit({
    ...county, ...county.pressKitProvenance!, countyFips: county.fips,
    measures: [{ ...prov, usesChanged: true }],
    errata: [],
    wordingLimitations: county.unknowns ?? [],
  })));
  assert.equal(rows[0]!.filing_status, 'Changed');
});

test('County Press Kit labels spending_per_voter as within-state in modal, Markdown, and CSV, and handles peerCount=0 and withArticle', () => {
  const spendingMeasure = {
    key: 'spending_per_voter',
    label: 'Election spending per voter, per year',
    unit: 'dollars' as const,
    value: 12.09,
    formattedValue: '$12.09',
    numerator: 120_900,
    denominator: 10_000,
    wilsonCI: null,
    peerMedian: 8.02,
    formattedPeerMedian: '$8.02',
    statusLabel: 'Higher than most',
    source: 'State-published county budgets',
  };

  // Without spending comparison, peerSummary omits the within-state spending note.
  const withoutSpending = buildCountyPressKit(SAMPLE_PRESS_KIT_INPUT);
  assert.doesNotMatch(withoutSpending.peerSummary, /Election spending is compared/);

  // With spending comparison (and peerCount > 0), peerSummary, modal, Markdown, and CSV all label within-state clearly.
  const withSpendingInput = {
    ...SAMPLE_PRESS_KIT_INPUT,
    measures: [SAMPLE_PRESS_KIT_INPUT.measures[0]!, spendingMeasure],
  };
  const packet = buildCountyPressKit(withSpendingInput);
  assert.match(packet.peerSummary, /Election spending is compared with the other counties in Ohio\./);

  const md = formatPressKitMarkdown(packet);
  assert.match(md, /\| Typical peer \|/);
  assert.doesNotMatch(md, /\| Typical similar county \|/);
  assert.match(md, /\$8\.02 \(in state\)/);

  const html = renderToStaticMarkup(
    React.createElement(CountyPressKitDrawer, { input: withSpendingInput, defaultOpen: true }),
  );
  assert.match(html, /<th scope="col">Typical peer<\/th>/);
  assert.match(html, /\$8\.02[\s\S]*in state/);

  const csvRows = parseCsv(formatPressKitCsv(packet));
  assert.equal(csvRows.find((r) => r.measure_key === 'mail_rejection_rate')!.comparison_group, 'similar counties');
  assert.equal(csvRows.find((r) => r.measure_key === 'spending_per_voter')!.comparison_group, 'other counties in state');

  // peerCount === 0 + District of Columbia uses withArticle ("the District of Columbia") and keeps spending note.
  const dcZeroPeers = buildCountyPressKit({
    ...withSpendingInput,
    stateAbbr: 'DC',
    stateName: 'District of Columbia',
    peerCount: 0,
    peerGroupLabel: null,
  });
  assert.equal(
    dcZeroPeers.peerSummary,
    'No comparison with similar counties is available. Election spending is compared with the other counties in the District of Columbia.',
  );

  // peerGroupRange renders when comparable; 1 <= peerCount < MIN_PEERS, peerCount=0 with label, empty label, and Infinity do not say "Compared with".
  const range = '75,000 to 250,000 voters, and under 25% of people in rural areas';
  const withRange = buildCountyPressKit({ ...SAMPLE_PRESS_KIT_INPUT, peerGroupLabel: 'large urban counties', peerGroupRange: range, peerCount: 24 });
  assert.equal(withRange.peerSummary, `Compared with 24 large urban counties (${range})`);
  assert.match(formatPressKitMarkdown(withRange), /Compared with 24 large urban counties \(75,000 to 250,000 voters, and under 25% of people in rural areas\)/);

  for (const blocked of [
    { peerCount: 5, peerGroupLabel: 'large urban counties', peerGroupRange: range },
    { peerCount: 0, peerGroupLabel: 'large urban counties', peerGroupRange: range },
    { peerCount: 24, peerGroupLabel: '', peerGroupRange: range },
    { peerCount: Infinity, peerGroupLabel: 'large urban counties', peerGroupRange: range },
  ]) {
    const pkt = buildCountyPressKit({ ...SAMPLE_PRESS_KIT_INPUT, ...blocked });
    assert.equal(pkt.peerSummary, 'No comparison with similar counties is available.');
    assert.doesNotMatch(pkt.peerSummary, /Compared with/);
  }
});
