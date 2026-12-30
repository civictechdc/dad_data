import assert from 'node:assert/strict';
import test from 'node:test';
import { percent } from './percent.js';
import { formatMeasureValue } from './server/analytics.js';

test('a share is 0% only for none and 100% only for all', () => {
  assert.equal(percent(0), '0%');
  assert.equal(percent(1), '100%');
  assert.equal(percent(0, 2), '0.00%');
  // The national chart had "Other ways 0%" next to 39,000 ballots.
  assert.equal(percent(0.00028), 'under 1%');
  assert.equal(percent(0.996), 'over 99%');
  assert.equal(percent(0.00004, 2), 'under 0.01%');
  assert.equal(percent(0.99981, 1), 'over 99.9%');
  assert.equal(percent(0.005), '1%');
  assert.equal(percent(0.994), '99%');
  // Turnout can pass 100% of the adults the Census counts. That isn't "over 99%".
  assert.equal(percent(1.0004, 1), '100.0%');
});

test('shares that add up to all or none but for floating point stay 100% and 0%', () => {
  assert.equal(percent(0.1 + 0.2 + 0.3 + 0.4 - 1e-16), '100%');
  assert.equal(percent(0.3 - 0.1 - 0.2), '0%');
  assert.equal(percent(1 - 0.9 - 0.1, 1), '0.0%');
});

test('a measure shows a tiny rate as tiny, whatever its unit', () => {
  assert.equal(formatMeasureValue(0.0000194, 'percent'), 'under 0.01%');
  assert.equal(formatMeasureValue(0.99981, 'percent'), 'over 99.9%');
  assert.equal(formatMeasureValue(0.9963, 'score'), 'over 99%');
  assert.equal(formatMeasureValue(0.02, 'per1k'), 'under 0.1 per 1,000');
  assert.equal(formatMeasureValue(0.0414, 'percent'), '4.14%');
  assert.equal(formatMeasureValue(0.125, 'percent'), '12.5%');
});
