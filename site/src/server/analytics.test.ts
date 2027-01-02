import test from 'node:test';
import assert from 'node:assert/strict';
import {
  classifyStateTrajectory,
  classifyVsPeers,
  cleanNumeric,
  computePeerBucket,
  computeQuantiles,
  erratumMatchesPlace,
  expandSearchQuery,
  formatCounts,
  formatCourtDetail,
  formatMeasureValue,
  formatPolicyName,
  formatPolicyRuleValue,
  formatRuralPercent,
  formatWilsonCI,
  hasBallotCuring,
  hasSameDayRegistration,
  MIN_PEERS,
  PEER_SETTING_WORDS,
  PEER_SIZE_WORDS,
  sortEventsNewestFirst,
  sumPairedRatio,
  surveyWait,
  toCsv,
  toTitleCaseCounty,
  waitSource,
  wilsonInterval,
} from './analytics.js';
import { canCompare, similarWords } from '../peer-words.js';
import { ruleChangesPanel, rulesChangedBetween, rulesElection } from './rule-changes.js';

test('cleanNumeric treats EAVS sentinels (-99, -88, -77, -66) and blank/NaN as null, never zero', () => {
  assert.equal(cleanNumeric(-99), null);
  assert.equal(cleanNumeric(-88), null);
  assert.equal(cleanNumeric(-77), null);
  assert.equal(cleanNumeric(-66), null);
  assert.equal(cleanNumeric(null), null);
  assert.equal(cleanNumeric(undefined), null);
  assert.equal(cleanNumeric(''), null);
  assert.equal(cleanNumeric(Number.NaN), null);
  assert.equal(cleanNumeric(0), 0);
  assert.equal(cleanNumeric(42n), 42);
  assert.equal(cleanNumeric(1.25, { maxRate: 1 }), null);
  assert.equal(cleanNumeric(-0.15, { allowNegative: true }), -0.15);
});

test('wilsonInterval computes valid 95% bounds and rejects zero denominators', () => {
  assert.equal(wilsonInterval(10, 0), null);
  assert.equal(wilsonInterval(null, 100), null);
  const ci = wilsonInterval(40, 1000);
  assert.ok(ci);
  assert.equal(ci.rate, 0.04);
  assert.ok(ci.low > 0.028 && ci.low < 0.031, `expected low ~0.0295, got ${ci.low}`);
  assert.ok(ci.high > 0.053 && ci.high < 0.056, `expected high ~0.0540, got ${ci.high}`);
});

test('computeQuantiles ignores nulls and returns median and IQR accurately', () => {
  const q = computeQuantiles([1, null, 2, 3, 4, 5, undefined]);
  assert.ok(q);
  assert.equal(q.count, 5);
  assert.equal(q.median, 3);
  assert.equal(q.p25, 2);
  assert.equal(q.p75, 4);
  assert.equal(q.iqr, 2);
});

test('classifyVsPeers distinguishes higher, lower, typical, and not_reported', () => {
  const peers = [0.008, 0.01, 0.012, 0.014, 0.015, 0.016, 0.018, 0.02, 0.022, 0.025];
  const high = classifyVsPeers(0.065, peers);
  assert.equal(high.status, 'higher');
  assert.equal(high.label, 'Higher than most');
  assert.ok((high.zScore ?? 0) > 1.5);

  const typical = classifyVsPeers(0.016, peers);
  assert.equal(typical.status, 'typical');
  assert.equal(typical.label, 'Typical');

  const missing = classifyVsPeers(null, peers);
  assert.equal(missing.status, 'not_reported');
  assert.equal(missing.label, 'No number');

  const fewPeers = classifyVsPeers(0.065, peers.slice(0, MIN_PEERS - 1));
  assert.equal(fewPeers.status, 'no_comparison');
  assert.equal(fewPeers.peerMedian, null);
});

test('The words of a group of similar counties are built once and reused frozen across calls', () => {
  // One page asks for 200,000 groups. Reusing precomputed frozen descriptors avoids repeated formatting and allocations.
  const midMixed = computePeerBucket(20_000, 40)!;
  assert.deepEqual(midMixed, {
    bucketKey: 'mid_mixed',
    label: 'mid-sized suburban and small-town counties',
    range: '15,000 to 75,000 voters, and 25% to 65% of people in rural areas',
  });
  assert.equal(computePeerBucket(20_000, 40), midMixed);
  assert.equal(computePeerBucket(60_000, 50), midMixed);
  assert.equal(Object.isFrozen(midMixed), true);

  const metroNoRural = computePeerBucket(300_000, null)!;
  assert.deepEqual(metroNoRural, {
    bucketKey: 'metro_mixed',
    label: 'very large mixed urban-rural counties',
    range: '250,000 or more voters; no Census rural share here, so grouped with 25% to 65% rural counties',
  });
  assert.equal(computePeerBucket(400_000, Number.NaN), metroNoRural);
  assert.equal(Object.isFrozen(metroNoRural), true);

  const rollupNoRural = computePeerBucket(300_000, null, { isStatisticalCountyRollup: true })!;
  assert.equal(rollupNoRural.bucketKey, 'statistical_rollup_metro_mixed');
  assert.equal(rollupNoRural.range, '250,000 or more voters; no Census rural share here, so grouped with 25% to 65% rural county areas');
  assert.equal(computePeerBucket(500_000, null, { isStatisticalCountyRollup: true }), rollupNoRural);
  assert.notEqual(rollupNoRural, metroNoRural);
  assert.equal(Object.isFrozen(rollupNoRural), true);
});

test('computePeerBucket treats pdb_pct_rural_pop_cen_2020 strictly as 0-100 percent', () => {
  const ruralSmall = computePeerBucket(8_000, 82)!;
  assert.equal(ruralSmall.bucketKey, 'small_rural');
  assert.equal(ruralSmall.label, 'small rural counties');

  // Los Angeles County (0.88% rural) and Miami-Dade (0.77% rural) must stay urban, never rural!
  const laMetro = computePeerBucket(6_290_572, 0.88)!;
  assert.equal(laMetro.bucketKey, 'metro_urban');
  assert.equal(laMetro.label, 'very large urban counties');

  const alamedaMetro = computePeerBucket(1_096_859, 0.48)!;
  assert.equal(alamedaMetro.bucketKey, 'metro_urban');

  const suburbanMid = computePeerBucket(45_000, 40)!;
  assert.equal(suburbanMid.bucketKey, 'mid_mixed');

  const rollupMetro = computePeerBucket(900_000, 4.5, { isStatisticalCountyRollup: true })!;
  assert.equal(computePeerBucket(null, 40), null);
  assert.equal(rollupMetro.bucketKey, 'statistical_rollup_metro_urban');
  assert.match(rollupMetro.label, /county areas added up from town reports/);
});

test('hasBallotCuring and hasSameDayRegistration accurately parse Law-in-Force codes', () => {
  assert.equal(hasBallotCuring('notice_and_cure'), true);
  assert.equal(hasBallotCuring('notice_only'), false);
  assert.equal(hasBallotCuring('no_notice'), false);
  assert.equal(hasBallotCuring(null), false);

  assert.equal(hasSameDayRegistration('yes'), true);
  assert.equal(hasSameDayRegistration('early_voting_only'), true);
  assert.equal(hasSameDayRegistration('no'), false);
  assert.equal(hasSameDayRegistration(undefined), false);
});

test('sumPairedRatio pairs numerators and denominators and excludes rows missing either side', () => {
  const rows = [
    { num: 10, den: 1000 },
    { num: 20, den: 1000 },
    { num: null, den: 5000 }, // missing numerator must NOT inflate denominator
    { num: 5, den: 0 }, // zero denominator excluded
  ];
  const res = sumPairedRatio(rows, (r) => r.num, (r) => r.den);
  assert.equal(res.numerator, 30);
  assert.equal(res.denominator, 2000);
  assert.equal(res.rate, 0.015);
  assert.equal(res.matchedCount, 2);
  const none = sumPairedRatio([{ num: 40, den: null }], (r) => r.num, (r) => r.den);
  assert.deepEqual(none, { numerator: null, denominator: null, rate: null, matchedCount: 0 }, 'a missing whole leaves no sum, not 0 of 0');
  assert.deepEqual([formatCounts(none.numerator, none.denominator, 'percent'), formatCounts(0, 12, 'percent')], ['No number', '0 of 12']);
});

test('a wait time needs 30 survey answers, and says whose they are', () => {
  const row = {
    spae_direct_wait_valid_n: 30,
    spae_direct_wait_mean_minutes: 18.2,
    spae_direct_wait_over_30m_share: 0.22,
    spae_state_wait_valid_n: 29,
    spae_state_wait_mean_minutes: 11.4,
    spae_state_wait_over_30m_share: 0.14,
  };
  const county = surveyWait(row, 'county');
  assert.deepEqual(county, { minutes: 18.2, over30Share: 0.22, answers: 30, of: 'county' });
  assert.equal(waitSource(county), 'Survey answers from 30 in-person voters here');
  assert.equal(surveyWait(row, 'state'), null);
  assert.equal(waitSource(surveyWait({ ...row, spae_state_wait_valid_n: 150 }, 'state')), 'Survey answers from 150 in-person voters in the whole state');
});

test('erratumMatchesPlace scopes jurisdiction errata by county FIPS and measure domain', () => {
  const harrisUocava = {
    state_abbr: 'TX',
    years: '2024',
    scope: 'jurisdiction',
    places: '4820100000',
    affected_columns: 'rej_tot;rej_late_tot',
    evidence_summary: 'Harris County TX (4820100000) reports UOCAVA rej_late_tot=585 exceeding rej_tot=359.',
  };
  // Must NOT flag Fort Bend County (48157) or Texas mail rejections
  assert.equal(
    erratumMatchesPlace(harrisUocava, { stateAbbr: 'TX', fips: '48157', year: 2024, measureKey: 'mail_rejection_rate' }),
    false,
  );
  // Must flag Harris County (48201) on UOCAVA
  assert.equal(
    erratumMatchesPlace(harrisUocava, { stateAbbr: 'TX', fips: '48201', year: 2024, measureKey: 'uocava_rejection_rate' }),
    true,
  );
  // Statewide AL UOCAVA erratum must flag AL on UOCAVA in 2024, not on mail or 2022
  const alUocava = {
    state_abbr: 'AL',
    years: '2024',
    scope: 'statewide',
    affected_columns: 'trans_tot;mail_trans_tot;retrn_tot',
    evidence_summary: 'All 67/67 Alabama counties report UOCAVA trans_tot identical to domestic mail_trans_tot.',
  };
  assert.equal(
    erratumMatchesPlace(alUocava, { stateAbbr: 'AL', year: 2024, measureKey: 'uocava_rejection_rate' }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(alUocava, { stateAbbr: 'AL', year: 2022, measureKey: 'uocava_rejection_rate' }),
    false,
  );
});

test('formatMeasureValue follows plain-English voice rules', () => {
  assert.equal(formatMeasureValue(null, 'percent'), 'No number');
  assert.equal(formatMeasureValue(0.0345, 'percent'), '3.45%');
  assert.equal(formatMeasureValue(0.892, 'score'), '89%');
});

test('expandSearchQuery translates election administration jargon to plain topics', () => {
  const cure = expandSearchQuery('ballot cure');
  assert.equal(cure.jargon?.questionSlug, 'mail');
  assert.ok(cure.tokens.includes('mail'));

  const purge = expandSearchQuery('A12e purge');
  assert.equal(purge.jargon?.questionSlug, 'removals');

  const dre = expandSearchQuery('paperless DRE');
  assert.equal(dre.jargon?.questionSlug, 'equipment');
});

test('expandSearchQuery normalizes underscores without partial-word or Ada_County false positives', () => {
  const expected: Array<[string, string | null, string | undefined]> = [
    ['fpca_tot', 'uocava', undefined],
    ['fwab_count_tot', 'uocava', undefined],
    ['fwab_rej_tot', 'uocava', undefined],
    ['mail_cure_tot', 'mail', undefined],
    ['mail_cure_rej', 'mail', undefined],
    ['prov_rej_tot', 'provisional', undefined],
    ['bmd_count1', 'equipment', undefined],
    ['epb_count1', 'equipment', undefined],
    ['scanner_count1', 'equipment', undefined],
    ['has_paperless_dre_2024', 'equipment', undefined],
    ['is_purcell_citation', null, 'laws'],
    ['AL_2024_UOCAVA_MAIL_DUPLICATION', 'uocava', undefined],
    ['KS_2020_TREGO_A12E_EXCEEDS_REMOV', 'removals', undefined],
    ['value_-99', 'missing', undefined],
    ['value__-88', 'missing', undefined],
    // Whole underscore-delimited word token behaves identically to space-delimited "cure not a match".
    ['cure_not_a_match', 'mail', undefined],
  ];
  for (const [query, qSlug, tSlug] of expected) {
    const res = expandSearchQuery(query);
    assert.ok(res.jargon, `${query} should match jargon`);
    assert.equal(res.jargon.questionSlug, qSlug, `${query} questionSlug`);
    assert.equal(res.jargon.topicSlug, tSlug, `${query} topicSlug`);
  }
  assert.deepEqual(
    expandSearchQuery('fpca_tot').tokens,
    ['fpca', 'tot', 'uocava', 'overseas', 'military'],
  );

  // Place guards, unrelated underscore columns, hyphenated sentinels, and partial words stay null.
  for (const nonMatch of [
    'Ada_County',
    'Ada_County_ID',
    'ada_id',
    'ada__idaho',
    'ada_township',
    'total_votes',
    'cureall_total',
    'procure_rate',
    'accuracy_score',
    'providence_ri',
    'dresden_oh',
    'foo-99',
    'qux-88',
    'foo_99',
    'qux_88',
  ]) {
    const res = expandSearchQuery(nonMatch);
    assert.equal(res.jargon, null, `${nonMatch} must not match jargon`);
  }
});

test('toCsv escapes quotes, commas, and neutralizes formula injection', () => {
  const csv = toCsv(['County', 'Rate', 'Note'], [
    ['Cook, IL', 0.02, '=SUM(A1:A2)'],
    ['"Quote" County', null, 'normal'],
  ]);
  const lines = csv.trim().split('\r\n');
  assert.equal(lines[0], 'County,Rate,Note');
  assert.equal(lines[1], '"Cook, IL",0.02,\'=SUM(A1:A2)');
  assert.equal(lines[2], '"""Quote"" County",,normal');
});

test('toTitleCaseCounty converts ALL CAPS EAVS names into readable editorial case', () => {
  assert.equal(toTitleCaseCounty('FORT BEND COUNTY'), 'Fort Bend County');
  assert.equal(toTitleCaseCounty('MCLENNAN COUNTY'), 'McLennan County');
  assert.equal(toTitleCaseCounty("ST. MARY'S COUNTY"), "St. Mary's County");
  assert.equal(toTitleCaseCounty('CITY OF ALEXANDRIA'), 'City of Alexandria');
});

test('formatRuralPercent treats Census 0-100 rural shares accurately without inflating <1% metros', () => {
  assert.equal(formatRuralPercent(0.88007), '0.9%');
  assert.equal(formatRuralPercent(0.04), '<0.1%');
  assert.equal(formatRuralPercent(0), '0%');
  assert.equal(formatRuralPercent(66.54), '67%');
  assert.equal(formatRuralPercent(null), '—');
});

test('formatWilsonCI respects measure units (percent vs per1k)', () => {
  const ci = wilsonInterval(394, 10_000)!;
  assert.equal(formatWilsonCI(ci, 'percent'), '3.58% – 4.34%');
  assert.equal(formatWilsonCI(ci, 'per1k'), '35.8 – 43.4 / 1,000');
  assert.equal(formatWilsonCI(null, 'percent'), null);
});

test('formatPolicyRuleValue turns raw Law-in-Force snake_case tokens into plain English', () => {
  assert.equal(formatPolicyRuleValue('no_excuse'), 'Any voter, no reason needed');
  assert.equal(formatPolicyRuleValue('notice_and_cure', 26), 'Voters are told and can fix it, until 26 days after Election Day');
  assert.equal(formatPolicyRuleValue('notice_only'), 'Voters are told, with no set way to fix it');
  assert.equal(formatPolicyRuleValue('no_notice'), 'No statewide rule to tell voters');
  assert.equal(formatPolicyRuleValue('non_strict_non_photo'), 'ID asked for, no photo needed; other ways to prove who you are');
  assert.equal(formatPolicyRuleValue('early_voting_only'), 'Early voting only');
  assert.equal(formatPolicyRuleValue('available', 29), 'Available (29 days)');
  assert.equal(formatPolicyRuleValue('yes'), 'Yes');
  assert.equal(formatPolicyRuleValue('no'), 'No');
  assert.equal(formatPolicyRuleValue(null), 'Not recorded');
});

test('sortEventsNewestFirst sorts chronologically descending BEFORE taking limit', () => {
  const events = [
    { id: 'old1', date: '2016-01-01' },
    { id: 'old2', date: '2017-05-01' },
    { id: 'newest', date: '2024-03-15' },
    { id: 'mid', date: '2021-09-01' },
  ];
  const top2 = sortEventsNewestFirst(events, (e) => e.date, 2);
  assert.deepEqual(
    top2.map((e) => e.id),
    ['newest', 'mid'],
  );
});

test('formatPolicyRuleValue is context-aware for ambiguous tokens like none and DPOC codes', () => {
  assert.equal(formatPolicyRuleValue('none', undefined, 'mail_automatic'), 'No automatic mailings');
  assert.equal(formatPolicyRuleValue('none', undefined, 'voter_id'), 'No ID document required');
  assert.equal(formatPolicyRuleValue('none', undefined, 'early_voting'), 'Not offered');
  assert.equal(formatPolicyRuleValue('none', undefined, 'no_witness'), 'No witness or notary required');
  assert.equal(formatPolicyRuleValue('dpoc_required_some', undefined, 'no_dpoc'), 'Some people must show a document');
  assert.equal(formatPolicyRuleValue('attestation_only', undefined, 'no_dpoc'), 'Signing that you are a citizen is enough');
});

test('formatPolicyName converts raw Law-in-Force policy keys into readable labels', () => {
  assert.equal(formatPolicyName('no_dpoc'), 'Proof of citizenship to register');
  assert.equal(formatPolicyName('voter_id'), 'Voter ID');
  assert.equal(formatPolicyName('mail_automatic'), 'Automatic mailings');
  assert.equal(formatPolicyName('no_witness'), 'Witness or notary for a mail ballot');
});

test('formatCourtDetail normalizes raw snake_case statuses and omits empty court separator', () => {
  assert.equal(formatCourtDetail('D. Conn.', 'pending_or_open'), 'D. Conn. · Still open');
  assert.equal(formatCourtDetail('D. Or.', 'terminated'), 'D. Or. · Closed');
  assert.equal(formatCourtDetail('', 'Decided'), 'Decided');
  assert.equal(formatCourtDetail(null, 'Filed'), 'Filed');
});

test('classifyStateTrajectory surfaces counter-examples and non-changing states honestly', () => {
  assert.deepEqual(
    classifyStateTrajectory(0.08, 0.12, {
      hasPolicyChange: true,
      riseLabel: 'ROSE AFTER EXIT',
      fallLabel: 'FELL AFTER EXIT',
    }),
    { tag: 'ROSE AFTER EXIT', tone: 'orange' },
  );
  assert.deepEqual(
    classifyStateTrajectory(0.12, 0.08, {
      hasPolicyChange: true,
      riseLabel: 'ROSE AFTER EXIT',
      fallLabel: 'FELL AFTER EXIT',
    }),
    { tag: 'FELL AFTER EXIT', tone: 'blue' },
  );
  assert.deepEqual(
    classifyStateTrajectory(0.10, 0.102, {
      hasPolicyChange: true,
      steadyLabel: 'HELD STEADY',
    }),
    { tag: 'HELD STEADY', tone: 'neutral' },
  );
  assert.deepEqual(
    classifyStateTrajectory(0.09, 0.13, {
      hasPolicyChange: false,
      noChangeLabel: 'REMAINED IN ERIC',
    }),
    { tag: 'REMAINED IN ERIC', tone: 'neutral' },
  );
  assert.deepEqual(
    classifyStateTrajectory(null, 0.11, { hasPolicyChange: true }),
    { tag: 'PARTIAL DATA', tone: 'neutral' },
  );
});

const similarIs = (voters: number | null, rural: number, peerCount: number) => {
  const group = computePeerBucket(voters, rural);
  return similarWords({ name: 'Test County', year: 2024, peerGroupLabel: group?.label ?? null, peerGroupRange: group?.range, peerCount });
};

test('a page says in numbers which counties count as similar', () => {
  assert.equal(
    similarIs(171_401, 18, 185),
    'The shaded bar is where the middle half of similar counties fall. The line is the typical one. Similar here means large urban counties: 75,000 to 250,000 voters, and under 25% of people in rural areas.',
  );
  // Each step starts at its first number, so a county on the line goes with the larger group.
  assert.equal(computePeerBucket(75_000, 25)!.range, '75,000 to 250,000 voters, and 25% to 65% of people in rural areas');
  assert.equal(computePeerBucket(74_999, 24.9)!.range, '15,000 to 75,000 voters, and under 25% of people in rural areas');
  assert.equal(computePeerBucket(250_000, 65)!.range, '250,000 or more voters, and 65% or more of people in rural areas');
  const noRural = computePeerBucket(300, null)!;
  assert.equal(noRural.bucketKey, 'small_mixed');
  assert.equal(noRural.label, 'small mixed urban-rural counties');
  assert.equal(noRural.range, 'under 15,000 voters; no Census rural share here, so grouped with 25% to 65% rural counties');
  assert.equal(computePeerBucket(Number.NaN, 40), null);
  assert.equal(computePeerBucket(Infinity, 40), null);
  assert.equal(computePeerBucket(-Infinity, 40), null);
  assert.deepEqual(computePeerBucket(300, Number.NaN), noRural);
  assert.deepEqual(computePeerBucket(300, Infinity), noRural);
});

test('a county with too few similar ones is not said to have an unknown size', () => {
  assert.match(similarIs(420_000, 30, 5), /^Similar here means very large suburban and small-town counties: .* Only 5 others are like that, too few to compare with\. We can't say what is typical\.$/);
  assert.match(similarIs(9_000, 3, 1), /Only 1 other one is like that/);
  assert.match(similarIs(9_000, 3, 0), /No other one is like that, so we can't say what is typical\.$/);
  assert.match(similarIs(null, 3, 0), /^We don't know how many voters Test County had in 2024/);
  assert.equal(canCompare({ peerGroupLabel: 'large urban counties', peerCount: 9 }), false);
  assert.equal(canCompare({ peerGroupLabel: '', peerCount: 25 }), false);
  assert.equal(canCompare({ peerGroupLabel: 'large urban counties', peerCount: Infinity }), false);
  assert.equal(canCompare({ peerGroupLabel: 'large urban counties', peerCount: Number.NaN }), false);
});

test('the page on how we work lists the same groups', () => {
  assert.deepEqual(PEER_SIZE_WORDS, ['small (under 15,000)', 'mid-sized (15,000 to 75,000)', 'large (75,000 to 250,000)', 'very large (250,000 or more)']);
  assert.deepEqual(PEER_SETTING_WORDS, ['urban (under 25%)', 'suburban and small-town (25% to 65%)', 'rural (65% or more)']);
});

test('the newest election with rules is one that has been held', () => {
  assert.equal(rulesElection([2022, 2024, 2026], '2026-11-02'), 2024);
  assert.equal(rulesElection([2022, 2024, 2026], '2026-11-03'), 2026);
});

test('a rule counts as changed between two elections only where it reads differently', () => {
  const row = (State_Abbr: string, Year: number, more: object) => ({ State_Abbr, Year, tpm_mail_cure: 'notice_and_cure', vv_audit_statute_required_flag: true, vv_rla_authorized_or_required_flag: false, ...more });
  const rows = [
    row('OH', 2024, { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 4, tpm_voter_identification: 'strict_photo' }),
    row('OH', 2026, { tpm_mail_receipt_deadline: 'election_day', tpm_voter_identification: 'strict_photo' }),
    // Five business days, which Veterans Day makes longer in some years. No law changed.
    row('HI', 2024, { tpm_mail_cure_days: 8 }),
    row('HI', 2026, { tpm_mail_cure_days: 7 }),
    row('CA', 2024, { tpm_mail_cure_days: 26 }),
    row('CA', 2026, { tpm_mail_cure_days: 22 }),
    row('AL', 2024, { vv_audit_statute_required_flag: false }),
    row('AL', 2026, {}),
    // Not recorded in one year is a gap in the table, not a change.
    row('TX', 2024, {}),
    row('TX', 2026, { tpm_drop_boxes: 'prohibited' }),
  ];
  const events = [
    { State_Abbr: 'OH', policy: 'mail_receipt_deadline', value: 'election_day', effective_date: '2026-03-20', is_temporary: false },
    { State_Abbr: 'OH', policy: 'voter_id', value: 'strict_photo', effective_date: '2026-11-03', is_temporary: false },
    { State_Abbr: 'CA', policy: 'mail_cure', value: 'notice_and_cure', effective_date: '2026-01-01', is_temporary: false },
  ];
  const changes = rulesChangedBetween(rows, events, 2024, 2026);
  assert.deepEqual(changes.map((c) => [c.abbr, c.rule, c.before, c.after, c.since]), [
    ['AL', 'Checking results after the election', 'State law did not require an audit', 'State law requires an audit', null],
    ['CA', 'Fixing a mail ballot problem', 'Voters are told and can fix it, until 26 days after Election Day', 'Voters are told and can fix it, until 22 days after Election Day', '2026-01-01'],
    ['OH', 'Mail ballot deadline', 'Can arrive up to 4 days after Election Day if mailed on time', 'Must arrive by Election Day', '2026-03-20'],
  ]);
  const panel = ruleChangesPanel(changes, 2024, 2026, (abbr) => ({ name: abbr, to: `/places/${abbr.toLowerCase()}` }));
  assert.deepEqual(panel.table!.rows.map((r) => r[4]!.text), ['No date on our list', 'January 1, 2026', 'March 20, 2026']);
  assert.match(panel.text, /3 rules had changed\.$/);
});
