import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { readFileSync } from 'node:fs';
import lists from '../data/search_words.json' with { type: 'json' };
import { SITE_PAGES } from '../site-pages.js';
import { SearchResultsView } from '../client/components/SearchResultsView.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { panelAnswers, ruleAnswers } from './search-answers.js';
import { getSearchIndex } from './search-index.js';
import { searchIndex, type SearchIndex } from './search.js';
import { asksAboutOwnVote, matchWords, rankByWords, readWords, splitPlace, stem, textOf } from './search-words.js';
import { ELECTION_RESULTS_BOX, TOPICS } from './topics.js';

const rule = (title: string, values: Record<string, string>) => ({
  title,
  from: 'Rules in each state',
  text: 'Pick a state to see its rule.',
  words: Object.values(values).join(' · '),
  to: '/places#states',
  onStatePage: { section: 'rules-heading', texts: values },
});
const chart = (slug: string, id: string, title: string, text = '', words = '') => ({
  title,
  from: TOPICS.find((t) => t.slug === slug)!.name,
  text,
  words,
  to: `/topics/${slug}#panel-${id}-heading`,
});

const index: SearchIndex = {
  yearSpan: '2004 to 2024',
  states: [
    { name: 'District of Columbia', abbr: 'DC' },
    { name: 'Georgia', abbr: 'GA' },
    { name: 'Idaho', abbr: 'ID' },
    { name: 'Indiana', abbr: 'IN' },
    { name: 'Maine', abbr: 'ME' },
    { name: 'Ohio', abbr: 'OH' },
    { name: 'Oregon', abbr: 'OR' },
    { name: 'Texas', abbr: 'TX' },
    { name: 'Virginia', abbr: 'VA' },
    { name: 'West Virginia', abbr: 'WV' },
  ],
  counties: [
    { name: 'Early County', stateAbbr: 'GA', fips: '13099', voters: 7_000 },
    { name: 'Harris County', stateAbbr: 'TX', fips: '48201', voters: 2_600_000 },
    { name: 'Harris County', stateAbbr: 'GA', fips: '13145', voters: 30_000 },
    { name: 'Los Angeles County', stateAbbr: 'CA', fips: '06037', voters: 5_700_000 },
    { name: 'Texas County', stateAbbr: 'MO', fips: '29215', voters: 15_000 },
    { name: 'Capitol Planning Region', stateAbbr: 'CT', fips: '09110', voters: 600_000 },
  ],
  topics: TOPICS.map((t) => ({ slug: t.slug, name: t.name, title: t.title, shortDesc: t.shortDesc, sources: t.sources, path: `/topics/${t.slug}` })),
  answers: [
    chart('mail-voting', 'reasons', 'Why were mail ballots rejected?', 'The share turned down for each reason.', 'Signature did not match · Arrived too late'),
    chart('mail-voting', 'usps-spm-delivery', 'How often did election mail arrive on time?', '', 'Postal Service weekly scores'),
    chart('votes', 'how-people-voted', 'How did people vote?', 'The share of ballots cast each way.'),
    chart('machines', 'audit-checks-and-paperless', 'Where were counts checked, and where is there no paper record?'),
    chart('machines', 'post-election-audit-laws', 'Which states require a check after the election?', '', 'Risk-limiting audit'),
    chart('money', 'macoupin-grant-items', 'What did one county buy with its election grant?', '', 'Security cameras'),
    chart('polling-places', 'fewer-places', 'Where did the number of polling places drop most?'),
    rule('Voter ID rule', { TX: 'At the 2024 election: Photo ID asked for.', GA: 'At the 2024 election: Photo ID required.' }),
    rule('Early in-person voting', { TX: 'At the 2024 election: Available.' }),
    { ...ELECTION_RESULTS_BOX, from: 'Background', to: '/topics/votes#results-heading' },
    ...SITE_PAGES.filter((p) => p.path === '/about').map((p) => ({
      title: p.title,
      from: 'About this site',
      text: p.description ?? '',
      names: p.names,
      to: p.path,
    })),
  ],
  findings: [],
  questions: [],
  datasets: [],
};
const best = (query: string) => searchIndex(index, query).bestMatch?.to ?? null;
const answers = (query: string) => searchIndex(index, query).groups.answers!.map((a) => a.to);

test('Different forms of a word meet, and different words do not', () => {
  for (const [a, b] of [
    ['rejected', 'rejection'],
    ['rejects', 'rejections'],
    ['vote', 'voting'],
    ['audits', 'audit'],
    ['required', 'requirements'],
    ['counties', 'county'],
    ["voter's", 'voters'],
  ]) assert.equal(stem(a!), stem(b!), `${a} and ${b}`);
  assert.notEqual(stem('station'), stem('state'));
  assert.ok(!matchWords(textOf('Mail ballot deadline'), readWords('dead')), 'a short word is not the start of another');
  assert.ok(!matchWords(textOf('Did mail ballots count?'), readWords('id')));
  assert.ok(!matchWords(textOf('Citizens of voting age'), readWords('non-citizens')));
});

test('Words that mean the same are found, and words that go together stay together', () => {
  assert.ok(matchWords(textOf('Why were people taken off the list?'), readWords('voter purges')));
  assert.ok(matchWords(textOf('Postal Service weekly scores'), readWords('post office')));
  assert.deepEqual(readWords('post office').map((w) => w.word), ['post offic']);
  assert.deepEqual(readWords('how long are the lines').map((w) => w.word), [stem('line')]);
  // Every word in the lists is written once, in lower case, and no list is filler.
  for (const group of lists.same) assert.equal(new Set(group).size, group.length, group.join());
  const all = [...lists.filler, ...lists.common, ...lists.ownVote, ...lists.same.flat()];
  assert.deepEqual(all.filter((w) => w !== w.toLowerCase()), []);
  assert.deepEqual(lists.same.flat().filter((w) => lists.filler.includes(w)), []);
});

test('An entry with every word comes first, and one with some of them only where none has all', () => {
  const items = [
    { item: 'both', titles: ['Drop boxes and early voting'], text: '' },
    { item: 'one', titles: ['Drop boxes'], text: '' },
  ];
  assert.deepEqual(rankByWords(items, readWords('early drop boxes')).map((r) => r.item), ['both']);
  assert.deepEqual(rankByWords(items, readWords('drop boxes')).map((r) => r.item), ['one', 'both'], 'the shorter name fits better');
  const part = rankByWords(items, readWords('drop box vandalism'));
  assert.deepEqual([part.map((r) => r.item), part[0]!.isFull], [['one', 'both'], false]);
  assert.deepEqual(rankByWords(items, readWords('vandalism')), []);
});

test('A place beside a subject is told apart from it', () => {
  const isPlace = (name: string) => ['georgia', 'ga', 'id', 'in', 'virginia', 'west virginia'].includes(name.toLowerCase());
  assert.deepEqual(splitPlace('wait times in Georgia?', isPlace), { place: 'Georgia', rest: 'wait times in' });
  assert.deepEqual(splitPlace('ga wait times', isPlace), { place: 'ga', rest: 'wait times' });
  assert.equal(splitPlace('West Virginia turnout', isPlace)?.place, 'West Virginia');
  assert.equal(splitPlace('voter ID', isPlace), null, 'not Idaho');
  assert.equal(splitPlace('voting in person', isPlace), null, 'not Indiana');
  assert.equal(splitPlace('my Georgia county', isPlace), null, 'no subject is left');

  const capsPlaces = (name: string) => ['in', 'or', 'me', 'oh'].includes(name.toLowerCase());
  for (const query of ['VOTING IN PERSON', 'BALLOTS CAST IN 2024', 'MAIL OR ABSENTEE BALLOTS', 'WHERE DO I VOTE NEAR ME']) {
    assert.equal(splitPlace(query, capsPlaces), null, `${query} must not split all-caps state word`);
  }
  assert.deepEqual(splitPlace('OH wait times', capsPlaces), { place: 'OH', rest: 'wait times' });
  assert.deepEqual(splitPlace('IN turnout', capsPlaces), { place: 'IN', rest: 'turnout' });
});

test('Everyday searches find the page that answers them', () => {
  assert.equal(best('2026 turnout'), '/topics/votes');
  assert.equal(best('voter id'), '/places#states');
  assert.equal(best('audits'), '/topics/machines#panel-post-election-audit-laws-heading');
  assert.equal(best('paper ballots'), '/topics/machines#panel-audit-checks-and-paperless-heading');
  assert.equal(best('polling places closed'), '/topics/polling-places#panel-fewer-places-heading');
  assert.equal(best('who won'), '/topics/votes#results-heading');
  assert.equal(best('early'), '/places#states', 'early voting, not Early County');
  assert.equal(best('Early County'), '/places/ga/13099');
  assert.ok(answers('usps').includes('/topics/mail-voting#panel-usps-spm-delivery-heading'));
});

test('A state and a rule give the state\'s own rule, and a county and a subject give both', () => {
  const texas = searchIndex(index, 'texas voter id');
  assert.deepEqual(
    [texas.bestMatch?.title, texas.bestMatch?.subtitle, texas.bestMatch?.to],
    ['Voter ID rule: Texas', 'At the 2024 election: Photo ID asked for.', '/places/tx#rules-heading'],
  );
  assert.deepEqual(texas.groups.places.map((p) => p.to), ['/places/tx'], 'not Texas County, Missouri');
  // Without an answer for the state, the entry for all states stays as it is.
  assert.ok(answers('georgia early voting').includes('/places#states'));

  const la = searchIndex(index, 'los angeles rejected mail ballots');
  assert.equal(la.bestMatch?.to, '/places/ca/06037');
  assert.ok(la.groups.answers!.some((a) => a.to === '/topics/mail-voting#panel-reasons-heading'));

  const harris = searchIndex(index, 'harris county polling places');
  assert.equal(harris.bestMatch, null, 'two counties have that name');
  assert.deepEqual(harris.groups.places.map((p) => p.to), ['/places/tx/48201', '/places/ga/13145']);
  assert.ok(searchIndex(index, 'georgia wait times').groups.measures.some((m) => m.to.endsWith('&state=GA')));
});

test('A search says so when nothing has all its words, and nothing is made up for subjects we do not have', () => {
  const some = searchIndex(index, 'paper shortage');
  assert.match(some.wordsNote!, /No page has all of these words/);
  assert.equal(some.bestMatch, null);
  for (const query of ['gerrymandering', 'noncitizen voting', 'voter fraud', 'api']) {
    const res = searchIndex(index, query);
    assert.deepEqual([query, res.totalCount, res.bestMatch], [query, 0, null]);
  }
  assert.match(searchIndex(index, 'texas abortion').wordsNote!, /Nothing else here matched “abortion”/);
  // Words that only a chart's small print has are listed, but that chart isn't the best match.
  const hidden = searchIndex(index, 'election security');
  assert.deepEqual([hidden.bestMatch, hidden.groups.answers!.length], [null, 1]);

  const html = renderToStaticMarkup(
    React.createElement(MemoryRouter, null, React.createElement(SearchResultsView, { data: searchIndex(index, 'gerrymandering') })),
  );
  for (const t of TOPICS) assert.ok(html.includes(`href="/topics/${t.slug}"`), t.slug);
});

test('A question about one\'s own vote leads to the election office', () => {
  for (const query of ['Where do I vote?', 'register to vote', 'ballot drop box near me', 'check my registration']) {
    assert.ok(asksAboutOwnVote(query), query);
    const res = searchIndex(index, query);
    assert.deepEqual([query, res.ownVote?.href, res.bestMatch], [query, 'https://www.usa.gov/state-election-office', null]);
  }
  assert.equal(searchIndex(index, 'registered voters').ownVote, null);
});

test('Every chart is listed under its own heading, and the sections it links to exist', () => {
  const [entry] = panelAnswers({ slug: 'votes', name: 'Votes cast and counted' }, [
    {
      id: 'ways',
      eyebrow: 'Federal election survey',
      heading: 'How did people vote?',
      text: 'The share cast each way.',
      bars: [
        { label: 'By mail', value: 0.3, formatted: '30%' },
        { label: 'Texas', value: 0.1, formatted: '10%' },
      ],
    },
  ]);
  assert.deepEqual(entry, {
    title: 'How did people vote?',
    from: 'Votes cast and counted',
    text: 'The share cast each way.',
    words: 'Federal election survey · By mail',
    to: '/topics/votes#panel-ways-heading',
  });
  const source = (file: string) => readFileSync(new URL(`../client/${file}`, import.meta.url), 'utf8');
  assert.match(source('components/DataPanels.tsx'), /id=\{`panel-\$\{p\.id\}-heading`\}/);
  assert.match(source('components/PlaceSections.tsx'), /id="rules-heading"/);
  assert.match(source('components/ElectionResultsBox.tsx'), /id="results-heading"/);
  assert.match(source('pages/PlacesIndexPage.tsx'), /id="states"/);
});

test('Topic winner and topic ordering prefer Laws and Records over Voter rolls', () => {
  for (const query of ['voting laws', 'state laws', 'election laws', 'voting rules', 'bills', 'legislation']) {
    const res = searchIndex(index, query);
    assert.equal(res.bestMatch?.to, '/topics/laws', `${query} should return /topics/laws`);
    assert.equal(res.groups.topics[0]?.to, '/topics/laws', `${query} should order /topics/laws first`);
  }
  const records = searchIndex(index, 'records');
  assert.equal(records.bestMatch?.to, '/topics/records');
  assert.equal(records.groups.topics[0]?.to, '/topics/records');
});

test('All-caps queries do not treat IN/OR/ME as states, while mixed-case OH/IN still work', () => {
  for (const query of ['VOTING IN PERSON', 'BALLOTS CAST IN 2024', 'MAIL OR ABSENTEE BALLOTS']) {
    const res = searchIndex(index, query);
    assert.deepEqual(res.groups.places, [], `${query} must not resolve IN/OR as a state`);
    assert.notEqual(res.bestMatch?.to, '/places/in', query);
    assert.notEqual(res.bestMatch?.to, '/places/or', query);
  }
  const whereCaps = searchIndex(index, 'WHERE DO I VOTE NEAR ME');
  assert.equal(whereCaps.ownVote?.href, 'https://www.usa.gov/state-election-office');
  assert.equal(whereCaps.bestMatch, null);
  assert.deepEqual(whereCaps.groups.places, []);

  assert.equal(searchIndex(index, 'OH wait times').bestMatch?.to, '/places/oh');
  assert.equal(searchIndex(index, 'IN turnout').bestMatch?.to, '/places/in');
});

test('All-stopword queries return empty results, while explicit page names like "about" still match', () => {
  for (const query of ['how the', 'the', 'a', 'of', 'what is the', 'in the']) {
    const res = searchIndex(index, query);
    assert.deepEqual([query, res.totalCount, res.bestMatch], [query, 0, null]);
  }
  const emptyHtml = renderToStaticMarkup(
    React.createElement(MemoryRouter, null, React.createElement(SearchResultsView, { data: searchIndex(index, 'how the') })),
  );
  for (const t of TOPICS) assert.ok(emptyHtml.includes(`href="/topics/${t.slug}"`), t.slug);

  for (const query of ['about', 'about us']) {
    const res = searchIndex(index, query);
    assert.equal(res.bestMatch?.to, '/about', `${query} should match /about`);
  }
});

test('getSearchIndex caches per store, evicts on rejection, and ruleAnswers skips territories', async () => {
  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'TX', state_fips: '48', state_full: 'Texas', is_territory: false },
      { State_Abbr: 'PR', state_fips: '72', state_full: 'Puerto Rico', is_territory: true },
    ],
    dimCounties: [],
    lawPanel: [
      { Year: 2024, State_Abbr: 'TX', tpm_voter_identification: 'non_strict_photo' },
      { Year: 2024, State_Abbr: 'PR', tpm_voter_identification: 'strict_photo' },
    ],
    errataRows: [],
    ericTimeline: [],
  });

  const rules = ruleAnswers(store);
  const voterId = rules.find((r) => r.title === 'Voter ID rule');
  assert.ok(voterId?.onStatePage?.texts.TX, 'state rules must be included in ruleAnswers');
  assert.ok(!('PR' in (voterId?.onStatePage?.texts ?? {})), 'territories must be excluded from ruleAnswers');

  let calls = 0;
  await assert.rejects(
    getSearchIndex(
      store,
      async () => {
        calls += 1;
        throw new Error('transient');
      },
      async () => [],
    ),
    /transient/,
  );
  const first = getSearchIndex(store, async () => { calls += 1; return []; }, async () => []);
  const second = getSearchIndex(store, async () => { calls += 1; return []; }, async () => []);
  assert.equal(first, second, 'subsequent calls reuse the cached promise');
  await first;
  assert.equal(calls, 2, 'failed call evicted cleanly and retry succeeded once');

  const unsafeOwnVote = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      null,
      React.createElement(SearchResultsView, {
        data: { ...searchIndex(index, 'where do i vote'), ownVote: { label: 'Bad link', href: 'javascript:alert(1)' } },
      }),
    ),
  );
  assert.doesNotMatch(unsafeOwnVote, /javascript:/i);
});
