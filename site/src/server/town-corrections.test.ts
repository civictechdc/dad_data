import assert from 'node:assert/strict';
import test from 'node:test';
import type { HeldCount } from './held-back.js';
import type { Office, RateKey } from './offices.js';
import { giveBackUnmarked, matchCode, TOWN_NUMBERS } from './town-corrections.js';
import type { VcuJurisdictionRow } from './types.js';

function town(overrides: Partial<VcuJurisdictionRow> = {}): VcuJurisdictionRow {
  return {
    registeredVoters: 1000,
    turnoutTotal: 700,
    removTot: 50,
    removA12e: 10,
    mailTrans: 200,
    mailRet: 180,
    mailRej: 5,
    ...overrides,
  } as VcuJurisdictionRow;
}

function office(overrides: Partial<Office> = {}, held: HeldCount[] = []): Office {
  return {
    registered: 1000,
    ballots: 750,
    removed: 60,
    removedNotVoting: 12,
    mailSent: 220,
    mailReturned: 190,
    mailRejected: 8,
    held: new Set(held),
    ...overrides,
  } as Office;
}

test('giveBackUnmarked leaves existing town values untouched even when the office differs', () => {
  const row = town({ turnoutTotal: 700, mailRet: 180 });
  const tables: Partial<Record<RateKey, number | null>> = {
    turnout_of_registered: 0.7,
    mail_return_rate: null,
    purge_rate: null,
  };
  giveBackUnmarked(row, tables, office({ ballots: 999, mailReturned: 250 }));
  assert.equal(row.turnoutTotal, 700);
  assert.equal(row.mailRet, 180);
  assert.deepEqual(tables, { turnout_of_registered: 0.7, mail_return_rate: null, purge_rate: null });
});

test('giveBackUnmarked restores unmarked null counts and clears only dependent null rates', () => {
  const row = town({ turnoutTotal: null, mailRet: null });
  const tables: Partial<Record<RateKey, number | null>> = {
    turnout_of_registered: null,
    mail_return_rate: null,
    mail_rejection_rate: 0.03,
    purge_rate: null,
  };
  giveBackUnmarked(row, tables, office({ ballots: 750, mailReturned: 190 }));
  assert.equal(row.turnoutTotal, 750);
  assert.equal(row.mailRet, 190);
  assert.deepEqual(tables, { mail_rejection_rate: 0.03, purge_rate: null });

  // Calling it again does not overwrite restored values or touch remaining entries.
  giveBackUnmarked(row, tables, office({ ballots: 999, mailReturned: 999 }));
  assert.equal(row.turnoutTotal, 750);
  assert.equal(row.mailRet, 190);
  assert.deepEqual(tables, { mail_rejection_rate: 0.03, purge_rate: null });
});

test('giveBackUnmarked does not restore a held or missing survey value', () => {
  const row = town({ turnoutTotal: null, mailRet: null });
  const tables: Partial<Record<RateKey, number | null>> = {
    turnout_of_registered: null,
    mail_return_rate: null,
  };
  giveBackUnmarked(row, tables, office({ ballots: 750, mailReturned: null }, ['ballots']));
  assert.equal(row.turnoutTotal, null);
  assert.equal(row.mailRet, null);
  assert.deepEqual(tables, { turnout_of_registered: null, mail_return_rate: null });
  assert.equal(Object.keys(TOWN_NUMBERS).length, 8);
});

test('two towns that the survey lists under each other\'s code match by their own, whichever code a table has', () => {
  for (const code of ['2301955225', '2303155085']) {
    assert.equal(matchCode('ME', 'OLD TOWN', code), '2301955225');
    assert.equal(matchCode('ME', 'Old Orchard Beach', code), '2303155085');
  }
  assert.equal(matchCode('ME', 'ORONO', '2301955565'), '2301955565');
});
