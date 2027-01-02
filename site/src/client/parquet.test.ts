// The rows that a table's page shows: the fuller end of the table, without extra reads when opening rows are full.
import assert from 'node:assert/strict';
import test from 'node:test';
import { fullerEnd, hasBlank, readSample, type FileOpener, type Row } from './parquet.js';

const FILE = { url: 'https://example.invalid/table.parquet', sizeBytes: 1024 };

function makeOpener(rows: Row[]): { open: FileOpener; calls: Array<[number, number]> } {
  const calls: Array<[number, number]> = [];
  const open: FileOpener = async () => ({
    total: rows.length,
    read: async (start, end) => {
      calls.push([start, end]);
      return rows.slice(start, end);
    },
  });
  return { open, calls };
}

test('a table that starts with its oldest, empty years shows its last rows', () => {
  const old = [{ Year: 2004, sent: null, returned: undefined }];
  const recent = [{ Year: 2024, sent: 0, returned: 10n }];
  assert.deepEqual(fullerEnd(old, recent), { end: 'last', rows: recent });
  assert.deepEqual(fullerEnd(recent, old), { end: 'first', rows: recent });
  // Equally full, or a table with so few rows that there is no other end.
  assert.equal(fullerEnd(recent, [{ Year: 2022, sent: 3, returned: 1 }]).end, 'first');
  assert.equal(fullerEnd(old, []).end, 'first');
});

test('hasBlank detects null, undefined, and empty string while treating 0 and 0n as filled', () => {
  assert.equal(hasBlank([{ a: 0, b: 0n, c: false, d: 'x' }]), false);
  assert.equal(hasBlank([{ a: 1, b: null }]), true);
  assert.equal(hasBlank([{ a: 1, b: undefined }]), true);
  assert.equal(hasBlank([{ a: 1, b: '' }]), true);
  assert.equal(hasBlank([]), false);
});

test('readSample handles empty tables without reading any row range', async () => {
  const { open, calls } = makeOpener([]);
  const sample = await readSample(FILE, 5, { open });
  assert.deepEqual(sample, { end: 'first', rows: [] });
  assert.deepEqual(calls, []);
});

test('readSample reads once when total <= count even if opening rows have blanks', async () => {
  const rows = [
    { Year: 2004, sent: null },
    { Year: 2006, sent: 12 },
  ];
  const { open, calls } = makeOpener(rows);
  const sample = await readSample(FILE, 5, { open });
  assert.deepEqual(sample, { end: 'first', rows });
  assert.deepEqual(calls, [[0, 2]]);
});

test('readSample skips reading the tail when the opening rows have zero blank cells', async () => {
  const rows = Array.from({ length: 12 }, (_, i) => ({ Year: 2004 + i, sent: i, returned: BigInt(i) }));
  const { open, calls } = makeOpener(rows);
  const sample = await readSample(FILE, 5, { open });
  assert.deepEqual(sample, { end: 'first', rows: rows.slice(0, 5) });
  assert.deepEqual(calls, [[0, 5]]);
});

test('readSample reads the tail when opening rows have blanks and returns the fuller end', async () => {
  const rows = [
    { Year: 2004, sent: null, returned: null },
    { Year: 2006, sent: null, returned: null },
    { Year: 2010, sent: 1, returned: 1 },
    { Year: 2020, sent: 10, returned: 9 },
    { Year: 2024, sent: 20, returned: 19 },
  ];
  const { open, calls } = makeOpener(rows);
  const sample = await readSample(FILE, 2, { open });
  assert.deepEqual(sample, { end: 'last', rows: rows.slice(3, 5) });
  assert.deepEqual(calls, [
    [0, 2],
    [3, 5],
  ]);
});

test('readSample respects onlyFirst for multi-file tables even when opening rows have blanks', async () => {
  const rows = [
    { Year: 2004, sent: null },
    { Year: 2006, sent: null },
    { Year: 2020, sent: 10 },
    { Year: 2024, sent: 20 },
  ];
  const { open, calls } = makeOpener(rows);
  const sample = await readSample(FILE, 2, { onlyFirst: true, open });
  assert.deepEqual(sample, { end: 'first', rows: rows.slice(0, 2) });
  assert.deepEqual(calls, [[0, 2]]);
});
