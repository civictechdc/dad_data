// One row for each lawsuit. The table of court cases joins several trackers, so one lawsuit can be in it
// more than once: from two trackers, or from the federal courts again when a judge reopens it.

import { str } from './core-store.js';

type Case = Record<string, any>;

/** Best first. The trackers name and describe a case for readers. The federal courts' own list holds codes. */
const FEEDS = ['democracy_docket', 'healthy_elections_2020', 'scdb_2026_01', 'fjc_idb_nos_441'];
const rank = (c: Case) => FEEDS.indexOf(str(c.source_feed)) + (FEEDS.includes(str(c.source_feed)) ? 0 : FEEDS.length + 1);

const OPEN_IN_2020 = /^open when last checked/i;

/** The court, office and docket number in a federal court row's id, such as "11:1:2501453". */
const federalDocket = (c: Case) => /^fjc_idb_441:(.+?:.+?:\d+):/.exec(str(c.case_uid))?.[1];

const letters = (s: string) => s.toUpperCase().replace(/\bET AL\b.*/, '').replace(/[^A-Z]/g, '');

/** Both sides of "Yazzie et al v. Hobbs, 3:20-cv-08222 (D. Ariz.)" as plain letters: YAZZIE and HOBBS. */
function sides(c: Case): [string, string] | null {
  const m = /^(.+?)\s+vs?\.?\s+(.+?)(?:,|\(|$)/i.exec(str(c.case_parties) || str(c.case_name));
  const pair = m ? ([letters(m[1]!), letters(m[2]!)] as [string, string]) : null;
  return pair && pair[0] && pair[1] ? pair : null;
}

/** The federal courts cut long names short, so the shorter one has to begin the longer one. */
const sameName = (a: string, b: string) => a.startsWith(b) || b.startsWith(a);

function sameParties(a: Case, b: Case): boolean {
  const [x, y] = [sides(a), sides(b)];
  return !!x && !!y && sameName(x[0], y[0]) && sameName(x[1], y[1]);
}

const filed = (c: Case) => str(c.date_filed).slice(0, 10);

/** Two reports of one lawsuit as one: the clearest name, the court when only one report has it, the newest status. */
function merge(a: Case, b: Case): Case {
  const [best, other] = rank(a) <= rank(b) ? [a, b] : [b, a];
  return {
    ...best,
    court_name: best.court_name || other.court_name,
    status: OPEN_IN_2020.test(str(best.status)) ? other.status : best.status,
  };
}

export function oncePerLawsuit(cases: Case[]): Case[] {
  // A reopened case keeps the day it was first filed and the status it has now.
  const byDocket = new Map<string, Case>();
  const rows: Case[] = [];
  for (const c of cases) {
    const docket = federalDocket(c);
    const seen = docket ? byDocket.get(docket) : undefined;
    if (!docket) rows.push(c);
    else if (!seen) byDocket.set(docket, c);
    else {
      const lastFiled = (x: Case) => str(x.case_uid).split(':')[4] ?? '';
      const [first, last] = lastFiled(seen) <= lastFiled(c) ? [seen, c] : [c, seen];
      byDocket.set(docket, { ...last, Year: first.Year, date_filed: first.date_filed });
    }
  }
  rows.push(...byDocket.values());

  const byDay = new Map<string, Case[]>();
  const undated: Case[] = [];
  for (const c of rows) {
    if (!filed(c)) {
      undated.push(c);
      continue;
    }
    const key = `${str(c.State_Abbr).toUpperCase()}:${filed(c)}`;
    const day = byDay.get(key) ?? [];
    const twin = day.findIndex((d) => d.source_feed !== c.source_feed && sameParties(d, c));
    if (twin >= 0) day[twin] = merge(day[twin]!, c);
    else day.push(c);
    byDay.set(key, day);
  }
  return [...[...byDay.values()].flat(), ...undated];
}
