/**
 * Sentences on place pages. Two rest on short lists kept by hand: what a state's rule for fixing a mail ballot says, read in the law
 * itself, and which election offices nobody has asked about their number. Reads src/data, no network.
 */
import { cleanNumeric, formatPolicyRuleValue, hasBallotCuring, waitSource, type SurveyWait } from './analytics.js';
import { countOf, joinWords } from './narrative.js';
import { loadFixRules, loadOfficesNotAsked } from './sources.js';

interface FixRule {
  stateAbbr: string;
  year: number;
  sentence: string;
  label: string;
  source: string;
  url: string;
}

const FIX_RULES = loadFixRules() as FixRule[];
const NOT_ASKED = new Set((loadOfficesNotAsked() as { countyFips: string[] }).countyFips);

const readInLaw = (stateAbbr: string, year: number) => FIX_RULES.find((r) => r.stateAbbr === stateAbbr && r.year === year);

/** What the state's rule was, for a finding. Says "had to" only where someone read the law. */
export function fixRuleSentence(stateAbbr: string, stateName: string, year: number, rule: unknown, daysRaw: unknown): string {
  const read = readInLaw(stateAbbr, year);
  if (read) return `In ${year}, ${read.sentence}`;
  if (!hasBallotCuring(rule)) {
    return `In ${year}, ${stateName} had no statewide rule giving voters a chance to fix a problem with their ballot.`;
  }
  const days = cleanNumeric(daysRaw);
  const problem = String(rule) === 'cure_mismatch_only' ? "a signature that didn't match" : 'a ballot problem';
  return `In ${year}, ${stateName} had a statewide rule for telling voters about ${problem} and giving them ${days ? countOf(Math.round(days), 'day') : 'time'} to fix it.`;
}

/** The same rule in a few words, for the list of rules on a state or county page. */
export function fixRule(stateAbbr: string, year: number, rule: unknown, days: unknown): { label: string; value: string; source: string } {
  const read = readInLaw(stateAbbr, year);
  return {
    label: 'Fixing a mail ballot problem',
    value: read?.label ?? formatPolicyRuleValue(rule, days, 'mail_cure'),
    source: read?.source ?? 'State voting rules',
  };
}

/** Said on a finding whose county has not been asked about the number. */
export const notAskedYet = (fips: string): string[] =>
  NOT_ASKED.has(fips) ? ["How the county explains this number. We haven't asked its election office."] : [];

/** Says when a county's wait is really its state's average, next to the number as well as in the sentence. */
export function sayWhoseWait(
  line: { formattedValue: string; plainSentence: string },
  wait: SurveyWait | null | undefined,
  stateName: string,
): { formattedValue: string; plainSentence: string } {
  if (wait?.of !== 'state') return { formattedValue: line.formattedValue, plainSentence: `${line.plainSentence} ${waitSource(wait)}.` };
  return {
    formattedValue: `${line.formattedValue}, all of ${stateName}`,
    plainSentence: `This is ${stateName}’s average, because too few voters here answered: ${line.plainSentence[0]!.toLowerCase()}${line.plainSentence.slice(1)} ${waitSource(wait)}.`,
  };
}

/** Where everyone gets a ballot in the mail, a low share sent back is normal, not a sign that ballots went missing. */
export const sayEveryoneMailed = (sentence: string): string => `${sentence} Every voter here is mailed a ballot, so many go unused.`;

export { withArticle } from '../place-name.js';

/** Joins measure names. Some hold an "and" of their own, so those lists need semicolons. */
export const joinMeasures = (labels: string[]): string =>
  !labels.some((l) => l.includes(' and ')) || labels.length < 2 ? joinWords(labels) : labels.length === 2 ? labels.join('; ') : `${labels.slice(0, -1).join('; ')}; and ${labels.at(-1)}`;
