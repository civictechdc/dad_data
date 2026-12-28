/**
 * Unit & SSR tests for County Broadsheet, County Press Kit, verified sister links,
 * 15-portal Cash-vs-Ceiling archival Vendor Ledger, and DistrictPage/CountyPage wiring (dd-fiqc).
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import {
  buildCountyPressKit,
  buildCourtCaseUrl,
  buildDistrictSisterLinks,
  buildGrantEntityLinks,
  buildSe2EntityUrl,
  buildVendorLedger,
  formatDistrictSlug,
  formatPressKitCsv,
  formatPressKitMarkdown,
  type CountyPressKitInput,
  type VendorPaymentInputRow,
} from './county-press-kit.js';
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
  assert.equal(links.spicyGovCongressUrl, 'https://congress.spicygov.ai/?district=OH-03&congress=119');
  assert.ok(links.federationFooterLinks.every((l) => !l.href.includes('house.gov')));

  const se2IdUrl = buildSe2EntityUrl({ entityId: 'org-runbeck' });
  assert.equal(se2IdUrl, 'https://spicygov.ai/#/entity/org-runbeck');
  const se2SchemeUrl = buildSe2EntityUrl({ scheme: 'ein', identifierValue: '26-3416210' });
  assert.equal(se2SchemeUrl, 'https://spicygov.ai/#/entities?scheme=ein&identifier_value=26-3416210');
  assert.ok(!se2SchemeUrl!.includes('organization-crosswalk'));

  const grant = buildGrantEntityLinks({
    funderName: 'Center for Tech and Civic Life',
    funderEin: '472158694',
    recipientName: 'Example County Elections Fund',
    recipientEin: '36-1234567',
  });
  assert.equal(grant.funderEin, '47-2158694');
  assert.equal(grant.recipientEin, '36-1234567');
  assert.equal(grant.funderUrl, 'https://spicygov.ai/#/entities?scheme=ein&identifier_value=47-2158694');
  assert.equal(grant.recipientUrl, 'https://spicygov.ai/#/entities?scheme=ein&identifier_value=36-1234567');

  assert.equal(buildCourtCaseUrl(998877), 'https://spicygov.ai/#/entity/court-opinion/998877');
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
  assert.match(unpinned.datasetSha256, /dad\.spicygov\.ai\/current\.json/);

  const md = formatPressKitMarkdown(packet);
  assert.match(md, /Franklin County, OH \(2024\)/);
  assert.match(md, /1,500 \/ 100,000/);
  assert.match(md, /\\\| pipe/);
  assert.match(md, /\\`code\\`/);
  assert.doesNotMatch(md, /Sample county erratum note\nwith newline/);
  assert.doesNotMatch(md, /\/Users\//);

  const csv = formatPressKitCsv(packet);
  assert.match(csv, /'=SUM\(A1:A2\) Check/);
  assert.match(csv, /errata_summary,wording_limitations/);
  assert.match(csv, /Counts reflect official filings as reported to the EAC\./);
});

test('Vendor ledger strictly separates actual payments from contract ceilings, validates portalCount, and flags Liberty Vote & Chicago BOEC', () => {
  const ledger = buildVendorLedger(SAMPLE_VENDOR_ROWS, 15);
  assert.equal(ledger.exceptionPill, '15-portal sample');
  assert.equal(ledger.scopeSentence, 'Covers 15 local checkbook portals — not national market share.');
  assert.equal(ledger.actualPayments.label, 'Actual payments made');
  assert.equal(ledger.contractCeilings.label, 'Maximum contract value (not actual spending)');
  assert.equal(ledger.actualPayments.totalUsd, 1_700_000);
  assert.equal(ledger.contractCeilings.totalUsd, 18_500_000);
  assert.equal('combinedTotalUsd' in ledger, false);
  assert.equal(ledger.hasLibertyVoteRebrand, true);
  assert.match(ledger.rebrandFootnote!, /October 2025/);
  assert.equal(ledger.hasChicagoBoard, true);
  assert.match(ledger.chicagoBoardFootnote!, /Chicago Board of Election Commissioners/);

  // Pre-2025 Dominion canonicalCompany still surfaces the Oct 2025 Liberty Vote rebrand footnote.
  const dominionOnly = buildVendorLedger([SAMPLE_VENDOR_ROWS[0]!], 15);
  assert.equal(dominionOnly.hasLibertyVoteRebrand, true);

  assert.throws(() => buildVendorLedger(SAMPLE_VENDOR_ROWS, 0), RangeError);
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
  assert.match(broadsheetHtml, /My Ballot/);
  assert.match(broadsheetHtml, /My Congress/);
  assert.match(broadsheetHtml, /https:\/\/spicygov\.ai\/#\/entity\/place-district\/OH-03/);
  assert.match(broadsheetHtml, /https:\/\/congress\.spicygov\.ai\/\?district=OH-03&amp;congress=119/);
  assert.doesNotMatch(broadsheetHtml, /house\.gov/);
  // Desktop columns must not have role="tabpanel" pointing to a md:hidden tab.
  assert.doesNotMatch(broadsheetHtml, /role="tabpanel"/);

  const pressKitHtml = renderToStaticMarkup(
    React.createElement(CountyPressKitDrawer, {
      input: SAMPLE_PRESS_KIT_INPUT,
      defaultOpen: true,
    }),
  );
  assert.match(pressKitHtml, /Verify &amp; cite this data/);
  assert.match(pressKitHtml, /role="dialog"/);
  assert.match(pressKitHtml, /aria-modal="true"/);
  assert.match(pressKitHtml, /1,500 \/ 100,000/);
  assert.match(pressKitHtml, /95% Wilson CI/);
  assert.match(pressKitHtml, /Download CSV/);

  const ledgerHtml = renderToStaticMarkup(
    React.createElement(VendorLedger, {
      rows: SAMPLE_VENDOR_ROWS,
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
  );
  assert.match(ledgerHtml, /15-portal sample/);
  assert.match(ledgerHtml, /Covers 15 local checkbook portals — not national market share\./);
  assert.match(ledgerHtml, /Actual payments made/);
  assert.match(ledgerHtml, /Maximum contract value \(not actual spending\)/);
  assert.match(ledgerHtml, /\$1,700,000/);
  assert.match(ledgerHtml, /\$18,500,000/);
  assert.doesNotMatch(ledgerHtml, /\$20,200,000/);
  assert.match(ledgerHtml, /Liberty Vote/);

  // DistrictPage integration: missing measure must NOT be tagged "(Estimated district range)".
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
    counties: [],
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
  assert.match(districtHtml, /https:\/\/spicygov\.ai\/#\/entity\/place-district\/OH-03/);
  assert.doesNotMatch(districtHtml, /house\.gov/);

  // CountyPage integration: renders "Verify & cite this data" trigger cleanly without toolbar overflow.
  const countyData: CountyDetailResponse = {
    fips: '39049',
    countyName: 'Franklin County',
    stateAbbr: 'OH',
    stateName: 'Ohio',
    year: 2024,
    availableYears: [2024],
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
    localContext: [],
    measures: [],
    history: [],
    findings: [],
    rules: [],
    changeLog: [],
    courtCaseTotal: 0,
    companionTables: [],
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
  assert.doesNotMatch(countyHtml, /unverified-local-snapshot/);

  const combinedText = `${broadsheetHtml} ${pressKitHtml} ${ledgerHtml} ${districtHtml} ${countyHtml}`.replace(/<[^>]+>/g, ' ');
  assert.doesNotMatch(combinedText, BANNED_ESSAY_JARGON_RE);
  assert.doesNotMatch(combinedText, /\bNaN\b/);
  assert.doesNotMatch(combinedText, /\/Users\//);
});
