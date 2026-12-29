// One row for each lawsuit. The table of court cases joins several trackers, so one lawsuit can be in it
// more than once: from two trackers, or from the federal courts again when a judge reopens it.

import { formatCourtDetail } from './analytics.js';
import { str } from './core-store.js';

type Case = Record<string, any>;

/** Best first. The trackers name and describe a case for readers. The federal courts' own list holds codes. */
const FEEDS = ['democracy_docket', 'healthy_elections_2020', 'scdb_2026_01', 'fjc_idb_nos_441'];
const rank = (c: Case) => FEEDS.indexOf(str(c.source_feed)) + (FEEDS.includes(str(c.source_feed)) ? 0 : FEEDS.length + 1);

const OPEN_IN_2020 = /^open when last checked/i;

/** The court, office and docket number in a federal court row's id, such as "11:1:2501453". */
const federalDocket = (c: Case) => /^fjc_idb_441:(.+?:.+?:\d+):/.exec(str(c.case_uid))?.[1];

/** A tracker's federal docket number, "3:20-cv-08222-GMS", as the federal courts' list writes it: 2008222. */
function docketNumber(c: Case): string | undefined {
  const m = /^(?:\d+:)?(\d\d)-cv-0*(\d{1,5})\b/i.exec(str(c.docket_number));
  return m ? m[1]! + m[2]!.padStart(5, '0') : undefined;
}

const letters = (s: string) => s.replace(/^(THE|STATE OF)\s+/, '').replace(/^USA\b/, 'UNITED STATES OF AMERICA').replace(/[^A-Z]/g, '');

/** Words that many parties share, so that they don't tell two lawsuits apart. */
const COMMON = new Set(
  ('STATE STATES UNITED AMERICA COUNTY COUNTIES COUNTYS BOARD ELECTION ELECTIONS SECRETARY COMMISSION COMMISSIONERS DEMOCRATIC ' +
    'REPUBLICAN PARTY LEAGUE WOMEN VOTERS VOTER OFFICE REGISTRATION SUPERVISORS').split(' '),
);
const tellingWords = (s: string) => (s.match(/[A-Z]{4,}/g) ?? []).filter((w) => !COMMON.has(w));

/** Both sides of "Yazzie et al v. Hobbs, 3:20-cv-08222 (D. Ariz.)": YAZZIE and HOBBS. */
function sides(c: Case): [string, string] | null {
  const m = /^(.+?)\s+VS?\.?\s+(.+?)(?:,? NO\.|, \d|\(|$)/.exec((str(c.case_parties) || str(c.case_name)).toUpperCase());
  const [suing, sued] = m ? [m[1]!, m[2]!].map((x) => x.replace(/,?\s*\bET AL\b.*/, '').trim()) : [];
  return suing && sued ? [suing, sued] : null;
}

/** The federal courts cut long names short, so the shorter one has to begin the longer one. */
function sameName(a: string, b: string): boolean {
  const [x, y] = [letters(a), letters(b)];
  return Boolean(x && y) && (x.startsWith(y) || y.startsWith(x));
}

const alike = (a: string, b: string) => sameName(a, b) || tellingWords(a).some((w) => tellingWords(b).includes(w));

/** Whether two trackers mean one lawsuit, for cases filed in one state on one day. */
function sameParties(a: Case, b: Case): boolean {
  const [x, y] = [sides(a), sides(b)];
  if (!x || !y) return false;
  if (sameName(x[0], y[0]) && alike(x[1], y[1])) return true;
  // An appeal can turn the names around: "Robinson v. Ardoin" becomes "Ardoin v. Robinson".
  if (sameName(x[0], y[1]) && sameName(x[1], y[0])) return true;
  // The person sued changes when the office does, and the federal courts keep the first one.
  return Boolean(federalDocket(a) || federalDocket(b)) && sameName(x[0], y[0]) && tellingWords(x[0]).length > 0;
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

/** The federal courts' own list has room for 30 characters of each side, with ", ET AL" in them. */
const ROOM_FOR_A_NAME = 30;

/** A case's name as a page shows it, and a note where the courts' list may have cut it. */
export function shownName(c: Case): { name: string; note: string } {
  const filed = str(c.case_name);
  const mayBeCut = Boolean(federalDocket(c)) && filed.split(/\s+vs?\.?\s+/i).some((side) => side.length >= ROOM_FOR_A_NAME);
  return { name: filed.replace(/\s+,/g, ','), note: mayBeCut ? `The courts' list cuts names after ${ROOM_FOR_A_NAME} characters` : '' };
}

/** Maps a court case row into a chronological changeLog entry. */
export function courtChangeEvent(pc: Case): { date: string; category: 'court'; title: string; detail: string } {
  const { name, note } = shownName(pc);
  return {
    date: str(pc.date_filed) || `${pc.Year ?? ''}`,
    category: 'court',
    title: name,
    detail: [formatCourtDetail(pc.court_name, pc.status), note].filter(Boolean).join(' · '),
  };
}

export function oncePerLawsuit(all: Case[]): Case[] {
  // Court clerks file some suits over jobs or contracts under the code for voting.
  const cases = all.filter((c) => c.is_voting_rights_case !== false);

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

  // The surest match: the same court and docket number. The court's own list has the day it was filed.
  const byNumber = new Map<string, string[]>();
  for (const [docket, c] of byDocket) {
    const number = str(c.docket_number);
    byNumber.set(number, [...(byNumber.get(number) ?? []), docket]);
  }
  for (const [i, c] of [...rows.entries()].reverse()) {
    const docket = byNumber.get(docketNumber(c) ?? '')?.find((d) => {
      const court = str(byDocket.get(d)!.court_name);
      return court && (court === c.court_name || str(c.case_name).includes(`(${court})`));
    });
    if (!docket) continue;
    const federal = byDocket.get(docket)!;
    byDocket.set(docket, { ...merge(c, federal), court_name: federal.court_name, State_Abbr: federal.State_Abbr, Year: federal.Year, date_filed: federal.date_filed });
    rows.splice(i, 1);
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
