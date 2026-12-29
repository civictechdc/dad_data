import test from 'node:test';
import assert from 'node:assert/strict';
import type { FindingCardSummary } from '../server/types.js';
import { homeFindings } from './home-findings.js';

const card = (id: string, over: Partial<FindingCardSummary>) => ({ id, kind: 'place', topicSlug: id, outsideAgree: 1, ...over }) as FindingCardSummary;
const ids = (cards: FindingCardSummary[]) => cards.map((c) => c.id);

test('the front page takes two counties with an outside check, on different topics, then the first pattern', () => {
  const ranked = [
    card('mail-a', { topicSlug: 'mail' }),
    card('mail-b', { topicSlug: 'mail' }),
    card('survey-only', { outsideAgree: 0 }),
    card('rolls', {}),
    card('pattern-1', { kind: 'pattern', outsideAgree: 0 }),
    card('pattern-2', { kind: 'pattern' }),
  ];
  const { cards, keepsRule } = homeFindings(ranked);
  assert.deepEqual(ids(cards), ['mail-a', 'rolls', 'pattern-1']);
  assert.equal(keepsRule, true);
});

test('when too few counties qualify, the page still shows three but no longer claims the rule', () => {
  const { cards, keepsRule } = homeFindings([card('survey-only', { outsideAgree: 0 }), card('rolls', {}), card('p', { kind: 'pattern' })]);
  assert.deepEqual(ids(cards), ['rolls', 'p', 'survey-only']);
  assert.equal(keepsRule, false);
  assert.deepEqual(homeFindings([]), { cards: [], keepsRule: false });
});
