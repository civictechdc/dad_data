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
import { renderToStaticMarkup } from 'react-dom/server';
import {
  applyK11CureSuppression,
  assertPlainEnglishEssayCopy,
  BANNED_ESSAY_JARGON_RE,
  buildAct1MailEssay,
  buildAct2VoterRollEssay,
  isImpossibleNoticeFiling,
  K_SUPPRESSION_THRESHOLD,
  lookupZipMailExposure,
  OH_MONTGOMERY_VIOLATION,
  SELF_REPORTED_RACE_FOOTER,
  validateKThreshold,
  fixRuleNote,
  lateByDistance,
  type CountyMailExposureRow,
  type DeadlineDistanceCell,
  type EricNoticeStateRow,
  type NcMailRaceInputRow,
} from './mail-roll-essay.js';
import { MailVoterRollEssay } from '../client/components/MailVoterRollEssay.js';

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
    lateRejectionRate: 0.018,
    signatureMismatchRate: 0.004,
    mailReturned: 10_000,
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
    lateRejectionRate: 0.007,
    signatureMismatchRate: 0.003,
    mailReturned: 10_000,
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
    lateRejectionRate: 0.006,
    signatureMismatchRate: 0.004,
    mailReturned: 10_000,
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
    lateRejectionRate: 0.004,
    signatureMismatchRate: 0.005,
    mailReturned: 10_000,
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
    ballotsFlagged: 120,
    ballotsCured: 72,
    ballotsRejected: 50,
    rejPostalLate: 20,
    rejSignatureWitness: 30,
    controlledCureRate: 0.58,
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
    ballotsFlagged: 90,
    ballotsCured: 40,
    ballotsRejected: 40,
    rejPostalLate: 15,
    rejSignatureWitness: 25,
    controlledCureRate: 0.49,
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
    ballotsFlagged: 28,
    ballotsCured: 15,
    ballotsRejected: 15,
    rejPostalLate: 0,
    rejSignatureWitness: 15,
    controlledCureRate: 0.54,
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

const SAMPLE_ERIC_ROWS: readonly EricNoticeStateRow[] = [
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
        countyFips: OH_MONTGOMERY_VIOLATION.countyFips,
        countyName: OH_MONTGOMERY_VIOLATION.countyName,
        filedUnreturned: OH_MONTGOMERY_VIOLATION.filedUnreturned,
        filedTotalSent: OH_MONTGOMERY_VIOLATION.filedTotalSent,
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
];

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
      ballotsFlagged: 30,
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
      ballotsFlagged: 50,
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

test('Act 1 switches modes, guards NaN inputs, preserves caveats, and filters ZIP lookup', () => {
  const weighted = buildAct1MailEssay({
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
        lateRejectionRate: Number.NaN,
        signatureMismatchRate: Number.NaN,
        mailReturned: Number.NaN,
      },
    ],
    ncRaceRows: SAMPLE_NC_RACE_ROWS,
    adjustmentMode: 'unadjusted',
  });
  assert.equal(weighted.allCountiesRanked[0]!.countyFips, '54001');
  assert.ok(weighted.allCountiesRanked.every((c) => Number.isFinite(c.distanceMiles)));
  assert.equal(weighted.raceFooter, SELF_REPORTED_RACE_FOOTER);
  assert.equal(weighted.lostVotesUnderstatementFlag, true);
  assert.ok(!weighted.cureDumbbellRows.some((r) => r.race === 'ALL_SUPPRESSED' || r.race === 'American Indian'));

  const raw = buildAct1MailEssay({
    counties: SAMPLE_COUNTIES,
    ncRaceRows: SAMPLE_NC_RACE_ROWS,
    adjustmentMode: 'controlled',
  });
  const whiteControlled = raw.cureDumbbellRows.find((r) => r.race === 'White')!;
  assert.equal(whiteControlled.activeCureRate, 0.58);
  assert.equal(whiteControlled.hasControlledRate, true);

  const zipHit = lookupZipMailExposure(weighted.allCountiesRanked, '27601');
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
    React.createElement(MailVoterRollEssay, {
      act1: { counties: SAMPLE_COUNTIES, ncRaceRows: SAMPLE_NC_RACE_ROWS },
      act2: { rows: SAMPLE_ERIC_ROWS, hideOhio: false },
    }),
  );

  assert.match(html, /Were more mail ballots late far from a mail hub\?/);
  assert.doesNotMatch(html, /weighted risk|Act [12]\b|\bpp\b/i);
  assert.match(html, /Small groups are hidden to protect voters’ privacy/);
  assert.match(html, /Same county, same experience with mail/);
  assert.match(html, /We don’t guess it/);
  assert.match(html, /Did address-check notices rise in states that left ERIC\?/);
  assert.match(html, /Leave out Ohio/);
  assert.match(html, /viewBox="0 0 680 190"/);
  assert.match(html, /min-h-\[44px\]/);

  const visibleText = html.replace(/<[^>]+>/g, ' ');
  assert.doesNotMatch(visibleText, BANNED_ESSAY_JARGON_RE);
  assertPlainEnglishEssayCopy(visibleText);
  assert.doesNotMatch(visibleText, /\bNaN\b/);
  assert.doesNotMatch(visibleText, /\/Users\//);
});

test('the answer about distance follows the bars, whichever way they point', () => {
  const cells = (rates: number[]) =>
    (['receipt', 'postmark'] as const).flatMap((deadlineRule, i) =>
      (['over_50mi', 'under_or_50mi'] as const).map((distanceBand, j) => ({
        deadlineRule,
        distanceBand,
        weightedLateRejectionRate: rates[i * 2 + j]!,
      })),
    ) as unknown as DeadlineDistanceCell[];
  assert.match(lateByDistance(cells([0.0021, 0.0026, 0.0018, 0.0021]))!, /^No\. .* 2\.1 in every 1,000 .* and 2\.6 in closer ones/);
  assert.match(lateByDistance(cells([0.003, 0.002, 0.003, 0.002]))!, /^Yes\./);
  assert.match(lateByDistance(cells([0.003, 0.002, 0.001, 0.002]))!, /^It depends on the deadline\./);
  assert.equal(lateByDistance([]), null);
});

test('late ballots are added up, so a tiny county cannot move the bar like a large one', () => {
  const at = (countyFips: string, mailReturned: number, lateRejectionRate: number) => ({ ...SAMPLE_COUNTIES[0]!, countyFips, mailReturned, lateRejectionRate });
  const { cells } = buildAct1MailEssay({ counties: [at('00001', 100_000, 0.001), at('00002', 10, 0.5)], ncRaceRows: [] });
  const bar = cells.find((c) => c.id === 'receipt_over_50mi')!;
  assert.ok(Math.abs(bar.weightedLateRejectionRate! - 105 / 100_010) < 1e-9);
});

test('the sentence on rules for fixing a ballot is worked out from the counts, or left out', () => {
  const note = fixRuleNote({ withRule: { states: 2, rejected: 10, returned: 1000 }, withoutRule: { states: 3, rejected: 25, returned: 1000 } })!;
  assert.match(note, /^Yes\. Among places with usable numbers, 2\.5 in every 100 .* in the 3 states without .*, and 1\.0 in the 2 with a rule\. The rule may not be the reason/);
  assert.equal(fixRuleNote(null), null);
  assert.equal(fixRuleNote({ withRule: { states: 0, rejected: 0, returned: 0 }, withoutRule: { states: 1, rejected: 1, returned: 10 } }), null);
});

test('the answer about notices also gives the figure without Ohio, and says so when Ohio is left out', () => {
  const all = buildAct2VoterRollEssay({ rows: SAMPLE_ERIC_ROWS });
  assert.match(all.leadInsight, /^Yes\. In the 7 states that left .* Without Ohio, it went from \d+\.\d to \d+\.\d\. In the 1 states? that stayed/);
  assert.match(all.federalTwoCycleNote, /doesn't show why.*after the 2026 election/);
  const without = buildAct2VoterRollEssay({ rows: SAMPLE_ERIC_ROWS, hideOhio: true });
  assert.match(without.leadInsight, /^Yes\. In the 6 other states/);
  assert.doesNotMatch(without.leadInsight, /Without Ohio/);
  const fell = buildAct2VoterRollEssay({ rows: SAMPLE_ERIC_ROWS.map((r) => ({ ...r, year: (r.year === 2020 ? 2024 : 2020) as 2020 | 2024 })) });
  assert.match(fell.leadInsight, /^No\./);
});
