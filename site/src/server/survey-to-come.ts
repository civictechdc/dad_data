import { electionDayOf, formatDay } from './law-status.js';

/** A federal election that has been held, whose numbers aren't out yet. */
export interface SurveyToCome {
  year: number;
  text: string;
  sources: Array<{ label: string; href: string }>;
  /** Whether the votes page already has its turnout. */
  hasTurnout?: boolean;
}

/** Its paragraph (a)(3) sets the date: June 30 of each odd-numbered year, for the two years before. */
const LAW = { label: 'The law that sets the date', href: 'https://www.govinfo.gov/link/uscode/52/20508' };
/** The federal agency's own schedule, where we have it. */
const SCHEDULES: Record<number, string> = { 2026: 'https://www.eac.gov/sites/default/files/2026-11/2026_EAVS_At_a_Glance_FINAL.pdf' };

/**
 * The federal election that has been held but isn't in our tables, because the federal survey reports on it half a year later.
 * Null once its numbers are here, and until the next election.
 */
export function surveyToCome(latestYear: number, today = new Date().toISOString().slice(0, 10)): SurveyToCome | null {
  if (!Number.isInteger(latestYear)) return null;
  const year = latestYear + 2;
  if (today <= electionDayOf(year)) return null;
  const due = `${year + 1}-06-30`;
  return {
    year,
    text: today <= due
      ? `Looking for the ${year} election? The federal survey’s numbers aren’t out yet. Its report is due by ${formatDay(due)}.`
      : `Looking for the ${year} election? The federal survey’s report was due by ${formatDay(due)}. Its numbers aren’t in our tables yet.`,
    sources: [LAW, ...(SCHEDULES[year] ? [{ label: `The survey’s schedule for ${year}`, href: SCHEDULES[year] }] : [])],
  };
}

/** The same election, for a list of years to choose from. */
export const yearToCome = (latestYear: number, today?: string): number | null => surveyToCome(latestYear, today)?.year ?? null;
