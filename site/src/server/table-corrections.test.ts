// The published tables, as corrected by table_corrections.csv.

import test from 'node:test';
import assert from 'node:assert/strict';
import { parquetReadObjects } from 'hyparquet';
import { compressors } from 'hyparquet-compressors';
import { getCoreStore, getStateDetail } from './data-service.js';
import { activeFetch, getDdkCatalog, loadParquetTable } from './ddk-client.js';
import { buildElectionResults } from './election-results.js';
import { wasInEric } from './law-status.js';
import { correctTable, TABLE_CORRECTIONS } from './table-corrections.js';
import { urgentRequests } from './topic-pages.js';

test('every correction still changes the published table', async () => {
  const catalog = await getDdkCatalog();
  for (const table of new Set(TABLE_CORRECTIONS.map((c) => c.table))) {
    const file = await (await activeFetch()(catalog.tableMap.get(table)!.url)).arrayBuffer();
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
  // Added up from the counties, because the page itself shows the certified state count.
  const rows = await loadParquetTable('medsl-countypres-clean');
  const totals = async (year: number) =>
    rows
      .filter((r) => Number(r.year) === year)
      .reduce((m, r) => {
        const sum = m.get(String(r.state_po)) ?? [0, 0, 0];
        return m.set(String(r.state_po), [Number(r.dem_votes), Number(r.rep_votes), Number(r.total_pres_votes)].map((v, i) => v + sum[i]!));
      }, new Map<string, number[]>());
  const y2020 = await totals(2020);
  assert.deepEqual(y2020.get('IA'), [759_061, 897_672, 1_690_871]);
  assert.deepEqual(y2020.get('GA'), [2_473_633, 2_461_854, 4_999_960]);
  assert.deepEqual(y2020.get('WI'), [1_630_866, 1_610_184, 3_298_041]);
  assert.deepEqual(y2020.get('ME')?.slice(0, 2), [435_072, 360_737]);
  assert.deepEqual(y2020.get('RI')?.slice(0, 2), [307_486, 199_922]);
  assert.deepEqual(y2020.get('IN'), [1_242_498, 1_729_857, 3_033_210]);
  assert.deepEqual(y2020.get('MA'), [2_382_202, 1_167_202, 3_631_402]);
  assert.deepEqual(y2020.get('NJ'), [2_608_400, 1_883_313, 4_549_457]);
  assert.deepEqual(y2020.get('NY')?.slice(0, 2), [5_244_886, 3_251_997]);
  const y2024 = await totals(2024);
  assert.deepEqual(y2024.get('ME')?.slice(0, 2), [435_652, 377_977]);
  assert.deepEqual(y2024.get('RI')?.slice(0, 2), [285_156, 214_406]);
});

test('state results are the certified counts, and counties add up to nearly the same', async () => {
  const store = await getCoreStore();
  const rows = await loadParquetTable('medsl-countypres-clean');
  for (const year of [2020, 2024]) {
    const states = (await buildElectionResults(store, year))!.rows;
    assert.equal(states.length, 51);
    const total = states.reduce((a, r) => a + r.total, 0);
    assert.equal(total, year === 2020 ? 158_429_631 : 155_238_302);
    for (const r of rows.filter((x) => Number(x.year) === year)) {
      const parts = Number(r.dem_votes) + Number(r.rep_votes) + Number(r.other_votes);
      assert.equal(parts, Number(r.total_pres_votes), `${year} ${r.state_po} ${r.county_name}`);
    }
    const counties = rows.filter((r) => Number(r.year) === year).reduce((a, r) => a + Number(r.total_pres_votes), 0);
    assert.ok(Math.abs(counties / total - 1) < 0.001, `${year}: ${counties}`);
  }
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

test('correctTable preserves bigint types for replacements and insertions and guards non-integer strings', () => {
  const rows: Array<Record<string, unknown>> = [
    { id: 10n, votes: 1n, note: 2n },
    { id: 20n, votes: 5n, note: 3n },
  ];
  const unused = correctTable('synthetic-bigint', rows, [
    {
      table: 'synthetic-bigint',
      key: [{ column: 'id', options: ['10'] }],
      columns: ['votes', 'note'],
      was: ['1', '2'],
      value: ['9007199254740993', '-7'],
      source: 'https://example.invalid/source',
      reason: 'exact int64 replacement',
    },
    {
      table: 'synthetic-bigint',
      key: [{ column: 'id', options: ['20'] }],
      columns: ['votes', 'note'],
      was: ['5', '3'],
      value: ['', '3.14'],
      source: 'https://example.invalid/source',
      reason: 'blank to null and invalid integer fallback',
    },
    {
      table: 'synthetic-bigint',
      key: [{ column: 'id', options: ['30'] }],
      columns: ['votes', 'note'],
      was: null,
      value: ['42', 'bad'],
      source: 'https://example.invalid/source',
      reason: 'missing row insertion preserves bigint keys and values',
    },
  ]);
  assert.deepEqual(unused, []);
  assert.deepEqual(rows, [
    { id: 10n, votes: 9007199254740993n, note: -7n },
    { id: 20n, votes: null, note: '3.14' },
    { id: 30n, votes: 42n, note: 'bad' },
  ]);
});
