/**
 * What the words of a search mean. Entry points: readWords (which words say something), textOf and matchWords (whether a text
 * has them), rankByWords (which entries fit best), splitPlace (which words name a place). Pure, and safe in a browser.
 * The lists of filler words and of words that mean the same are in data/search_words.json.
 */
import lists from '../data/search_words.json' with { type: 'json' };

/** The part of a word that "rejected", "rejection" and "rejects" share. Both the search and the text go through it. */
export function stem(word: string): string {
  const w = word.replace(/'s?$/, '');
  if (w.length <= 3 || /\d/.test(w)) return w;
  if (w.endsWith('ies')) return `${w.slice(0, -3)}y`;
  const one = w.replace(/(?<!s)s$/, '');
  // "Rejection" goes with "rejected". Shorter words, such as "station", are left alone.
  const cut = one.length >= 8 && /[st]ion$/.test(one) ? one.slice(0, -3) : one.replace(/(?:e?ment|ing|ed|e)$/, '');
  return cut.length >= 3 ? cut : one;
}

const wordsIn = (text: string): string[] =>
  text
    .toLowerCase()
    .replace(/[\u2018\u2019]/g, "'")
    // "non-citizens" is one word, and not about citizens.
    .replace(/\bnon[\s-]+(?=[a-z])/g, 'non')
    .split(/[^a-z0-9']+/)
    .filter(Boolean);

const stems = (text: string): string => wordsIn(text).map(stem).join(' ');

/** A text, ready to be searched. */
export const textOf = (text: string): string => ` ${stems(text)} `;

export const FILLER: ReadonlySet<string> = new Set(lists.filler);
/** Words that say something, but that nothing here has. They are one letter from one that something has, such as Champaign. */
export const NO_MISTAKE: readonly string[] = lists.noMistake;
/** The words of the other lists, for telling a misspelled one. */
export const LISTED_WORDS = [...lists.common, ...lists.same.flat(), ...lists.ownVote].join(' ');
const FILLER_STEMS = new Set(lists.filler.map(stem));
const COMMON = new Set(lists.common.map(stem));
const SAME = new Map<string, string[]>();
for (const group of lists.same) {
  const all = [...new Set(group.map(stems))];
  for (const one of all) SAME.set(one, [...new Set([...(SAME.get(one) ?? []), ...all.filter((s) => s !== one)])]);
}

export interface SearchWord {
  word: string;
  /** Other words for the same thing. */
  same: string[];
  /** "Vote" is on nearly every page. It helps to rank an entry but doesn't rule one out. */
  isCommon: boolean;
  /** Most pages name a few years, often without giving numbers for all of them. */
  isYear: boolean;
}

const asSearchWords = (words: readonly string[]): SearchWord[] =>
  [...new Set(words)].map((word) => ({
    word,
    same: SAME.get(word) ?? [],
    isCommon: COMMON.has(word),
    isYear: /^(?:19|20)\d\d$/.test(word),
  }));

/** The words of a search that say something. Words that mean one thing together, such as "post office", stay together. */
export function readWords(query: string): SearchWord[] {
  const all = wordsIn(query);
  const found: string[] = [];
  for (let i = 0; i < all.length; i++) {
    const size = [4, 3, 2].find((n) => i + n <= all.length && SAME.has(all.slice(i, i + n).map(stem).join(' ')));
    if (size) found.push(all.slice(i, i + size).map(stem).join(' '));
    else if (!FILLER.has(all[i]!)) found.push(stem(all[i]!));
    i += (size ?? 1) - 1;
  }
  return asSearchWords(found);
}

/** Whether someone asks how to vote themselves, which this site can't answer. */
const OWN_VOTE = lists.ownVote.map((phrase) => textOf(phrase));
export const asksAboutOwnVote = (query: string): boolean => OWN_VOTE.some((phrase) => textOf(query).includes(phrase));

/** Short words have to match in full: "dead" is not "deadline". Longer ones can be the start of a word. */
const has = (text: string, word: string): boolean => text.includes(word.length >= 5 ? ` ${word}` : ` ${word} `);

/** How well a text fits one word: 1 for the word itself, less for another word for it, 0 if it has neither. */
const fit = (text: string, w: SearchWord): number => (has(text, w.word) ? 1 : w.same.some((s) => has(text, s)) ? 0.8 : 0);

const required = (words: readonly SearchWord[]): readonly SearchWord[] => {
  const telling = words.filter((w) => !w.isCommon && !w.isYear);
  const common = words.filter((w) => !w.isYear);
  return telling.length > 0 ? telling : common.length > 0 ? common : words;
};

/** Whether a text has every word that matters. */
export const matchWords = (text: string, words: readonly SearchWord[]): boolean =>
  words.length > 0 && required(words).every((w) => fit(text, w) > 0);

export interface Ranked<T> {
  item: T;
  score: number;
  /** It has every word that matters. */
  isFull: boolean;
  /** One of its names has at least one of them. */
  isNamed: boolean;
}

const COMMON_WEIGHT = 0.25;
const TITLE_WEIGHT = 3;
/** Of the words' weight, what an entry has to have where none has all of them. */
const MIN_PART = 0.3;

/** The share of a title's own words that the search has, so that "Drop boxes" comes before a long title that mentions them. */
function titleShare(title: string, words: readonly SearchWord[]): number {
  const own = title.trim().split(' ').filter((w) => !FILLER_STEMS.has(w));
  return own.length === 0 ? 0 : Math.min(1, words.filter((w) => fit(title, w) > 0).length / own.length);
}

export interface Rankable<T> {
  item: T;
  /** Its names. The one that fits best counts. */
  titles: readonly string[];
  text: string;
  /** Above 1 for an overview, which comes before its parts. */
  boost?: number;
}

/**
 * The entries that fit, best first. A word in the title counts more than one in the text, and a word that few entries have counts
 * more than one that many have. If no entry has every word that matters, these are the ones with much of their weight.
 */
export function rankByWords<T>(items: ReadonlyArray<Rankable<T>>, words: readonly SearchWord[]): Ranked<T>[] {
  if (words.length === 0 || items.length === 0) return [];
  const ready = items.map((i) => ({ item: i.item, titles: i.titles.map(textOf), text: textOf([...i.titles, i.text].join(' · ')), boost: i.boost ?? 1 }));
  const weighed = words.map((w) => {
    const found = ready.filter((i) => fit(i.text, w) > 0).length;
    return { w, weight: (w.isCommon || w.isYear ? COMMON_WEIGHT : 1) * Math.log(1 + ready.length / Math.max(found, 0.5)) };
  });
  const whole = weighed.reduce((sum, { weight }) => sum + weight, 0);
  const needed = new Set(required(words));
  const ranked = ready.map((i) => {
    const scoreOf = (text: string) => weighed.reduce((sum, { w, weight }) => sum + weight * fit(text, w), 0);
    const inTitle = Math.max(...i.titles.map((t) => scoreOf(t) * (1 + titleShare(t, words))));
    const found = weighed.filter(({ w }) => fit(i.text, w) > 0);
    return {
      item: i.item,
      score: i.boost * (TITLE_WEIGHT * inTitle + scoreOf(i.text)),
      isFull: [...needed].every((w) => found.some((f) => f.w === w)),
      isNamed: [...needed].some((w) => i.titles.some((t) => fit(t, w) > 0)),
      covered: found.reduce((sum, { weight }) => sum + weight, 0),
    };
  });
  const full = ranked.filter((r) => r.isFull);
  const kept = full.length > 0 ? full : ranked.filter((r) => r.covered >= whole * MIN_PART);
  return kept.sort((a, b) => b.score - a.score).map(({ covered: _covered, ...r }) => r);
}

/** State codes that are also everyday words, so "voter id" isn't about Idaho. */
const CODES_THAT_ARE_WORDS = new Set(['al', 'as', 'de', 'hi', 'id', 'in', 'la', 'ma', 'me', 'oh', 'ok', 'or']);

/** Longest name of a place, in words: "prince george's county maryland". */
const MAX_PLACE_WORDS = 6;

/**
 * Splits "wait times in georgia" into the place and the rest. `isPlace` says whether a run of words names a place. The longest run
 * wins, so West Virginia isn't Virginia. Null where no run does, or where nothing is left that says more than the place.
 */
export function splitPlace(query: string, isPlace: (name: string) => boolean): { place: string; rest: string } | null {
  const words = query
    .replace(/[\u2018\u2019]/g, "'")
    .replace(/[.?!]/g, '')
    .split(/[\s,]+/)
    .filter(Boolean)
    .slice(0, 20);
  const isAllCaps = words.length > 1 && query === query.toUpperCase();
  for (let size = Math.min(words.length - 1, MAX_PLACE_WORDS); size >= 1; size--) {
    for (let start = words.length - size; start >= 0; start--) {
      const place = words.slice(start, start + size).join(' ');
      if (size === 1 && CODES_THAT_ARE_WORDS.has(place.toLowerCase()) && (isAllCaps || place !== place.toUpperCase() || place === 'ID')) continue;
      const rest = [...words.slice(0, start), ...words.slice(start + size)].join(' ');
      if (wordsIn(rest).every((w) => FILLER.has(w)) || !isPlace(place)) continue;
      return { place, rest };
    }
  }
  return null;
}
