// Unit tests for Story 13 topic panels: Macoupin County receipts, IRS Form 990 filings, and Purcell citations.
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables } from '../data-service.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import {
  FUNDER_FILINGS_PANEL_ID, FUNDER_FILINGS_TABLE, MACOUPIN_GRANT_ITEMS_TABLE, MACOUPIN_PANEL_ID,
  PURCELL_CITATIONS_PANEL_ID, PURCELL_CITATIONS_TABLE,
  buildGrantReceiptsPanels, buildPurcellCitationsPanel, isCleanFunderName,
} from './grants-purcell-panel.js';

const store = buildCoreStoreFromTables({
  dimStates: [{ State_Abbr: 'IL', state_full: 'Illinois', state_fips: '17', is_territory: false }],
  dimCounties: [], errataRows: [], ericTimeline: [],
  mart3: [{ Year: 2024, State_Abbr: 'IL', county_fips_2022: '17117' }],
});
const loaderFor = (tables: Record<string, Row[]>): OptionalPanelLoader => async (name) => tables[name] ?? [];
const cite = (over: Partial<Row>): Row => ({
  cited_landmark_name: 'Purcell v. Gonzalez', cited_cluster_id: '145774', citing_opinion_id: '9000', citing_cluster_id: '500',
  is_purcell_citation: true, Year: 2024, date_filed: '2024-10-15', federal_circuit: '9', court_level: 'federal_appellate', ...over,
});
const macRow = (item_description: string, amount_usd: number, is_summary_total = false, over: Partial<Row> = {}): Row => ({
  State_Abbr: 'IL', county_fips_2022: '17117', jurisdiction_name: 'Macoupin County',
  grant_program: 'U.S. Alliance for Election Excellence', item_description, amount_usd, is_summary_total,
  source_url: 'https://data.macoupincountyil.gov/resource/a3et-kwuq.json', ...over,
});
const filing = (over: Partial<Row>): Row => ({
  funder_ein: '472158694', funder_name: 'Center for Tech and Civic Life', tax_year: 2020, form_type: '990',
  irs_teos_batch_status: 'no_batch_id_pre2024_index', xml_fetch_source: 'gt990_open_xml_mirror',
  xml_verified_ein_match: true, xml_grants_extracted_count: 10, xml_grants_extracted_usd: 1_000_000,
  propublica_totrevenue_usd: 2_000_000, propublica_totfuncexpns_usd: 1_500_000, ...over,
});

test('isCleanFunderName rejects malformed, blank, numeric, and XML-like strings', () => {
  assert.equal(isCleanFunderName('Center for Tech and Civic Life'), true);
  for (const bad of ['', '472158694', '501(C)(3)', 'N/A', '<Org>']) assert.equal(isCleanFunderName(bad), false);
});

test('buildGrantReceiptsPanels emits two sibling panels, dedups (funder_ein, tax_year), filters county/state, and avoids null coercion', async () => {
  const seenCols: Record<string, string[] | undefined> = {};
  const load: OptionalPanelLoader = async (name, cols) => {
    seenCols[name] = cols;
    if (name === FUNDER_FILINGS_TABLE) {
      return [
        filing({ tax_year: 2020, xml_grants_extracted_count: 100, xml_grants_extracted_usd: 10_000_000, propublica_totrevenue_usd: 12_000_000, propublica_totfuncexpns_usd: 11_000_000, recipient_irc_section: 'MACOUPIN COUNTY CLER' }),
        // Duplicate (funder_ein, tax_year) with higher completeness replaces older row instead of double-summing.
        filing({ tax_year: 2024, irs_teos_batch_status: 'batch_unavailable_irs_404', xml_grants_extracted_count: 1, xml_grants_extracted_usd: 2_000_000, propublica_totrevenue_usd: null, propublica_totfuncexpns_usd: null }),
        filing({ tax_year: 2024, irs_teos_batch_status: 'batch_unavailable_irs_404', xml_grants_extracted_count: 1, xml_grants_extracted_usd: 2_000_000, propublica_totrevenue_usd: 5_000_000, propublica_totfuncexpns_usd: null }),
        // Funder with all-null/sentinel grants and unverified row.
        filing({ funder_ein: '383926408', funder_name: 'Democracy Fund', tax_year: 2023, form_type: '990PF', irs_teos_batch_status: 'batch_unavailable_irs_404', xml_grants_extracted_count: null, xml_grants_extracted_usd: -99, propublica_totrevenue_usd: -99, propublica_totfuncexpns_usd: 6_000_000 }),
        filing({ funder_ein: '999999999', funder_name: 'Bad EIN Org', xml_verified_ein_match: false }),
        filing({ funder_ein: '000000000', funder_name: '501(C)(3)' }),
      ];
    }
    if (name === MACOUPIN_GRANT_ITEMS_TABLE) {
      return [
        macRow('TOTAL SPENT', 1500, true),
        macRow('ADA Door Upgrade', 1000),
        macRow('Laptops', 500),
        macRow('Other County Noise', 9999, false, { State_Abbr: 'CA', county_fips_2022: '06001' }),
        macRow('Bad sentinel amount', -99),
      ];
    }
    return [];
  };

  const panels = await buildGrantReceiptsPanels(store, load);
  assert.equal(panels.length, 2);
  const [macPanel, filingsPanel] = panels as [NonNullable<(typeof panels)[0]>, NonNullable<(typeof panels)[1]>];
  assert.equal(macPanel.id, MACOUPIN_PANEL_ID);
  assert.equal(filingsPanel.id, FUNDER_FILINGS_PANEL_ID);
  assert.equal(macPanel.link?.to, `/data/${MACOUPIN_GRANT_ITEMS_TABLE}`);
  assert.equal(filingsPanel.link?.to, `/data/${FUNDER_FILINGS_TABLE}`);
  assert.ok(!seenCols[FUNDER_FILINGS_TABLE]?.includes('recipient_irc_section'));

  const serialized = JSON.stringify(panels);
  assert.doesNotMatch(serialized, /NaN|undefined|null|No years|IRS batch 404|via mirror|XML mirror|MACOUPIN COUNTY CLER|501\(C\)\(3\)|TOTAL SPENT|Other County Noise/);

  assert.deepEqual(macPanel.bars?.map((b) => [b.label, b.value]), [['ADA Door Upgrade', 1000], ['Laptops', 500]]);
  assert.match(macPanel.note ?? '', /match the county’s reported \$1,500\.00 total/);
  assert.equal(macPanel.source?.href, 'https://data.macoupincountyil.gov/resource/a3et-kwuq.json');

  assert.deepEqual(filingsPanel.table?.columns, ['Organization', 'Tax years', 'Grants listed (all years)', 'Latest revenue', 'Latest spending']);
  assert.equal(filingsPanel.table?.rows.length, 2);
  const [ctcl, df] = filingsPanel.table!.rows;
  assert.equal(ctcl![1]?.text, '2020–2024 (2)');
  assert.equal(ctcl![2]?.text, '$12.0 million (101 grants)');
  assert.equal(ctcl![3]?.text, '$5.0 million (2024)');
  assert.equal(ctcl![4]?.text, '$11.0 million (2020)');
  assert.equal(df![2]?.text, 'Not recorded');
  assert.equal(df![2]?.missing, true);
  assert.equal(df![3]?.text, 'Not recorded');
  assert.equal(df![3]?.missing, true);
  assert.match(filingsPanel.note ?? '', /GivingTuesday’s public copy of Internal Revenue Service \(IRS\) filings/);
  assert.match(filingsPanel.note ?? '', /2 could not be downloaded from the IRS bulk archive/);
  assert.match(filingsPanel.note ?? '', /Form 990-PF/);
  assert.match(filingsPanel.note ?? '', /Center for Tech and Civic Life \(2024\)/); // single-sided missing exp caught
  assert.match(filingsPanel.note ?? '', /1 duplicate return/);
  assert.match(filingsPanel.note ?? '', /1 return left out because the tax ID did not match/);
  assert.match(filingsPanel.note ?? '', /1 row left out/);
});

test('buildGrantReceiptsPanels handles partial, insecure URL, and empty tables gracefully', async () => {
  assert.deepEqual(await buildGrantReceiptsPanels(store, loaderFor({})), []);
  const panels = await buildGrantReceiptsPanels(store, loaderFor({
    [MACOUPIN_GRANT_ITEMS_TABLE]: [macRow('Printer', 2050, false, { source_url: 'http://insecure.example/x' })],
  }));
  assert.equal(panels.length, 1);
  assert.equal(panels[0]!.id, MACOUPIN_PANEL_ID);
  assert.equal(panels[0]!.source, undefined);
});

test('buildPurcellCitationsPanel splits non-federal vs orphan rows, caps table at 6 cols x 10 rows, and uses plain English', async () => {
  const rows: Row[] = [
    cite({ citing_opinion_id: '145774', citing_cluster_id: '145774', date_filed: '2006-10-20', Year: 2006, court_level: 'scotus' }),
    cite({ citing_opinion_id: '9001', citing_cluster_id: '500', date_filed: '2024-10-15' }),
    cite({ citing_opinion_id: '9002', citing_cluster_id: '500', date_filed: '2024-10-16' }),
    cite({ cited_landmark_name: 'RNC v. DNC', cited_cluster_id: '4500', citing_opinion_id: '9003', citing_cluster_id: '500' }),
    cite({ citing_opinion_id: '9004', citing_cluster_id: '501', Year: 2023, date_filed: '2023-06-01', court_level: 'federal_district' }),
    cite({ citing_opinion_id: '9005', citing_cluster_id: '502', Year: 2022, date_filed: '2022-09-20', federal_circuit: null, court_level: 'scotus' }),
    cite({ citing_opinion_id: '9012', citing_cluster_id: '508', Year: 2024, date_filed: '2024-09-10', federal_circuit: null, court_level: 'scotus' }),
    cite({ cited_landmark_name: 'RNC v. DNC', cited_cluster_id: '4500', citing_opinion_id: '9006', citing_cluster_id: '503', federal_circuit: '5' }),
    // State court case vs null-metadata orphan row (must stay distinct).
    cite({ citing_opinion_id: '9007', citing_cluster_id: '504', federal_circuit: null, court_level: 'state_supreme' }),
    cite({ citing_opinion_id: '9008', citing_cluster_id: null, date_filed: null, Year: null, federal_circuit: null, court_level: 'other' }),
    // Federal bankruptcy court case tracked separately from district trial courts.
    cite({ citing_opinion_id: '9009', citing_cluster_id: '505', Year: 2024, date_filed: '2024-03-01', federal_circuit: '1', court_level: 'federal_bankruptcy' }),
    // Undated federal row + unrelated landmark.
    cite({ citing_opinion_id: '9010', citing_cluster_id: '506', Year: -99, date_filed: null, federal_circuit: '4', court_level: 'federal_district' }),
    cite({ cited_landmark_name: 'Reynolds v. Sims', cited_cluster_id: '100', citing_opinion_id: '9011', citing_cluster_id: '507', is_purcell_citation: false }),
    // Fill 10 more circuits so table exceeds 10 rows and must cap at 10 (9 + "Other N federal circuits").
    ...['2', '3', '4', '5', '6', '7', '8', '10', '11', 'DC'].map((cir, i) =>
      cite({ citing_opinion_id: String(9100 + i), citing_cluster_id: String(600 + i), federal_circuit: cir, date_filed: '2024-08-01' })),
  ];
  const panel = await buildPurcellCitationsPanel(store, loaderFor({ [PURCELL_CITATIONS_TABLE]: rows }));
  assert.ok(panel);
  assert.doesNotMatch(JSON.stringify(panel), /NaN|undefined|null|No years|case cluster/);
  assert.equal(panel.id, PURCELL_CITATIONS_PANEL_ID);
  assert.equal(panel.table?.columns.length, 6);
  assert.equal(panel.table?.rows.length, 10);
  assert.match(panel.text, /from September 2022 through October 2024/);
  assert.match(panel.text, /warning courts not to change election rules shortly before voting/);
  const scotusRow = panel.table!.rows.find((r) => r[0]?.text === 'Supreme Court');
  assert.ok(scotusRow);
  assert.equal(scotusRow[1]?.text, 'Not applicable');
  assert.equal(scotusRow[2]?.text, 'Not applicable');
  assert.match(panel.note ?? '', /not a complete record of every federal election injunction/);
  assert.match(panel.note ?? '', /1 state or territorial court case/);
  assert.match(panel.note ?? '', /1 unmatched record missing court and date/);
  assert.match(panel.note ?? '', /Republican National Committee v\. Democratic National Committee \(2020\) alone/);
  assert.match(panel.note ?? '', /1 self-citation/);
  assert.match(panel.note ?? '', /1 federal record missing a date/);
  assert.match(panel.note ?? '', /1 special or bankruptcy federal court case/);
  assert.match(panel.note ?? '', /Other 4 federal circuits/);
});

test('buildPurcellCitationsPanel returns null on empty tables and both panels make 0 fetches offline', async () => {
  assert.equal(await buildPurcellCitationsPanel(store, loaderFor({})), null);
  let fetchCount = 0;
  clearDdkCacheForTest();
  configureDdkClientForTest({ fetchFn: (async () => { fetchCount += 1; throw new Error('Unexpected fetch'); }) as typeof fetch });
  try {
    assert.deepEqual(await buildGrantReceiptsPanels(store), []);
    assert.equal(await buildPurcellCitationsPanel(store), null);
    assert.equal(fetchCount, 0);
  } finally {
    clearDdkCacheForTest();
  }
});
