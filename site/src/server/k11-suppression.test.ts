/**
 * Planted exact-pin (<= k) slack boundary tests for site/src/server/k11-suppression.ts.
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  applyK11CureSuppression,
  K_SUPPRESSION_THRESHOLD,
  type NcMailRaceInputRow,
} from './k11-suppression.js';

function makeRow(race: string, count: number): NcMailRaceInputRow {
  return {
    year: 2024,
    countyFips: '37183',
    countyName: 'Wake County',
    mailChannel: 'domestic_mail',
    race,
    ethnicity: 'Non-Hispanic',
    ballotsSent: count,
    ballotsReturned: count,
    ballotsAccepted: count,
    ballotsFlagged: 0,
    ballotsCured: 0,
    ballotsRejected: 0,
    rejPostalLate: 0,
    rejSignatureWitness: 0,
  };
}

test('exact-pin (11, 1) slack suppresses visible sibling while (11, 2) keeps it intact', () => {
  // Hidden pair [1, 11] has sum=12, slack = 12 - 1 = 11 <= 11 -> must pull in White (40) too.
  const leaky = applyK11CureSuppression(
    [makeRow('Asian', 1), makeRow('Other', 11), makeRow('White', 40)],
    K_SUPPRESSION_THRESHOLD,
  );
  assert.equal(leaky.collapsedStratumCount, 0);
  assert.equal(leaky.suppressedRowCount, 3);
  assert.equal(leaky.rows.every((r) => r.isSuppressed && r.suppressionKind === 'k11_suppressed'), true);

  // Hidden pair [2, 11] has sum=13, slack = 13 - 1 = 12 > 11 -> White (40) stays visible.
  const safe = applyK11CureSuppression(
    [makeRow('Asian', 2), makeRow('Other', 11), makeRow('White', 40)],
    K_SUPPRESSION_THRESHOLD,
  );
  assert.equal(safe.collapsedStratumCount, 0);
  assert.equal(safe.suppressedRowCount, 2);
  const visible = safe.rows.filter((r) => !r.isSuppressed);
  assert.equal(visible.length, 1);
  assert.equal(visible[0]!.race, 'White');
  assert.equal(visible[0]!.ballotsSent, 40);
});
