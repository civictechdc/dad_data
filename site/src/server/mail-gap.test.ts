// Mail ballot counts that are off by under 1%: the rate is shown, next to the ballots that they are off by.

import test from 'node:test';
import assert from 'node:assert/strict';
import { giveBackMailRates, mailGap, mailGapContext, mailGapNote } from './mail-gap.js';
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

test('several offices: how many of them, and by how many ballots in all', () => {
  const [sound, off, alsoOff] = [office([1200, 1000, 950, 50]), office([1200, 1000, 1000, 6]), office([1200, 1000, 990, 12])];
  assert.equal(
    say('mail_rejection_rate', sound, off, alsoOff),
    'In 2 of the 3 election offices behind this number, the counted and rejected ballots add up to more than came back, by 8 ballots in all. So the true share could be up to 0.27 percentage points lower.',
  );
  assert.match(say('mail_rejection_rate', sound, office([1200, 1000, 950, 51])), /^In 1 of the 2 election offices .* more than came back, by 1 ballot\. So/);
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

test('a gap in the tables rules a rate out, unless the counts are only off by under 1%', () => {
  const read = (o: Office, tooManyReasons = false) => {
    const rates = { mail_return_rate: null, mail_rejection_rate: null, purge_rate: null };
    giveBackMailRates(rates, [o], tooManyReasons);
    return Object.keys(rates);
  };
  assert.deepEqual(read(office([1200, 1000, 950, 50])), ['mail_return_rate', 'mail_rejection_rate', 'purge_rate']);
  assert.deepEqual(read(office([1200, 1000, 1000, 6])), ['purge_rate']);
  // A county that gave 9 reasons for 6 rejected ballots has no share rejected in the tables either way.
  assert.deepEqual(read(office([1200, 1000, 1000, 6]), true), ['mail_rejection_rate', 'purge_rate']);
});
