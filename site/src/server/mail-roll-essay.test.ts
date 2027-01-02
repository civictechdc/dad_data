/**
 * Unit & SSR tests for Two-Act Mail & Voter-Roll Visual Essay (dd-nw0l).
 * Verifies k >= 11 2D primary + complementary suppression, zero-sibling exploit defense,
 * derived-complement & accounting-contradiction guards, ALL_SUPPRESSED rollover,
 * Ohio Montgomery County accounting guard (no fabrication on clean OH rows, NaN safety),
 * and zero jargon/leaks (including Unicode k >= 11).
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  applyK11CureSuppression,
  assertPlainEnglishEssayCopy,
  BANNED_ESSAY_JARGON_RE,
  buildAct1MailEssay,
  buildAct2VoterRollEssay,
  compareCures,
  isImpossibleNoticeFiling,
  K_SUPPRESSION_THRESHOLD,
  lookupZipMailExposure,
  SELF_REPORTED_RACE_FOOTER,
  statesToExplain,
  validateKThreshold,
  type Act2VoterRollInput,
  type CountyMailExposureRow,
  type EricNoticeStateRow,
  type NcMailRaceInputRow,
} from './mail-roll-essay.js';
import { movedOrNotVotedNotices, type TRACKED_NOTICE_FIELDS } from './notice-pairs.js';
import { EricEssayAct2, MailVoterRollEssay } from '../client/components/MailVoterRollEssay.js';

const SAMPLE_COUNTIES: readonly CountyMailExposureRow[] = [
  {
    countyFips: '12001',
    countyName: 'Alachua County',
    stateAbbr: 'FL',
    zipPrefixes: ['326'],
    distanceMiles: 74,
    rtoGt50MiShare: 0.9,
    mailBallotShare: 0.4,
    hasDropboxAccess: true,
    deadlineRule: 'receipt',
    mailReturnedCount: 1000, mailLateRejectedCount: 18, mailSignatureRejectedCount: 4,
    lateRejectionRate: 0.018,
    signatureMismatchRate: 0.004,
  },
  {
    countyFips: '54001',
    countyName: 'Barbour County',
    stateAbbr: 'WV',
    zipPrefixes: ['262'],
    distanceMiles: 92,
    rtoGt50MiShare: 1.0,
    mailBallotShare: 0.04,
    hasDropboxAccess: false,
    deadlineRule: 'postmark',
    mailReturnedCount: 1000, mailLateRejectedCount: 7, mailSignatureRejectedCount: 3,
    lateRejectionRate: 0.007,
    signatureMismatchRate: 0.003,
  },
  {
    countyFips: '37183',
    countyName: 'Wake County',
    stateAbbr: 'NC',
    zipPrefixes: ['276', '275'],
    distanceMiles: 14,
    rtoGt50MiShare: 0.05,
    mailBallotShare: 0.25,
    hasDropboxAccess: false,
    deadlineRule: 'receipt',
    mailReturnedCount: 1000, mailLateRejectedCount: 6, mailSignatureRejectedCount: 4,
    lateRejectionRate: 0.006,
    signatureMismatchRate: 0.004,
  },
  {
    countyFips: '06037',
    countyName: 'Los Angeles County',
    stateAbbr: 'CA',
    zipPrefixes: ['900', '902'],
    distanceMiles: 18,
    rtoGt50MiShare: 0.08,
    mailBallotShare: 0.82,
    hasDropboxAccess: true,
    deadlineRule: 'postmark',
    mailReturnedCount: 1000, mailLateRejectedCount: 4, mailSignatureRejectedCount: 5,
    lateRejectionRate: 0.004,
    signatureMismatchRate: 0.005,
  },
];

const SAMPLE_NC_RACE_ROWS: readonly NcMailRaceInputRow[] = [
  // Stratum 1 (37183 Wake): 3 large groups + 1 small group (< 11) -> complementary suppression masks Asian too
  {
    year: 2024,
    countyFips: '37183',
    countyName: 'Wake County',
    mailChannel: 'domestic_mail',
    race: 'White',
    ethnicity: 'Non-Hispanic',
    ballotsSent: 2000,
    ballotsReturned: 1800,
    ballotsAccepted: 1750,
    ballotsFlagged: 102,
    ballotsCured: 72,
    ballotsRejected: 50,
    rejPostalLate: 20,
    rejSignatureWitness: 30,
  },
  {
    year: 2024,
    countyFips: '37183',
    countyName: 'Wake County',
    mailChannel: 'domestic_mail',
    race: 'Black',
    ethnicity: 'Non-Hispanic',
    ballotsSent: 900,
    ballotsReturned: 800,
    ballotsAccepted: 760,
    ballotsFlagged: 65,
    ballotsCured: 40,
    ballotsRejected: 40,
    rejPostalLate: 15,
    rejSignatureWitness: 25,
  },
  {
    year: 2024,
    countyFips: '37183',
    countyName: 'Wake County',
    mailChannel: 'domestic_mail',
    race: 'Asian',
    ethnicity: 'Non-Hispanic',
    ballotsSent: 200,
    ballotsReturned: 170,
    ballotsAccepted: 155,
    ballotsFlagged: 30,
    ballotsCured: 15,
    ballotsRejected: 15,
    rejPostalLate: 0,
    rejSignatureWitness: 15,
  },
  {
    year: 2024,
    countyFips: '37183',
    countyName: 'Wake County',
    mailChannel: 'domestic_mail',
    race: 'American Indian',
    ethnicity: 'Non-Hispanic',
    ballotsSent: 7,
    ballotsReturned: 6,
    ballotsAccepted: 5,
    ballotsFlagged: 2,
    ballotsCured: 1,
    ballotsRejected: 1,
    rejPostalLate: 0,
    rejSignatureWitness: 1,
  },
  // Stratum 2 (37005 Alleghany): tiny stratum where slack cannot reach 11 -> collapses to ONE ALL_SUPPRESSED row
  {
    year: 2024,
    countyFips: '37005',
    countyName: 'Alleghany County',
    mailChannel: 'domestic_mail',
    race: 'White',
    ethnicity: 'Non-Hispanic',
    ballotsSent: 6,
    ballotsReturned: 5,
    ballotsAccepted: 5,
    ballotsFlagged: 0,
    ballotsCured: 0,
    ballotsRejected: 0,
    rejPostalLate: 0,
    rejSignatureWitness: 0,
  },
  {
    year: 2024,
    countyFips: '37005',
    countyName: 'Alleghany County',
    mailChannel: 'domestic_mail',
    race: 'Black',
    ethnicity: 'Non-Hispanic',
    ballotsSent: 3,
    ballotsReturned: 2,
    ballotsAccepted: 2,
    ballotsFlagged: 0,
    ballotsCured: 0,
    ballotsRejected: 0,
    rejPostalLate: 0,
    rejSignatureWitness: 0,
  },
];

const SAMPLE_ERIC_ROWS: readonly EricNoticeStateRow[] = ([
  {
    year: 2020,
    stateAbbr: 'OH',
    stateName: 'Ohio',
    ericGroup: 'eric_exit',
    registeredVoters: 8_000_000,
    confnotcTot: 560_000,
    confnotcUnret: 250_000,
    movedRemovals: 200_000,
  },
  {
    year: 2024,
    stateAbbr: 'OH',
    stateName: 'Ohio',
    ericGroup: 'eric_exit',
    registeredVoters: 8_100_000,
    confnotcTot: 1_550_000,
    confnotcUnret: 1_100_000,
    movedRemovals: 110_000,
    impossibleCounties: [
      {
        countyFips: '39113',
        countyName: 'Montgomery County',
        filedUnreturned: 219_845,
        filedTotalSent: 114_322,
      },
    ],
  },
  { year: 2020, stateAbbr: 'FL', stateName: 'Florida', ericGroup: 'eric_exit', registeredVoters: 14_000_000, confnotcTot: 1_100_000, confnotcUnret: 500_000, movedRemovals: 300_000 },
  { year: 2024, stateAbbr: 'FL', stateName: 'Florida', ericGroup: 'eric_exit', registeredVoters: 14_500_000, confnotcTot: 2_779_650, confnotcUnret: 1_990_000, movedRemovals: 210_000 },
  { year: 2020, stateAbbr: 'LA', stateName: 'Louisiana', ericGroup: 'eric_exit', registeredVoters: 3_000_000, confnotcTot: 240_000, confnotcUnret: 110_000, movedRemovals: 60_000 },
  { year: 2024, stateAbbr: 'LA', stateName: 'Louisiana', ericGroup: 'eric_exit', registeredVoters: 3_000_000, confnotcTot: 549_300, confnotcUnret: 395_000, movedRemovals: 50_000 },
  { year: 2020, stateAbbr: 'TX', stateName: 'Texas', ericGroup: 'eric_exit', registeredVoters: 17_000_000, confnotcTot: 1_150_000, confnotcUnret: 520_000, movedRemovals: 400_000 },
  { year: 2024, stateAbbr: 'TX', stateName: 'Texas', ericGroup: 'eric_exit', registeredVoters: 18_500_000, confnotcTot: 2_190_400, confnotcUnret: 1_560_000, movedRemovals: 220_000 },
  { year: 2020, stateAbbr: 'MO', stateName: 'Missouri', ericGroup: 'eric_exit', registeredVoters: 4_300_000, confnotcTot: 260_000, confnotcUnret: 120_000, movedRemovals: 100_000 },
  { year: 2024, stateAbbr: 'MO', stateName: 'Missouri', ericGroup: 'eric_exit', registeredVoters: 4_300_000, confnotcTot: 432_150, confnotcUnret: 310_000, movedRemovals: 32_000 },
  { year: 2020, stateAbbr: 'VA', stateName: 'Virginia', ericGroup: 'eric_exit', registeredVoters: 6_000_000, confnotcTot: 320_000, confnotcUnret: 150_000, movedRemovals: 110_000 },
  { year: 2024, stateAbbr: 'VA', stateName: 'Virginia', ericGroup: 'eric_exit', registeredVoters: 6_200_000, confnotcTot: 506_540, confnotcUnret: 360_000, movedRemovals: 95_000 },
  { year: 2020, stateAbbr: 'WV', stateName: 'West Virginia', ericGroup: 'eric_exit', registeredVoters: 1_200_000, confnotcTot: 50_000, confnotcUnret: 22_000, movedRemovals: 25_000 },
  { year: 2024, stateAbbr: 'WV', stateName: 'West Virginia', ericGroup: 'eric_exit', registeredVoters: 1_200_000, confnotcTot: 87_720, confnotcUnret: 63_000, movedRemovals: 28_000 },
  { year: 2020, stateAbbr: 'CO', stateName: 'Colorado', ericGroup: 'eric_stayed', registeredVoters: 4_000_000, confnotcTot: 280_000, confnotcUnret: 120_000, movedRemovals: 140_000 },
  { year: 2024, stateAbbr: 'CO', stateName: 'Colorado', ericGroup: 'eric_stayed', registeredVoters: 4_200_000, confnotcTot: 315_000, confnotcUnret: 140_000, movedRemovals: 145_000 },
  { year: 2020, stateAbbr: 'NC', stateName: 'North Carolina', ericGroup: 'never_eric', registeredVoters: 7_300_000, confnotcTot: 420_000, confnotcUnret: 210_000, movedRemovals: 160_000 },
  { year: 2024, stateAbbr: 'NC', stateName: 'North Carolina', ericGroup: 'never_eric', registeredVoters: 7_600_000, confnotcTot: 490_000, confnotcUnret: 250_000, movedRemovals: 170_000 },
] satisfies EricNoticeStateRow[]).map((r) => ({
  ...r, pairedUnretNum: r.impossibleCounties ? null : r.confnotcUnret,
  pairedUnretDen: r.impossibleCounties ? null : r.confnotcTot,
}));

test('k >= 11 suppression fails closed on invalid thresholds/contradictions and enforces complementary + ALL_SUPPRESSED rollover', () => {
  assert.equal(validateKThreshold(K_SUPPRESSION_THRESHOLD), 11);
  assert.throws(() => validateKThreshold(10), RangeError);
  assert.throws(() => validateKThreshold(0), RangeError);
  assert.throws(() => validateKThreshold(11.5), RangeError);
  assert.throws(() => validateKThreshold(Number.NaN), RangeError);

  // Accounting contradictions must fail closed.
  assert.throws(
    () => applyK11CureSuppression([{ ...SAMPLE_NC_RACE_ROWS[0]!, ballotsSent: -1 }]),
    RangeError,
  );
  assert.throws(
    () =>
      applyK11CureSuppression([
        { ...SAMPLE_NC_RACE_ROWS[0]!, ballotsSent: 100, ballotsReturned: 120 },
      ]),
    RangeError,
  );
  assert.throws(
    () =>
      applyK11CureSuppression([
        { ...SAMPLE_NC_RACE_ROWS[0]!, ballotsFlagged: 20, ballotsCured: 25 },
      ]),
    RangeError,
  );
  assert.throws(
    () =>
      applyK11CureSuppression([
        { ...SAMPLE_NC_RACE_ROWS[0]!, ballotsRejected: 20, rejPostalLate: 15, rejSignatureWitness: 10 },
      ]),
    RangeError,
  );

  const result = applyK11CureSuppression(SAMPLE_NC_RACE_ROWS, 11);
  assert.equal(result.collapsedStratumCount, 1);

  const wakeRows = result.rows.filter((r) => r.countyFips === '37183');
  assert.equal(wakeRows.length, 4);
  const wakeSuppressed = wakeRows.filter((r) => r.isSuppressed);
  assert.equal(wakeSuppressed.length, 2);
  for (const row of wakeSuppressed) {
    assert.equal(row.suppressionKind, 'k11_suppressed');
    assert.equal(row.ballotsSent, null);
    assert.equal(row.cureRate, null);
  }
  const wakeVisible = wakeRows.filter((r) => !r.isSuppressed);
  assert.deepEqual(
    wakeVisible.map((r) => r.race).sort(),
    ['Black', 'White'],
  );

  const alleghanyRows = result.rows.filter((r) => r.countyFips === '37005');
  assert.equal(alleghanyRows.length, 1);
  assert.equal(alleghanyRows[0]!.race, 'ALL_SUPPRESSED');
  assert.equal(alleghanyRows[0]!.ethnicity, 'ALL_SUPPRESSED');
});

test('k >= 11 blocks zero-sibling exploit, otherRejected/acceptedNotCured leaks, and preserves safe 2-row suppression', () => {
  // Exploit regression: Row 1 suppressed on unreturned=3, Row 2 is all-zero -> MUST NOT pick Row 2 and publish Row 0!
  const zeroSiblingStratum: NcMailRaceInputRow[] = [
    {
      year: 2024,
      countyFips: '37099',
      countyName: 'Jackson County',
      mailChannel: 'domestic_mail',
      race: 'White',
      ethnicity: 'Non-Hispanic',
      ballotsSent: 200,
      ballotsReturned: 180,
      ballotsAccepted: 158,
      ballotsFlagged: 26,
      ballotsCured: 15,
      ballotsRejected: 22,
      rejPostalLate: 11,
      rejSignatureWitness: 11,
    },
    {
      year: 2024,
      countyFips: '37099',
      countyName: 'Jackson County',
      mailChannel: 'domestic_mail',
      race: 'Black',
      ethnicity: 'Non-Hispanic',
      ballotsSent: 15,
      ballotsReturned: 12, // unreturned = 3 (< 11 -> primary suppressed!)
      ballotsAccepted: 12,
      ballotsFlagged: 0,
      ballotsCured: 0,
      ballotsRejected: 0,
      rejPostalLate: 0,
      rejSignatureWitness: 0,
    },
    {
      year: 2024,
      countyFips: '37099',
      countyName: 'Jackson County',
      mailChannel: 'domestic_mail',
      race: 'Other',
      ethnicity: 'Non-Hispanic',
      ballotsSent: 0,
      ballotsReturned: 0,
      ballotsAccepted: 0,
      ballotsFlagged: 0,
      ballotsCured: 0,
      ballotsRejected: 0,
      rejPostalLate: 0,
      rejSignatureWitness: 0,
    },
  ];
  const exploitRes = applyK11CureSuppression(zeroSiblingStratum, 11);
  // Row 0 MUST also be suppressed (never published alone next to Row 1 + zero Row 2).
  assert.ok(!exploitRes.rows.some((r) => !r.isSuppressed && r.race === 'White'));

  // Within-row otherRejected = 3 (< 11) and acceptedNotCured = 5 (< 11) must trigger primary suppression.
  const subPartitionLeak: NcMailRaceInputRow[] = [
    {
      year: 2024,
      countyFips: '37101',
      countyName: 'Johnston County',
      mailChannel: 'domestic_mail',
      race: 'White',
      ethnicity: 'Non-Hispanic',
      ballotsSent: 100,
      ballotsReturned: 80,
      ballotsAccepted: 55,
      ballotsFlagged: 61,
      ballotsCured: 50, // acceptedNotCured = 5 -> primary suppressed
      ballotsRejected: 25,
      rejPostalLate: 11,
      rejSignatureWitness: 11, // otherRejected = 3 -> primary suppressed
    },
  ];
  const subRes = applyK11CureSuppression(subPartitionLeak, 11);
  assert.equal(subRes.rows[0]!.isSuppressed, true);
  assert.equal(subRes.rows[0]!.race, 'ALL_SUPPRESSED');

  // Safe 2-row stratum ([100, 5] with safe unreturned=[20, 0] and zero sub-leaks) suppresses both without forced collapse.
  const safeTwoRow: NcMailRaceInputRow[] = [
    {
      year: 2024,
      countyFips: '37105',
      countyName: 'Lee County',
      mailChannel: 'domestic_mail',
      race: 'White',
      ethnicity: 'Non-Hispanic',
      ballotsSent: 100,
      ballotsReturned: 80,
      ballotsAccepted: 80,
      ballotsFlagged: 0,
      ballotsCured: 0,
      ballotsRejected: 0,
      rejPostalLate: 0,
      rejSignatureWitness: 0,
    },
    {
      year: 2024,
      countyFips: '37105',
      countyName: 'Lee County',
      mailChannel: 'domestic_mail',
      race: 'Black',
      ethnicity: 'Non-Hispanic',
      ballotsSent: 15,
      ballotsReturned: 15,
      ballotsAccepted: 15,
      ballotsFlagged: 0,
      ballotsCured: 0,
      ballotsRejected: 0,
      rejPostalLate: 0,
      rejSignatureWitness: 0,
    },
  ];
  // Both rows have all counts >= 11 or 0 and all complements >= 11 or 0 -> neither suppressed.
  const safeRes = applyK11CureSuppression(safeTwoRow, 11);
  assert.equal(safeRes.suppressedRowCount, 0);
  assert.equal(safeRes.collapsedStratumCount, 0);
});

test('Act 1 lists counties without ranking them, guards NaN inputs, preserves caveats, and filters ZIP lookup', () => {
  const mail = buildAct1MailEssay({
    counties: [
      ...SAMPLE_COUNTIES,
      {
        countyFips: '99999',
        countyName: 'NaN Guard County',
        stateAbbr: 'FL',
        zipPrefixes: ['399'],
        distanceMiles: Number.NaN,
        rtoGt50MiShare: Number.NaN,
        mailBallotShare: Number.POSITIVE_INFINITY,
        hasDropboxAccess: false,
        deadlineRule: 'receipt',
        mailReturnedCount: null, mailLateRejectedCount: null, mailSignatureRejectedCount: null,
        lateRejectionRate: Number.NaN,
        signatureMismatchRate: Number.NaN,
      },
    ],
    ncRaceRows: SAMPLE_NC_RACE_ROWS,
  });
  assert.ok(!Object.keys(mail.countiesByName[0]!).some((k) => /score/i.test(k)), 'no composite score');
  assert.deepEqual(mail.countiesByName.map((c) => c.countyName), mail.countiesByName.map((c) => c.countyName).sort((a, b) => a.localeCompare(b)));
  const unknown = mail.countiesByName.find((c) => c.countyFips === '99999')!;
  assert.deepEqual([unknown.distanceMiles, unknown.mailBallotShare], [0, null]);
  assert.equal(mail.raceFooter, SELF_REPORTED_RACE_FOOTER);
  assert.equal(mail.lostVotesUnderstatementFlag, true);
  assert.equal(mail.nationalNoCureSummary, null);
  assert.doesNotMatch(mail.leadInsight, /1\.83|×/);
  assert.deepEqual(mail.cureRows.map((g) => g.voters), ['Black voters'], 'small groups and the ones hidden to protect them stay out');

  const zipHit = lookupZipMailExposure(mail.countiesByName, '27601');
  assert.equal(zipHit.length, 1);
  assert.equal(zipHit[0]!.countyFips, '37183');
});

test('Act 2 guards impossible OH filing, never fabricates anomalies on clean OH rows, and blocks NaN poisoning', () => {
  assert.equal(isImpossibleNoticeFiling({ confnotcTot: 114_322, confnotcUnret: 219_845 }), true);
  assert.equal(isImpossibleNoticeFiling({ confnotcTot: 114_322, confnotcUnret: 80_000 }), false);
  assert.equal(isImpossibleNoticeFiling({ confnotcTot: 100, confnotcUnret: Number.NaN }), true);

  // Clean 2020/2024 OH rows with zero impossible filings must NOT fabricate Montgomery County anomaly!
  const cleanOhOnly = buildAct2VoterRollEssay({
    rows: [
      { year: 2020, stateAbbr: 'OH', stateName: 'Ohio', ericGroup: 'eric_exit', registeredVoters: 8_000_000, confnotcTot: 560_000, confnotcUnret: 250_000, movedRemovals: 200_000 },
      { year: 2024, stateAbbr: 'OH', stateName: 'Ohio', ericGroup: 'eric_exit', registeredVoters: 8_100_000, confnotcTot: 1_550_000, confnotcUnret: 900_000, movedRemovals: 110_000 },
    ],
    hideOhio: false,
  });
  assert.equal(cleanOhOnly.anomalies.length, 0);
  assert.equal(cleanOhOnly.exitStateSparklines[0]!.hasImpossibleFiling, false);

  // NaN in confnotcUnret must NOT poison group unreturnedShare2024.
  const nanProtected = buildAct2VoterRollEssay({
    rows: [
      ...SAMPLE_ERIC_ROWS,
      { year: 2024, stateAbbr: 'IA', stateName: 'Iowa', ericGroup: 'eric_exit', registeredVoters: 2_000_000, confnotcTot: 200_000, confnotcUnret: Number.NaN, movedRemovals: 10_000 },
    ],
    hideOhio: false,
  });
  const exitNan = nanProtected.slopeGroups.find((g) => g.group === 'eric_exit')!;
  assert.ok(exitNan.unreturnedShare2024 !== null && Number.isFinite(exitNan.unreturnedShare2024));

  const withOh = buildAct2VoterRollEssay({ rows: SAMPLE_ERIC_ROWS, hideOhio: false });
  assert.equal(withOh.includedExitStates.length, 7);
  assert.ok(withOh.anomalies.some((a) => a.countyFips === '39113' && a.filedUnreturned === 219_845));

  const exitWithOh = withOh.slopeGroups.find((g) => g.group === 'eric_exit')!;
  const withoutOh = buildAct2VoterRollEssay({ rows: SAMPLE_ERIC_ROWS, hideOhio: true });
  const exitWithoutOh = withoutOh.slopeGroups.find((g) => g.group === 'eric_exit')!;

  assert.equal(withoutOh.includedExitStates.length, 6);
  assert.ok(!withoutOh.includedExitStates.includes('OH'));
  assert.equal(exitWithOh.unreturnedShare2024, exitWithoutOh.unreturnedShare2024);
  assert.ok(exitWithoutOh.totalNotices2024 < exitWithOh.totalNotices2024);
});

test('MailVoterRollEssay SSR markup enforces plain English (incl. Unicode k>=11 check), 44px controls, and zero leaks', () => {
  // Verify BANNED_ESSAY_JARGON_RE catches both ASCII and Unicode variants.
  assert.throws(() => assertPlainEnglishEssayCopy('Uses k ≥ 11 masking'));
  assert.throws(() => assertPlainEnglishEssayCopy('Uses k >= 11 masking'));
  assert.throws(() => assertPlainEnglishEssayCopy('Purge Fuse warning'));

  const html = renderToStaticMarkup(
    React.createElement(MemoryRouter, null, React.createElement(MailVoterRollEssay, {
      act1: { counties: SAMPLE_COUNTIES, ncRaceRows: SAMPLE_NC_RACE_ROWS },
      act2: { rows: SAMPLE_ERIC_ROWS, hideOhio: false },
    })),
  );

  assert.match(html, /Did ballots from far away arrive late\?/);
  assert.doesNotMatch(html, /Top \d+ counties|Distance and mail use|Distance only/, 'counties are looked up, not ranked');
  assert.ok(html.indexOf('Did it help when voters could fix a problem?') < html.indexOf('Did ballots from far away arrive late?'));
  assert.match(html, /How often did signatures fail to match/);
  assert.match(html, /Small groups hidden to protect voter privacy/);
  assert.match(html, /Race as voters reported it/);
  assert.match(html, /How did address checks change after states left ERIC/);
  assert.match(html, /role="switch" aria-checked="false" aria-live="polite" aria-label="Exclude Ohio"/);
  assert.equal(html.match(/Show the numbers/g)?.length, 2);
  assert.equal(html.match(/<caption /g)?.length, 2);
  assert.equal(html.match(/What don&#x27;t we know\?<\/h2>/g)?.length, 2);
  assert.match(html, /href="\/places\/oh\/39113"/);
  assert.match(html, /href="\/how-we-know#errata"/);
  assert.match(html, />Inconsistent<\/strong>/);
  assert.match(html, /2020, National Change of Address updates and schedules set by state law/);
  assert.match(html, /voters fixed, plus those rejected for a signature, witness or envelope problem/);
  assert.match(html.replace(/<!-- -->/g, ""), /White voters in Wake County · 71%/);
  assert.ok(html.indexOf('size-3 bg-[var(--blue-deep)]') < html.lastIndexOf('rounded-full border-2'), 'hollow circle paints after solid square');
  assert.match(html, /rounded-full border-2/);
  assert.match(html, /size-3 bg-\[var\(--blue-deep\)\]/);
  assert.match(html, /mx-1\.5/);
  assert.match(html, /stroke-dasharray="6 4"/);
  assert.match(html, /stroke="var\(--ink-muted\)"/);
  assert.doesNotMatch(html, /line-strong|font-size="(?:[0-9]|1[01])"|American Indian|ALL_SUPPRESSED/);
  assert.doesNotMatch(html, /Wilson/, 'a full count of ballots has no margin of error');
  assert.match(html, /1 of 1 county reported both counts/);
  assert.match(html, /viewBox="0 0 680 190"/);
  assert.match(html, /min-h-\[44px\]/);

  const visibleText = html.replace(/<[^>]+>/g, ' ');
  assert.doesNotMatch(visibleText, BANNED_ESSAY_JARGON_RE);
  assertPlainEnglishEssayCopy(visibleText);
  assert.doesNotMatch(visibleText, /surge|can drive removals|late rej:|\bcuring\b|moved removals|unadjusted vs\. controlled/i);
  assert.doesNotMatch(visibleText, /\bNaN\b/);
  assert.doesNotMatch(visibleText, /\/Users\//);
});

test('Each outcome uses its own paired ballot volume including zero rejections', () => {
  const sample = SAMPLE_COUNTIES[0]!;
  const county = (returned: number | null, late: number | null, signature: number | null, share = 0.25) => ({
    ...sample, mailReturnedCount: returned, mailLateRejectedCount: late, mailSignatureRejectedCount: signature,
    mailBallotShare: share, lateRejectionRate: 0.99, signatureMismatchRate: 0.99,
  });
  const counties = [
    county(50, 25, null, 0.95), county(300_000, 300, 0), county(1_000, null, 11),
    county(60, 61, -99), county(0, 0, 0), county(null, 10, 10), county(100, -88, Number.NaN),
  ];
  const model = buildAct1MailEssay({ counties, ncRaceRows: [] });
  const cell = model.cells.find((c) => c.id === 'receipt_over_50mi')!;
  assert.equal(cell.weightedLateRejectionRate, 325 / 300_050);
  assert.equal(cell.weightedSignatureMismatchRate, 11 / 301_000);
  assert.equal(cell.lateCoverage.matchedCount, 2);
  assert.equal(cell.lateCoverage.totalCount, 7);
  assert.equal(cell.lateCoverage.mailBallotShare, 300_050 / 301_210);
  assert.equal(cell.signatureCoverage.mailBallotShare, 301_000 / 301_210);
  assert.equal(cell.lateCoverage.wilsonCI?.n, 300_050);
  assert.equal(cell.signatureCoverage.wilsonCI?.n, 301_000);
  assert.ok(cell.lateCoverage.wilsonCI!.low < 325 / 300_050 && cell.lateCoverage.wilsonCI!.high > 325 / 300_050);
  const empty = model.cells.find((c) => c.id === 'postmark_over_50mi')!;
  assert.equal(empty.weightedLateRejectionRate, null);
  assert.equal(empty.lateCoverage.wilsonCI, null);
  assert.equal(empty.signatureCoverage.mailBallotShare, null);
});

test('Returned minus accepted and the remaining pending count both protect groups below eleven', () => {
  const row = { ...SAMPLE_NC_RACE_ROWS[0]!, ballotsReturned: 1800, ballotsAccepted: 1795, ballotsRejected: 0,
    ballotsFlagged: 72, rejPostalLate: 0, rejSignatureWitness: 0 };
  const pending = { ...SAMPLE_NC_RACE_ROWS[0]!, ballotsAccepted: 1745 };
  for (const small of [row, pending]) {
    const hidden = applyK11CureSuppression([small]);
    assert.equal(hidden.collapsedStratumCount, 1);
    assert.equal(hidden.rows[0]!.race, 'ALL_SUPPRESSED');
    assert.equal(hidden.rows[0]!.ballotsReturned, null);
    assert.equal(hidden.rows[0]!.ballotsAccepted, null);
  }
  assert.equal(applyK11CureSuppression([{ ...pending, ballotsAccepted: 1739 }]).suppressedRowCount, 0);
  const groups = buildAct1MailEssay({
    counties: [], ncRaceRows: [pending, ...['White', 'Black'].flatMap((race) => ['A', 'B'].map((ethnicity) => ({
      ...SAMPLE_NC_RACE_ROWS[0]!, countyFips: '37001', race, ethnicity,
    })))],
  });
  assert.equal(groups.cureRows[0]!.counties.length, 1);
  assert.deepEqual([groups.cureRows[0]!.own.flagged, groups.cureRows[0]!.white.flagged], [204, 204]);
});

test('Unpaired totals and unmatched moves stay unknown, with evidence named for the actual state', () => {
  const rows = SAMPLE_ERIC_ROWS.filter(r => r.stateAbbr === 'FL').map(r => ({
    ...r, pairedUnretDen: null,
    impossibleCounties: r.year === 2024 ? [{
      countyFips: '12001', countyName: 'Alachua County', filedUnreturned: 301, filedTotalSent: 200,
    }] : [],
  }));
  const model = buildAct2VoterRollEssay({ rows });
  assert.equal(model.slopeGroups[0]!.unreturnedShare2024, null);
  assert.equal(model.exitStateSparklines[0]!.movedRemovalChangePct, null);
  assert.match(model.anomalies[0]!.plainExplanation, /Alachua County, Florida reported 301.*200/);
  const html = renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(MailVoterRollEssay, {
    act1: { counties: [], ncRaceRows: [] }, act2: { rows, excludedExitStates: ['Iowa'] },
  })));
  assert.match(html, /comparable notice counts for both years in Iowa/);
  assert.match(html, /No states in this group reported comparable unanswered counts in both years/);
  assert.doesNotMatch(html, /Ohio|Montgomery|stroke-dasharray|NaN|Infinity/);
});

test('Flagged counts must match the stated formula, and each group is compared with white voters in the same counties', () => {
  const row = SAMPLE_NC_RACE_ROWS[0]!;
  assert.throws(() => applyK11CureSuppression([{ ...row, ballotsFlagged: row.ballotsFlagged + 11 }]), /flagged ballots/);
  const black = (countyFips: string, fixed: number) => ({
    ...row, countyFips, race: 'BLACK OR AFRICAN AMERICAN', ballotsCured: fixed, ballotsFlagged: fixed + row.rejSignatureWitness,
  });
  const white = (countyFips: string) => ({ ...row, countyFips, race: 'WHITE' });
  // Alamance has white voters only. They can't stand for the other counties.
  const model = buildAct1MailEssay({ counties: [], ncRaceRows: [
    white('37001'), white('37063'), black('37063', 20), white('37081'), black('37081', 30), white('37183'), black('37183', 90),
  ] });
  assert.equal(model.cureRows.length, 1);
  const group = model.cureRows[0]!;
  assert.deepEqual(group.own, { fixed: 140, flagged: 230 });
  assert.deepEqual(group.white, { fixed: 3 * 72, flagged: 3 * 102 });
  assert.equal(model.cureAnswer, 'In 2 of the 3 counties where we can show both, ballots of Black or African American voters were fixed less often than those of white voters.');
  assert.equal(buildAct1MailEssay({ counties: [], ncRaceRows: [white('37063'), black('37063', 20)] }).cureAnswer, null, 'one county says nothing about the state');

  // All higher (lower === 0) says "more often", never "0 of the 4 ... less often".
  const allHigher = buildAct1MailEssay({
    counties: [],
    ncRaceRows: ['37063', '37081', '37119', '37183'].flatMap((fips) => [white(fips), black(fips, 90)]),
  });
  assert.equal(
    allHigher.cureAnswer,
    'In all 4 counties where we can show both, ballots of Black or African American voters were fixed more often than those of white voters.',
  );

  // Mixed (2 lower, 2 higher out of 4) says it varied by county.
  const mixed = buildAct1MailEssay({
    counties: [],
    ncRaceRows: [
      white('37063'), black('37063', 20),
      white('37081'), black('37081', 30),
      white('37119'), black('37119', 90),
      white('37183'), black('37183', 95),
    ],
  });
  assert.equal(
    mixed.cureAnswer,
    'In the 4 counties where we can show both, whether ballots of Black or African American voters were fixed more or less often than those of white voters varied by county.',
  );
});

test('compareCures ignores ALL_SUPPRESSED, negative flagged counts, and non-domestic mail channels', () => {
  const base = {
    year: 2024,
    countyFips: '37183',
    countyName: 'Wake County',
    mailChannel: 'domestic_mail',
    race: 'WHITE',
    ethnicity: 'Non-Hispanic',
    isSuppressed: false,
    suppressionKind: null,
    ballotsSent: 2000,
    ballotsReturned: 1800,
    ballotsAccepted: 1750,
    ballotsFlagged: 100,
    ballotsCured: 70,
    ballotsRejected: 50,
    rejPostalLate: 20,
    rejSignatureWitness: 30,
    cureRate: 0.7,
    lateRejectionRate: 20 / 1800,
    signatureDefectRate: 30 / 1800,
  } as const;
  const groups = compareCures([
    base,
    { ...base, race: 'BLACK', ballotsFlagged: 60, ballotsCured: 30 },
    { ...base, race: 'ALL_SUPPRESSED', ballotsFlagged: 50, ballotsCured: 25 },
    { ...base, race: 'ASIAN', ballotsFlagged: -12, ballotsCured: 10 },
    { ...base, mailChannel: 'uocava_mail', race: 'BLACK', ballotsFlagged: 50, ballotsCured: 45 },
    { ...base, mailChannel: 'uocava_mail', race: 'WHITE', ballotsFlagged: 50, ballotsCured: 40 },
  ]);
  assert.equal(groups.length, 1);
  assert.equal(groups[0]!.voters, 'Black voters');
  assert.deepEqual(groups[0]!.own, { fixed: 30, flagged: 60 });
  assert.deepEqual(groups[0]!.white, { fixed: 70, flagged: 100 });
});

test('RejectionRates gates quartiles at 4+ counties, avoids 0.00% on nonzero rates, and RaceNumbers capitalizes labels', () => {
  const makeCounty = (i: number, late: number, returned: number): CountyMailExposureRow => ({
    ...SAMPLE_COUNTIES[0]!,
    countyFips: `1200${i}`,
    countyName: `County ${i}`,
    mailReturnedCount: returned,
    mailLateRejectedCount: late,
    mailSignatureRejectedCount: 1,
    lateRejectionRate: late / returned,
    signatureMismatchRate: 1 / returned,
  });
  const renderAct1 = (counties: readonly CountyMailExposureRow[], ncRaceRows: readonly NcMailRaceInputRow[] = []) =>
    renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(MailVoterRollEssay, {
      act1: { counties, ncRaceRows },
      act2: { rows: [] },
    }))).replace(/<!-- -->/g, '');

  // 2 and 3 counties: plain median only, no "middle half of the counties"; tiny nonzero rate says "under 0.01%", not "0.00%".
  const threeHtml = renderAct1([makeCounty(1, 1, 50_000), makeCounty(2, 1, 50_000), makeCounty(3, 1, 50_000)]);
  assert.match(threeHtml, /under 0\.01%/);
  assert.doesNotMatch(threeHtml, />0\.00%<\/strong>/);
  assert.match(threeHtml, /In the typical county it was under 0\.01%\./);
  assert.doesNotMatch(threeHtml, /middle half of the counties/);

  // 4 counties: includes "middle half of the counties".
  const fourHtml = renderAct1([
    makeCounty(1, 10, 1000), makeCounty(2, 20, 1000), makeCounty(3, 30, 1000), makeCounty(4, 40, 1000),
  ]);
  assert.match(fourHtml, /In the typical county it was 2\.50%, and in the middle half of the counties 1\.75% to 3\.25%\./);

  // RaceNumbers capitalizes "Voters who gave no race" and uses percent(..., 1) (e.g. "over 99.9%" for 25000/25011, not "100.0%").
  const undesignatedHtml = renderAct1([], [
    { ...SAMPLE_NC_RACE_ROWS[0]!, race: 'WHITE', ballotsSent: 30_000, ballotsReturned: 26_000, ballotsAccepted: 25_500, ballotsFlagged: 25_011, ballotsCured: 25_000, ballotsRejected: 50, rejPostalLate: 20, rejSignatureWitness: 11 },
    { ...SAMPLE_NC_RACE_ROWS[0]!, race: 'UNDESIGNATED', ballotsSent: 30_000, ballotsReturned: 26_000, ballotsAccepted: 25_500, ballotsFlagged: 25_011, ballotsCured: 25_000, ballotsRejected: 50, rejPostalLate: 20, rejSignatureWitness: 11 },
  ]);
  assert.match(undesignatedHtml, /<td>Voters who gave no race<\/td>/);
  assert.match(undesignatedHtml, /<td>over 99\.9%<\/td>/);
});

test('Act 2 compares unanswered notices in the same states without narrowing the notices-sent group', () => {
  type Pair = [unanswered: number, sent: number] | null;
  const reports = (abbr: string, first: Pair, last: Pair) =>
    SAMPLE_ERIC_ROWS.filter(r => r.stateAbbr === abbr).map(r => {
      const pair = r.year === 2020 ? first : last;
      return {
        ...r, registeredVoters: 10_000, confnotcTot: 1_000, confnotcUnret: pair?.[0] ?? null,
        pairedUnretNum: pair?.[0] ?? null, pairedUnretDen: pair?.[1] ?? null,
      };
    });
  const rows = [
    ...reports('FL', [0, 50], [80, 100]), ...reports('TX', [20, 150], [10, 200]),
    ...reports('OH', [900, 950], null), ...reports('WV', null, [700, 850]),
    ...reports('VA', [50, 100], [12, 10]), // Both counts exist but the 2024 pair is impossible.
  ];
  for (const hideOhio of [false, true]) {
    const input = { rows, hideOhio };
    const group = buildAct2VoterRollEssay(input).slopeGroups[0]!;
    const states = hideOhio ? 4 : 5;
    assert.equal(group.stateCount, states);
    assert.equal(group.totalNotices2020, states * 1_000);
    assert.equal(group.totalNotices2024, states * 1_000);
    assert.equal(group.unreturnedShare2020, 20 / 200);
    assert.equal(group.unreturnedShare2024, 90 / 300);
    assert.equal(group.unreturnedStateCount, 2);
    assert.deepEqual(group.unreturnedSensitivity?.states.map(s => s.stateAbbr), ['FL', 'TX']);
    assert.deepEqual(group.unreturnedSensitivity?.drivers.map(d => d.stateAbbr), ['FL']);
    assert.ok(Math.abs(group.unreturnedDeltaPp! - 20) < 1e-10);
    const html = renderToStaticMarkup(React.createElement(MemoryRouter, null,
      React.createElement(MailVoterRollEssay, { act1: { counties: [], ncRaceRows: [] }, act2: input })));
    assert.ok(html.includes(`Unanswered notices (2 of ${states} states)`));
    assert.match(html, /10\.0% \(20 of 200\) in 2020 and 30\.0% \(90 of 300\) in 2024/);
  }
});

type Report = [unanswered: number, pairedSent: number, registered?: number, allSent?: number];

function noticePair(stateAbbr: string, stateName: string, first: Report, last: Report): EricNoticeStateRow[] {
  return ([2020, 2024] as const).map(year => {
    const [unanswered, sent, registeredVoters = 1_000, confnotcTot = sent] = year === 2020 ? first : last;
    return {
      year, stateAbbr, stateName, ericGroup: 'never_eric', registeredVoters, confnotcTot,
      confnotcUnret: unanswered, pairedUnretNum: unanswered, pairedUnretDen: sent, movedRemovals: null,
    };
  });
}

function renderNotices(rows: EricNoticeStateRow[], stateComments?: Act2VoterRollInput['stateComments']) {
  return renderToStaticMarkup(React.createElement(MemoryRouter, null,
    React.createElement(EricEssayAct2, { input: { rows, ...(stateComments ? { stateComments } : {}) } })));
}

test('The eight matched never-ERIC states reverse direction without Montana in both years', () => {
  // Topic loader, release 3de84c1f6087. Some offices in Arkansas and South Dakota reported only sent counts.
  const rows = [
    ...noticePair('AR', 'Arkansas', [263149, 432798, 1738614], [357629, 484452, 1809896, 491074]),
    ...noticePair('MT', 'Montana', [69633, 107111, 747439], [754068, 781886, 777956]),
    ...noticePair('NC', 'North Carolina', [563120, 873911, 7372608], [424361, 707618, 7854464]),
    ...noticePair('NE', 'Nebraska', [87110, 160117, 1266730], [68111, 123673, 1263487]),
    ...noticePair('NH', 'New Hampshire', [10234, 15180, 1087145], [9649, 11521, 1008952]),
    ...noticePair('OK', 'Oklahoma', [131617, 181034, 2259107], [227222, 326603, 2442211]),
    ...noticePair('SD', 'South Dakota', [5084, 17744, 632968], [5604, 18394, 683847, 18449]),
    ...noticePair('TN', 'Tennessee', [92832, 137130, 4436727], [114820, 280046, 4825601]),
  ];
  const group = buildAct2VoterRollEssay({ rows }).slopeGroups.find(g => g.group === 'never_eric')!;
  const check = group.unreturnedSensitivity;
  assert.ok(check);
  assert.equal(check.pooledShare2020, 1_222_779 / 1_925_025);
  assert.equal(check.pooledShare2024, 1_961_464 / 2_734_193);
  assert.deepEqual(check.states.map(s => s.stateAbbr), ['AR', 'MT', 'NC', 'NE', 'NH', 'OK', 'SD', 'TN']);
  // Leaving out North Carolina amplifies the rise. It does not account for the rise.
  assert.deepEqual(check.drivers.map(d => d.stateAbbr), ['MT']);
  const driver = check.drivers[0]!;
  assert.equal(driver.stateName, 'Montana');
  assert.equal(driver.reversesDirection, true);
  assert.equal(driver.withoutShare2020, 1_153_146 / 1_817_914);
  assert.equal(driver.withoutShare2024, 1_207_396 / 1_952_307);
  assert.equal(driver.sentShare2020, 107_111 / 1_925_025);
  assert.equal(driver.unansweredShare2020, 69_633 / 1_222_779);
  assert.equal(driver.sentShare2024, 781_886 / 2_734_193);
  assert.equal(driver.unansweredShare2024, 754_068 / 1_961_464);

  const html = renderNotices(rows);
  const text = html.replace(/<[^>]+>/g, '');
  assert.match(text, /63\.5% \(1,222,779 of 1,925,025\) in 2020 and 71\.7% \(1,961,464 of 2,734,193\) in 2024/);
  assert.match(text, /Without Montana, the unanswered share fell from 63\.4% in 2020 to 61\.8% in 2024/);
  assert.match(text, /In 2024, the Montana offices counted here reported 781,886 notices sent and 777,956 registered voters/);
  assert.match(text, /Unusual, not proven wrong/);
  assert.doesNotMatch(text, /Inconsistent|Without North Carolina/);
  const details = html.match(/<details\b[\s\S]*?<\/details>/g) ?? [];
  assert.equal(details.length, 1);
  assert.match(details[0]!, /Show the numbers by state/);
  assert.match(details[0]!, /Montana accounted for 28\.6% of notices sent and 38\.4% of unanswered notices/);
  assert.match(details[0]!, /Montana.*69,633 of 107,111.*754,068 of 781,886/);
  assert.match(details[0]!, /Arkansas.*357,629 of 484,452/);
  assert.match(details[0]!, /href="\/data\/timeseries"/);
  assert.match(details[0]!, /href="\/how-we-know#errata"/);
  assertPlainEnglishEssayCopy(text);

  // Next to the state that turns the change around stands what it wrote itself, and nobody else's words.
  assert.doesNotMatch(html, /<blockquote|Office notes filed in/);
  const wrote = (words: string) => [{ questions: 'A10', topic: 'Address check notices', words, offices: [], alike: 56, year: 2024 }];
  const quoted = renderNotices(rows, { MT: wrote('Most counties sent a new card to every voter.'), NC: wrote('No remarks.') });
  assert.match(quoted.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' '), /Office notes filed in Montana about this section of the survey: “Most counties sent a new card to every voter\.” On question A10 \(Address check notices\), 2024 survey\. This response appears in 56 Montana records\./);
  assert.doesNotMatch(quoted, /No remarks|haven’t checked|so the state may have written them/);
});

test('Next to the number of notices sent stands the state that turns its change around', () => {
  // Unanswered notices play no part here: each state has as many in both years.
  const rows = [
    ...noticePair('CA', 'California', [10, 100, 1_000, 250], [10, 100, 1_000, 150]),
    ...noticePair('NC', 'North Carolina', [10, 100, 1_000, 100], [10, 100, 1_000, 130]),
    ...noticePair('TN', 'Tennessee', [10, 100, 1_000, 100], [10, 100, 1_000, 120]),
  ];
  const group = buildAct2VoterRollEssay({ rows }).slopeGroups.find(g => g.group === 'never_eric')!;
  assert.deepEqual([group.noticeRate2020, group.noticeRate2024], [0.15, 400 / 3_000]);
  assert.deepEqual(group.rateStates, [{ stateAbbr: 'CA', stateName: 'California', without: { rate2020: 0.1, rate2024: 0.125 }, aboveRegistered: [], comments: [] }]);
  assert.deepEqual(statesToExplain({ rows }), ['CA']);
  const text = renderNotices(rows).replace(/<[^>]+>/g, '');
  assert.match(text, /15\.00 in 2020 and 13\.33 in 2024\.Without California, that number rose from 10\.00 in 2020 to 12\.50 in 2024\./);
  assert.doesNotMatch(text, /Unusual|wrote about/);
  // A fraction or a single state can't be tested, and a shared rise hangs on nobody.
  const never = (all: EricNoticeStateRow[]) => buildAct2VoterRollEssay({ rows: all }).slopeGroups.find(g => g.group === 'never_eric')!.rateStates;
  assert.deepEqual(never(rows.map(r => ({ ...r, confnotcTot: r.confnotcTot! + 0.5 }))), []);
  assert.deepEqual(never(rows.slice(0, 2)), []);
  assert.deepEqual(never(rows.slice(2)), []);
});

test('When three states or more can turn the unanswered share around, one sentence names them', () => {
  const rows = [
    ...noticePair('AK', 'Alaska', [98, 100], [70, 100]), ...noticePair('CT', 'Connecticut', [10, 100], [40, 100]),
    ...noticePair('SC', 'South Carolina', [70, 100], [95, 100]), ...noticePair('NV', 'Nevada', [50, 100], [75, 100]),
    ...noticePair('MI', 'Michigan', [90, 100], [55, 100]),
  ];
  const text = renderNotices(rows).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
  assert.match(text, /This change hangs on single states\. Leaving out any one of these reverses it or cuts it by more than half: Connecticut, Nevada, South Carolina\./);
  assert.doesNotMatch(text, /Without Connecticut/);
});

test('A decline can depend on one state without reversing, even with zero unanswered at the end', () => {
  const rows = [
    ...noticePair('NV', 'Nevada', [90, 100], [0, 100]),
    ...noticePair('MD', 'Maryland', [10, 100], [0, 100]),
  ].map(r => ({ ...r, ericGroup: 'eric_stayed' as const }));
  const group = buildAct2VoterRollEssay({ rows }).slopeGroups.find(g => g.group === 'eric_stayed')!;
  const check = group.unreturnedSensitivity;
  assert.ok(check);
  assert.deepEqual(check.drivers.map(d => d.stateAbbr), ['NV']);
  const driver = check.drivers[0]!;
  assert.equal(driver.reversesDirection, false);
  assert.equal(driver.withoutShare2020, 0.1);
  assert.equal(driver.withoutShare2024, 0);
  assert.equal(driver.unansweredShare2024, null);
  assert.doesNotMatch(renderNotices(rows), /NaN|Infinity/);
});

test('Each qualifying state is omitted independently and shares a single breakdown', () => {
  const rows = [
    ...noticePair('AR', 'Arkansas', [10, 100], [50, 100]),
    ...noticePair('NC', 'North Carolina', [10, 100], [60, 100]),
    ...noticePair('NE', 'Nebraska', [80, 100], [40, 100]),
  ];
  const html = renderNotices(rows);
  const text = html.replace(/<[^>]+>/g, '');
  assert.match(text, /Without Arkansas, the unanswered share rose from 45\.0% in 2020 to 50\.0% in 2024/);
  assert.match(text, /Without North Carolina, the unanswered share was 45\.0% in both years/);
  assert.doesNotMatch(text, /Without Nebraska/);
  assert.equal(html.match(/<details\b/g)?.length, 1);
});

test('No driver for a shared trend, exactly half, no net change or just one matched state', () => {
  const first = noticePair('AR', 'Arkansas', [10, 100], [40, 100]);
  for (const rows of [
    [...first, ...noticePair('NC', 'North Carolina', [30, 100], [60, 100])],
    // 10% to 30% pooled, 20% to 30% without Arkansas. Subtracting rounded floats can flag this tie.
    [...noticePair('AR', 'Arkansas', [0, 100], [30, 100]), ...noticePair('NC', 'North Carolina', [20, 100], [30, 100])],
    [...first, ...noticePair('NC', 'North Carolina', [40, 100], [10, 100])],
    first,
  ]) {
    const group = buildAct2VoterRollEssay({ rows }).slopeGroups.find(g => g.group === 'never_eric')!;
    assert.equal(group.unreturnedStateCount, rows.length / 2);
    assert.equal(group.unreturnedSensitivity, null);
    assert.doesNotMatch(renderNotices(rows), /Without |NaN|Infinity/);
  }
});

test('A fractional count cannot enter either year of the paired comparison', () => {
  const rows = [
    ...noticePair('AR', 'Arkansas', [10, 100], [20, 100]),
    ...noticePair('NC', 'North Carolina', [0, 100], [99.5, 100]),
  ];
  const group = buildAct2VoterRollEssay({ rows }).slopeGroups.find(g => g.group === 'never_eric')!;
  assert.equal(group.stateCount, 2);
  assert.equal(group.unreturnedStateCount, 1);
  assert.equal(group.unreturnedShare2020, 0.1);
  assert.equal(group.unreturnedShare2024, 0.2);
  assert.equal(group.unreturnedSensitivity, null);
});

test('k >= 11 stratum awareness closes a sole residual sibling next to upstream-suppressed rows', async () => {
  const { k11StratumKey } = await import('./mail-roll-essay.js');
  const stratumKey = k11StratumKey(2024, '37183', 'domestic_mail');
  const soleVisible = { ...SAMPLE_NC_RACE_ROWS[0]!, countyFips: '37183' };
  const res = applyK11CureSuppression([soleVisible], K_SUPPRESSION_THRESHOLD, {
    upstreamSuppressedByStratum: new Map([[stratumKey, 1]]),
  });
  assert.equal(res.collapsedStratumCount, 1);
  assert.equal(res.rows.length, 1);
  assert.equal(res.rows[0]!.isSuppressed, true);
  assert.equal(res.rows[0]!.race, 'ALL_SUPPRESSED');

  // Exactly one upstream-suppressed row with two visible siblings must still collapse (H === 1 differencing leak).
  const twoVisible = [
    { ...SAMPLE_NC_RACE_ROWS[0]!, countyFips: '37183' },
    { ...SAMPLE_NC_RACE_ROWS[1]!, countyFips: '37183' },
  ];
  const singleHidden = applyK11CureSuppression(twoVisible, K_SUPPRESSION_THRESHOLD, {
    upstreamSuppressedByStratum: new Map([[stratumKey, 1]]),
  });
  assert.equal(singleHidden.collapsedStratumCount, 1);
  assert.equal(singleHidden.rows.length, 1);
  assert.equal(singleHidden.rows[0]!.isSuppressed, true);
  assert.equal(singleHidden.rows[0]!.race, 'ALL_SUPPRESSED');

  // Two upstream-suppressed rows (already closed by upstream 2D slack) leave two clean visible siblings intact.
  const ok = applyK11CureSuppression(twoVisible, K_SUPPRESSION_THRESHOLD, {
    upstreamSuppressedByStratum: new Map([[stratumKey, 2]]),
  });
  assert.equal(ok.suppressedRowCount, 0);
  assert.equal(ok.collapsedStratumCount, 0);
});

test('Notices count for the reasons of 2020 only where an office gave reasons that fit its total', () => {
  const office = (numbers: Partial<Record<(typeof TRACKED_NOTICE_FIELDS)[number], number>>) =>
    movedOrNotVotedNotices((name) => numbers[name] ?? null);
  assert.equal(office({ confnotc_tot: 100, confrsn_moved: 30, confrsn_undeliv: 10, confrsn_license: 1, confrsn_novote: 20, confrsn_routine: 39 }), 61);
  // No contact with the office isn't one of the two reasons, and neither are an office's own words.
  assert.equal(office({ confnotc_tot: 100, confrsn_nocontct: 60, confrsn_oth1: 40 }), 0);
  assert.equal(office({ confnotc_tot: 100, confrsn_moved: 80, confrsn_novote: 40 }), 0, 'a notice stands under two reasons');
  assert.equal(office({ confnotc_tot: 100 }), null, 'no reasons given');
});

test('Act 2 says that the question changed, and how much of the rise is left without the new kinds of notices', () => {
  const state = (stateAbbr: string, stateName: string, before: number, after: number, old: number | null): EricNoticeStateRow[] =>
    noticePair(stateAbbr, stateName, [0, before], [0, after])
      .map((r) => ({ ...r, ericGroup: 'eric_exit', ...(r.year === 2024 ? { movedOrNotVotedNotices: old } : {}) }));
  const rows = [...state('FL', 'Florida', 85, 190, 84), ...state('TX', 'Texas', 63, 120, 70), ...state('MO', 'Missouri', 50, 60, null)];
  const model = buildAct2VoterRollEssay({ rows });
  assert.match(model.leadInsight, /6\.60 address checks per 100 registered voters in 2020 and 12\.33 in 2024, when the survey asked about more kinds/);
  assert.match(model.leadInsight, /At least 5\.13 of those in 2024 were the kinds that the 2020 survey asked about/);
  assert.equal(model.roseLikeForLike, 1, 'Florida stays below 2020, Missouri gave no reasons');
  const html = renderNotices(rows);
  assert.match(html, /still rose in at least 1 of the 3 states shown/);
  assert.match(html, /At least 7\.00 of those in 2024 went to voters who may have moved or hadn’t voted/);
  assert.equal(html.match(/eac\.gov[^"]*\.pdf#page=/g)?.length, 2);

  const noReasons = buildAct2VoterRollEssay({ rows: state('MO', 'Missouri', 50, 60, null) });
  assert.doesNotMatch(noReasons.leadInsight, /At least/);
  assert.doesNotMatch(renderNotices(state('MO', 'Missouri', 50, 60, null)), /At least [\d.]+ of those|still rose/);
});
