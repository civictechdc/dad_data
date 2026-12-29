// Runs the cases of a function in functions/ on the site's own copy of the same rule. For tests only.

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

type Cell = number | string | null;
type Result = number | boolean | null;

/** Runs an SQL function's own cases on the site's copy of it, and says how many there were. */
export function sameAsSql<Row extends Cell[] = Array<number | null>>(name: string, argumentNames: string[], run: (row: Row) => Result): number {
  const file = path.resolve(import.meta.dirname, `../../../functions/${name}/function.json`);
  const { arguments: names, tests } = JSON.parse(fs.readFileSync(file, 'utf8')) as { arguments: Array<{ name: string }>; tests: Array<{ name: string; arguments: Row[]; expected: Result[] }> };
  assert.deepEqual(names.map((a) => a.name), argumentNames);
  return tests.flatMap((t) =>
    t.arguments.map((row, i) => {
      const [found, expected] = [run(row), t.expected[i]!];
      const same = typeof found === 'number' && typeof expected === 'number' ? Math.abs(found - expected) < 1e-12 : found === expected;
      assert.ok(same, `${name}, ${t.name}: ${JSON.stringify(row)} is ${found}, not ${expected}`);
    }),
  ).length;
}
