// What the findings share: the method's cut-offs, their labels and links, and the page that each belongs to.

import { computeQuantiles } from './analytics.js';
import { QUESTION_BY_SLUG } from './questions.js';
import { questionPath, TOPIC_BY_SLUG, topicOfQuestion, type TopicMeta } from './topics.js';
import type { CheckItem, FindingDetail } from './types.js';

/**
 * The method's cut-offs, in one place. Sentences that mention a cut-off read it from here.
 */
export const FINDING_RULES = {
  /** Earlier elections of the same kind (presidential or midterm) used as a place's own past. */
  historyElections: 4,
  /** With fewer earlier elections than this, we can't say what is usual for a place. */
  minPastElections: 2,
  /** Elections drawn on a pattern chart. */
  patternElections: 5,
  /** How far above similar counties a place must be, in robust standard deviations. */
  unusualSpread: 1.5,
  /** A change smaller than this share of the earlier value counts as "about the same". */
  sameAsBefore: 0.15,
  /** Two records of one number that differ by less than this share of it are nearly the same. */
  nearlyTheSame: 0.05,
  /** A median gap between two groups of states smaller than this counts as no gap. */
  groupTolerance: 0.0025,
  /** A year is charted only if at least this share of places reported the measure. */
  minYearCoverage: 0.5,
  /** Offices that answered less than this share of the survey can't have a finding. */
  minReportingScore: 0.75,
  /** Most places named per question, from different states. */
  maxPlacesPerQuestion: 2,
  /** A pattern is shown only when at least this many checks agree. */
  minPatternChecks: 2,
  /** A pattern was there before if it shows in at least this share of the earlier elections. */
  mostYears: 2 / 3,
  /** Overlap needed before two machine inventories count as naming the same places. */
  inventoryOverlap: 0.8,
} as const;

/** How big a county's numbers must be before it can be a finding, and what counts as unusual. */
export const PLACE_LIMITS = {
  /** Counts are mail ballots sent back. */
  mail_rejection_rate: { minBase: 5000, minEvents: 250, minBaseForPeers: 500, maxPlausible: 0.35, minGap: 0.01 },
  /** Counts are registered voters. */
  purge_rate: { minBase: 25_000, minEvents: 1500, minBaseForPeers: 5000, maxPlausible: 0.45, minGap: 0.02 },
  /** Counts are votes cast. The rate is per 1,000 votes. */
  provisional_rejection_per_1k: { minBase: 20_000, minEvents: 100, minBaseForPeers: 5000, maxPlausible: 150, minGap: 1.5 },
  /** Counts are Election Day polling places. Events are people who voted at them that day. */
  voters_per_polling_place: { minBase: 10, minEvents: 20_000, minBaseForPeers: 3, maxPlausible: 10_000, minGap: 200 },
} as const;

export const KIND_LABEL = { place: 'One place stands out', pattern: 'Seen across states' } as const;

export const ELECTION_OFFICE_LINK = {
  label: 'Find your election office',
  href: 'https://www.usa.gov/state-election-office',
};

/** The page a finding belongs to: one of the older question pages, or a topic. */
export function pageOf(slug: string): { slug: string; title: string; shortDesc: string; path: string; topic: TopicMeta } {
  const question = QUESTION_BY_SLUG[slug];
  if (question) return { ...question, path: questionPath(slug), topic: topicOfQuestion(slug) };
  const topic = TOPIC_BY_SLUG[slug];
  if (!topic) throw new Error(`No page called "${slug}"`);
  return { slug, title: topic.title, shortDesc: topic.shortDesc, path: `/topics/${slug}`, topic };
}

export const isPresent = (v: number | null): v is number => v !== null;
export const median = (vals: Array<number | null>): number | null => computeQuantiles(vals)?.median ?? null;

/** Said once on the page of a finding whose number no other record gives. */
export const NO_SECOND_SOURCE = 'We have no second source for the number itself.';

/** The same explanation on every finding page. */
export const CHECKS_GLOSSARY = {
  term: 'Comparisons',
  plain:
    'We compare the number with other places, other years or other records, and count the ones where it stands out. Many use the same federal survey, so they cannot rule out a mistake in what an office reported.',
};

/** Marks a check that uses a record other than the one the headline comes from. */
export const fromAnotherRecord = (check: CheckItem): CheckItem => ({ ...check, outside: true });

/** The counts shown with a finding. Only its checks are counted, never what the headline itself is based on. */
export function countChecks(checks: CheckItem[]): Pick<FindingDetail, 'checksAgree' | 'checksTotal' | 'checksNoData' | 'outsideAgree'> {
  const agreeing = checks.filter((c) => c.agrees);
  return {
    checksAgree: agreeing.length,
    checksTotal: checks.length,
    checksNoData: checks.filter((c) => c.verdict === 'no_data').length,
    outsideAgree: agreeing.filter((c) => c.outside).length,
  };
}
