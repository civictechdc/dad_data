import assert from 'node:assert/strict';
import test from 'node:test';
import { CENSUS_MARGIN_COLUMNS, censusFacts, censusShares } from './census-shares.js';

const facts = (row: Record<string, unknown>) => censusFacts(censusShares(row)).map((f) => [f.label, f.value, f.detail]);

test('a Census share says how far off it can be', () => {
  assert.deepEqual(
    facts({
      acs_b18101_adult_disability_rate: 0.0958,
      acs_b18101_adult_disability_rate_moe: 0.015,
      acs_adult_18plus_lep_share: 0.009,
      acs_adult_18plus_lep_share_moe: 0.012,
    }),
    [
      ['Adults with a disability', '9.6%', 'Census estimate. Likely between 8.1% and 11.1%.'],
      ['Adults who speak limited English', '0.9%', 'Census estimate. Likely between 0% and 2.1%.'],
    ],
  );
});

test('where few people were asked, the share stands with its whole range', () => {
  // Loving County, Texas: an estimate of 24 of 33 adults.
  assert.deepEqual(facts({ acs_b18101_adult_disability_rate: 0.7273, acs_b18101_adult_disability_rate_moe: 0.994 }), [
    ['Adults with a disability', '73%', 'Census estimate. Few people were asked here, so it could be anywhere between 0% and 100%.'],
  ]);
});

test('a release without the margins shows the share alone, and no share shows nothing', () => {
  assert.deepEqual(facts({ acs_no_internet_share: 0.0577, acs_b18101_adult_disability_rate: null }), [
    ['Homes without internet', '5.8%', 'Census estimate'],
  ]);
  assert.equal(CENSUS_MARGIN_COLUMNS.length, 3);
});
