import assert from 'node:assert/strict';
import test from 'node:test';
import { blankedNumbers } from './blanked-numbers.js';
import { matchingNotes, parseDoubtful } from './doubtful-numbers.js';
import { loadCorrections } from './sources.js';

const blankRow = (overrides: Record<string, unknown>) => ({
  Year: '2008',
  State_Abbr: 'WI',
  FIPSCode: 'NA',
  Jurisdiction_Name: 'BROWN COUNTY',
  canonical_geo_id: '',
  level: 'row',
  action: 'blank',
  columns: 'reg_tot;regtot_inpers;regtot_oth1',
  ...overrides,
});

test('forward direction: NA FIPS corrections match null/empty timeseries FIPS independently by jurisdiction name', () => {
  const corrections = [
    blankRow({
      Year: '2008',
      State_Abbr: 'WI',
      FIPSCode: 'NA',
      Jurisdiction_Name: 'BROWN COUNTY',
      columns: 'reg_tot;regtot_inpers;regtot_oth1',
    }),
    blankRow({
      Year: '2008',
      State_Abbr: 'WI',
      FIPSCode: 'NA',
      Jurisdiction_Name: 'DANE COUNTY',
      columns: 'reg_tot;regtot_oth1',
    }),
    blankRow({
      Year: '2008',
      State_Abbr: 'PR',
      FIPSCode: 'NA',
      Jurisdiction_Name: 'PUERTO RICO',
      columns: 'reg_dup;regdup_inpers',
    }),
    blankRow({
      Year: '2008',
      State_Abbr: 'PR',
      FIPSCode: 'NA',
      Jurisdiction_Name: 'PUERTO RICO',
      columns: 'reg_valid;regnew_inpers',
    }),
  ];
  const cols = [
    'reg_tot',
    'regtot_inpers',
    'regtot_oth1',
    'reg_dup',
    'regdup_inpers',
    'reg_valid',
    'regnew_inpers',
  ] as const;
  const blanked = blankedNumbers(corrections, cols);

  for (const missingFips of [null, '', undefined, '   ']) {
    const brown = blanked.onRow({
      Year: 2008,
      State_Abbr: 'WI',
      FIPSCode: missingFips,
      Jurisdiction_Name: 'BROWN COUNTY',
    });
    assert.deepEqual([...brown].sort(), ['reg_tot', 'regtot_inpers', 'regtot_oth1']);

    // Zero cross-office bleed: Brown County's regtot_inpers must not blank Dane County.
    const dane = blanked.onRow({
      Year: 2008,
      State_Abbr: 'WI',
      FIPSCode: missingFips,
      Jurisdiction_Name: 'DANE COUNTY',
    });
    assert.deepEqual([...dane].sort(), ['reg_tot', 'regtot_oth1']);
    assert.equal(dane.has('regtot_inpers'), false);

    // Unlisted office in same state/year with null/empty FIPS gets nothing.
    const unlisted = blanked.onRow({
      Year: 2008,
      State_Abbr: 'WI',
      FIPSCode: missingFips,
      Jurisdiction_Name: 'ADAMS COUNTY',
    });
    assert.equal(unlisted.size, 0);

    // Multiple NA-FIPS rows for PR 2008 union cleanly without bleeding WI columns.
    const pr = blanked.onRow({
      Year: 2008,
      State_Abbr: 'PR',
      FIPSCode: missingFips,
      Jurisdiction_Name: 'PUERTO RICO',
    });
    assert.deepEqual([...pr].sort(), ['reg_dup', 'reg_valid', 'regdup_inpers', 'regnew_inpers']);
    assert.equal(pr.has('reg_tot'), false);
  }
});

test('reverse direction: empty-FIPS corrections match NA FIPS rows (including eavs_row_id-derived rows)', () => {
  const corrections = [
    blankRow({
      Year: '2006',
      State_Abbr: 'VT',
      FIPSCode: '',
      Jurisdiction_Name: 'ADDISON COUNTY',
      columns: 'turnout_tot;turnout_prov',
    }),
    blankRow({
      Year: '2006',
      State_Abbr: 'VT',
      FIPSCode: '',
      Jurisdiction_Name: 'CHITTENDEN COUNTY',
      columns: 'turnout_tot',
    }),
  ];
  const blanked = blankedNumbers(corrections, ['turnout_tot', 'turnout_prov'] as const);

  const addison = blanked.onRow({
    Year: 2006,
    State_Abbr: 'VT',
    FIPSCode: 'NA',
    Jurisdiction_Name: 'ADDISON COUNTY',
  });
  assert.deepEqual([...addison].sort(), ['turnout_prov', 'turnout_tot']);

  const chittenden = blanked.onRow({
    Year: 2006,
    State_Abbr: 'VT',
    FIPSCode: 'NA',
    Jurisdiction_Name: 'CHITTENDEN COUNTY',
  });
  assert.deepEqual([...chittenden].sort(), ['turnout_tot']);
  assert.equal(chittenden.has('turnout_prov'), false);

  // End-to-end doubtful-numbers.ts path: eavs_row_id carries 'NA' while corrections.csv has FIPSCode=''.
  // Uses COUNT_OF questions so survey=[] hits the eavs_row_id fallback at doubtful-numbers.ts:83-85 directly.
  const notes = parseDoubtful([
    {
      eavs_row_id: '2006|VT|NA|ADDISON COUNTY|1',
      Year: '2006',
      State_Abbr: 'VT',
      FIPSCode: 'NA',
      question: 'turnout_tot',
      number: '1234',
      unusual: 'Synthetic check for empty-FIPS correction vs NA eavs_row_id.',
    },
    {
      eavs_row_id: '2006|VT|NA|ADDISON COUNTY|1',
      Year: '2006',
      State_Abbr: 'VT',
      FIPSCode: 'NA',
      question: 'regist_tot',
      number: '2345',
      unusual: 'Unblanked column on the same NA office must remain.',
    },
    {
      eavs_row_id: '2006|VT|NA|WINDHAM COUNTY|1',
      Year: '2006',
      State_Abbr: 'VT',
      FIPSCode: 'NA',
      question: 'turnout_tot',
      number: '567',
      unusual: 'Unlisted sibling office must remain (zero cross-office bleed).',
    },
  ]);
  const kept = matchingNotes(notes, [], corrections);
  assert.deepEqual(
    kept.map((n) => [n.eavs_row_id, n.question]),
    [
      ['2006|VT|NA|ADDISON COUNTY|1', 'regist_tot'],
      ['2006|VT|NA|WINDHAM COUNTY|1', 'turnout_tot'],
    ],
  );
});

test('non-empty numeric FIPS non-collision control and case/whitespace NA normalization', () => {
  const corrections = [
    blankRow({
      Year: '2024',
      State_Abbr: 'WI',
      FIPSCode: '5500900000',
      Jurisdiction_Name: 'TOWN OF SPRINGFIELD',
      columns: 'mail_rej_tot',
    }),
    blankRow({
      Year: '2024',
      State_Abbr: 'WI',
      FIPSCode: '5502500000',
      Jurisdiction_Name: 'TOWN OF SPRINGFIELD',
      columns: 'mail_ret',
    }),
    blankRow({
      Year: '2024',
      State_Abbr: 'WI',
      FIPSCode: ' na ',
      Jurisdiction_Name: 'UNASSIGNED OFFICE',
      columns: 'regist_tot',
    }),
  ];
  const blanked = blankedNumbers(corrections, ['mail_rej_tot', 'mail_ret', 'regist_tot'] as const);

  // Distinct numeric FIPS with identical name match only their own FIPS key.
  assert.deepEqual(
    [...blanked.onRow({ Year: 2024, State_Abbr: 'WI', FIPSCode: '5500900000', Jurisdiction_Name: 'TOWN OF SPRINGFIELD' })],
    ['mail_rej_tot'],
  );
  assert.deepEqual(
    [...blanked.onRow({ Year: 2024, State_Abbr: 'WI', FIPSCode: ' 5500900000 ', Jurisdiction_Name: 'TOWN OF SPRINGFIELD' })],
    ['mail_rej_tot'],
  );
  assert.deepEqual(
    [...blanked.onRow({ Year: 2024, State_Abbr: 'WI', FIPSCode: '5502500000', Jurisdiction_Name: 'TOWN OF SPRINGFIELD' })],
    ['mail_ret'],
  );
  // Missing / NA FIPS never collides with numeric FIPS rows.
  assert.equal(
    blanked.onRow({ Year: 2024, State_Abbr: 'WI', FIPSCode: null, Jurisdiction_Name: 'TOWN OF SPRINGFIELD' }).size,
    0,
  );
  assert.equal(
    blanked.onRow({ Year: 2024, State_Abbr: 'WI', FIPSCode: 'NA', Jurisdiction_Name: 'TOWN OF SPRINGFIELD' }).size,
    0,
  );
  // Case-insensitive and whitespace-padded 'na' / ' NA ' normalize identically to null / ''.
  for (const variant of [null, '', 'NA', 'na', 'Na', ' NA ', '\tna\n']) {
    assert.deepEqual(
      [...blanked.onRow({ Year: 2024, State_Abbr: 'WI', FIPSCode: variant, Jurisdiction_Name: 'UNASSIGNED OFFICE' })],
      ['regist_tot'],
      `expected variant ${JSON.stringify(variant)} to match`,
    );
  }
});

test('real answers/assets/corrections.csv: all 18 NA-FIPS rows resolve with null FIPS and empty-FIPS rows resolve with NA FIPS', () => {
  const corrections = loadCorrections();
  const naRows = corrections.filter(
    (r) => r.level === 'row' && r.action === 'blank' && (r.FIPSCode ?? '').trim().toUpperCase() === 'NA',
  );
  assert.ok(naRows.length >= 18, `expected at least 18 NA-FIPS rows in corrections.csv, got ${naRows.length}`);

  const emptyRows = corrections.filter(
    (r) => r.level === 'row' && r.action === 'blank' && (r.FIPSCode ?? '').trim() === '',
  );
  assert.ok(emptyRows.length > 0, 'expected empty-FIPS level=row blank entries in corrections.csv');

  const exactCols = (rows: readonly Record<string, string | undefined>[]) => [
    ...new Set(
      rows.flatMap((r) =>
        (r.columns ?? '')
          .split(';')
          .map((c) => c.trim())
          .filter((c) => c && !c.includes('*')),
      ),
    ),
  ];

  const allCols = exactCols([...naRows, ...emptyRows]);
  const blanked = blankedNumbers(corrections, allCols);

  for (const row of naRows) {
    const expected = (row.columns ?? '')
      .split(';')
      .map((c) => c.trim())
      .filter((c) => c && !c.includes('*'));
    assert.ok(expected.length > 0, `expected columns on ${row.erratum_id}`);
    const withNull = blanked.onRow({
      Year: Number(row.Year),
      State_Abbr: row.State_Abbr,
      FIPSCode: null,
      Jurisdiction_Name: row.Jurisdiction_Name,
    });
    const withEmpty = blanked.onRow({
      Year: Number(row.Year),
      State_Abbr: row.State_Abbr,
      FIPSCode: '',
      Jurisdiction_Name: row.Jurisdiction_Name,
    });
    for (const col of expected) {
      assert.equal(
        withNull.has(col),
        true,
        `${row.Year} ${row.State_Abbr} ${row.Jurisdiction_Name} missing ${col} for FIPSCode=null`,
      );
      assert.equal(
        withEmpty.has(col),
        true,
        `${row.Year} ${row.State_Abbr} ${row.Jurisdiction_Name} missing ${col} for FIPSCode=''`,
      );
    }
  }

  // Real-CSV non-bleed check: WI 2008 Brown County blanks regtot_inpers while Dane County does not.
  const wiBrown = blanked.onRow({ Year: 2008, State_Abbr: 'WI', FIPSCode: null, Jurisdiction_Name: 'BROWN COUNTY' });
  const wiDane = blanked.onRow({ Year: 2008, State_Abbr: 'WI', FIPSCode: null, Jurisdiction_Name: 'DANE COUNTY' });
  assert.equal(wiBrown.has('regtot_inpers'), true);
  assert.equal(wiDane.has('regtot_inpers'), false);

  // Reverse direction on real CSV: empty-FIPS blank rows resolve when probed with FIPSCode='NA'.
  for (const row of emptyRows) {
    const expected = (row.columns ?? '')
      .split(';')
      .map((c) => c.trim())
      .filter((c) => c && !c.includes('*'));
    const withNa = blanked.onRow({
      Year: Number(row.Year),
      State_Abbr: row.State_Abbr,
      FIPSCode: 'NA',
      Jurisdiction_Name: row.Jurisdiction_Name,
    });
    for (const col of expected) {
      assert.equal(
        withNa.has(col),
        true,
        `${row.Year} ${row.State_Abbr} ${row.Jurisdiction_Name} missing ${col} for FIPSCode='NA'`,
      );
    }
  }
});
