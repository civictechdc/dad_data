// The rows that a table's page shows: the fuller end of the table.
import assert from 'node:assert/strict';
import test from 'node:test';
import { fullerEnd } from './parquet.js';

test('a table that starts with its oldest, empty years shows its last rows', () => {
  const old = [{ Year: 2004, sent: null, returned: undefined }];
  const recent = [{ Year: 2024, sent: 0, returned: 10n }];
  assert.deepEqual(fullerEnd(old, recent), { end: 'last', rows: recent });
  assert.deepEqual(fullerEnd(recent, old), { end: 'first', rows: recent });
  // Equally full, or a table with so few rows that there is no other end.
  assert.equal(fullerEnd(recent, [{ Year: 2022, sent: 3, returned: 1 }]).end, 'first');
  assert.equal(fullerEnd(old, []).end, 'first');
});
