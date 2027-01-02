import test from 'node:test';
import assert from 'node:assert/strict';
import { hasPageText, pageText, plainHtml } from './page-text.js';

test('A page is drawn as plain headings, text and links by its own component', () => {
  const about = pageText('/about', null);
  assert.match(about, /<h1>What is this site, and how do I use it\?<\/h1>/);
  assert.match(about, /<a href="\/findings">Read the findings<\/a>/);
  assert.doesNotMatch(about, /class=|style=|<svg|<button|<div/);
  const findings = pageText('/findings', { findings: [] });
  assert.match(findings, /<h1>What stands out\?<\/h1>/);
  assert.match(findings, /Nothing on this topic stands out in enough comparisons/);
  assert.throws(() => pageText('/topics', null), /\/topics can't be drawn from its saved answer/, 'a page that only says it is loading');
});

test('Pages that do nothing without scripts have no text', () => {
  const has = ['/', '/about', '/topics', '/topics/money', '/questions/uocava', '/findings/removals-06081-2024', '/places', '/places/tx', '/places/tx/districts/22', '/data/mart-1'];
  const none = ['/search', '/explore', '/places/zip', '/places/compare', '/places/tx/48201', '/places/ma/towns/2501711000'];
  assert.deepEqual(has.filter((p) => !hasPageText(p)), []);
  assert.deepEqual(none.filter(hasPageText), []);
});

test('Looks, controls and hidden parts go, and words, tables and targets of links stay', () => {
  const html =
    '<section class="a" id="s"><h2 class="b" id="reasons">Why &lt;5%?</h2><div><div>Rejected</div><div>12 <span class="c">ballots</span></div></div><nav><a href="/x">Home</a></nav>' +
    '<button type="button" aria-label="a &gt; b">Show<svg aria-hidden="true"><path d="M1 1"/></svg></button><span aria-hidden="true">/</span><p hidden="">Not yet</p>' +
    '<svg viewBox="0 0 1 1" role="img" aria-label="Rate by year: 1% in 2020."><text x="1">2020</text></svg><p>One<br/>two <a class="c" href="/places/ga" target="_blank">Georgia<span class="sr-only"> (opens in new tab)</span></a></p>' +
    '<a href="/places/ga/13117"><div>Forsyth County</div><div>1.55%</div></a><a href="/places/ga/13121"><div>Fulton County</div><div>3.17%</div></a>' +
    '<table><tr><th scope="col" class="d">Year</th><td colSpan="2">2024</td></tr></table><label>Year<select><option selected="">2024</option></select></label></section>';
  assert.deepEqual(plainHtml(html).split('\n'), [
    '<h2 id="reasons">Why &lt;5%?</h2>',
    'Rejected<br>',
    '12 ballots',
    '<p>Rate by year: 1% in 2020.</p>',
    '<p>',
    'One<br>',
    'two <a href="/places/ga">Georgia</a>',
    '</p>',
    '<a href="/places/ga/13117">Forsyth County 1.55%</a><br>',
    '<a href="/places/ga/13121">Fulton County 3.17%</a>',
    '<table>',
    '<tr>',
    '<th scope="col">Year</th>',
    '<td colSpan="2">2024</td>',
    '</tr>',
    '</table>',
  ]);
});
