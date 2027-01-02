/**
 * The law behind a state's voting rule on one Election Day, with its link. Pure over the list of laws, no network.
 * Entry points: indexLaws, indexLawHistory, lawBehind.
 */
import { boolVal, sortEventsNewestFirst, str } from './analytics.js';
import { electionDayOf, isIsoDay, isRuleChange, lawEventSource, rulesNoLongerInForce, type LawEvent } from './law-status.js';
import type { LawEventSource } from '../safe-url.js';

/** Every law, the ones from before 2016 included, by state and rule ("NH:voter_id"), newest first (temporary overlays first on ties). */
export type LawsByRule = ReadonlyMap<string, readonly LawEvent[]>;

export function indexLaws(events: readonly LawEvent[]): LawsByRule {
  const laws = new Map<string, LawEvent[]>();
  const sorted = events
    .filter((x) => isIsoDay(str(x.effective_date)))
    .sort(
      (a, b) =>
        str(b.effective_date).localeCompare(str(a.effective_date)) ||
        Number(boolVal(b.is_temporary) === true) - Number(boolVal(a.is_temporary) === true),
    );
  for (const e of sorted) {
    const key = `${str(e.State_Abbr).toUpperCase()}:${str(e.policy)}`;
    laws.set(key, [...(laws.get(key) ?? []), e]);
  }
  return laws;
}

/** Bundles the full law index, post-2016 change list, and ended-rule map from raw law events. */
export const indexLawHistory = (events: Array<Record<string, any>>) => ({
  lawsByRule: indexLaws(events),
  lawEvents: sortEventsNewestFirst(events.filter(isRuleChange), (e) => str(e.effective_date)),
  endedRules: rulesNoLongerInForce(events),
});

/**
 * The newest law that ran on that Election Day (preferring an active temporary overlay on the same effective date).
 * Undefined where it gives another rule than the one the page shows, so no page sends readers to a law that says something else.
 */
export function lawBehind(laws: LawsByRule, abbr: string, year: number, policy: string, rule: unknown): LawEventSource | undefined {
  const day = electionDayOf(year);
  const target = abbr.toUpperCase();
  const ran = (laws.get(`${target}:${policy}`) ?? []).filter((e) => {
    const end = str(e.end_date);
    return str(e.effective_date) <= day && (!end || (isIsoDay(end) && end > day));
  });
  if (ran.length === 0) return undefined;
  const newestDay = str(ran[0]!.effective_date);
  const newestTemp = boolVal(ran[0]!.is_temporary) === true;
  const law = ran.find(
    (e) =>
      str(e.effective_date) === newestDay &&
      (boolVal(e.is_temporary) === true) === newestTemp &&
      str(e.value) === str(rule),
  );
  return law && lawEventSource(str(law.source_name), str(law.source_url));
}
