import assert from 'node:assert/strict';
import test from 'node:test';
import { labelFits, logTicks, rangeTicks, zeroAxis } from './chart-scale.js';

const round = (values: number[]) => values.map((v) => Number(v.toFixed(6)));

test('An axis is marked at round numbers and covers the highest value', () => {
  assert.deepEqual(round(zeroAxis(0.0815, 'percent').ticks), [0, 0.025, 0.05, 0.075, 0.1]);
  for (const highest of [0.0004, 0.01, 0.0815, 0.32, 0.77, 3, 48, 1405, 99999]) {
    const { max, ticks } = zeroAxis(highest, 'count');
    assert.ok(max >= highest, `${max} should cover ${highest}`);
    assert.ok(ticks.length >= 3 && ticks.length <= 6, `${ticks.length} marks for ${highest}`);
  }
});

test('A share of a whole never gets an axis past 100%', () => {
  assert.equal(zeroAxis(1, 'score').max, 1);
  assert.equal(zeroAxis(0.97, 'percent').max, 1);
});

test('A log axis is marked at round counts', () => {
  assert.deepEqual(logTicks(2.4, 6.7).map((v) => Math.round(10 ** v)), [1000, 10000, 100000, 1000000]);
  assert.deepEqual(logTicks(3.1, 4.4).map((v) => Math.round(10 ** v)), [2000, 5000, 10000, 20000]);
});

test('Ticks stay inside a range that does not start at zero', () => {
  assert.deepEqual(round(rangeTicks(0.13, 0.47)), [0.2, 0.3, 0.4]);
  assert.deepEqual(rangeTicks(5, 5), [5]);
});

test('Labels are thinned out on a narrow chart, and the newest always shows', () => {
  const shown = (width: number) => Array.from({ length: 11 }, (_, i) => i).filter((i) => labelFits(i, 11, width));
  assert.equal(shown(600).length, 11);
  assert.ok(shown(260).length <= 6);
  assert.equal(shown(260).at(-1), 10);
});
