// Exercise the shared survey-note path offline, from quoted CSV through the place disclosure.
import assert from 'node:assert/strict';
import test from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { UnusualBox } from '../client/components/Inconsistent.js';
import { parseCsv } from '../csv-parse.js';
import { UNUSUAL } from '../inconsistent.js';
import { readOffices } from './data-service.js';
import { matchingNotes, mergeDoubtful, parseDoubtful } from './doubtful-numbers.js';
import { addUp } from './offices.js';
import { loadDoubtfulRows } from './sources.js';
import { describe, indexUnusual, ofOffice, usesUnusualMeasure } from './unusual-numbers.js';

const header = 'eavs_row_id,Year,State_Abbr,FIPSCode,question,number,unusual';
const id = '2024|VT|NA|EAST|1';
const input = parseCsv(`${header}\r
# a comment

${id},2024,VT,NA,mail_rej_tot,2,"Two, ""as filed"".
<script>text</script>"
,2024,VT,,pworker_under18,0,An estimate.
`);
const east = { eavs_row_id: id, Year: 2024, State_Abbr: 'VT', FIPSCode: 'NA', Jurisdiction_Name: 'EAST', mail_ret: 50, mail_rej_tot: 2, regist_tot: 100 };
const office = readOffices([east], new Map(), [])[0]!;

test('the entire curated file has named questions, separate state totals and full office identities', () => {
  const rows = loadDoubtfulRows();
  const notes = parseDoubtful(rows);
  assert.equal(notes.length, rows.length);
  assert.ok(notes.length > 500);
  assert.ok(notes.some((n) => n.level === 'state' && n.State_Abbr === 'NC' && n.question === 'pworker_under18' && n.number === 457));
  assert.ok(notes.some((n) => n.eavs_row_id === '2024|OH|3902300000|CLARK COUNTY|1' && n.number === 22482));
});

test('a literal NA is local to the named survey row, including its sequence number', () => {
  const notes = parseDoubtful(input);
  assert.equal(notes.length, 2);
  const all = indexUnusual(mergeDoubtful([], notes));
  assert.equal(ofOffice(all, office).length, 1);
  for (const surveyRow of [id.replace('EAST', 'WEST'), id.replace('|1', '|2'), id.replace('VT', 'NH'), id.replace('2024', '2022')]) {
    assert.deepEqual(ofOffice(all, { ...office, surveyRow }), []);
  }
  assert.deepEqual(ofOffice(all, { ...office, mailRejected: 3 }), []);
  assert.deepEqual(ofOffice(all, { ...office, held: new Set(['mail_rejected']) }), []);
  assert.deepEqual(ofOffice(all, { ...office, official: new Set(['mail_rejected']) }), []);
  const total = describe(all.get('state|VT')!, 'Vermont')!;
  assert.equal(total.numbers[0]!.filed, '0');
  assert.deepEqual(total.counts, []);
  assert.equal(all.has('state|NH'), false);
});

test('a malformed office note cannot turn into a statewide note or a zero', () => {
  const changes: Record<string, string>[] = [{ Year: '2022' }, { State_Abbr: 'NH' }, { FIPSCode: '05100' }, { eavs_row_id: '' },
    { number: '' }, { number: '-99' }, { unusual: ' ' }, { question: '__proto__' }];
  for (const change of changes) {
    assert.throws(() => parseDoubtful([{ ...input[1]!, ...change }]), /doubtful_numbers.csv/);
  }
});

test('the same published and reviewed number appears once, keeps its range and stays in rates', () => {
  const notes = parseDoubtful(input);
  const published = [{ ...notes[0]!, evidence: 'Earlier wording.', lowest_other: 8, highest_other: 15, other_surveys: 3 }];
  const all = indexUnusual(mergeDoubtful(published, notes));
  const found = ofOffice(all, office);
  assert.equal(found.length, 1);
  assert.equal(found[0]!.others?.highest, 15);
  assert.equal(usesUnusualMeasure(found, 'mail_rejection_rate'), true);
  assert.equal(usesUnusualMeasure(found, 'mail_return_rate'), false);
  const rate = addUp([office], 'mail_rejection_rate');
  assert.deepEqual([rate.numerator, rate.denominator, rate.value], [2, 50, 0.04]);
  const data = describe(found, 'East')!;
  assert.deepEqual(data.reasons, ['Rejected mail ballots: Two, "as filed".\n<script>text</script>']);
  const html = renderToStaticMarkup(<MemoryRouter><UnusualBox data={data} year={2024} /></MemoryRouter>);
  assert.ok(html.includes(UNUSUAL));
  assert.match(html, /2 in 2024/);
  assert.match(html, /&lt;script&gt;text&lt;\/script&gt;/);
  assert.doesNotMatch(html, /<script>|Earlier wording|Inconsistent|What we changed/);
});

test('a separately reviewed answer needs the same filed number and never flags a related rate', () => {
  const notes = parseDoubtful([{ ...input[1]!, question: 'turnout_allmail' }]);
  const row = { ...east, turnout_allmail: 2 };
  const matched = matchingNotes(notes, [row], []);
  assert.deepEqual(matched, notes);
  assert.deepEqual(matchingNotes(notes, [], []), []);
  assert.deepEqual(matchingNotes(notes, [{ ...row, turnout_allmail: 3 }], []), []);
  assert.deepEqual(matchingNotes(notes, [row], [{ ...east, level: 'row', action: 'blank', columns: 'turnout_*' }]), []);
  const data = describe(ofOffice(indexUnusual(mergeDoubtful([], matched)), office), 'East')!;
  assert.deepEqual(data.counts, []);
  assert.equal(data.numbers[0]!.label, 'Voters in an election by mail');
  assert.equal(data.numbers[0]!.filed, '2');
});
