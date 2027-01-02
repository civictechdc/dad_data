import test from 'node:test';
import assert from 'node:assert/strict';
import type { FindingCardSummary } from '../server/types.js';
import { homeFindings } from './home-findings.js';

const card = (id: string, over: Partial<FindingCardSummary>) => ({ id, kind: 'place', topicSlug: id, outsideAgree: 1, ...over }) as FindingCardSummary;
const ids = (cards: FindingCardSummary[]) => cards.map((c) => c.id);

test('the front page takes a county that stands out in an outside record, a county on another topic, and the first pattern', () => {
  const ranked = [
    card('survey-only', { outsideAgree: 0 }),
    card('mail-a', { topicSlug: 'mail' }),
    card('mail-b', { topicSlug: 'mail' }),
    card('rolls', {}),
    card('pattern-1', { kind: 'pattern', outsideAgree: 0 }),
    card('pattern-2', { kind: 'pattern' }),
  ];
  const { cards, keepsRule } = homeFindings(ranked);
  assert.deepEqual(ids(cards), ['mail-a', 'survey-only', 'pattern-1']);
  assert.equal(keepsRule, true);
});

test('when too few counties qualify, the page still shows three but no longer claims the rule', () => {
  const pattern = card('p', { kind: 'pattern' });
  const oneTopic = homeFindings([card('mail-a', { topicSlug: 'mail' }), card('mail-b', { topicSlug: 'mail' }), pattern]);
  assert.deepEqual(ids(oneTopic.cards), ['mail-a', 'p', 'mail-b']);
  assert.equal(oneTopic.keepsRule, false);
  assert.equal(homeFindings([card('survey-only', { outsideAgree: 0 }), card('rolls', { outsideAgree: 0 }), pattern]).keepsRule, false);
  assert.deepEqual(homeFindings([]), { cards: [], keepsRule: false });
});
