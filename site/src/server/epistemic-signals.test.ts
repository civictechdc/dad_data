import assert from 'node:assert/strict';
import test from 'node:test';
import { gunzipSync } from 'node:zlib';
import { parquetReadObjects } from 'hyparquet';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { UnusualBox } from '../client/components/Inconsistent.js';
import { UnknownsBox } from '../client/components/UiPrimitives.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { evidenceSignal, plainEvidence, possibleExplanations, voteCountExplanation } from './epistemic-signals.js';
import { describe, indexUnusual, ofOffice, UNUSUAL_QUESTIONS, usesUnusualMeasure } from './unusual-numbers.js';
import type { AuditabilityDetails, UnusualNumbers } from './types.js';

const LEGACY = 'H4sIAAAAAAACE4WVMW/TQBTHz07qWm0KqOpZtchwQqpVJGq5paUdWKpmQapEBV2QKiwnvmBDYoc7x1VRhwp1ZqwEn4GZgZmhSB0Q' +
  'I2JCDJ36GXg+O6ldnCR6uTs/v997d/93Sva2n61iBTdw4wCrGIlvFaP5OkJIlS6nkfiMmoHcx/tlpAJj2G77LTp+NT5DK+wH0dH4' +
  'FWRYx+tlGWQYd57+PwKxi3fLiCkYrS3LWh2zAPq9BFbGz8DYdfyOLbY2C0+MdsPYdqkTebcGLyPmBNyOwqg28DD6Onke3YjzVG9k' +
  'ZvMeKn6AXMALCakUyEr1Sp4UcVCZFCFfV/kqgZXtcAHGtsPsNgu7No+ciKYi3M77hQ5cy7vCyKPM5n0W0yM+n3TVo6031LXDgNrN' +
  'o2SCsj9ksLKyd2Hc9ygRFf+cfOSk7Xco8RxOHlob5r3s9Q4NeJ8TyiO/C4HkEN6vrpF0P+ZKFpVeSZFFbItk24J0MSWbGxaJQrL1' +
  'yDIfFABR0iXvKAtNsh2kKKOtkLliI2smruq/N9CiwuFwXQcvwgmW5MXqC+owhGuwnOrQmHaW0G5yKuGZpU7MbRYe2r6b9888F9pu' +
  'N5ss71Z7HadFb8Sqb/vJicNg4EyqKkG/26Qsfah1wkMISbuQuuY8/5V301foUppcYdTh16lFPRr7Lg1aNHNqql7XLwxUh/MvKUhP' +
  'T4zBr0VaZKhP6tBLhGX0+L6iG0gFJAmupcGpJiL6VAIzjq/jNUsvIfKa5bgTeRKYE1VwruYap5UcdaeMGmoumGPt2LjMM8ulzKAl' +
  'gvkigRl/qznqZYHKdMt6NlTukzJCuiy+0FZBNbSG8WG6SClykSp2foj9nIQVLscQO1NHYJkS2f0R8VcSmPErR2hnUql8gxuWtrcC' +
  'ZpzP5LDP8hDTvs1pqqHChJZJz2GgfLTS6vVWHAZXhMSUcegDWds0LdPSL+DCTjT0HX4r9+Av8x+cb01jNwcAAA==';
const CLASSIFIED = 'H4sIAAAAAAACE42WQWvUUBCAX9JtDLW1VTbBxRWj0KBgl3S16sFLsRehoGgvQvHxNnm7iWbz6ntJlkoPInr1KCj+BM8e/AUeRMSj' +
  'R/HgQXr24MHJS3abaNq6TCfJZL6ZeTOzbW+v3lk2NGPNWNs0dAPJn4aBTrQRQrry4wiSn/2uQG4YG3WkBpr1+4FLD747OILLkije' +
  'PvgOIlw2LtdFUEHfuPWvBmLdWK8jpkE71xxn+YAboJ8qIHX8DOghCUIsSzsKT5wOWYo9SmL/2PhlzEkkcMzi2bGF0wfZ8/6D+JD3' +
  'G3WK621U/QDZNJoZqVXIqcauepjH5tRhHupelvcKSF2FTdB9wnGfsyEWMYlp3oT5sl32QZhlE4t9yrFIeEq3xYlsqj51H1IPs4ji' +
  '3nZ2gbSfVZC6tKdAb/jUkhm/PXklrH4QUssnwrrkrHTOFa9v0EgkwqIiDobgaI3g/XLXyuvpLBVe+UrKKLIsqygLwqXUurriWDGz' +
  'rl1xOhcrgEzpWY8pZx1rNcpRTl3GPVlItwMneKOC1J3gDOg4gB50e9jlTAgsWMJdir0gpXxAI5f+h8vpiQvBIogGIR37sCQO4cXZ' +
  'iYOL/WRIIli6NKAj6HQScSpYmFIP6nytgNTVuQA6nyvxhkGEs8Wdy+YlW1uM9jgYKEkFDlk0COLECyIivSBhQsIip9Fo/Z5fQSc1' +
  'AcMeEqMNeRbVk417lHBkzMLtdEhTGi6i9Sy3tByVYTkb4cAr22fuyppWez1eNutbIYHDV331R0m2ASwaG7OsWpQMe5TnD7MhG4FL' +
  'vpW5ac4PBv7ftsrW5sE1TonYCy3zwWm9bDqVg4hgAE3B2TDK9ibsC2c9xklWISaR67Oxg6m32q2fNmpD5xY11MpbZYDdjM3Y1m+2' +
  'YVTIUNH1C1rLRjogmfNs7pw3U3o/U0DsnT1/02nVEOVml7gn6mFgaRqS80zPfjZVohbqqMmwJLNj7tg/ysz5WmY8S8m8U0Ds740S' +
  'db9CFX0rhj3p3Gttn9YV/pV9kNSauWa/OFKlNLVKVVdmgn05DKts1QR7qe+DFZ0oFk/67yog9tcSYb5Uats3Xs18vFMg9oeZEvZW' +
  'rV2M0vJK8rMKYn+cK5G/ahPWrrcM8UkBsd8slEKkkwjmt+OmbutwQeetLcJh6vGSu7W1RCDayIJffwLCWd2rHafjtH7Cl+U/BT1v' +
  'wJ9R+O/nD4YQAacCCQAA';
const read = (fixture: string) => parquetReadObjects({
  file: Uint8Array.from(gunzipSync(Buffer.from(fixture, 'base64'))).buffer,
});

const FORBIDDEN = /\b(HMPB|BMD|DRE|RLA|CVR|EAVS|E[1-5])\b/;
const assertPlain = (text: string) => assert.doesNotMatch(text, FORBIDDEN);
const place = { Year: 2024, State_Abbr: 'CO', eavs_row_id: 'county', FIPSCode: '0800100000', Jurisdiction_Name: 'ADAMS COUNTY' };

function renderNotice(notice: UnusualNumbers, items = ['Original explanation.'], year = 2024) {
  const html = renderToStaticMarkup(React.createElement(MemoryRouter, null,
    React.createElement(UnusualBox, { data: notice, year }),
    React.createElement(UnknownsBox, { items, explanations: notice.explanations })));
  return html.replace(/<[^>]*>/g, ' ').replace(/&#x27;/g, "'").replace(/\s+/g, ' ').trim();
}

test('all nine comparisons agree with the published reason-to-evidence mapping', () => {
  const mapping = [
    ['far_from_state_count', 'tier_2b_cross_source_divergence', 'state_admin_mail'],
    ['far_from_deaths', 'tier_2b_cross_source_divergence', 'census_deaths'],
    ['checked_one_by_one', 'tier_2c_human_reviewed_unresolved', 'manual_review'],
    ['active_voters_near_ballots', 'tier_2a_single_source_outlier', 'eavs_internal_ratio'],
    ['contradicted_by_own_answers', 'tier_2a_single_source_outlier', 'eavs_internal_ratio'],
    ['zero_unlike_similar_offices', 'tier_2a_single_source_outlier', 'eavs_peer_size'],
    ['far_from_other_surveys', 'tier_2a_single_source_outlier', 'eavs_longitudinal'],
    ['zero_unlike_other_surveys', 'tier_2a_single_source_outlier', 'eavs_longitudinal'],
    ['state_far_from_other_surveys', 'tier_2a_single_source_outlier', 'eavs_longitudinal'],
  ];
  for (const [reason, tier, anchor] of mapping) {
    const signal = evidenceSignal({ reason });
    assert.equal(signal?.tier, tier, reason);
    assert.equal(signal?.anchor, anchor, reason);
    assert.deepEqual(evidenceSignal({ signal_tier: tier, corroboration_anchor: anchor }), signal);
  }
  assert.equal(evidenceSignal({ reason: 'unknown' }), null);
  assert.equal(evidenceSignal({ reason: 'far_from_deaths', signal_tier: 'tier_2b_cross_source_divergence', corroboration_anchor: 'state_admin_mail' })?.anchor, 'census_deaths');
});

test('both unusual-number schemas render the same counts, comparisons and plain-language explanations', async () => {
  const office = buildCoreStoreFromTables({ timeseries: [
    { ...place, mail_count: 200, mail_trans_tot: 80, mail_rej_tot: 0 },
  ] }).officesByStateYear.get('2024:CO')![0]!;
  const describeFixture = async (fixture: string) => {
    const rows = (await read(fixture)).filter((row) => UNUSUAL_QUESTIONS.includes(String(row.question)));
    const deaths = [{ ...place, remov_death: 46 }];
    const all = indexUnusual(rows, deaths);
    const numbers = ofOffice(all, office);
    const notice = describe(numbers, 'Adams County')!;
    assert.equal(notice.numbers.length, 4);
    assert.ok(notice.counts.includes('mailCounted'));
    assert.ok(!notice.counts.includes('removed'), 'a reason for removals is not the total number removed');
    assert.doesNotMatch(notice.note, /far from its other surveys/);
    assert.doesNotMatch(JSON.stringify(ofOffice(all, { ...office, mailCounted: 201 })), /mailCounted/);
    assert.doesNotMatch(JSON.stringify(ofOffice(all, { ...office, held: new Set(['mail_counted', 'removed']) })), /mailCounted|remov_death/);
    assert.doesNotMatch(JSON.stringify(ofOffice(indexUnusual(rows, [{ ...place, remov_death: 45 }]), office)), /remov_death/);
    const exclusion = { ...place, action: 'blank', level: 'row', columns: 'remov_death' };
    assert.doesNotMatch(JSON.stringify(ofOffice(indexUnusual(rows, deaths, [exclusion]), office)), /remov_death/);
    return notice;
  };
  const legacy = await describeFixture(LEGACY);
  const before = renderNotice(legacy);
  assert.equal(renderNotice(await describeFixture(CLASSIFIED)), before);
  assert.match(before, /Unusual, not proven wrong/);
  assert.match(before, /Differs from this office's other surveys/);
  assert.match(before, /Differs from the state's own file/);
  assert.match(before, /Differs from Census death estimates/);
  assert.match(before, /We looked into it and could not settle it/);
  assert.match(before, /750 to 860/);
  assert.match(before, /305/);
  assert.match(before, /46/);
  assert.match(before, /12 deaths/);
  assert.match(before, /Original explanation\..*several years after they died.*never came back/);
  assert.doesNotMatch(before, /first-time voters/);
  const rejectedNotice = describe(
    indexUnusual([{ ...place, question: 'mail_rej_tot', level: 'office', number: 12, reason: 'checked_one_by_one', evidence: 'Checked.' }]).get('county')!,
    'Adams County',
  )!;
  assert.match(renderNotice(rejectedNotice), /first-time voters/);
  assertPlain(before);
  for (const word of ['BMD', 'RLA', 'CVR', 'E3']) {
    const planted = renderNotice(legacy, ['First explanation', word, 'Last explanation']);
    assert.throws(() => assertPlain(planted), { name: 'AssertionError' }, word);
  }
});

test('a death-removal comparison with earlier surveys makes no Census claim', () => {
  const noxubee = { Year: 2012, State_Abbr: 'MS', eavs_row_id: 'noxubee', FIPSCode: '2810300000', Jurisdiction_Name: 'NOXUBEE COUNTY' };
  const olderSurveys = {
    ...noxubee, question: 'remov_death', level: 'office', number: 28, lowest_other: 252, highest_other: 656,
    other_surveys: 5, reason: 'far_from_other_surveys',
  };
  const classified = { ...olderSurveys, signal_tier: 'tier_2a_single_source_outlier', corroboration_anchor: 'eavs_longitudinal' };
  for (const row of [olderSurveys, classified]) {
    const found = indexUnusual([row], [{ ...noxubee, remov_death: 28 }]);
    const notice = describe(found.get('noxubee')!, 'Noxubee County')!;
    const text = renderNotice(notice, [], 2012);
    assert.match(text, /28 in 2012, against 252 to 656 in its five other surveys/);
    assert.doesNotMatch(text, /Census/);
  }
});

test('a number that other answers of the office do not fit says which, without repeating the usual range', () => {
  const found = indexUnusual([{
    ...place, question: 'pollplace_ed_tot', level: 'office', number: 0, lowest_other: 7, highest_other: 18, other_surveys: 8,
    reason: 'contradicted_by_own_answers',
    evidence: "The office's 8 other surveys with a usable number have 7 to 18. The office's number of all polling places is 18, but its places for Election Day and for early voting add up to 1. So one of the office's answers is wrong, incomplete or counted in another way.",
  }]).get('county')!;
  const text = renderNotice(describe(found, 'Pope County')!, [], 2008);
  assert.match(text, /number of all polling places is 18, but its places for Election Day and for early voting add up to 1\./);
  assert.doesNotMatch(text, /usable number/);
});

test('death-removal anomalies do not flag total purge_rate in place tables and plainEvidence avoids double-s', () => {
  const deathOnly = indexUnusual(
    [{ ...place, question: 'remov_death', level: 'office', number: 46, reason: 'far_from_deaths', evidence: '46 vs 12' }],
    [{ ...place, remov_death: 46 }],
  ).get('county')!;
  assert.equal(usesUnusualMeasure(deathOnly, 'purge_rate'), false);
  const totalRemoved = indexUnusual(
    [{ ...place, question: 'remov_tot', level: 'office', number: 500, reason: 'far_from_other_surveys', lowest_other: 100, highest_other: 200, other_surveys: 3 }],
  ).get('county')!;
  assert.equal(usesUnusualMeasure(totalRemoved, 'purge_rate'), true);
  assert.equal(plainEvidence('HMPBs and BMDs'), 'hand-marked paper ballots and ballot-marking machines');
});

test('what stands under "What don\'t we know?" says what we don\'t know', () => {
  const measures = ['mail_rejection_rate', 'mail_return_rate', 'mailRejected', 'mailSent', 'turnout_rate', 'ballots'];
  const shown = [
    ...measures.flatMap((m) => possibleExplanations(m)),
    ...possibleExplanations('remov_death', 'census_deaths'),
    ...voteCountExplanation({ voteCountDifference: 75, county: false } as AuditabilityDetails),
  ];
  assert.equal(new Set(shown).size, 5);
  for (const text of shown) assert.match(text, /^(?:Why|How many) /, text);
  assert.deepEqual(possibleExplanations('mailCounted'), []);
  assert.deepEqual(possibleExplanations('mailCounted', 'state_admin_mail', 200), []);
  assert.match(possibleExplanations('mailRejected')[0]!, /first-time voters/);
  assert.match(possibleExplanations('mailRejected', undefined, 12)[0]!, /first-time voters/);
  assert.deepEqual(possibleExplanations('mailRejected', undefined, 0), []);
  assert.deepEqual(possibleExplanations('mail_rejection_rate', undefined, 0), []);
  assert.match(possibleExplanations('mail_rejection_rate', undefined, 0.02)[0]!, /first-time voters/);
  assert.deepEqual(possibleExplanations('mail_return_rate', undefined, 1), []);
  assert.deepEqual(possibleExplanations('mail_return_rate', undefined, 1.05), []);
  assert.match(possibleExplanations('mail_return_rate', undefined, 0.85)[0]!, /never came back/);
  assert.match(possibleExplanations('mailSent', undefined, 80)[0]!, /never came back/);
  const stateCount = voteCountExplanation({ voteCountDifference: 75, county: false } as AuditabilityDetails);
  const countyCount = voteCountExplanation({ voteCountDifference: 75, county: true } as AuditabilityDetails);
  assert.match(stateCount[0]!, /counted 75 votes differently in the state's check after the election\./);
  assert.doesNotMatch(stateCount[0]!, /across the state/);
  assert.match(countyCount[0]!, /counted 75 votes differently across the state in the check after the election\./);
  assert.deepEqual(voteCountExplanation({ voteCountDifference: 0, county: true } as AuditabilityDetails), []);
});
