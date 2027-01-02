import { percent } from './percent.js';

/** What the newest test of our survey checks came to, in words. A line of `answers/assets/check_tests.csv`. */
export interface CheckTest {
  date?: string;
  planted?: string;
  caught?: string;
  unweighted_recall?: string;
  voter_weighted_recall?: string;
  small_recall?: string;
  medium_recall?: string;
  large_recall?: string;
  shock_cases?: string;
  shock_false_positives?: string;
  shock_fp_rate?: string;
  rules_checked?: string;
  rule_tables?: string;
  seed?: string;
  git_sha?: string;
  corpus_mode?: string;
}

/** An empty cell is no number, and not 0. */
export function finiteNumber(value: string | undefined): number | null {
  const parsed = value?.trim() ? Number(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
}

export const longDate = (day?: string) =>
  new Date(`${day?.trim()}T00:00:00Z`).toLocaleDateString('en-US', { dateStyle: 'long', timeZone: 'UTC' });

/** "To test our checks, we put 60 made-up mistakes into a copy of the survey …, The checks caught 45 (…)." Null without a valid test. */
export function checkTestWords(test?: CheckTest | null): string | null {
  const planted = finiteNumber(test?.planted);
  const caught = finiteNumber(test?.caught);
  if (!test || planted === null || planted <= 0 || caught === null || caught < 0) return null;
  const day = test.date?.trim();
  const voterRecall = finiteNumber(test.voter_weighted_recall);
  const recallDetail =
    voterRecall !== null && voterRecall >= 0
      ? ` (${percent(caught / planted, 1)} of the mistakes, covering ${percent(voterRecall, 1)} of the registered voters at those offices)`
      : '';
  const real = finiteNumber(test.shock_cases);
  const mistaken = finiteNumber(test.shock_false_positives);
  const shockSentence =
    real !== null && real > 0 && mistaken !== null && mistaken >= 0
      ? ` We also made up ${real} ${real === 1 ? 'change' : 'changes'} that can really happen, such as a state's switch to voting by mail. The checks took ${mistaken === 0 ? 'none' : mistaken} of them for ${mistaken === 1 ? 'a mistake' : 'mistakes'}.`
      : '';
  return `To test our checks, we put ${planted} made-up mistakes into a copy of the survey${day ? ` on ${longDate(day)}` : ''}. The checks caught ${caught}${recallDetail}.${shockSentence}`;
}
