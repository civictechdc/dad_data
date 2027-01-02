/**
 * Misspelled words in a search. Entry points: spellingOf (which words the site has, and the closest one to a word it doesn't have)
 * and respell (a search with its wrong words put right). Pure, and safe in a browser. The words come from the search index.
 */
import { stem } from './search-words.js';

/** Shorter words have too many neighbors: "bus" is one letter from "but". */
const MIN_LETTERS = 4;
/** From this length on, two wrong letters still leave one clear word: "masachusets". */
const TWO_MISTAKES_FROM = 9;

/** Up to this length, another letter makes another word: "Plano" is not "plant". Letters can still be missing, added or swapped. */
const SHORT = 5;

const spelledWords = (text: string): string[] =>
  text
    .toLowerCase()
    .replace(/[\u2018\u2019]/g, "'")
    .replace(/'s?\b/g, ' ')
    .split(/[^a-z]+/)
    .filter(Boolean);

/** How many letters have to be added, dropped, changed or swapped with their neighbor. More than `max` counts as max + 1. */
export function mistakesBetween(a: string, b: string, max: number): number {
  if (Math.abs(a.length - b.length) > max) return max + 1;
  let before: number[] = [];
  let last = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const row = [i];
    for (let j = 1; j <= b.length; j++) {
      const changed = last[j - 1]! + Number(a[i - 1] !== b[j - 1]);
      const isSwap = i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1];
      row.push(Math.min(last[j]! + 1, row[j - 1]! + 1, changed, isSwap ? before[j - 2]! + 1 : Infinity));
    }
    if (Math.min(...row) > max) return max + 1;
    before = last;
    last = row;
  }
  return last[b.length]!;
}

/** Whether both have the same letters, in any order. */
const isSwapped = (a: string, b: string): boolean => [...a].sort().join('') === [...b].sort().join('');

export interface Spelling {
  /** Whether something on the site has this word, or one that starts with it. */
  isKnown: (word: string) => boolean;
  /** Whether that is a word worth putting in place of a wrong one. */
  isTelling: (word: string) => boolean;
  /** The closest telling word, null where none is close. Of two as close, the one that more entries have. */
  closest: (word: string) => string | null;
}

/**
 * `telling` has the texts whose words can take the place of a wrong one. `other` is the rest of what a search looks through, and
 * `filler` has words that are neither wrong nor take another's place.
 */
export function spellingOf(telling: readonly string[], other: readonly string[], filler: ReadonlySet<string>): Spelling {
  const counts = new Map<string, number>();
  for (const text of telling) {
    for (const w of new Set(spelledWords(text))) if (w.length >= MIN_LETTERS && !filler.has(w)) counts.set(w, (counts.get(w) ?? 0) + 1);
  }
  const words = [...new Set([...[...telling, ...other].flatMap(spelledWords), ...filler])];
  const knownStems = new Set(words.map(stem));
  const tellingStems = new Set([...counts.keys()].map(stem));
  const closest = (word: string): string | null => {
    if (word.length < MIN_LETTERS) return null;
    const max = word.length >= TWO_MISTAKES_FROM ? 2 : 1;
    let best: { word: string; mistakes: number; count: number } | null = null;
    for (const [candidate, count] of counts) {
      // Hardly anyone gets the first letter wrong, and "youth" is not "south".
      if (candidate[0] !== word[0] || candidate === word) continue;
      if (word.length <= SHORT && candidate.length === word.length && !isSwapped(word, candidate)) continue;
      const mistakes = mistakesBetween(word, candidate, max);
      if (mistakes > max) continue;
      if (!best || mistakes < best.mistakes || (mistakes === best.mistakes && count > best.count)) best = { word: candidate, mistakes, count };
    }
    return best?.word ?? null;
  };
  return {
    // "Rejecting" is no mistake where the site has "rejected", and neither is "philadel" for someone still typing.
    isKnown: (word) => knownStems.has(stem(word)) || words.some((w) => w.startsWith(word)),
    isTelling: (word) => tellingStems.has(stem(word)) || filler.has(word),
    closest,
  };
}

/** The search with its wrong words put right, and the words that were. Null where no word is wrong, or none has a close one. */
export function respell(query: string, isRight: (word: string) => boolean, closest: Spelling['closest']): { used: string; wrong: string[] } | null {
  const wrong: string[] = [];
  const used = query.replace(/[a-z]+(?:['\u2019][a-z]+)?/gi, (typed) => {
    const word = spelledWords(typed)[0] ?? '';
    const right = isRight(word) ? null : closest(word);
    if (!right) return typed;
    wrong.push(typed);
    return /^[A-Z]/.test(typed) ? right[0]!.toUpperCase() + right.slice(1) : right;
  });
  return wrong.length > 0 ? { used, wrong } : null;
}
