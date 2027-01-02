/**
 * The law behind a state's voting rule on one Election Day, with its link. Pure over the list of laws, no network.
 * Entry points: indexLaws, lawBehind.
 */
import { str } from './core-store.js';
import { electionDayOf, isIsoDay, lawEventSource, type LawEvent } from './law-status.js';
import type { LawEventSource } from '../safe-url.js';

/** Every law, the ones from before 2016 included, by state and rule ("NH:voter_id"), newest first. */
export type LawsByRule = ReadonlyMap<string, readonly LawEvent[]>;

export function indexLaws(events: readonly LawEvent[]): LawsByRule {
  const laws = new Map<string, LawEvent[]>();
  for (const e of events.filter((x) => isIsoDay(str(x.effective_date))).sort((a, b) => str(b.effective_date).localeCompare(str(a.effective_date)))) {
    const key = `${str(e.State_Abbr).toUpperCase()}:${str(e.policy)}`;
    laws.set(key, [...(laws.get(key) ?? []), e]);
  }
  return laws;
}

/**
 * The newest law that ran on that Election Day. Undefined where it gives another rule than the one the page shows, so that no
 * page sends its readers to a law that says something else.
 */
export function lawBehind(laws: LawsByRule, abbr: string, year: number, policy: string, rule: unknown): LawEventSource | undefined {
  const day = electionDayOf(year);
  const ran = (laws.get(`${abbr}:${policy}`) ?? []).filter((e) => str(e.effective_date) <= day && (!str(e.end_date) || str(e.end_date) > day));
  const law = ran.find((e) => str(e.effective_date) === str(ran[0]!.effective_date) && str(e.value) === str(rule));
  return law && lawEventSource(str(law.source_name), str(law.source_url));
}
