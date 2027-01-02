import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { SearchResultsView } from '../client/components/SearchResultsView.js';
import { mistakesBetween, respell, spellingOf } from './search-spelling.js';
import { searchIndex, type SearchIndex } from './search.js';
import { NO_MISTAKE } from './search-words.js';
import { TOPICS } from './topics.js';

const index: SearchIndex = {
  yearSpan: '2004 to 2024',
  states: [
    ['Georgia', 'GA'], ['Hawaii', 'HI'], ['Illinois', 'IL'], ['Missouri', 'MO'], ['North Carolina', 'NC'], ['North Dakota', 'ND'],
    ['Pennsylvania', 'PA'], ['South Carolina', 'SC'], ['Texas', 'TX'],
  ].map(([name, abbr]) => ({ name: name!, abbr: abbr! })),
  counties: [
    { name: 'Champaign County', stateAbbr: 'IL', fips: '17019', voters: 130_000 },
    { name: 'Comal County', stateAbbr: 'TX', fips: '48091', voters: 130_000 },
    { name: 'Fulton County', stateAbbr: 'GA', fips: '13121', voters: 800_000 },
    { name: 'Hawaii County', stateAbbr: 'HI', fips: '15001', voters: 130_000 },
    { name: 'Los Angeles County', stateAbbr: 'CA', fips: '06037', voters: 5_700_000 },
    { name: 'Medina County', stateAbbr: 'OH', fips: '39103', voters: 130_000 },
    { name: 'Philadelphia County', stateAbbr: 'PA', fips: '42101', voters: 1_000_000 },
    { name: 'Tama County', stateAbbr: 'IA', fips: '19171', voters: 12_000 },
  ],
  vcus: [{ name: 'Angelo', base: 'Angelo', stateAbbr: 'WI', geoId: '5508102000', grain: 'town', parentCounty: 'Monroe County', isMultiCounty: false, voters: 900 }],
  districts: [
    { code: '1', stateAbbr: 'HI', name: 'Hawaii District 1', path: '/places/hi/district/1' },
    { code: '1', stateAbbr: 'NC', name: 'North Carolina District 1', path: '/places/nc/district/1' },
  ],
  topics: TOPICS.map((t) => ({ slug: t.slug, name: t.name, title: t.title, shortDesc: t.shortDesc, sources: t.sources, path: `/topics/${t.slug}` })),
  answers: [
    { title: 'Did provisional ballots count?', from: 'Votes cast and counted', text: '', to: '/topics/votes#panel-provisional-heading' },
    { title: 'How often do polling places move in North Carolina?', from: 'Polling places and lines', text: '', to: '/topics/polling-places#panel-moves-heading' },
    { title: 'How many counties sit far from a mail processing plant?', from: 'Mail voting', text: '', to: '/topics/mail-voting#panel-plants-heading' },
  ],
  findings: [],
  questions: [],
  datasets: [{ alias: 'mart_1', name: 'County records', layer: 'marts', rows: 1, description: 'Registered voters and turnout.' }],
};

const used = (query: string) => searchIndex(index, query).spelling?.used ?? null;

test('Mistakes are counted in letters, and two swapped letters are one', () => {
  const of = (a: string, b: string) => mistakesBetween(a, b, 2);
  assert.deepEqual([of('ballot', 'ballot'), of('balot', 'ballot'), of('turnot', 'turnout'), of('illinios', 'illinois'), of('signiture', 'signature')], [0, 1, 1, 1, 1]);
  assert.equal(of('masachusets', 'massachusetts'), 2);
  assert.equal(of('turnout', 'registration'), 3, 'more than two are not counted further');
});

test('A misspelled word finds what the right one finds, and the page says so', () => {
  for (const [typed, right] of [
    ['gorgia', 'georgia'], ['pensilvania', 'pennsylvania'], ['illinios', 'illinois'], ['North Carolna', 'North Carolina'], ['philidelphia', 'philadelphia'],
    ['provisonal ballots', 'provisional ballots'], ['registation', 'registration'], ['mail balots', 'mail ballots'], ['erly voting', 'early voting'],
    ['voting machnes', 'voting machines'], ['lawsiuts', 'lawsuits'], ['inactve voters', 'inactive voters'], ['fulton conty', 'fulton county'], ['mail ballots gorgia', 'mail ballots georgia'],
    // A town is called Angelo, but nothing matches both words.
    ['los angelos', 'los angeles'],
  ] as const) {
    const res = searchIndex(index, typed);
    assert.deepEqual([typed, res.spelling?.used, res.query], [typed, right, typed]);
    const { query: _query, spelling: _spelling, ...found } = res;
    const { query: _rightQuery, ...wanted } = searchIndex(index, right);
    assert.deepEqual(found, wanted, typed);
    assert.ok(res.totalCount > 0, typed);
  }
  const html = renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(SearchResultsView, { data: searchIndex(index, 'provisonal balots') })));
  assert.match(html.replace(/<[^>]+>/g, ''), /^Showing results for provisional ballots\. Nothing here matched “provisonal” or “balots”\./);
});

test('Words that are right, still being typed or about something else are left alone', () => {
  for (const query of ['georgia', 'rejecting ballots', 'philadel', 'Tama', 'hb 1205', '13121', 'DRE', 'voter id', 'what happened', "Georgia's turnout"]) assert.equal(used(query), null, query);
  // Places and subjects that this site doesn't have, next to a word that it does.
  for (const query of ['Plano', 'Tampa', 'youth', 'fraud', 'bus', 'felons', ...NO_MISTAKE, 'campaign finance']) {
    assert.deepEqual([query, used(query)], [query, null]);
  }
  // Where the other spelling has only some of the words, it isn't what was meant.
  assert.equal(used('gorgia abortion'), null);
});

test('Only a word from the pages, or a name that many know, takes the place of a wrong one', () => {
  const spelling = spellingOf(['Mail ballots', 'Mail voting'], ['Angelo'], new Set(['which']));
  assert.deepEqual(['balots', 'angeloo', 'whihc', 'mial', 'mall'].map(spelling.closest), ['ballots', null, null, 'mail', null]);
  assert.deepEqual(['ballot', 'ang', 'which', 'angeloo'].map(spelling.isKnown), [true, true, true, false]);
  assert.deepEqual(respell('Balots by mial', spelling.isKnown, spelling.closest), { used: 'Ballots by mail', wrong: ['Balots', 'mial'] });
  assert.equal(respell('mail ballots', spelling.isKnown, spelling.closest), null);
});

test('A state is the best match for its name alone, and a part of the name is enough', () => {
  const dakota = searchIndex(index, 'North Dakota');
  assert.deepEqual([dakota.bestMatch?.to, dakota.groups.answers, dakota.wordsNote], ['/places/nd', [], null], 'a chart about North Carolina is no answer');
  for (const [query, to] of [['hawai', '/places/hi'], ['missour', '/places/mo'], ['pennsylv', '/places/pa']]) assert.equal(searchIndex(index, query!).bestMatch?.to, to, query);
  const two = searchIndex(index, 'carolina');
  assert.deepEqual([two.bestMatch, two.groups.places.slice(0, 2).map((p) => p.to)], [null, ['/places/nc', '/places/sc']]);
});
