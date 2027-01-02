import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { InconsistentBox, UnusualBox } from '../client/components/Inconsistent.js';
import { columnsBehind } from './held-back.js';
import { commentsForAsked, commentsForInconsistent, commentsOfStates, commentsOn, isNeeded, type Asked } from './office-comments.js';
import type { Office } from './offices.js';
import { integrityNotices } from './press-kit-integrity.js';
import type { InconsistentNumbers, OfficeComment, UnusualNumbers } from './types.js';

const removals = { questions: 'A9', topic: 'Voters taken off the list', numbers: ['remov_*'], words: 'WE JOINED ERIC.', alike: 1 };
const everyone = { ...removals, words: 'ONLY VOTERS WHO REMAIN REMOVED ARE INCLUDED.', alike: 1850 };
const mail = { questions: 'C1', topic: 'Mail ballots sent out and sent back', numbers: ['mail_trans_tot', 'mail_ret'], words: 'Did not send any.', alike: 1 };
const all = new Map([
  ['a', [everyone, removals, mail]],
  ['b', [everyone]],
]);
const asked = (row: string, name: string, columns: string[]): Asked => ({ office: { surveyRow: row, name, stateAbbr: 'FL' }, columns });

test('a page gets the comments on the questions behind its marked numbers, the office’s own words first', () => {
  const found = commentsOn(all, [asked('a', 'Flagler County', columnsBehind(['removed']))], true);
  assert.deepEqual(found.map((c) => [c.words, c.offices, c.alike]), [
    [removals.words, [], 1],
    [everyone.words, [], 1850],
  ]);
  assert.deepEqual(commentsOn(all, [asked('a', 'Flagler County', columnsBehind(['mail_returned']))], true).map((c) => c.questions), ['C1']);
  assert.deepEqual(commentsOn(all, [asked('a', 'Flagler County', columnsBehind(['ballots']))], true), []);
  assert.deepEqual(commentsOn(new Map(), [asked('a', 'Flagler County', ['remov_tot'])], true), [], 'A release without the table shows nothing.');
});

test('only the comments next to a marked or an unusual number are read', () => {
  // The state's own total has no office, and neither have some comments.
  const keeps = isNeeded([{ eavs_row_id: 'a', question: 'remov_death' }, { eavs_row_id: 'a', question: 'mail_ret' }, { eavs_row_id: null, question: 'remov_tot' }]);
  const comment = (eavs_row_id: string | null, numbers: string, numbers_marked: number | null) => ({ eavs_row_id, numbers, numbers_marked });
  assert.ok(keeps(comment('a', 'remov_*', 0)));
  assert.ok(keeps(comment('a', 'mail_trans_tot;mail_ret', 0)));
  assert.ok(!keeps(comment('a', 'regist_*', 0)));
  assert.ok(!keeps(comment('b', 'remov_*', 0)));
  assert.ok(keeps(comment('b', 'remov_*', 2)));
  assert.ok(!keeps(comment(null, 'remov_*', null)));
});

test('the same words of several offices stand once, with the offices that wrote them', () => {
  const found = commentsOn(all, [asked('a', 'Town of Albion', ['remov_tot']), asked('b', 'Town of Berry', ['remov_tot']), asked('b', 'Town of Berry', ['remov_tot']), asked('b', 'Not marked', [])], false);
  assert.deepEqual(found.map((c) => c.offices), [['Town of Albion'], ['Town of Albion', 'Town of Berry']]);
});

test('commentsOn shortens MA Boston City to Boston while preserving VT Barre City and MO Kansas City', () => {
  const shared = new Map([
    ['ma', [everyone]],
    ['vt', [everyone]],
    ['mo', [everyone]],
  ]);
  const found = commentsOn(
    shared,
    [
      { office: { surveyRow: 'ma', name: 'Boston City', stateAbbr: 'MA' }, columns: ['remov_tot'] },
      { office: { surveyRow: 'vt', name: 'Barre City', stateAbbr: 'VT' }, columns: ['remov_tot'] },
      { office: { surveyRow: 'mo', name: 'Kansas City', stateAbbr: 'MO' }, columns: ['remov_tot'] },
    ],
    false,
  );
  assert.deepEqual(found.map((c) => c.offices), [['Boston', 'Barre City', 'Kansas City']]);
});

test('comments tie-break deterministically by words and skip loading when no office has columns', async () => {
  const tied = new Map([['a', [{ ...removals, words: 'Zeta.' }, { ...removals, words: 'Alpha.' }]]]);
  assert.deepEqual(commentsOn(tied, [asked('a', 'Flagler County', ['remov_tot'])], true).map((c) => c.words), ['Alpha.', 'Zeta.']);

  let calls = 0;
  const load = async () => {
    calls++;
    return all;
  };
  assert.deepEqual(await commentsForAsked([], 2024, false, load), []);
  assert.deepEqual(await commentsForAsked([asked('a', 'Flagler County', [])], 2024, true, load), []);
  const offices = [{ surveyRow: 'a', name: 'Town A', held: new Set() }, { surveyRow: 'b', name: 'Town B', held: new Set() }] as unknown as Office[];
  assert.deepEqual(await commentsForInconsistent(2024, offices, ['removed'], true, load), []);
  assert.deepEqual(await commentsForInconsistent(2024, offices, ['removed'], false, load), []);
  assert.equal(calls, 0);

  const loaded = await commentsForInconsistent(2024, [offices[0]!], ['removed'], false, load);
  assert.equal(calls, 1);
  assert.equal(loaded.length, 2);
});

test('a state speaks where more than half of its offices filed the same words', async () => {
  const filed = (state: string, comment: string, alike: number, over: Record<string, unknown> = {}) => ({
    State_Abbr: state, questions: 'A10', topic: 'Address check notices', numbers: 'confnotc_*', comment, offices_with_same_comment: alike, ...over,
  });
  const rows = [
    ...Array.from({ length: 3 }, () => filed('MT', 'We sent a card to every voter.', 3)),
    filed('MT', 'Half of us.', 2), filed('MT', '', 4), filed('MT', 'Another question.', 4, { numbers: 'remov_*' }),
    filed('NV', 'Only we wrote this.', 1), filed('OH', 'Not asked for.', 88),
  ];
  const years: number[] = [];
  const load = (async (_table: string, _columns: string[], options: { year: number; only: { keeps: (r: Record<string, unknown>) => boolean } }) => {
    years.push(options.year);
    return rows.filter(options.only.keeps);
  }) as unknown as Parameters<typeof commentsOfStates>[3];
  const found = await commentsOfStates(2024, new Map([['MT', 4], ['NV', 17]]), ['confnotc_tot'], load);
  assert.deepEqual([...found], [['MT', [{ questions: 'A10', topic: 'Address check notices', words: 'We sent a card to every voter.', offices: [], alike: 3, year: 2024 }]]]);
  assert.equal((await commentsOfStates(2024, new Map(), ['confnotc_tot'], load)).size, 0);
  assert.deepEqual(years, [2024]);
});

const box: InconsistentNumbers = { note: 'One number is inconsistent.', numbers: [], reasons: [], files: [] };
const unusual: UnusualNumbers = { note: 'One number is unusual.', counts: [], numbers: [], reasons: [], places: [], files: [] };
const said = (over: Partial<OfficeComment>): OfficeComment => ({ questions: 'A9', topic: 'Voters taken off the list', words: 'We joined <ERIC>.', offices: [], alike: 1, ...over });
const show = (element: React.ReactElement) => renderToStaticMarkup(React.createElement(MemoryRouter, null, element));
const text = (html: string) => html.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ');

test('both boxes quote the office neutrally without unchecked-comment stigma', () => {
  for (const html of [
    show(React.createElement(InconsistentBox, { data: { ...box, comments: [said({})] }, year: 2022 })),
    show(React.createElement(UnusualBox, { data: { ...unusual, comments: [said({})] }, year: 2022 })),
  ]) {
    assert.match(html, /<blockquote[^>]*>“We joined &lt;ERIC&gt;\.”<\/blockquote>/);
    assert.match(html, /href="\/data\/survey-office-comments"/);
    assert.match(text(html), /What the office wrote .*This note was filed by the office for the whole group of questions in the federal survey\..* On question A9 \(Voters taken off the list\), 2022 survey\. /);
    assert.doesNotMatch(text(html), /haven’t checked|same words/);
  }
  assert.doesNotMatch(show(React.createElement(InconsistentBox, { data: box, year: 2022 })), /wrote|blockquote|survey-office-comments/);
});

test('a sentence of the whole state is told apart neutrally, and long lists stay short', () => {
  const comments = [
    said({ offices: ['Town of Albion'] }),
    said({ words: 'Two.', offices: ['Town of Albion', 'Town of Berry'], alike: 2, questions: 'B5 to B8' }),
    said({ words: 'State.', offices: Array.from({ length: 60 }, (_, i) => `Town ${i}`), alike: 1851 }),
    said({ words: 'Fourth.' }),
  ];
  const html = show(React.createElement(InconsistentBox, { data: { ...box, comments }, year: 2022, stateName: 'Wisconsin' }));
  const shown = text(html);
  assert.match(shown, /What the offices wrote/);
  assert.match(shown, /Town of Albion, Town of Berry, on questions B5 to B8 \(.*?\), 2022 survey\. This response appears in 2 Wisconsin records\. /);
  assert.match(shown, /60 offices here, on question A9 .*? This response appears in 1,851 Wisconsin records\./);
  assert.doesNotMatch(shown, /so the state may have written them/);
  assert.match(html, /<summary[^>]*>Show 1 more comment<\/summary>.*Fourth\./);
});

test('the press kit quotes the office too', () => {
  const [notice] = integrityNotices({ inconsistent: { ...box, comments: [said({ words: 'Not tracked.' })] } });
  assert.ok(notice!.details.includes('On question A9 (Voters taken off the list), the office wrote: “Not tracked.” (office comment on this section of the survey)'));
  const manyOffices = integrityNotices({
    inconsistent: { ...box, comments: [said({ words: 'Shared.', offices: ['T1', 'T2', 'T3', 'T4', 'T5', 'T6'] })] },
  })[0]!;
  assert.ok(manyOffices.details.includes('On question A9 (Voters taken off the list), 6 offices here wrote: “Shared.” (office comment on this section of the survey)'));
});
