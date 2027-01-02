// Unit tests for Story 13 topic panels: IRS Form 990 filings + Macoupin County receipts, and Purcell citations.
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables } from '../data-service.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import {
  FUNDER_FILINGS_TABLE, GRANT_RECEIPTS_PANEL_ID, MACOUPIN_GRANT_ITEMS_TABLE,
  PURCELL_CITATIONS_PANEL_ID, PURCELL_CITATIONS_TABLE,
  buildGrantReceiptsPanel, buildPurcellCitationsPanel, isCleanFunderName,
} from './grants-purcell-panel.js';

const store = buildCoreStoreFromTables({
  dimStates: [{ State_Abbr: 'IL', state_full: 'Illinois', state_fips: '17', is_territory: false }],
  dimCounties: [], errataRows: [], ericTimeline: [],
  mart3: [{ Year: 2024, State_Abbr: 'IL', county_fips_2022: '17117' }],
});

const loaderFor = (tables: Record<string, Row[]>): OptionalPanelLoader =>
  async (tableName) => tables[tableName] ?? [];

const cite = (over: Partial<Row>): Row => ({
  cited_landmark_name: 'Purcell v. Gonzalez', cited_cluster_id: '145774',
  citing_opinion_id: '9000', citing_cluster_id: '500', is_purcell_citation: true,
  Year: 2024, date_filed: '2024-10-15', federal_circuit: '9', court_level: 'federal_appellate',
  ...over,
});

const macRow = (item_description: string, amount_usd: number, is_summary_total = false, source_url = 'https://data.macoupincountyil.gov/resource/a3et-kwuq.json'): Row => ({
  State_Abbr: 'IL', county_fips_2022: '17117', jurisdiction_name: 'Macoupin County',
  grant_program: 'U.S. Alliance for Election Excellence', item_description, amount_usd, is_summary_total, source_url,
});

test('isCleanFunderName rejects malformed, blank, numeric, and XML-like strings', () => {
  assert.equal(isCleanFunderName('Center for Tech and Civic Life'), true);
  for (const bad of ['', '472158694', '501(C)(3)', 'N/A', '<Org>']) {
    assert.equal(isCleanFunderName(bad), false, `expected reject for ${bad}`);
  }
});

test('buildGrantReceiptsPanel aggregates IRS 990 filings, excludes summary total, and omits shifted recipient_irc_section', async () => {
  const seenCols: Record<string, string[] | undefined> = {};
  const load: OptionalPanelLoader = async (name, cols) => {
    seenCols[name] = cols;
    if (name === FUNDER_FILINGS_TABLE) {
      return [
        {
          funder_ein: '472158694', funder_name: 'Center for Tech and Civic Life', tax_year: 2020, form_type: '990',
          irs_teos_batch_status: 'no_batch_id_pre2024_index', xml_grants_extracted_count: 100, xml_grants_extracted_usd: 10_000_000,
          propublica_totrevenue_usd: 12_000_000, propublica_totfuncexpns_usd: 11_000_000, recipient_irc_section: 'MACOUPIN COUNTY CLER',
        },
        {
          funder_ein: '472158694', funder_name: 'Center for Tech and Civic Life', tax_year: 2024, form_type: '990',
          irs_teos_batch_status: 'batch_unavailable_irs_404', xml_grants_extracted_count: 1, xml_grants_extracted_usd: 2_000_000,
          propublica_totrevenue_usd: null, propublica_totfuncexpns_usd: null,
        },
        {
          funder_ein: '383926408', funder_name: 'Democracy Fund', tax_year: 2023, form_type: '990PF',
          irs_teos_batch_status: 'batch_unavailable_irs_404', xml_grants_extracted_count: 1, xml_grants_extracted_usd: 5_000_000,
          propublica_totrevenue_usd: -99, propublica_totfuncexpns_usd: 6_000_000,
        },
        { funder_ein: '000000000', funder_name: '501(C)(3)', tax_year: 2024, form_type: '990', xml_grants_extracted_usd: 999 },
      ];
    }
    if (name === MACOUPIN_GRANT_ITEMS_TABLE) {
      return [
        macRow('TOTAL SPENT', 1500, true),
        macRow('ADA Door Upgrade', 1000),
        macRow('Laptops', 500),
        macRow('Bad sentinel amount', -99),
      ];
    }
    return [];
  };

  const panel = await buildGrantReceiptsPanel(store, load);
  assert.ok(panel);
  assert.equal(panel.id, GRANT_RECEIPTS_PANEL_ID);
  assert.ok(!seenCols[FUNDER_FILINGS_TABLE]?.includes('recipient_irc_section'));
  const serialized = JSON.stringify(panel);
  assert.doesNotMatch(serialized, /NaN|undefined|null|No years/);
  assert.ok(!serialized.includes('MACOUPIN COUNTY CLER'));
  assert.ok(!serialized.includes('501(C)(3)'));
  assert.ok(!serialized.includes('TOTAL SPENT'));

  assert.deepEqual(panel.bars?.map((b) => [b.label, b.value]), [['ADA Door Upgrade', 1000], ['Laptops', 500]]);
  assert.match(panel.text, /one county’s itemized grant record: Macoupin County, Illinois \(\$1,500\.00 across 2 items/);
  assert.match(panel.text, /not a national breakdown/);
  assert.match(panel.note ?? '', /match the county’s reported \$1,500\.00 total, with the summary row excluded/);
  assert.match(panel.note ?? '', /Democracy Fund also funds journalism and civic projects/);
  assert.match(panel.note ?? '', /2 of 3 returns returned 404/);
  assert.match(panel.note ?? '', /1 row left out/);

  assert.equal(panel.table?.rows.length, 2);
  assert.equal(panel.table!.rows[0]![4]?.text, '$12.0 million (101 grants)');
  assert.equal(panel.table!.rows[0]![4]?.sort, 12_000_000);
  assert.equal(panel.table!.rows[0]![5]?.text, '$12.0 million (2020)');
  assert.equal(panel.table!.rows[0]![7]?.text, '1 via mirror');
  assert.equal(panel.table!.rows[1]![1]?.text, 'Form 990-PF');
  assert.equal(panel.table!.rows[1]![4]?.text, '$5.0 million (1 grant)');
  assert.equal(panel.table!.rows[1]![5]?.text, 'Not recorded');
  assert.equal(panel.table!.rows[1]![5]?.missing, true);
  assert.equal(panel.table!.rows[1]![6]?.text, '$6.0 million (2023)');
  assert.equal(panel.source?.href, 'https://data.macoupincountyil.gov/resource/a3et-kwuq.json');
});

test('buildGrantReceiptsPanel handles partial, insecure URL, and empty tables gracefully', async () => {
  assert.equal(await buildGrantReceiptsPanel(store, loaderFor({})), null);
  const macOnly = await buildGrantReceiptsPanel(
    store,
    loaderFor({ [MACOUPIN_GRANT_ITEMS_TABLE]: [macRow('Printer', 2050, false, 'http://insecure.example/x')] }),
  );
  assert.ok(macOnly);
  assert.equal(macOnly.table, undefined);
  assert.equal(macOnly.source, undefined);
  assert.equal(macOnly.bars?.length, 1);
});

test('buildPurcellCitationsPanel deduplicates clusters, separates RNC v. DNC and state courts, and drops self/null rows', async () => {
  const rows: Row[] = [
    cite({ citing_opinion_id: '145774', citing_cluster_id: '145774', date_filed: '2006-10-20', Year: 2006, court_level: 'scotus' }),
    cite({ citing_opinion_id: '9001', citing_cluster_id: '500', date_filed: '2024-10-15' }),
    cite({ citing_opinion_id: '9002', citing_cluster_id: '500', date_filed: '2024-10-16' }),
    cite({ cited_landmark_name: 'RNC v. DNC', cited_cluster_id: '4500', citing_opinion_id: '9003', citing_cluster_id: '500' }),
    cite({ citing_opinion_id: '9004', citing_cluster_id: '501', Year: 2023, date_filed: '2023-06-01', court_level: 'federal_district' }),
    cite({ citing_opinion_id: '9005', citing_cluster_id: '502', Year: 2022, date_filed: '2022-09-20', federal_circuit: null, court_level: 'scotus' }),
    cite({ cited_landmark_name: 'RNC v. DNC', cited_cluster_id: '4500', citing_opinion_id: '9006', citing_cluster_id: '503', federal_circuit: '5' }),
    cite({ citing_opinion_id: '9007', citing_cluster_id: '504', federal_circuit: null, court_level: 'state_supreme' }),
    cite({ citing_opinion_id: '9008', citing_cluster_id: '505', Year: -99, date_filed: null, federal_circuit: '4', court_level: 'federal_district' }),
    cite({ cited_landmark_name: 'Reynolds v. Sims', cited_cluster_id: '100', citing_opinion_id: '9009', citing_cluster_id: '506', is_purcell_citation: false }),
  ];
  const panel = await buildPurcellCitationsPanel(store, loaderFor({ [PURCELL_CITATIONS_TABLE]: rows }));
  assert.ok(panel);
  assert.doesNotMatch(JSON.stringify(panel), /NaN|undefined|null|No years/);
  assert.equal(panel.id, PURCELL_CITATIONS_PANEL_ID);
  assert.match(panel.text, /3 cases from 2022-09-20 through 2024-10-15/);
  assert.match(panel.text, /67% landed in even-numbered general-election years/);
  assert.match(panel.text, /67% were filed in September or October/);
  assert.match(panel.note ?? '', /1 state-court or other non-federal case/);
  assert.match(panel.note ?? '', /1 federal case citing RNC v\. DNC alone/);
  assert.match(panel.note ?? '', /1 self-citation/);
  assert.match(panel.note ?? '', /1 federal record missing a date/);
  assert.deepEqual(panel.table?.rows.map((r) => r.map((c) => c.text)), [
    ['9th Circuit', '1', '1', '0', '2', '1', '2024-10-15'],
    ['Supreme Court', '0', '0', '1', '1', '1', '2022-09-20'],
  ]);
  assert.equal(panel.source?.href, 'https://www.courtlistener.com/opinion/145774/purcell-v-gonzalez/');
});

test('buildPurcellCitationsPanel returns null on empty or non-Purcell tables', async () => {
  assert.equal(await buildPurcellCitationsPanel(store, loaderFor({})), null);
  assert.equal(
    await buildPurcellCitationsPanel(store, loaderFor({ [PURCELL_CITATIONS_TABLE]: [cite({ cited_landmark_name: 'Reynolds v. Sims', is_purcell_citation: false })] })),
    null,
  );
});

test('both panels make 0 network fetches when store.catalog.tableMap omits their aliases', async () => {
  let fetchCount = 0;
  clearDdkCacheForTest();
  configureDdkClientForTest({
    fetchFn: (async () => {
      fetchCount += 1;
      throw new Error('Unexpected network fetch');
    }) as typeof fetch,
  });
  try {
    assert.equal(await buildGrantReceiptsPanel(store), null);
    assert.equal(await buildPurcellCitationsPanel(store), null);
    assert.equal(fetchCount, 0);
  } finally {
    clearDdkCacheForTest();
  }
});
