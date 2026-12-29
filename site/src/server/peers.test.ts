import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore, CountyYearRecord } from './core-store.js';
import type { Metric } from './offices.js';
import { compareWithSimilar, compareWithStates, mailingEveryone } from './peers.js';

const share = (value: number) => ({ value, numerator: value * 1000, denominator: 1000, missing: null }) as unknown as Metric;

/** Twelve places in California that mail everyone a ballot, twelve in Texas that don't, alike in all else. */
function counties(): CountyYearRecord[] {
  const of = (stateAbbr: string, code: number, lifAllMail: boolean, value: number) =>
    Array.from({ length: 12 }, (_, i) => ({
      fips: `${code}${String(i).padStart(3, '0')}`,
      year: 2024,
      stateAbbr,
      lifAllMail,
      groupVoters: 50_000,
      ruralPct: 0.2,
      rates: { mail_return_rate: share(value + i / 1000), mail_rejection_rate: share(value + i / 1000) },
    }));
  return [...of('CA', 6, true, 0.6), ...of('TX', 48, false, 0.9)] as unknown as CountyYearRecord[];
}

const storeOf = (all: CountyYearRecord[]) =>
  ({
    countiesByYear: new Map([[2024, all]]),
    statesByAbbr: new Map(['CA', 'TX'].map((abbr) => [abbr, { abbr, isTerritory: false }])),
  }) as unknown as CoreStore;

test('the share of mail ballots sent back is compared only among places that mail everyone one, or among the rest', () => {
  const all = counties();
  const store = storeOf(all);
  for (const [rec, typical] of [[all[0]!, 0.606], [all[12]!, 0.906]] as const) {
    const cmp = compareWithSimilar(store, rec, 'mail_return_rate');
    assert.equal(cmp.peerCount, 11);
    assert.equal(cmp.peerMedian, typical);
  }
  // How many were rejected doesn't depend on who got one, so every similar county counts.
  assert.equal(compareWithSimilar(store, all[0]!, 'mail_rejection_rate').peerCount, 23);
});

test('a state that mails everyone a ballot is compared with the states that do the same, if there are enough', () => {
  const states = Array.from({ length: 24 }, (_, i) => `S${i}`);
  const all = states.map((stateAbbr, i) => ({ stateAbbr, lifAllMail: i < 12 })) as unknown as CountyYearRecord[];
  const store = storeOf(all);
  const metrics = new Map(states.map((abbr, i) => [abbr, share(i < 12 ? 0.6 : 0.9)]));
  assert.equal(compareWithStates(store, 'S0', 2024, 'mail_return_rate', 0.6, metrics).peerMedian, 0.6);
  assert.equal(compareWithStates(store, 'S20', 2024, 'mail_return_rate', 0.9, metrics).peerMedian, 0.9);
  assert.equal(compareWithStates(store, 'S0', 2024, 'purge_rate', 0.6, metrics).peerCount, 23);

  const few = storeOf(all.map((c, i) => ({ ...c, lifAllMail: i < 8 })));
  assert.equal(compareWithStates(few, 'S0', 2024, 'mail_return_rate', 0.6, metrics).status, 'no_comparison');
});

test('a state counts as mailing everyone a ballot only if the law says so for all of it', () => {
  const of = (stateAbbr: string, lifAllMail: boolean | null) => ({ stateAbbr, lifAllMail });
  const store = storeOf([of('CA', true), of('CA', true), of('MT', true), of('MT', false), of('TX', null)] as unknown as CountyYearRecord[]);
  assert.deepEqual([...mailingEveryone(store, 2024)], ['CA']);
  assert.deepEqual([...mailingEveryone(store, 1990)], []);
});
