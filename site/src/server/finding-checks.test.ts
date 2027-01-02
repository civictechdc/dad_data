// What counts as a check, what doesn't, and the sentences that rest on it. Uses the live tables.

import test from 'node:test';
import assert from 'node:assert/strict';
import { getAllStatesSummary, getCoreStore, getCountyDetail, getFindingById, getHomeSummary, getStateDetail, getTopicDetail } from './data-service.js';
import { byChecks, countChecks, fromAnotherRecord, isListed } from './finding-rules.js';
import { answeredShare, makeCheck, perHundred, perHundredNextTo, shareOf } from './narrative.js';
import { checksWords, notListedWords } from '../checks-words.js';
import { fixRuleSentence, joinMeasures, notAskedYet } from './place-notes.js';
import { homeFindings } from '../client/home-findings.js';
import type { FindingDetail } from './types.js';
import { countiesWithUnusual, loadUnusual, placesWithUnusual } from './unusual-numbers.js';

/** Comparisons that are the headline itself, or only split up its number. */
const REUSES_THE_NUMBER = ['similar-counties', 'share-rejected', 'not-voting', 'fewer-places', 'state-score', 'inventory', 'level', 'level-before', 'county-scores'];

const check = (id: string, agrees: boolean | null) => makeCheck(id, 'source', agrees, 'plain', 'technical');

test('only checks are counted, and outside records are told apart', () => {
  const checks = [check('a', true), fromAnotherRecord(check('b', true)), fromAnotherRecord(check('c', null)), check('d', false)];
  assert.deepEqual(countChecks(checks), { checksAgree: 2, checksTotal: 4, checksNoData: 1, outsideAgree: 1 });
});

test('half is not enough to be listed, and one check never makes a pattern', () => {
  assert.equal(isListed({ kind: 'place', checksAgree: 2, checksTotal: 4 }), false);
  assert.equal(isListed({ kind: 'place', checksAgree: 2, checksTotal: 3 }), true);
  assert.equal(isListed({ kind: 'pattern', checksAgree: 1, checksTotal: 1 }), false);
  assert.equal(isListed({ kind: 'pattern', checksAgree: 2, checksTotal: 2 }), true);
});

test('patterns that tie are listed by how many states they cover', () => {
  const f = (id: string, statesNamed: string[]) => ({ id, checksAgree: 2, checksTotal: 2, zScore: null, statesNamed }) as unknown as FindingDetail;
  assert.deepEqual([f('few', ['LA']), f('many', ['LA', 'TX'])].sort(byChecks).map((x) => x.id), ['many', 'few']);
});

test('no finding counts a check that reuses its own number, and each shows what its headline is based on', async () => {
  const store = await getCoreStore();
  const all = [...store.findingsById.values()];
  assert.ok(all.length >= 8, `${all.length} findings`);
  for (const f of all) {
    assert.deepEqual(f.checks.filter((c) => REUSES_THE_NUMBER.includes(c.id)), [], f.id);
    assert.ok(f.basis.length > 0, `${f.id}: says what the headline is based on`);
    assert.ok(f.basis.every((b) => REUSES_THE_NUMBER.includes(b.id)), f.id);
    assert.deepEqual(countChecks(f.checks), { checksAgree: f.checksAgree, checksTotal: f.checksTotal, checksNoData: f.checksNoData, outsideAgree: f.outsideAgree }, f.id);
    assert.ok(f.statesNamed.length > 0, f.id);
  }
});

test('no county on the list rests on a number that we call unusual', async () => {
  const store = await getCoreStore();
  const places = store.findings.filter((x) => x.kind === 'place');
  assert.ok(places.length > 0, 'expected listed place findings');
  for (const f of places) {
    assert.ok(!(await placesWithUnusual(store, 'county', f.measureKey, f.year)).has(f.countyFips!), f.id);
  }
  // Motivating live regression: Cleveland County, OK's total mail rejection rate is sound, but its top reason
  // (368 missing from envelope) is unusual — so the finding leaves it out of the summary and marks it in reasons.
  const cleveland = store.findingsById.get('mail-40027-2024');
  assert.ok(cleveland, 'Cleveland County, OK finding should exist');
  assert.match(cleveland.subtitle, /We leave out the most common reason here, because a number behind it is unusual, not proven wrong\.$/);
  assert.match(
    cleveland.context.find((c) => c.id === 'reasons')!.plainSummary,
    /That 368 were missing from the envelope is unusual, not proven wrong: the county had 0 to 2 in 6 other surveys with a number\.$/,
  );
});

test('the counties with an unusual number are looked up once for all pages, and no caller can change them', async () => {
  const store = await getCoreStore();
  const unusual = await loadUnusual(2024);
  const counties = countiesWithUnusual(store, unusual, 'mail_rejection_rate', 2024);
  const before = [...counties];
  assert.ok(before.length > 0);
  assert.equal(countiesWithUnusual(store, unusual, 'mail_rejection_rate', 2024), counties);
  assert.notDeepEqual([...countiesWithUnusual(store, unusual, 'purge_rate', 2024)], before);
  (await placesWithUnusual(store, 'county', 'mail_rejection_rate', 2024)).add('00000');
  assert.deepEqual([...counties], before);
});

test('a finding whose only other number is its own, split by county, is not listed', async () => {
  const f = (await getFindingById('pattern-missing-reporting-2024'))!;
  assert.ok(f.basis.some((b) => b.id === 'county-scores') && f.checksTotal === 1);
  assert.ok(!(await getCoreStore()).findings.includes(f));
});

test('where every voter is mailed a ballot, the share sent back says so', async () => {
  const said = async (fips: string) => (await getCountyDetail(fips, 2024))!.measures.find((m) => m.key === 'mail_return_rate')!.plainSentence;
  assert.match(await said('06081'), /Every voter here is mailed a ballot, so many go unused\. We compare it only with places that do the same\.$/);
  assert.doesNotMatch(await said('48157'), /is mailed a ballot/);
});

test('measure names with an "and" of their own are told apart', () => {
  assert.equal(joinMeasures(['a and b', 'c', 'd']), 'a and b; c; and d');
  assert.equal(joinMeasures(['a', 'b']), 'a and b');
  assert.equal(joinMeasures(['a and b', 'c']), 'a and b; c');
});

test('a finding that is not listed keeps its page', async () => {
  const store = await getCoreStore();
  const eric = await getFindingById('pattern-eric-removals-2024');
  assert.ok(eric && !store.findings.includes(eric) && !isListed(eric));
  assert.equal(eric.listed, false);
  assert.equal(notListedWords(eric), 'Not on our findings list: holds up in only 1 of 2 comparisons');
  assert.ok(store.findings.every((f) => f.listed));
});

test('the front page rule holds for the findings of today', async () => {
  const { cards, keepsRule } = homeFindings((await getHomeSummary()).findings);
  assert.equal(keepsRule, true);
  assert.deepEqual(cards.map((c) => c.kind), ['place', 'place', 'pattern']);
  assert.ok(cards[0]!.outsideAgree > 0);
  assert.notEqual(cards[0]!.topicSlug, cards[1]!.topicSlug);
});

test('a mail finding counts only comparisons of its own number', async () => {
  const mail = (await getCoreStore()).findings.filter((f) => f.id.startsWith('mail-'));
  assert.ok(mail.length > 0);
  for (const f of mail) {
    assert.deepEqual(f.checks.map((c) => c.id), ['same-state', 'own-past', 'state-records'], f.id);
    assert.ok(f.context.some((c) => c.id === 'mail-delivery'), f.id);
  }
});

test('county openings give the counts, the similar county and the state, and match them', async () => {
  const mail = (await getFindingById('mail-48157-2024'))!;
  const txHasMailRate = (await getStateDetail('TX', 2024))!.measures.find((m) => m.key === 'mail_rejection_rate')?.value != null;
  if (txHasMailRate) {
    assert.match(mail.plainSentence, /rejected [\d,]+ of [\d,]+ returned mail ballots, about [\d.]+ in every 100\. The typical similar county rejected (?:[\d.]+|fewer than 0\.1); Texas as a whole, (?:[\d.]+|fewer than 0\.1)(?: \(covering about \d+% of its voters\))?\.$/);
  } else {
    assert.match(mail.plainSentence, /rejected [\d,]+ of [\d,]+ returned mail ballots, about [\d.]+ in every 100\. The typical similar county rejected (?:[\d.]+|fewer than 0\.1)\.$/);
  }
  assert.match(mail.action.body, /in 2024, \d+ in every 100 ballots rejected here arrived too late/);
  // Also verify a mail finding in a state with >= 80% coverage unconditionally includes the state comparison.
  const store = await getCoreStore();
  let coveredMail: FindingDetail | undefined;
  for (const f of store.findings) {
    if (!f.id.startsWith('mail-') || !f.countyFips || !f.stateAbbr) continue;
    const st = await getStateDetail(f.stateAbbr, 2024);
    if (st?.measures.find((m) => m.key === 'mail_rejection_rate')?.value != null) {
      coveredMail = f;
      break;
    }
  }
  assert.ok(coveredMail, 'expected at least one county mail finding in a state with a statewide mail rejection rate');
  assert.match(coveredMail.plainSentence, /rejected [\d,]+ of [\d,]+ returned mail ballots, about [\d.]+ in every 100\. The typical similar county rejected (?:[\d.]+|fewer than 0\.1); .+ as a whole, (?:[\d.]+|fewer than 0\.1)(?: \(covering about \d+% of its voters\))?\.$/);
  const removals = (await getFindingById('removals-06081-2024'))!;
  assert.match(removals.subtitle, /took [\d,]+ voters off its list, about \d+ for every 100 on its 2024 list\./);
  const provisional = (await getFindingById('provisional-04001-2024'))!;
  assert.match(provisional.plainSentence, /rejected [\d,]+ of the [\d,]+ provisional ballots it decided on\./);
  assert.match(provisional.checks.find((c) => c.id === 'own-past')!.plainSummary, /^Higher than in any of those earlier presidential years\. They ranged from [\d.]+ to [\d.]+ in every 1,000 votes, and [\d.]+ was typical\. In 2024 it was [\d.]+\.$/);
  for (const f of [mail, removals, provisional]) assert.match(f.unknowns[0]!, /We haven't asked its election office/);
});

test('mail-fixing rule copy uses canonical law_in_force fields and notAskedYet fails closed', () => {
  assert.equal(
    fixRuleSentence('Texas', 2024, 'notice_and_cure', 6),
    'In 2024, Texas had a statewide rule for telling voters about a ballot problem. They had until 6 days after Election Day to fix it.',
  );
  const elsewhere = fixRuleSentence('North Carolina', 2024, 'notice_and_cure', 9);
  assert.equal(elsewhere, 'In 2024, North Carolina had a statewide rule for telling voters about a ballot problem. They had until 9 days after Election Day to fix it.');
  assert.match(fixRuleSentence('Alabama', 2024, 'no_notice', null), /no statewide rule/);
  assert.equal(notAskedYet('00000').length, 1);
  assert.deepEqual(notAskedYet('00000', new Set(['00000'])), []);
});

test('the county and state pages give the same mail-fixing rule from state voting rules', async () => {
  const [county, state] = await Promise.all([getCountyDetail('48157', 2024), getStateDetail('TX', 2024)]);
  const rule = (rules: Array<{ label: string; value: string }>) => rules.find((r) => r.label === 'Fixing a mail ballot problem')?.value;
  assert.ok(rule(county!.rules));
  assert.equal(rule(county!.rules), rule(state!.rules));
});

test('a pattern is shown on every state it names, and the lowest state says where it stands', async () => {
  const pattern = (await getFindingById('pattern-paperless-dre-audit-2024'))!;
  for (const abbr of pattern.statesNamed) {
    assert.ok((await getStateDetail(abbr, 2024))!.findings.some((f) => f.id === pattern.id), abbr);
  }
  const scores = (await getAllStatesSummary(2024, 'reporting_score')).tileMap.states.filter((s) => s.value !== null);
  const lowest = scores.reduce((min, s) => (s.value! < min.value! ? s : min));
  assert.ok(lowest.stateAbbr === 'MS' || lowest.stateAbbr === 'IA', `unexpected lowest 2024 reporting state: ${lowest.stateAbbr}`);
  assert.equal((await getStateDetail(lowest.stateAbbr, 2024))!.findingsNote, 'No state answered a smaller share of the federal survey in 2024. No single county here is on our findings list.');
  assert.equal((await getStateDetail('TX', 2024))!.findingsNote, null, 'nothing to add where a county is listed');
});

test('topics without a finding say so plainly, and the first lines answer their question', async () => {
  const topics = (await getHomeSummary()).topics;
  for (const slug of ['money', 'equal-access']) assert.equal(topics.find((t) => t.slug === slug)!.leadsLine, 'See what the records show');
  assert.match((await getTopicDetail('mail-voting'))!.plainIntro, /^Nearly all the ones sent back did\. In 2024, about [\d,]+,000, or 1\.\d in every 100, were rejected in the [\d,]+ counties with usable numbers, plus Alaska's statewide report\./);
  assert.match((await getTopicDetail('polling-places'))!.plainIntro, /^In the typical state, people who voted in person waited about \d+ minutes on average/);
});

test('national KPIs separate territories from conflicting filings and keep polling-place typos out of visible copy', async () => {
  const [polling, votes, mail, rolls] = await Promise.all([
    getTopicDetail('polling-places'),
    getTopicDetail('votes'),
    getTopicDetail('mail-voting'),
    getTopicDetail('voter-rolls'),
  ]);
  const pollKpi = polling!.kpis.find((k) => k.label === 'Polling places open')!;
  assert.notEqual(pollKpi.value, '94,936');
  assert.match(pollKpi.detail, /^On Election Day 2024, in [\d,]+ counties with a usable number$/);
  assert.doesNotMatch(pollKpi.detail, /94,936|All offices together/i);
  assert.match(pollKpi.technical, /usable county sum.*Crawford County, AR's 6,336.*Alaska's statewide 412.*territories 1,328.*raw filings across all offices: 94,936.*87,736/);

  const provKpi = votes!.kpis.find((k) => k.label === 'Provisional ballots rejected')!;
  assert.match(provKpi.detail, /in 50 states and D\.C\., 2024\. Adding the territories brings the raw federal survey to .+ rejected\.$/);
  assert.doesNotMatch(provKpi.detail, /usable numbers|conflicting filings/i);
  assert.match(provKpi.technical, /50 states and D\.C\. usable: [\d,]+; 50 states and D\.C\. raw: [\d,]+; territories: [\d,]+; all offices as filed: [\d,]+$/);

  const ballotsKpi = votes!.kpis.find((k) => k.label === 'Ballots cast')!;
  assert.match(ballotsKpi.detail, /from the offices with usable numbers, 2024\. The raw federal survey totals .+ ballots, including conflicting filings and the territories\.$/);

  const mailSentKpi = mail!.kpis.find((k) => k.label === 'Mail ballots sent back')!;
  assert.match(mailSentKpi.detail, /The raw federal survey totals .+ mail ballots sent back, including conflicting filings and the territories\.$/);
  assert.match(mailSentKpi.technical, /where C9a was also usable\); 50 states and D\.C\. usable:/);

  const mailRejKpi = mail!.kpis.find((k) => k.label === 'Mail ballots rejected')!;
  assert.match(mailRejKpi.detail, /The raw federal survey totals .+ mail ballots rejected, including conflicting filings and the territories\.$/);

  const removedKpi = rolls!.kpis.find((k) => k.label === 'People taken off the list')!;
  assert.match(removedKpi.detail, /Adding the territories and conflicting filings brings the raw federal survey to .+ removals\.$/);
  assert.match(removedKpi.technical, /50 states and D\.C\. usable: [\d,]+; 50 states and D\.C\. raw: [\d,]+; territories: [\d,]+; all offices as filed: [\d,]+$/);
});

test('two rates in one sentence use the same base', () => {
  assert.equal(shareOf(0.007, 'mail ballots', 0.012), 'about 0.7 in every 100 mail ballots');
  assert.equal(perHundredNextTo(0.012, 0.007), '1.2 in 100');
  assert.equal(perHundredNextTo(0.012, 0.081), '1.2 in 100');
  assert.equal(shareOf(0.007, 'mail ballots', 0.006), 'about 7 in every 1,000 mail ballots');
  // Only a full share is "all". One ballot short of it isn't "100 in every 100".
  assert.equal(shareOf(1, 'mail ballots', 0.97), 'all mail ballots');
  assert.equal(shareOf(0.9996, 'mail ballots', 1), 'more than 99 in every 100 mail ballots');
  assert.equal(perHundredNextTo(1, 0.007), 'all');
  assert.equal(perHundredNextTo(0.97, 1), '97 in 100');
  assert.equal(perHundred(0.994), 'about 99 in every 100');
  assert.deepEqual([1, 0.998, 0.93].map(answeredShare), ['all', 'more than 99 in every 100', '93 in every 100']);
});

test("a county that shows its state's wait says so next to the number", async () => {
  const wait = (await getCountyDetail('48157', 2024))!.measures.find((m) => m.key === 'wait_minutes')!;
  assert.match(wait.formattedValue, /^[\d.]+ min, all of Texas$/);
  assert.match(wait.plainSentence, /^This is Texas’s average, because too few in-person voters here answered: about \d+ minutes\. .* in the whole state\.$/);
});

test("a county's finding and its own page never disagree about whether a number is unusual", async () => {
  const store = await getCoreStore();
  const measureOf: Record<string, string> = { 'poll-workers': 'voters_per_pollworker', waits: 'wait_minutes' };
  let checked = 0;
  for (const f of store.findingsById.values()) {
    if (f.kind !== 'place') continue;
    const page = (await getCountyDetail(f.countyFips!, f.year))!;
    assert.equal(page.measures.find((m) => m.key === f.measureKey)!.status, 'higher', `${f.id}: its headline`);
    for (const c of f.checks) {
      const measure = measureOf[c.id] && page.measures.find((m) => m.key === measureOf[c.id]);
      if (!measure || c.verdict === 'no_data') continue;
      assert.notEqual(measure.status, 'no_comparison', `${f.id}: counts ${c.id}, which the county's page calls "${measure.statusLabel}"`);
      assert.equal(c.verdict === 'agrees', measure.status === 'higher', `${f.id}: ${c.id}`);
      checked++;
    }
  }
  assert.ok(checked > 0, 'compared nothing');
});

test("a county's own past has only elections of the same kind", async () => {
  const store = await getCoreStore();
  const pasts = [...store.findingsById.values()].flatMap((f) => f.checks.filter((c) => c.id === 'own-past').map((c) => ({ id: f.id, year: f.year, c })));
  assert.ok(pasts.length > 0);
  for (const { id, year, c } of pasts) {
    assert.match(`${c.source} ${c.plainSummary}`, year % 4 === 0 ? /presidential/ : /midterm/, id);
    assert.doesNotMatch(c.plainSummary, year % 4 === 0 ? /midterm/ : /presidential/, id);
  }
});

test('a county stands out from its own past only above every earlier year, and only with two or more of them', async () => {
  const store = await getCoreStore();
  const counts = { agrees: 0, no_data: 0 };
  for (const f of store.findingsById.values()) {
    if (f.kind !== 'place') continue;
    const check = f.checks.find((c) => c.id === 'own-past')!;
    const before = f.series.filter((s) => s.year < f.year && s.year % 4 === f.year % 4 && s.value !== null).slice(-4).map((s) => s.value!);
    if (check.verdict === 'agrees') {
      assert.ok(before.length >= 2 && f.value! > Math.max(...before), `${f.id}: ${check.plainSummary}`);
      assert.match(check.plainSummary, /^Higher than in any of those earlier/, f.id);
      counts.agrees++;
    } else if (check.verdict === 'no_data') {
      assert.ok(before.length < 2, `${f.id}: ${check.plainSummary}`);
      counts.no_data++;
    }
  }
  assert.ok(counts.agrees > 0 && counts.no_data > 0, JSON.stringify(counts));
});

test('the two numbers of a finding give the "times" of its headline when divided', async () => {
  const store = await getCoreStore();
  let checked = 0;
  for (const f of store.findingsById.values()) {
    const times = Number(/about ([\d.]+) times/.exec(f.title)?.[1]);
    if (f.kind !== 'place' || !times) continue;
    const numbers = (pattern: RegExp) => Number(pattern.exec(f.plainSentence)?.[1]?.replace(',', ''));
    const here = numbers(/(?:about|had) ([\d.,]+) (?:in every|for every|voters for each)/);
    const typical = numbers(/(?:against|similar county rejected|similar county took off about|similar counties, it was about) ([\d.,]*\d)/);
    assert.ok(Math.abs(here / typical / times - 1) < 0.03, `${f.title}: ${here} and ${typical}`);
    checked++;
  }
  assert.ok(checked >= 4, `checked ${checked}`);
});

test('the front page and the page on laws count the same changed rules, and a court made only some of the changes on record', async () => {
  const { topics } = await getHomeSummary();
  const laws = (await getTopicDetail('laws'))!;
  const [, changed, from, to] = /^(\d+) voting rules changed from (\d{4}) to (\d{4})$/.exec(topics.find((t) => t.slug === 'laws')!.leadsLine)!;
  assert.ok(laws.plainIntro.startsWith(`Between the ${from} and ${to} elections, ${changed} voting rules changed in `));
  const [onRecord, byCourt] = ['Rule changes on record', 'Changes made by a court'].map((label) => Number(laws.kpis.find((k) => k.label === label)!.value.replaceAll(',', '')));
  assert.ok(byCourt! > 0 && byCourt! < onRecord!);
});
