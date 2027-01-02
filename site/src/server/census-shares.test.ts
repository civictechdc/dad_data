import assert from 'node:assert/strict';
import test from 'node:test';
import { CENSUS_MARGIN_COLUMNS, censusFacts, censusShares } from './census-shares.js';

const facts = (row: Record<string, unknown>) => censusFacts(censusShares(row)).map((f) => [f.label, f.value, f.detail]);

test('a Census share states its 90% margin range cleanly', () => {
  assert.deepEqual(
    facts({
      acs_b18101_adult_disability_rate: 0.0958,
      acs_b18101_adult_disability_rate_moe: 0.015,
      acs_adult_18plus_lep_share: 0.009,
      acs_adult_18plus_lep_share_moe: 0.012,
    }),
    [
      ['Adults with a disability', '9.6%', 'Census estimate (90% margin). Likely between 8.1% and 11.1%.'],
      ['Adults who speak limited English', '0.9%', 'Census estimate (90% margin). Likely between 0% and 2.1%.'],
    ],
  );
});

test('near-0 lower bound and near-1 upper bound round cleanly without under/over prefixes', () => {
  // Falls Church, VA: 0.00909 ± 0.00908 has low = 0.00001 (0.001%), which must render as 0%, never "under 0.1%".
  const nearZero = facts({
    acs_adult_18plus_lep_share: 0.00909,
    acs_adult_18plus_lep_share_moe: 0.00908,
  });
  assert.deepEqual(nearZero, [
    ['Adults who speak limited English', '0.9%', 'Census estimate (90% margin). Likely between 0% and 1.8%.'],
  ]);
  assert.ok(!(nearZero[0]?.[2] ?? '').includes('under 0.1%'));

  // Near-1 upper bound: 0.991 ± 0.0089 has high = 0.9999 (99.99%), which must render as 100%, never "over 99.9%".
  const nearOne = facts({
    acs_no_internet_share: 0.991,
    acs_no_internet_share_moe: 0.0089,
  });
  assert.deepEqual(nearOne, [
    ['Homes without internet', '99.1%', 'Census estimate (90% margin). Likely between 98.2% and 100%.'],
  ]);
  assert.ok(!(nearOne[0]?.[2] ?? '').includes('over 99.9%'));
});

test('zero and sub-rounding margins avoid degenerate equal-endpoint ranges', () => {
  const zeroMargin = facts({
    acs_no_internet_share: 0.05,
    acs_no_internet_share_moe: 0,
  });
  assert.deepEqual(zeroMargin, [
    ['Homes without internet', '5.0%', 'Census estimate (90% margin is 0%).'],
  ]);
  assert.ok(!(zeroMargin[0]?.[2] ?? '').includes('Likely between'));

  const tinyMargin = facts({
    acs_no_internet_share: 0.05,
    acs_no_internet_share_moe: 0.0001,
  });
  assert.deepEqual(tinyMargin, [
    ['Homes without internet', '5.0%', 'Census estimate (90% margin under 0.1%).'],
  ]);
});

test('where few people were asked (margin >= 0.1), the share stands with its whole range', () => {
  // Loving County, Texas: an estimate of 24 of 33 adults.
  assert.deepEqual(
    facts({
      acs_b18101_adult_disability_rate: 0.7273,
      acs_b18101_adult_disability_rate_moe: 0.994,
      acs_no_internet_share: 0.25,
      acs_no_internet_share_moe: 0.1,
    }),
    [
      [
        'Adults with a disability',
        '73%',
        'Census estimate (90% margin). Few people were asked here, so it could be anywhere between 0% and 100%.',
      ],
      [
        'Homes without internet',
        '25%',
        'Census estimate (90% margin). Few people were asked here, so it could be anywhere between 15% and 35%.',
      ],
    ],
  );
});

test('a release without the margins shows the share alone, and no share shows nothing', () => {
  assert.deepEqual(facts({ acs_no_internet_share: 0.0577, acs_b18101_adult_disability_rate: null }), [
    ['Homes without internet', '5.8%', 'Census estimate'],
  ]);
  assert.equal(CENSUS_MARGIN_COLUMNS.length, 3);
});
