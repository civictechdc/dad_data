// The published tables, as corrected by table_corrections.csv.

import test from 'node:test';
import assert from 'node:assert/strict';
import { parquetReadObjects } from 'hyparquet';
import { compressors } from 'hyparquet-compressors';
import { getCoreStore, getStateDetail } from './data-service.js';
import { getDdkCatalog, loadParquetTable } from './ddk-client.js';
import { buildElectionResults } from './election-results.js';
import { wasInEric } from './law-status.js';
import { correctTable, TABLE_CORRECTIONS } from './table-corrections.js';
import { urgentRequests } from './topic-pages.js';

test('every correction still changes the published table', async () => {
  const catalog = await getDdkCatalog();
  for (const table of new Set(TABLE_CORRECTIONS.map((c) => c.table))) {
    const file = await (await fetch(catalog.tableMap.get(table)!.url)).arrayBuffer();
    const unused = correctTable(table, await parquetReadObjects({ file, compressors }));
    // A name here means the source was fixed: remove its line from table_corrections.csv.
    assert.deepEqual(unused.map((c) => JSON.stringify(c.key)), [], table);
  }
});

test('every correction has a source, a reason and a new value for each column', () => {
  for (const c of TABLE_CORRECTIONS) {
    assert.match(c.source, /^https:\/\//);
    assert.ok(c.reason);
    assert.equal(c.value.length, c.columns.length);
    if (c.was) assert.ok(c.was.length === c.columns.length && c.was.every((w, i) => w !== c.value[i]), JSON.stringify(c.key));
  }
});

test('a correction reaches a reader that asks for other columns, and adds none', async () => {
  const rows = await loadParquetTable('law-in-force-events', ['State_Abbr', 'value']);
  assert.ok(rows.some((r) => r.State_Abbr === 'KY' && r.value === 'cure_mismatch_only'));
  assert.deepEqual(Object.keys(rows[0]!), ['State_Abbr', 'value']);
});

test('presidential totals match the official count in the states we corrected', async () => {
  const store = await getCoreStore();
  const totals = async (year: number) =>
    new Map((await buildElectionResults(store, year))!.rows.map((r) => [r.name, [r.democrat, r.republican, r.total]]));
  const y2020 = await totals(2020);
  assert.deepEqual(y2020.get('Iowa'), [759_061, 897_672, 1_690_871]);
  assert.deepEqual(y2020.get('Georgia'), [2_473_633, 2_461_854, 4_997_716]);
  assert.deepEqual(y2020.get('Wisconsin'), [1_630_866, 1_610_184, 3_298_041]);
  assert.deepEqual(y2020.get('Maine')?.slice(0, 2), [435_072, 360_737]);
  assert.deepEqual(y2020.get('Rhode Island')?.slice(0, 2), [307_486, 199_922]);
  const y2024 = await totals(2024);
  assert.deepEqual(y2024.get('Maine')?.slice(0, 2), [435_652, 377_977]);
  assert.deepEqual(y2024.get('Rhode Island')?.slice(0, 2), [285_156, 214_406]);
});

test('only Alaska, Vermont and Wisconsin have one row for the whole state', async () => {
  // The note under the results table names these states.
  const rows = await loadParquetTable('medsl-countypres-clean');
  const whole = rows.filter((r) => Number(r.year) >= 2020 && String(r.medsl_join_fips).endsWith('000'));
  assert.deepEqual([...new Set(whole.map((r) => r.state_po))].sort(), ['AK', 'VT', 'WI']);
  const missouri = (await buildElectionResults(await getCoreStore(), 2020, 'MO'))!.rows;
  assert.ok(!missouri.some((r) => /kansas city/i.test(r.name)));
  assert.ok(missouri.find((r) => r.name.startsWith('Jackson'))!.total > 300_000);
});

test('ERIC membership agrees with the table of laws', async () => {
  const store = await getCoreStore();
  const differ = [...store.lawPanelByStateYear]
    .filter(([, r]) => r.tpm_ctx_eric_member)
    .filter(([, r]) => wasInEric(store.ericTimeline, String(r.State_Abbr), Number(r.Year)) !== (r.tpm_ctx_eric_member === 'yes'))
    .map(([key]) => key);
  // Louisiana stopped sharing its list in January 2022 and formally left the day after that election.
  assert.deepEqual(differ, ['2022:LA']);
  const sc = (await getStateDetail('SC', 2018))!;
  assert.equal(sc.rules.find((r) => r.label.includes('ERIC'))?.value, 'Yes');
});

test('the urgent Supreme Court list has each request once', async () => {
  const dockets = urgentRequests(await loadParquetTable('scotus-shadow-docket-elections')).map((r) => String(r.docket_number));
  assert.equal(new Set(dockets).size, dockets.length);
  for (const d of ['21A375', '21A376', '21A471', '14A358', '20A67', '19A1063', '20A55', '25A608']) assert.ok(dockets.includes(d), d);
  assert.ok(!dockets.some((d) => ['21-1086', '21-1087', '12A568'].includes(d)));
});

test('grants to nonprofits are not counted as grants to public offices', async () => {
  const byYear = new Map<number, number>();
  for (const r of await loadParquetTable('irs-990-election-grants-2021-2025')) {
    if (r.is_government_grantee) byYear.set(Number(r.tax_year), (byYear.get(Number(r.tax_year)) ?? 0) + Number(r.total_grant_usd));
  }
  assert.deepEqual([...byYear].sort(), [[2020, 367_361_915], [2021, 17_147_573], [2022, 4_450_000], [2023, 10_050_000], [2024, 2_478_248]]);
});

test('old case trackers and partial budgets are not shown as current or complete', async () => {
  const store = await getCoreStore();
  assert.ok(!store.purcellCases.some((c) => c.status === 'Active'));
  assert.ok(![2012, 2014, 2018, 2022, 2024].some((y) => store.countiesByYear.get(y)?.find((c) => c.fips === '53035')?.spendingPerVoter));
});
