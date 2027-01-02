// What a table shows where it has no number, and what those words mean. Shared by the server and the pages.

import { INCONSISTENT } from './inconsistent.js';
import { percent } from './percent.js';
import { EAVS_SENTINEL_LABELS } from './server/analytics.js';
import { MIN_COVERAGE } from './server/state-rate-math.js';

export const DOES_NOT_ADD_UP = "Doesn't add up";
export const NOT_IN_FULL = 'Not reported in full';
export const TOO_FEW_REPORTED = 'Too few reported';
export const TOO_SMALL = 'Too small to say';
/** Under the year, where a number of that year is one that we doubt. */
export const UNUSUAL_NOTED = 'Unusual count noted';

/** The words that don't explain themselves. "No number", "Not asked" and "None to count" do. */
export const WORD_MEANINGS: ReadonlyArray<readonly [word: string, meaning: string]> = [
  [INCONSISTENT, 'the federal survey conflicts with other records, so we leave it out of rates and totals.'],
  [DOES_NOT_ADD_UP, "the counts behind this number can't all be right (such as more ballots rejected than sent back), so we don't show a rate."],
  [NOT_IN_FULL, 'the survey has only some of the counts that we need for this number.'],
  [TOO_FEW_REPORTED, `the offices with numbers we can use have less than ${percent(MIN_COVERAGE)} of the voters.`],
  [TOO_SMALL, 'the counts are too small for a rate to mean much.'],
  [UNUSUAL_NOTED, "we doubt a number behind that year, but can't prove it wrong; we still show the numbers."],
  [EAVS_SENTINEL_LABELS.not_available, 'the survey records “not available” here. It is not the same as zero.'],
  [EAVS_SENTINEL_LABELS.not_applicable, 'this question does not apply here. It is not the same as zero, or as no answer.'],
];
