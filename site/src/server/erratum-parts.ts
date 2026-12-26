// The evidence for a known error often covers many places: one general sentence, then "Place (what was filed, what it
// conflicts with)" for each, separated by semicolons. This keeps the general part and the places a page is about.

export interface ErrorPlace {
  /** The survey's code for the office, or its name where it has none. */
  office: string;
  /** The office's name in the survey. */
  name: string;
}

interface Piece {
  text: string;
  /** What separates it from the next piece. */
  end: string;
}

/** Cuts a text at semicolons, colons and full stops that are not inside brackets. */
function pieces(text: string): Piece[] {
  const out: Piece[] = [];
  let [depth, start] = [0, 0];
  for (let i = 0; i < text.length; i++) {
    if (text[i] === '(') depth++;
    else if (text[i] === ')') depth = Math.max(0, depth - 1);
    else if (depth === 0 && /[;:.]/.test(text[i]!) && (i === text.length - 1 || text[i + 1] === ' ') && !/\b(St|Ste|Mt|No|vs|D\.C|U\.S)$/.test(text.slice(start, i))) {
      out.push({ text: text.slice(start, i).trim(), end: text[i]! });
      start = i + 1;
    }
  }
  const rest = text.slice(start).trim();
  if (rest) out.push({ text: rest, end: '.' });
  return out;
}

/** "Ellis County (14,029 ballots, 12,187 votes)": a name, then its numbers in brackets. */
const PLACE = /^(?:and )?([A-Z][^()]{0,90}) \((.*\d.*)\)$/s;

/** The words of a name that tell it from the others in its state. */
const nameWords = (name: string) =>
  name
    .toUpperCase()
    .replace(/ - .*$/, '')
    .replace(/\bSAINT\b/g, 'ST')
    .replace(/[^A-Z ]/g, '')
    .replace(/\b(COUNTY|PARISH|BOROUGH|OF|THE)\b/g, ' ')
    .trim()
    .replace(/ +/g, ' ');

/** The general part of an error's evidence, with the parts about these places. */
export function evidenceFor(evidence: string, year: number, stateAbbr: string, places: readonly ErrorPlace[]): string {
  const parts = pieces(evidence.replace(/\d+ places have this error, such as /g, '').replace(/ The corrections list names them all\./g, ''));
  const named = parts.map((p) => PLACE.exec(p.text));
  if (named.filter(Boolean).length < 2 && !/places have this error/.test(evidence)) return evidence;
  const codes = places.map((p) => `${year}|${stateAbbr}|${p.office}`);
  const names = new Set(places.map((p) => nameWords(p.name)));
  const kept = parts.flatMap((p, i) => {
    const match = named[i];
    if (match) {
      const code = /^\d{4}\|[A-Z]{2}\|\w+/.exec(match[2]!)?.[0];
      if (!(code ? codes.includes(code) : names.has(nameWords(match[1]!)))) return [];
    }
    return [{ ...p, isPlace: Boolean(match), opensList: Boolean(named[i + 1]) }];
  });
  return kept
    .map((p, i) => {
      // What closed a list, or opened one that has no place left, now ends the sentence.
      const endsHere = (p.isPlace || p.opensList) && !kept[i + 1]?.isPlace;
      return `${p.text}${endsHere ? '.' : p.end}`;
    })
    .join(' ');
}

/** Longer than this, a list of places hides what the error is. */
const LONG = 600;

/** An error's evidence for a list of errors: whole when it is short, and else without its places. The table has the whole text. */
export function evidenceInBrief(evidence: string): string {
  const general = evidence.length > LONG ? evidenceFor(evidence, 0, '', []) : evidence;
  return general.length < evidence.length ? `${general} The table of inconsistent numbers names each place, with its numbers.` : evidence;
}
