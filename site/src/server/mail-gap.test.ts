// Mail ballot counts that are off by under 1%: the rate is shown, next to the ballots that they are off by.

import test from 'node:test';
import assert from 'node:assert/strict';
import { buildCountyPressKit, formatPressKitCsv, formatPressKitMarkdown } from './county-press-kit.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { exploreCsv, exploreData } from './explore.js';
import { nationalMailComparison } from './national-mail-comparison.js';
import {
  exploreMailGapNote,
  giveBackMailRates,
  mailGap,
  mailGapContext,
  mailGapNote,
  mailGapSummary,
  mailRejectionBlockedKeys,
} from './mail-gap.js';
import { addUp, type Office } from './offices.js';

type Counts = [sent: number, returned: number, counted: number | null, rejected: number];
const office = ([mailSent, mailReturned, mailCounted, mailRejected]: Counts, held: string[] = []): Office =>
  ({
    year: 2024, stateAbbr: 'FL', code: '1204900000', countyFips: '12049', size: 1000, mailSent, mailReturned, mailCounted, mailRejected,
    held: new Set(held), heldInCounty: new Set(), heldInState: new Set(), official: new Set(), replaced: {}, rejected: new Set(),
  }) as unknown as Office;
const say = (key: 'mail_rejection_rate' | 'mail_return_rate', ...offices: Office[]) => mailGapNote(key, addUp(offices, key), offices, 'county');

test('one office: the three counts, and how much lower or higher the share could be', () => {
  const hardee = office([1026, 979, 979, 7]);
  const counts = "The counts behind this number don't quite add up: 979 counted and 7 rejected ballots make 986, but only 979 came back.";
  // Without the 7 no ballot was rejected, so the share could be all of its 0.72 points lower. With 986 back, 96.11% instead of 95.42%.
  assert.equal(say('mail_rejection_rate', hardee), `${counts} So the true share could be up to 0.72 percentage points lower.`);
  assert.equal(say('mail_return_rate', hardee), `${counts} So the true share could be up to 0.69 percentage points higher.`);
  // Los Angeles County, 2018.
  const losAngeles = say('mail_rejection_rate', office([2_723_710, 1_346_022, 1_330_611, 15_412]));
  assert.match(losAngeles, /make 1,346,023, but only 1,346,022 came back\. That can change the share by less than 0\.01 percentage points\.$/);
});

test('return-rate bound never exceeds 100% (100% returned Marshall SD/Meigs OH and 99.88% TX 48073 shapes)', () => {
  // Marshall County SD (588/588 returned, 588 counted, 2 rejected) and Meigs County OH (1,395/1,395 returned, 1,395 counted, 5 rejected)
  for (const [sent, ret, cnt, rej] of [[588, 588, 588, 2], [1395, 1395, 1395, 5]] as const) {
    const note = say('mail_return_rate', office([sent, ret, cnt, rej]));
    assert.doesNotMatch(note, /higher\./);
    assert.match(note, /Every ballot sent was already reported returned, so the mismatch is in the counted or rejected ballots and cannot raise the return share\.$/);
  }
  // TX 48073 shape: 99.88% returned (2,497 / 2,500), overlap is 10 ballots, but only 3 unreturned ballots exist (0.12 pp max!).
  const tx48073 = say('mail_return_rate', office([2500, 2497, 2497, 10]));
  assert.match(tx48073, /up to 0\.12 percentage points higher\.$/);
  // Multi-office: affected office already returned 100% of sent ballots while clean office returned <100%.
  const mixed = say('mail_return_rate', office([1200, 1000, 950, 50]), office([588, 588, 588, 2]));
  assert.doesNotMatch(mixed, /higher\./);
  assert.match(mixed, /In those offices, every ballot sent was already reported returned, so the mismatch is in the counted or rejected ballots and cannot raise the return share\.$/);
});

test('several offices: how many of them, and by how many ballots in all', () => {
  const [sound, off, alsoOff] = [office([1200, 1000, 950, 50]), office([1200, 1000, 1000, 6]), office([1200, 1000, 990, 12])];
  assert.equal(
    say('mail_rejection_rate', sound, off, alsoOff),
    'In 2 of the 3 election offices behind this number, the counted and rejected ballots add up to more than came back, by 8 ballots in all. So the true share could be up to 0.27 percentage points lower.',
  );
  assert.match(say('mail_rejection_rate', sound, office([1200, 1000, 950, 51])), /^In 1 of the 2 election offices .* more than came back, by 1 ballot\. So/);
  // Explore summary & copy distinguish 1-office vs multi-office (K of N) shapes.
  const oneSummary = mailGapSummary('mail_rejection_rate', addUp([off], 'mail_rejection_rate'), () => [off], 'county');
  assert.deepEqual(oneSummary, { ballots: 6, offCount: 1, usedCount: 1 });
  assert.equal(exploreMailGapNote(oneSummary), 'Its counted and rejected ballots add up to 6 more than came back.');
  const multiSummary = mailGapSummary('mail_rejection_rate', addUp([sound, off, alsoOff], 'mail_rejection_rate'), () => [sound, off, alsoOff], 'state');
  assert.deepEqual(multiSummary, { ballots: 8, offCount: 2, usedCount: 3 });
  assert.equal(exploreMailGapNote(multiSummary), 'In 2 of 3 offices, counted and rejected ballots add up to 8 more than came back.');
  const singleAffectedMulti = mailGapSummary('mail_rejection_rate', addUp([sound, off], 'mail_rejection_rate'), () => [sound, off], 'state');
  assert.equal(exploreMailGapNote(singleAffectedMulti), 'In 1 of 2 offices, counted and rejected ballots add up to 6 more than came back.');
});

test('Explore table and CSV use K of N offices prose for multi-office states with net fewer counted+rejected than returned', () => {
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'VT', state_fips: '50', state_full: 'Vermont', is_territory: false }],
    dimCounties: [
      { county_fips_2022: '50001', State_Abbr: 'VT', county_name: 'Addison County' },
      { county_fips_2022: '50007', State_Abbr: 'VT', county_name: 'Chittenden County' },
    ],
    timeseries: [
      // Clean county: 500 returned, 400 counted + 10 rejected = 410 (90 fewer than returned!)
      { eavs_row_id: '2024|VT|50001|ADDISON|1', Year: 2024, State_Abbr: 'VT', county_fips: '50001', Jurisdiction_Name: 'Addison', regist_tot: 1000, turnout_tot: 600, mail_trans_tot: 600, mail_ret: 500, mail_count: 400, mail_rej_tot: 10, turnout_mail: 400 },
      // Small-gap county: 1000 returned, 1000 counted + 5 rejected = 1005 (+5 overage, <1%), while state net is 1415 < 1500!
      { eavs_row_id: '2024|VT|50007|CHITTENDEN|1', Year: 2024, State_Abbr: 'VT', county_fips: '50007', Jurisdiction_Name: 'Chittenden', regist_tot: 1000, turnout_tot: 1100, mail_trans_tot: 1200, mail_ret: 1000, mail_count: 1000, mail_rej_tot: 5, turnout_mail: 1000 },
    ],
    mart3: [
      { Year: 2024, State_Abbr: 'VT', county_fips_2022: '50001' },
      { Year: 2024, State_Abbr: 'VT', county_fips_2022: '50007' },
    ],
    errataRows: [],
    ericTimeline: [],
  });
  const stateResp = exploreData(store, { measure: 'mail_rejection_rate', level: 'state', year: 2024 });
  const vtRow = stateResp.rows.find((r) => r.stateAbbr === 'VT')!;
  assert.equal(vtRow.mailGap, 5);
  assert.equal(vtRow.mailGapNote, 'In 1 of 2 offices, counted and rejected ballots add up to 5 more than came back.');
  const { csv } = exploreCsv(store, { measure: 'mail_rejection_rate', level: 'state', year: 2024 });
  assert.match(csv, /mail_overage_ballots_in_affected_offices,mail_overage_note/);
  assert.match(csv, /In 1 of 2 offices, counted and rejected ballots add up to 5 more than came back\./);
});

test('says nothing where the counts add up, where one is missing, or where one is marked as wrong or on the wrong row', () => {
  for (const o of [office([1200, 1000, 950, 50]), office([1200, 1000, 940, 50]), office([1200, 1000, null, 50]), office([1200, 1000, 1000, 6], ['mail_counted'])]) {
    assert.equal(say('mail_rejection_rate', o), '');
    assert.equal(mailGap('mail_rejection_rate', addUp([o], 'mail_rejection_rate'), () => [o], 'county'), 0);
    assert.deepEqual(mailGapContext('mail_rejection_rate', addUp([o], 'mail_rejection_rate'), () => [o]), []);
  }
  const off = office([1200, 1000, 1000, 6]);
  assert.equal(mailGap('mail_rejection_rate', addUp([off], 'mail_rejection_rate'), () => [off], 'county'), 6);
  assert.equal(mailGap('purge_rate', addUp([off], 'purge_rate'), () => assert.fail('no need to look at the offices'), 'county'), null);
  assert.equal(mailGapContext('mail_rejection_rate', addUp([off], 'mail_rejection_rate'), () => [off])[0]!.technicalDetail, 'mail_count + mail_rej_tot is 6 more than mail_ret.');
});

test('a gap in the tables rules a rate out, unless the counts are only off by under 1% (and never resurrects cure_rej_bad or rej_reasons_bad)', () => {
  const read = (o: Office, blocked = false) => {
    const rates = { mail_return_rate: null, mail_rejection_rate: null, purge_rate: null };
    giveBackMailRates(rates, [o], blocked);
    return Object.keys(rates);
  };
  assert.deepEqual(read(office([1200, 1000, 950, 50])), ['mail_return_rate', 'mail_rejection_rate', 'purge_rate']);
  assert.deepEqual(read(office([1200, 1000, 1000, 6])), ['purge_rate']);
  // A county that gave more reasons or rejected cures than rejected ballots stays blocked on mail_rejection_rate.
  assert.deepEqual(read(office([1200, 1000, 1000, 6]), true), ['mail_rejection_rate', 'purge_rate']);
  const blockedKeys = mailRejectionBlockedKeys([
    { Year: 2024, county_fips_2022: '12001', eavs_mail_rej_tot: 10, eavs_mail_cure_rej: 12 },
    { Year: 2024, county_fips_2022: '12003', eavs_mail_rej_tot: 10, eavs_mail_rej_late: 6, eavs_mail_rej_novotersign: 5 },
    { Year: 2024, county_fips_2022: '12005', eavs_mail_rej_tot: 10, eavs_mail_cure_rej: 4, eavs_mail_rej_late: 6, eavs_mail_rej_novotersign: 4 },
  ]);
  assert.deepEqual([...blockedKeys].sort(), ['2024:12001', '2024:12003']);
});

test('County Press Kit flags <1% mismatch counties (Hardee FL) with publishableAsFact=false and explicit gap disclosure in MD/CSV', () => {
  const hardee = office([1026, 979, 979, 7]);
  const gapNote = say('mail_rejection_rate', hardee);
  const sha = 'a'.repeat(64);
  const packet = buildCountyPressKit({
    countyFips: '12049',
    countyName: 'Hardee County',
    stateAbbr: 'FL',
    stateName: 'Florida',
    year: 2024,
    peerGroupLabel: 'similar counties',
    peerCount: 40,
    measures: [
      {
        key: 'mail_rejection_rate',
        label: 'Mail ballots rejected',
        unit: 'percent',
        value: 7 / 979,
        formattedValue: '0.72%',
        numerator: 7,
        denominator: 979,
        peerMedian: 0.01,
        formattedPeerMedian: '1.00%',
        statusLabel: 'Typical',
        source: 'Federal survey',
        mailGap: 7,
        mailGapNote: gapNote,
      },
    ],
    errata: [],
    wordingLimitations: [],
    datasetAlias: 'mart_2_mail_rejection_lost_votes',
    datasetSha256: sha,
    sourceDatasets: [{ alias: 'mart_2_mail_rejection_lost_votes', sha256: sha }],
  });
  const m = packet.measures[0]!;
  assert.equal(m.publishableAsFact, false);
  assert.match(m.filingStatus, /Counts off by <1%/);
  assert.equal(m.mailGap, 7);
  assert.equal(m.mailGapNote, gapNote);
  assert.ok(packet.notices.some((n) => n.label === 'Counts off by <1%' && n.details.some((d) => d.includes('979 counted and 7 rejected'))));
  const md = formatPressKitMarkdown(packet);
  assert.match(md, /Counts off by <1%/);
  assert.match(md, /979 counted and 7 rejected ballots make 986/);
  const csv = formatPressKitCsv(packet);
  assert.match(csv, /mail_gap_ballots,mail_gap_note/);
  assert.match(csv, /Counts off by <1%/);
  assert.match(csv, /,false,/);
  assert.match(csv, /979 counted and 7 rejected ballots make 986/);
});

test('Act 1 nationalMailComparison adds concise note when <1% overage counties are included and omits it otherwise', () => {
  const rec = (fips: string, stateAbbr: string, num: number, den: number) =>
    ({
      year: 2024,
      stateAbbr,
      fips,
      rates: { mail_rejection_rate: { value: num / den, numerator: num, denominator: den, coverage: 1 } },
      mailRej: num,
      mailRet: den,
      mailRejNoSig: null,
      mailCureCount: null,
      mailCureTot: null,
    }) as unknown as Parameters<typeof nationalMailComparison>[1][number];
  const rows = [rec('12049', 'FL', 7, 979), rec('01001', 'AL', 20, 1000)];
  const rules = new Map([['FL', true], ['AL', false]]);
  const withoutGap = nationalMailComparison(2024, rows, rules, new Set(), () => null, new Set());
  assert.equal(withoutGap?.smallMailGapNote, null);
  const withGap = nationalMailComparison(2024, rows, rules, new Set(), () => null, new Set(['12049']));
  assert.match(withGap?.smallMailGapNote ?? '', /less than 1%/);
});
