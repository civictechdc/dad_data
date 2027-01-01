// Which voters a place's total of registered voters counts, and what the pages say when it leaves out the inactive ones.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';
import { createElement } from 'react';
import { ActiveOnlyYears } from '../client/components/ActiveOnly.js';
import { COUNT_OF, label } from './changed-numbers.js';
import type { HeldCount } from './held-back.js';
import { activeOnlyNote, shownTotals } from './missing.js';
import { readCounts, type Office } from './offices.js';

const office = (regist_tot: number, regist_actv: number, regist_inctv: number | null, wrong: HeldCount[] = []) =>
  ({ ...readCounts({ regist_tot, regist_actv, regist_inctv }), held: new Set(wrong) }) as unknown as Office;

test('a total that equals the active voters says that it leaves out the inactive ones', () => {
  const [both, activeOnly] = [office(120, 100, 20), office(100, 100, 20)];
  assert.equal(activeOnlyNote([both]), null);
  assert.match(activeOnlyNote([activeOnly])!, /^Active voters only\. Inactive voters/);
  assert.match(activeOnlyNote([both, activeOnly, both])!, /^Active voters only at 1 of 3 offices\. /);
  assert.match(shownTotals(100, 50, null, [activeOnly]).activeOnly!, /can still vote/);
  assert.ok(!('activeOnly' in shownTotals(120, 50, null, [both])));
});

test('it says nothing where that changes little, or where we cannot tell', () => {
  assert.equal(activeOnlyNote([office(1000, 1000, 5)]), null);
  assert.equal(activeOnlyNote([office(100, 100, 20), office(90_000, 80_000, 10_000)]), null);
  assert.equal(activeOnlyNote([office(100, 100, null)]), null, 'no count of inactive voters');
  assert.equal(activeOnlyNote([office(100, 100, 0)]), null, 'no inactive voters');
  assert.equal(activeOnlyNote([office(100, 100, 20, ['registered'])]), null, 'the total is on the list of wrong numbers');
  assert.ok(!('activeOnly' in shownTotals(null, 50, null, [office(100, 100, 20)])), 'there is no total to explain');
});

test('the table of elections names the years that cannot be compared with the others', () => {
  const years = (...activeOnly: number[]) =>
    renderToStaticMarkup(createElement(ActiveOnlyYears, { history: [2008, 2010, 2016].map((year) => ({ year, shown: activeOnly.includes(year) ? { activeOnly: 'note' } : {} })) as never }));
  assert.match(years(2010, 2008), /In 2008 and 2010, offices here gave only active voters as registered/);
  assert.equal(years(), '');
  assert.equal(years(2008, 2010, 2016), '', 'every year counts the same voters');
});

test('every answer that a page can mark has a name', () => {
  for (const count of COUNT_OF.values()) assert.match(label(count), /^[A-Z]/, count);
  assert.ok(!COUNT_OF.has('regist_inctv'), 'the inactive voters stand on no page');
});
