import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore, CountyYearRecord } from './core-store.js';
import type { Metric } from './offices.js';
import { allMailByState, compareWithSimilar, compareWithStates, mailingEveryone, peerWords } from './peers.js';
import { sayEveryoneMailed } from './place-notes.js';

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

test('election spending is compared with the other counties in the state, large or small, honoring excludeFips', () => {
  // Every county in California spends about twice as much as any in Texas, and one county in each is much larger.
  const all = counties().map((c, i) => ({
    ...c,
    spendingPerVoter: (i < 12 ? 20 : 10) + (i % 12) / 10,
    registActv: 50_000,
    groupVoters: i % 12 ? 50_000 : 5_000_000,
  }));
  const store = storeOf(all);
  for (const [i, typical] of [[0, 20.6], [12, 10.6]] as const) {
    const { peerCount, peerMedian } = compareWithSimilar(store, all[i]!, 'spending_per_voter');
    assert.deepEqual([peerCount, peerMedian], [11, typical]);
  }
  assert.ok(
    all.slice(1, 11).every((c) => compareWithSimilar(store, c, 'spending_per_voter').status === 'typical'),
    'a state that counts more costs makes no county high',
  );
  // Unusual counties passed via excludeFips are still excluded from within-state peers.
  assert.equal(compareWithSimilar(store, all[0]!, 'spending_per_voter', new Set([all[1]!.fips])).peerCount, 10);
  assert.match(peerWords('spending_per_voter'), /in the state$/);
});

test('small states with <= MIN_PEERS counties return no_comparison on spending_per_voter, while 11-county states compare', () => {
  const mkState = (stateAbbr: string, code: number, n: number) =>
    Array.from({ length: n }, (_, i) => ({
      fips: `${code}${String(i + 1).padStart(3, '0')}`,
      year: 2024,
      stateAbbr,
      spendingPerVoter: 10 + i,
      registActv: 10_000,
      groupVoters: 10_000,
    })) as unknown as CountyYearRecord[];
  const de = mkState('DE', 10, 3); // 2 peers (< 10)
  const nh = mkState('NH', 33, 10); // 9 peers (< 10)
  const hi11 = mkState('MD', 24, 11); // 10 peers (=== MIN_PEERS)
  const store = {
    countiesByYear: new Map([[2024, [...de, ...nh, ...hi11]]]),
    statesByAbbr: new Map(['DE', 'NH', 'MD'].map((abbr) => [abbr, { abbr, isTerritory: false }])),
  } as unknown as CoreStore;

  for (const small of [de[0]!, nh[0]!]) {
    const cmp = compareWithSimilar(store, small, 'spending_per_voter');
    assert.equal(cmp.status, 'no_comparison');
    assert.equal(cmp.label, 'Too few to compare');
    assert.equal(cmp.peerMedian, null);
    assert.equal(cmp.zScore, null);
    assert.equal(cmp.peerCount, 0);
  }
  const enough = compareWithSimilar(store, hi11[0]!, 'spending_per_voter');
  assert.equal(enough.peerCount, 10);
  assert.notEqual(enough.peerMedian, null);
});

test('compareWithStates fails closed on spending_per_voter even when 12+ states report values', () => {
  const states = Array.from({ length: 14 }, (_, i) => `S${i}`);
  const store = storeOf([]);
  const metrics = new Map(states.map((abbr, i) => [abbr, share(5 + i * 3)]));
  const cmp = compareWithStates(store, 'S13', 2024, 'spending_per_voter', 44, metrics);
  assert.equal(cmp.status, 'no_comparison');
  assert.equal(cmp.label, 'Not compared across states');
  assert.equal(cmp.peerMedian, null);
  assert.equal(cmp.zScore, null);
  assert.equal(cmp.peerCount, 0);
  assert.equal(compareWithStates(store, 'S0', 2024, 'spending_per_voter', null, metrics).status, 'not_reported');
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

test('unknown all-mail law (null) never compares with opt-in mail, and statewide-only states use lawPanelByStateYear', () => {
  const base = counties();
  const withUnknown = [
    ...base,
    {
      fips: '41001',
      year: 2024,
      stateAbbr: 'OR',
      lifAllMail: null,
      groupVoters: 50_000,
      ruralPct: 0.2,
      rates: { mail_return_rate: share(0.55), mail_rejection_rate: share(0.01) },
    },
  ] as unknown as CountyYearRecord[];
  const countyStore = storeOf(withUnknown);
  const unknownCounty = withUnknown.at(-1)!;
  assert.equal(compareWithSimilar(countyStore, unknownCounty, 'mail_return_rate').status, 'no_comparison');
  assert.equal(compareWithSimilar(countyStore, base[12]!, 'mail_return_rate').peerCount, 11, 'null county must not join opt-in peers');
  assert.equal(compareWithSimilar(countyStore, unknownCounty, 'mail_rejection_rate').peerCount, 24);

  const states = Array.from({ length: 12 }, (_, i) => `S${i}`);
  const optInRows = states.map((stateAbbr) => ({ stateAbbr, lifAllMail: false })) as unknown as CountyYearRecord[];
  const akStore = {
    countiesByYear: new Map([[2024, optInRows]]),
    statesByAbbr: new Map([...states, 'AK', 'WA'].map((abbr) => [abbr, { abbr, isTerritory: false }])),
    lawPanelByStateYear: new Map([
      ['2024:AK', { tpm_mail_automatic: 'none', covi_no_all_mail_voting: 1 }],
      ['2024:WA', { tpm_mail_automatic: 'ballots_mailed', covi_no_all_mail_voting: 0 }],
    ]),
  } as unknown as CoreStore;
  const metrics = new Map([...states, 'AK', 'WA'].map((abbr) => [abbr, share(0.8)]));
  assert.equal(allMailByState(akStore, 2024).get('AK'), false);
  assert.equal(allMailByState(akStore, 2024).get('WA'), true);
  assert.equal(compareWithStates(akStore, 'AK', 2024, 'mail_return_rate', 0.8, metrics).peerCount, 12);
  // Missing law-panel row (e.g. 2014) stays null and returns no_comparison.
  assert.equal(allMailByState(akStore, 2014).get('AK'), null);
  assert.equal(compareWithStates(akStore, 'AK', 2014, 'mail_return_rate', 0.8, metrics).status, 'no_comparison');
  // Partial/null state rows never join opt-in peers either.
  const mixed = storeOf([...optInRows, { stateAbbr: 'DC', lifAllMail: null } as unknown as CountyYearRecord]);
  const mixedMetrics = new Map([...states, 'DC'].map((abbr) => [abbr, share(0.8)]));
  assert.equal(compareWithStates(mixed, 'DC', 2024, 'mail_return_rate', 0.8, mixedMetrics).status, 'no_comparison');
  assert.equal(compareWithStates(mixed, 'S0', 2024, 'mail_return_rate', 0.8, mixedMetrics).peerCount, 11);
});

test('sayEveryoneMailed omits the peer-count sentence when the county itself had too few ballots', () => {
  assert.equal(
    sayEveryoneMailed({ plainSentence: '12 of 20 returned. That is too few to compare.', peerMedian: null }, true),
    '12 of 20 returned. That is too few to compare. Every voter here is mailed a ballot, so many go unused.',
  );
  assert.equal(
    sayEveryoneMailed({ plainSentence: '600 of 1,000 returned.', peerMedian: null }, false),
    '600 of 1,000 returned. Every voter here is mailed a ballot, so many go unused. Too few similar places do the same to compare it with.',
  );
  assert.equal(
    sayEveryoneMailed({ plainSentence: '600 of 1,000 returned.', peerMedian: 0.6 }, false),
    '600 of 1,000 returned. Every voter here is mailed a ballot, so many go unused. We compare it only with places that do the same.',
  );
});

test('a rough survey estimate keeps its number and the typical one, and gets no rank or IQR band', () => {
  const states = new Map(Array.from({ length: 24 }, (_, i) => [`S${i}`, { ...share(0.05 + i / 1000), value: i ? 0.05 + i / 1000 : 0.3 }]));
  const store = { countiesByYear: new Map(), statesByAbbr: new Map() } as unknown as CoreStore;
  const compared = (key: string) => compareWithStates(store, 'S0', 2024, key, 0.3, states);
  assert.equal(compared('mail_rejection_rate').status, 'higher');
  const { status, label, value, peerMedian, peerP25, peerP75, peerCount, zScore } = compared('disability_turnout_gap');
  assert.deepEqual([status, label, value, peerP25, peerP75, peerCount, zScore], ['no_comparison', 'Too rough to compare', 0.3, null, null, 23, null]);
  assert.ok(Math.abs(peerMedian! - 0.062) < 1e-9);
});

test('small-sample state wait_minutes (n < 100) gets no_comparison and is excluded from other states peers', () => {
  const normalAbbrs = Array.from({ length: 15 }, (_, i) => `N${i}`);
  const states = new Map<string, Metric>([
    ['UT', share(24.1)],
    ['WA', share(21.8)],
    ...normalAbbrs.map((abbr, i): [string, Metric] => [abbr, share(8 + i * 0.5)]),
  ]);
  const waitsByState = new Map([
    ['UT', { minutes: 24.1, over30Share: 0.2, answers: 30, of: 'state' as const }],
    ['WA', { minutes: 21.8, over30Share: 0.2, answers: 33, of: 'state' as const }],
    ...normalAbbrs.map((abbr, i): [string, { minutes: number; over30Share: number; answers: number; of: 'state' }] => [
      abbr,
      { minutes: 8 + i * 0.5, over30Share: 0.05, answers: 120 + i, of: 'state' },
    ]),
  ]);
  const store = { countiesByYear: new Map(), statesByAbbr: new Map(), waitYear: 2024, waitsByState } as unknown as CoreStore;
  const ut = compareWithStates(store, 'UT', 2024, 'wait_minutes', 24.1, states);
  assert.deepEqual(
    [ut.status, ut.label, ut.peerP25, ut.peerP75, ut.zScore, ut.peerCount],
    ['no_comparison', 'Too few answers to compare', null, null, null, 15],
  );
  assert.ok(ut.peerMedian !== null && Math.abs(ut.peerMedian - 11.5) < 1e-9);

  const highNormal = compareWithStates(store, 'N14', 2024, 'wait_minutes', 15.0, states);
  assert.equal(highNormal.peerCount, 14, 'small-n wait states UT and WA are excluded from peer pool');
  assert.equal(highNormal.status, 'higher');
});
