// Search over a small index: names of places, topics, findings, questions, measures and tables, and what the pages say.
// The index is one small file, so the static site can search without the full data.

import { expandSearchQuery, JARGON_WORDS } from './analytics.js';
import { checksWords } from '../checks-words.js';
import { MEASURE_SPECS } from './measure-specs.js';
import { formatVcuAdminGrain, STATE_ABBR_BY_NAME, STATE_NAME_BY_ABBR, townPath } from '../places.js';
import { respell, spellingOf, type Spelling } from './search-spelling.js';
import { asksAboutOwnVote, FILLER, LISTED_WORDS, matchWords, NO_MISTAKE, rankByWords, readWords, splitPlace, textOf, type Ranked } from './search-words.js';
import { ELECTION_OFFICE_LINK, LAYER_LABELS, safeQuestionPath, safeTopicOfQuestion, type LayerKey } from './topics.js';
import type { FindingCardSummary, QuestionOverview, SearchResponse } from './types.js';

export interface SearchIndex {
  yearSpan: string;
  states: Array<{ name: string; abbr: string }>;
  counties: Array<{ name: string; stateAbbr: string; fips: string; voters?: number | null }>;
  vcus?: Array<{
    name: string;
    base: string;
    surveyName?: string;
    stateAbbr: string;
    geoId: string;
    grain: string | null;
    parentCounty: string | null;
    isMultiCounty: boolean;
    voters: number | null;
  }>;
  districts?: Array<{ code: string; stateAbbr: string; name: string; path: string }>;
  topics?: Array<{ slug: string; name: string; title: string; shortDesc: string; sources: string; path: string }>;
  /** What the pages say, under their own headings. `from` is the page. `words` and `names` help to find it but aren't shown. */
  answers?: Array<{ title: string; from: string; text: string; words?: string; names?: string[]; to: string; onStatePage?: { section: string; texts: Record<string, string> } }>;
  findings: Array<{ card: FindingCardSummary; text: string }>;
  questions: QuestionOverview[];
  datasets: Array<{ alias: string; name: string; layer: string; rows: number; description: string }>;
}

/** Most cities have no election office of their own, so a city's name finds counties and towns that share it. */
export const CITY_BY_ZIP = 'Found by name. For a city, use its ZIP code.';

/** Registered voters from which a town that is alone with its name is taken to be the one meant. */
const MIN_CITY_VOTERS = 25_000;

/** Registered voters from which a county or city is known by its bare name, as in "philadelphia wait times". */
const MIN_KNOWN_VOTERS = 100_000;
const MAX_ANSWERS = 8;
/** A topic page is the overview, so it comes before one of its charts that fits as well. */
const TOPIC_BOOST = 1.25;
/** An answer with less than this share of the best one's score is about something else. */
const MIN_ANSWER_SHARE = 0.4;

const COUNTY_SUFFIX_RE =
  /\s+(?:county|parish|borough|census area|municipality|city and borough|planning region|municipio|island|district|city)$/i;
const STATE_NAMES_DESC = Object.keys(STATE_ABBR_BY_NAME).sort((a, b) => b.length - a.length);
const STATE_NAME_PATTERN = STATE_NAMES_DESC.map((n) => n.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|');
const DISTRICT_CODE_GROUP = '(at[\\s-]+large|al|\\d{1,2}(?:st|nd|rd|th)?)';
const DISTRICT_PREFIX_GROUP = "(?:(?:'s)?[\\s/-]+(?:(?:congressional\\s+)?district|cd)[\\s/-]*|(?:'s)?[\\s/-]+)";
const DISTRICT_SUFFIX_GROUP = '(?:\\s+(?:congressional\\s+)?district)?';
// Compact form accepts digits only so words like "oral", "coal", "deal", and "meal" never match `al`.
const COMPACT_ABBR_DISTRICT_RE = /^([a-z]{2})(\d{1,2})(?:st|nd|rd|th)?$/i;
const ABBR_DISTRICT_RE = new RegExp(`^([a-z]{2})${DISTRICT_PREFIX_GROUP}${DISTRICT_CODE_GROUP}${DISTRICT_SUFFIX_GROUP}$`, 'i');
const NAME_DISTRICT_RE = new RegExp(`^(${STATE_NAME_PATTERN})${DISTRICT_PREFIX_GROUP}${DISTRICT_CODE_GROUP}${DISTRICT_SUFFIX_GROUP}$`, 'i');
const STATE_ABBR_BY_LOWER_NAME = new Map(Object.entries(STATE_ABBR_BY_NAME).map(([name, abbr]) => [name.toLowerCase(), abbr]));

function normalizeExact(s: string): string {
  return s
    .trim()
    .replace(/[\u2018\u2019]/g, "'")
    .toLowerCase()
    .replace(/[.?]/g, '')
    .replace(/,/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function countyBaseName(name: string): string {
  return normalizeExact(name).replace(COUNTY_SUFFIX_RE, '').trim();
}

function normalizeDistrictCode(raw: string): string {
  const lower = raw.toLowerCase().replace(/[\s-]+/g, '-');
  if (lower === 'al' || lower === 'at-large') return 'at-large';
  const num = Number(lower.replace(/(?:st|nd|rd|th)$/, ''));
  return num === 0 || num === 98 ? 'at-large' : String(num);
}

function numericDistrictCode(code: string): number {
  return /^\d+$/.test(code) ? Number(code) : 0;
}

/** Parses congressional district queries (e.g. "CA-12", "Ohio's 1st", "AK at large") into `{ stateAbbr, code }`. */
export function parseDistrictQuery(rawQuery: string): { stateAbbr: string; code: string } | null {
  const norm = rawQuery
    .trim()
    .replace(/\u2019/g, "'")
    .replace(/\./g, '')
    .replace(/,/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  if (!norm) return null;

  const compact = COMPACT_ABBR_DISTRICT_RE.exec(norm);
  if (compact) {
    const abbr = compact[1]!.toUpperCase();
    if (STATE_NAME_BY_ABBR.has(abbr)) {
      return { stateAbbr: abbr, code: normalizeDistrictCode(compact[2]!) };
    }
  }

  const abbrMatch = ABBR_DISTRICT_RE.exec(norm);
  if (abbrMatch) {
    const abbr = abbrMatch[1]!.toUpperCase();
    if (STATE_NAME_BY_ABBR.has(abbr)) {
      return { stateAbbr: abbr, code: normalizeDistrictCode(abbrMatch[2]!) };
    }
  }

  const nameMatch = NAME_DISTRICT_RE.exec(norm);
  if (nameMatch) {
    const abbr = STATE_ABBR_BY_LOWER_NAME.get(nameMatch[1]!.toLowerCase());
    if (abbr) {
      return { stateAbbr: abbr, code: normalizeDistrictCode(nameMatch[2]!) };
    }
  }

  return null;
}

interface PlaceNames {
  /** Names that can only mean a place: a state, "Harris County", "Austin TX". */
  sure: ReadonlySet<string>;
  /** Bare names, such as "Orange" or "Early", with the most voters that a place of that name has. */
  bare: ReadonlyMap<string, number>;
  /** The words of the headings. A bare name that is one of them is taken as that word. */
  headings: string;
}
const PLACE_NAMES = new WeakMap<SearchIndex, PlaceNames>();

function placeNamesOf(index: SearchIndex): PlaceNames {
  const known = PLACE_NAMES.get(index);
  if (known) return known;
  const sure = new Set(index.states.flatMap((s) => [normalizeExact(s.name), s.abbr.toLowerCase()]));
  const bare = new Map<string, number>();
  const add = (full: string, base: string, abbr: string, voters: number | null | undefined) => {
    const state = normalizeExact(STATE_NAME_BY_ABBR.get(abbr.toUpperCase()) ?? '');
    if (full !== base) sure.add(full);
    for (const name of [full, base]) for (const st of [abbr.toLowerCase(), state]) if (name && st) sure.add(`${name} ${st}`);
    bare.set(base, Math.max(bare.get(base) ?? 0, voters ?? 0));
  };
  for (const c of index.counties) add(normalizeExact(c.name), countyBaseName(c.name), c.stateAbbr, c.voters);
  for (const v of index.vcus ?? []) add(normalizeExact(v.surveyName ?? v.name), normalizeExact(v.base), v.stateAbbr, v.voters);
  const headings = textOf(
    [
      ...(index.topics ?? []).flatMap((t) => [t.name, t.title, t.shortDesc]),
      ...(index.answers ?? []).map((a) => a.title),
      ...Object.values(MEASURE_SPECS).map((m) => m.label),
    ].join(' '),
  );
  const names = { sure, bare, headings };
  PLACE_NAMES.set(index, names);
  return names;
}

/** "Wait times in Georgia" is about a place and a subject. Null for a search that is only a place, or has none. */
function placeAndSubject(index: SearchIndex, query: string): { place: string; rest: string } | null {
  const names = placeNamesOf(index);
  const whole = normalizeExact(query);
  if (names.sure.has(whole) || names.bare.has(whole)) return null;
  return splitPlace(query, (name) => {
    const n = normalizeExact(name);
    if (names.sure.has(n)) return true;
    return (names.bare.get(n) ?? 0) >= MIN_KNOWN_VOTERS && !matchWords(names.headings, readWords(n));
  });
}

const SPELLINGS = new WeakMap<SearchIndex, Spelling>();

/** A wrong word is put right to one of the pages, the measures, the states, or the counties and cities that many know by name. */
function spellingOfIndex(index: SearchIndex): Spelling {
  const ready = SPELLINGS.get(index);
  if (ready) return ready;
  const vcus = index.vcus ?? [];
  const known = [...index.counties.map((c) => ({ name: countyBaseName(c.name), voters: c.voters })), ...vcus.map((v) => ({ name: v.base, voters: v.voters }))].filter(
    (p) => (p.voters ?? 0) >= MIN_KNOWN_VOTERS,
  );
  const spelling = spellingOf(
    [
      LISTED_WORDS,
      JARGON_WORDS,
      'county',
      ...index.states.map((s) => s.name),
      ...known.map((p) => p.name),
      ...(index.topics ?? []).map((t) => `${t.name} ${t.title} ${t.shortDesc}`),
      ...(index.answers ?? []).map((a) => `${a.title} ${(a.names ?? []).join(' ')} ${a.text} ${a.words ?? ''}`),
      ...index.questions.map((q) => `${q.title} ${q.shortDesc}`),
      ...Object.values(MEASURE_SPECS).map((m) => `${m.label} ${m.description}`),
    ],
    [
      ...index.counties.map((c) => c.name),
      ...vcus.map((v) => `${v.surveyName ?? v.name} ${v.base}`),
      ...(index.topics ?? []).map((t) => t.sources),
      ...index.findings.map((f) => f.text),
      ...index.questions.map((q) => q.sourceLabel),
      ...index.datasets.map((d) => `${d.alias} ${d.name} ${d.description}`),
    ],
    // In "Fulton conty", that word is part of the place's name.
    new Set([...FILLER, ...NO_MISTAKE].filter((w) => w !== 'county')),
  );
  SPELLINGS.set(index, spelling);
  return spelling;
}

/**
 * A word that nothing here has is taken as the closest one that something has, and the answer says so. A search that finds nothing
 * is read once more with the words that only a small place or a table has: "Los Angelos", where a town is called Angelo.
 */
export function searchIndex(index: SearchIndex, rawQuery: string): SearchResponse {
  const typed = rawQuery.trim();
  const { isKnown, isTelling, closest } = spellingOfIndex(index);
  const answerTo = (isRight: (word: string) => boolean): SearchResponse | null => {
    const spelling = respell(typed, isRight, closest);
    const found = spelling && searchAsTyped(index, spelling.used);
    return found && found.totalCount > 0 && !found.wordsNote ? { ...found, query: typed, spelling } : null;
  };
  const respelled = answerTo(isKnown);
  if (respelled) return respelled;
  const asTyped = searchAsTyped(index, rawQuery);
  return asTyped.totalCount > 0 ? asTyped : (answerTo(isTelling) ?? asTyped);
}

function searchAsTyped(index: SearchIndex, rawQuery: string): SearchResponse {
  const query = rawQuery.trim();
  const parsedDistrict = parseDistrictQuery(query);
  const split = query && !parsedDistrict ? placeAndSubject(index, query) : null;
  const subject = split?.rest ?? query;
  const words = readWords(subject);
  const { jargon: rawJargon } = expandSearchQuery(subject);
  const subjectLower = subject.replace(/[\u2018\u2019]/g, "'").toLowerCase();
  const subjectNorm = normalizeExact(subject);
  // The words that places are matched with. Without a subject beside it, that is the whole search.
  const placeQuery = split?.place ?? query;
  const qLower = placeQuery.replace(/[\u2018\u2019]/g, "'").toLowerCase();
  const qNorm = normalizeExact(placeQuery);
  const rawTokens = qLower.split(/[^a-z0-9]+/).filter((t) => t.length >= 2);

  if (!query) {
    const validQuestions = index.questions.filter((q) => safeQuestionPath(q.slug) !== null);
    const questionPaths = new Set(
      validQuestions.flatMap((q) => {
        const p = safeQuestionPath(q.slug);
        return p ? [p] : [];
      }),
    );
    const topics = (index.topics ?? [])
      .filter((t) => !questionPaths.has(t.path))
      .map((t) => ({
        slug: t.slug,
        name: t.name,
        title: t.title,
        shortDesc: t.shortDesc,
        sources: t.sources,
        to: t.path,
      }));
    return {
      query: '',
      jargonNote: null,
      bestMatch: null,
      groups: {
        places: index.states
          .slice(0, 8)
          .map((s) => ({
            title: s.name,
            subtitle: `State overview · ${s.abbr}`,
            to: `/places/${s.abbr.toLowerCase()}`,
            badge: 'State',
          })),
        topics,
        findings: index.findings.slice(0, 4).map((f) => f.card),
        questions: validQuestions,
        measures: Object.values(MEASURE_SPECS).slice(0, 6).map((m) => ({
          key: m.key,
          title: m.label,
          subtitle: m.description,
          to: `/explore?measure=${m.key}`,
          officialCode: m.eavsItems,
        })),
        datasets: [],
      },
      totalCount: 0,
    };
  }

  // Parsed congressional district queries fail closed when invalid (e.g. CA-99, TX-0, DC 11, CT-20)
  // and return clean exact district matches without unrelated county/FIPS/dataset substring noise.
  if (parsedDistrict) {
    const exactDistricts = (index.districts ?? [])
      .filter((d) => d.stateAbbr.toUpperCase() === parsedDistrict.stateAbbr && d.code === parsedDistrict.code)
      .map((d) => {
        const shortCode = /^\d+$/.test(d.code)
          ? `${d.stateAbbr}-${d.code.padStart(2, '0')}`
          : `${d.stateAbbr}-AL`;
        return {
          title: d.name,
          subtitle: `Congressional district · ${shortCode}`,
          to: d.path,
          badge: 'Congressional district',
          shortCode,
        };
      });
    const best = exactDistricts[0];
    const places = exactDistricts.map(({ shortCode: _sc, ...p }) => p);
    return {
      query,
      jargonNote: null,
      bestMatch: best
        ? {
            kind: 'Congressional district',
            title: best.title,
            subtitle: `See mail ballots, removals, provisional ballots, and turnout estimates for ${best.title}.`,
            to: best.to,
            badge: best.shortCode,
          }
        : null,
      groups: { places, topics: [], findings: [], questions: [], measures: [], datasets: [] },
      totalCount: places.length,
    };
  }

  // Part of a place's name is enough, from the start of a word: "philadel", but not "api" in Capitol. With a subject beside it,
  // the place was named in full.
  const matchesPlace = (haystack: string): boolean => {
    if (split || words.length === 0) return false;
    const h = ` ${haystack.toLowerCase().replace(/[^a-z0-9]+/g, ' ')}`;
    return rawTokens.length > 0 && rawTokens.every((t) => h.includes(` ${t}`));
  };
  const matchesSubject = (haystack: string): boolean => matchWords(textOf(haystack), words);

  // Places: states, congressional districts, counties, and latest-year VCUs (sort exact before slicing!)
  const stateMatches = index.states
    .map((s) => {
      const exact = s.abbr.toLowerCase() === qNorm || normalizeExact(s.name) === qNorm;
      const matched = exact || matchesPlace(`${s.name} ${s.abbr}`);
      return matched
        ? {
            title: s.name,
            subtitle: `State overview · ${s.abbr}`,
            to: `/places/${s.abbr.toLowerCase()}`,
            badge: 'State',
            abbr: s.abbr,
            exact,
          }
        : null;
    })
    .filter((s): s is NonNullable<typeof s> => s !== null)
    .sort((a, b) => Number(b.exact) - Number(a.exact) || a.title.localeCompare(b.title));

  const districtMatches = (index.districts ?? [])
    .map((d) => {
      const shortCode = /^\d+$/.test(d.code)
        ? `${d.stateAbbr}-${d.code.padStart(2, '0')}`
        : `${d.stateAbbr}-AL`;
      const matched = matchesPlace(`${d.name} ${shortCode} ${d.stateAbbr}-${d.code} ${d.stateAbbr} congressional district`);
      return matched
        ? {
            title: d.name,
            subtitle: `Congressional district · ${shortCode}`,
            to: d.path,
            badge: 'Congressional district',
            shortCode,
            stateAbbr: d.stateAbbr,
            code: d.code,
          }
        : null;
    })
    .filter((d): d is NonNullable<typeof d> => d !== null)
    .sort((a, b) => a.stateAbbr.localeCompare(b.stateAbbr) || numericDistrictCode(a.code) - numericDistrictCode(b.code));

  const countyMatches = index.counties
    .map((c) => {
      const stateName = STATE_NAME_BY_ABBR.get(c.stateAbbr.toUpperCase()) ?? '';
      const stAbbr = c.stateAbbr.toLowerCase();
      const stNameNorm = normalizeExact(stateName);
      const cFull = normalizeExact(c.name);
      const cBase = countyBaseName(c.name);
      let exactRank = 0;
      if (
        (/^\d{5}$/.test(qLower) && c.fips === qLower) ||
        qNorm === `${cFull} ${stAbbr}` ||
        (stNameNorm.length > 0 && qNorm === `${cFull} ${stNameNorm}`) ||
        (cBase.length > 0 && (qNorm === `${cBase} ${stAbbr}` || (stNameNorm.length > 0 && qNorm === `${cBase} ${stNameNorm}`)))
      ) {
        exactRank = 3;
      } else if (qNorm === cFull) {
        exactRank = 2;
      } else if (cBase.length > 0 && qNorm === cBase) {
        exactRank = 1;
      }
      const matched = exactRank > 0 || matchesPlace(`${c.name} ${stateName} ${c.stateAbbr} ${c.fips}`);
      return matched
        ? {
            title: `${c.name}, ${c.stateAbbr}`,
            subtitle: `County profile · FIPS ${c.fips}`,
            to: `/places/${stAbbr}/${c.fips}`,
            badge: 'County',
            exactRank,
            voters: c.voters ?? -1,
          }
        : null;
    })
    .filter((c): c is NonNullable<typeof c> => c !== null)
    .sort((a, b) => b.exactRank - a.exactRank || b.voters - a.voters || a.title.localeCompare(b.title))
    .slice(0, 12);

  const vcuMatches = (index.vcus ?? [])
    .map((v) => {
      const vcuSt = v.stateAbbr.toLowerCase();
      const vcuStateName = STATE_NAME_BY_ABBR.get(v.stateAbbr.toUpperCase()) ?? '';
      const vcuStateNameNorm = normalizeExact(vcuStateName);
      const vcuNameNorm = normalizeExact(v.surveyName ?? v.name);
      const vcuBaseNorm = normalizeExact(v.base);
      const qualified =
        (vcuBaseNorm.length > 0 &&
          (qNorm === `${vcuBaseNorm} ${vcuSt}` ||
            (vcuStateNameNorm.length > 0 && qNorm === `${vcuBaseNorm} ${vcuStateNameNorm}`))) ||
        qNorm === `${vcuNameNorm} ${vcuSt}` ||
        (vcuStateNameNorm.length > 0 && qNorm === `${vcuNameNorm} ${vcuStateNameNorm}`);
      const exact =
        vcuNameNorm === qNorm ||
        (vcuBaseNorm.length > 0 && vcuBaseNorm === qNorm) ||
        qualified;
      const matched = exact || matchesPlace(`${v.surveyName ?? v.name} ${v.base} ${vcuStateName} ${v.stateAbbr} ${v.geoId}`);
      if (!matched) return null;
      const grainLabel = formatVcuAdminGrain(v.grain).replace(/^\w/, (ch) => ch.toUpperCase());
      const detailParts = [
        v.grain === 'municipal_board' ? grainLabel : `${grainLabel} election office`,
        v.isMultiCounty ? 'Multi-county municipality' : v.parentCounty,
        v.voters !== null ? `${v.voters.toLocaleString('en-US')} registered voters` : null,
      ].filter(Boolean);
      return {
        title: `${v.name}, ${v.stateAbbr}`,
        subtitle: detailParts.join(' · '),
        to: townPath(v.stateAbbr, v.geoId),
        badge: `City or town · ${v.stateAbbr}`,
        exact,
        qualified,
        voters: v.voters ?? -1,
      };
    })
    .filter((v): v is NonNullable<typeof v> => v !== null)
    .sort((a, b) => Number(b.exact) - Number(a.exact) || b.voters - a.voters || a.title.localeCompare(b.title))
    .slice(0, 12);

  // Suppress jargon banners/expansion when an unambiguous exact place matched (e.g. "Ada County, ID").
  const hasUnambiguousExactPlace =
    Boolean(stateMatches[0]?.exact) ||
    Boolean(countyMatches[0] && countyMatches[0].exactRank >= 2) ||
    Boolean(vcuMatches[0]?.qualified);
  const jargon = hasUnambiguousExactPlace ? null : rawJargon;
  const jargonTopicSlug =
    jargon?.topicSlug ?? (jargon?.questionSlug ? safeTopicOfQuestion(jargon.questionSlug)?.slug ?? null : null);

  const seenPlaceUrls = new Set<string>();
  const combinedPlaces: Array<{ title: string; subtitle: string; to: string; badge: string }> = [];
  const pushPlace = (p: { title: string; subtitle: string; to: string; badge: string }) => {
    if (seenPlaceUrls.has(p.to)) return;
    seenPlaceUrls.add(p.to);
    combinedPlaces.push({ title: p.title, subtitle: p.subtitle, to: p.to, badge: p.badge });
  };
  for (const s of stateMatches.filter((x) => x.exact)) pushPlace(s);
  // Places that share the name go by size, whether a county or a town runs their elections.
  const namesakes = [
    ...countyMatches.filter((x) => x.exactRank > 0).slice(0, 8).map((c) => ({ ...c, qualified: c.exactRank === 3 })),
    ...vcuMatches.filter((x) => x.exact).slice(0, 8),
  ].sort((a, b) => Number(b.qualified) - Number(a.qualified) || b.voters - a.voters);
  // "Texas voter ID" is about the state, not the two counties and the town that share its name.
  if (!split || combinedPlaces.length === 0) {
    for (const p of namesakes) pushPlace(p);
    for (const s of stateMatches) pushPlace(s);
    for (const d of districtMatches.slice(0, 8)) pushPlace(d);
    for (const c of countyMatches.slice(0, 8)) pushPlace(c);
    for (const v of vcuMatches.slice(0, 8)) pushPlace(v);
  }
  const places = combinedPlaces.slice(0, 18);
  // "Dallas" is the name of five counties and of a city that has no office of its own. No one of them is the best match.
  const isStateSearch = Boolean(stateMatches[0]?.exact);
  const isNamedFully = isStateSearch || namesakes.some((p) => p.qualified);
  // One county is an answer, and so is one city. One small town may only share a big city's name: "Atlanta" finds a town in Wisconsin.
  const isShared = !isNamedFully && (namesakes.length > 1 || namesakes.some((p) => p.badge !== 'County' && p.voters < MIN_CITY_VOTERS));
  const isByName = !isNamedFully && (isShared || countyMatches.length + vcuMatches.length > 1);

  // With a place beside the subject, only findings about that place's state.
  const statesMeant = new Set(places.map((p) => p.to.split('/')[2]?.toUpperCase()));
  const findings = index.findings
    .filter((f) => !split || f.card.statesNamed.some((abbr) => statesMeant.has(abbr)))
    .filter(
      (f) =>
        matchesSubject(f.text) ||
        (jargon?.questionSlug
          ? f.card.questionSlug === jargon.questionSlug
          : Boolean(jargonTopicSlug && f.card.topicSlug === jargonTopicSlug)),
    )
    .map((f) => f.card);

  const questions = index.questions.filter(
    (q) =>
      safeQuestionPath(q.slug) !== null &&
      (matchesSubject(`${q.title} ${q.shortDesc} ${q.sourceLabel}`) ||
        Boolean(jargon?.questionSlug && q.slug === jargon.questionSlug)),
  );

  // What the pages say, ranked together with the topics. A search of filler words alone only matches an explicit page name, such as "about".
  const stateMeant = split && stateMatches[0]?.exact ? { abbr: stateMatches[0].abbr, name: stateMatches[0].title } : null;
  // "Washington County" is a place, not a search for pages with those words. A state's name can be in a chart's text.
  const isOneOffice = !split && !stateMatches[0]?.exact && placeNamesOf(index).sure.has(qNorm);
  type RankedEntry = { topic: NonNullable<SearchIndex['topics']>[number] } | { answer: NonNullable<SearchIndex['answers']>[number] };
  const ranked: Ranked<RankedEntry>[] = isOneOffice
    ? []
    : words.length > 0
      ? rankByWords<RankedEntry>(
          [
            ...(index.topics ?? []).map((topic) => ({ item: { topic }, titles: [topic.name, topic.title], text: `${topic.shortDesc} ${topic.sources}`, boost: TOPIC_BOOST })),
            ...(index.answers ?? []).map((answer) => ({ item: { answer }, titles: [answer.title, ...(answer.names ?? [])], text: `${answer.from} ${answer.text} ${answer.words ?? ''}` })),
          ],
          words,
        )
      : (index.answers ?? [])
          .filter((answer) => (answer.names ?? []).some((name) => normalizeExact(name) === subjectNorm))
          .map((answer) => ({ item: { answer }, score: 1, isFull: true, isNamed: true }));
  const topicRankScore = new Map<string, number>();
  for (const r of ranked) if ('topic' in r.item) topicRankScore.set(r.item.topic.slug, r.score);
  const bestScore = ranked[0]?.score ?? 0;
  const isPartOnly = ranked.length > 0 && !ranked[0]!.isFull;
  const answers = ranked
    .filter((r) => r.score >= bestScore * MIN_ANSWER_SHARE)
    .flatMap(({ item }) => {
      if (!('answer' in item)) return isPartOnly ? [{ title: item.topic.title, from: item.topic.name, text: item.topic.shortDesc, to: item.topic.path }] : [];
      const { title, from, text, to, onStatePage } = item.answer;
      return [
        stateMeant && onStatePage?.texts[stateMeant.abbr]
          ? { title: `${title}: ${stateMeant.name}`, from, text: onStatePage.texts[stateMeant.abbr]!, to: `/places/${stateMeant.abbr.toLowerCase()}#${onStatePage.section}` }
          : { title, from, text, to },
      ];
    })
    .slice(0, MAX_ANSWERS);
  // A chart that has the words only in its text is listed, but isn't the best match.
  const top = ranked[0]?.isFull && ranked[0].isNamed ? ranked[0].item : undefined;
  const topAnswer = top && 'answer' in top ? { ...answers[0]!, isOfState: Boolean(stateMeant && top.answer.onStatePage?.texts[stateMeant.abbr]) } : undefined;
  const topTopic = top && 'topic' in top ? top.topic : undefined;

  const qSlug = subjectNorm.replace(/[\s_]+/g, '-');
  const allMatchedTopics = (index.topics ?? [])
    .map((t) => {
      const exact =
        t.slug.toLowerCase() === qSlug ||
        normalizeExact(t.name) === subjectNorm ||
        normalizeExact(t.title) === subjectNorm;
      const matched =
        exact ||
        matchesSubject(`${t.name} ${t.title} ${t.shortDesc} ${t.sources}`) ||
        Boolean(jargonTopicSlug && t.slug === jargonTopicSlug);
      return matched
        ? {
            slug: t.slug,
            name: t.name,
            title: t.title,
            shortDesc: t.shortDesc,
            sources: t.sources,
            to: t.path,
            exact,
          }
        : null;
    })
    .filter((t): t is NonNullable<typeof t> => t !== null)
    .sort((a, b) => Number(b.exact) - Number(a.exact) || (topicRankScore.get(b.slug) ?? -1) - (topicRankScore.get(a.slug) ?? -1));

  const matchedQuestionPaths = new Set(
    questions.flatMap((q) => {
      const p = safeQuestionPath(q.slug);
      return p ? [p] : [];
    }),
  );
  const topics = allMatchedTopics
    .filter((t) => !matchedQuestionPaths.has(t.to))
    .map(({ exact: _exact, ...rest }) => rest);

  const measures = Object.values(MEASURE_SPECS)
    .filter(
      (m) =>
        matchesSubject(`${m.label} ${m.description} ${m.eavsItems} ${m.formula}`) ||
        Boolean(jargonTopicSlug && m.topicSlug === jargonTopicSlug),
    )
    .map((m) => ({
      key: m.key,
      title: m.label,
      subtitle: m.description,
      to: `/explore?measure=${m.key}${stateMeant && m.levelSupport === 'both' ? `&state=${stateMeant.abbr}` : ''}`,
      officialCode: m.eavsItems,
    }));

  const qAlias = subjectLower.replace(/_/g, '-');
  const datasetMatches = index.datasets
    .map((d) => {
      const exactRank =
        qAlias && d.alias.toLowerCase() === qAlias
          ? 2
          : normalizeExact(d.name) === subjectNorm
            ? 1
            : 0;
      const matched =
        exactRank > 0 || matchesSubject(`${d.alias} ${d.name} ${d.description}`);
      return matched
        ? {
            alias: d.alias,
            title: d.name,
            layer: d.layer,
            rows: d.rows,
            description: d.description.slice(0, 180),
            exactRank,
          }
        : null;
    })
    .filter((d): d is NonNullable<typeof d> => d !== null)
    .sort((a, b) => b.exactRank - a.exactRank)
    .slice(0, 10);
  const datasets = datasetMatches.map(({ exactRank: _exactRank, ...rest }) => rest);

  // Best Match cascade: Stage-0 Exact > Stage-1 Jargon > Stage-2 Partial
  const jargonQuestion = jargon?.questionSlug ? questions.find((q) => q.slug === jargon.questionSlug) : undefined;
  const jargonTopic = jargonTopicSlug ? allMatchedTopics.find((t) => t.slug === jargonTopicSlug) : undefined;
  const ownVote = asksAboutOwnVote(query) ? ELECTION_OFFICE_LINK : null;
  // "Early" is a small county in Georgia, and also a word in "early voting".
  const isAlsoASubject = !split && namesakes.length > 0 && Math.max(...namesakes.map((p) => p.voters)) < MIN_KNOWN_VOTERS && matchWords(placeNamesOf(index).headings, words);
  let bestMatch: SearchResponse['bestMatch'] = null;
  const asBest = (a: (typeof answers)[number]): SearchResponse['bestMatch'] => ({ kind: a.from, title: a.title, subtitle: a.text, to: a.to, badge: '' });
  const asState = ({ title, to }: { title: string; to: string }): SearchResponse['bestMatch'] => ({
    kind: 'State overview',
    title,
    subtitle: `See ${index.yearSpan} election records, county comparisons, and rules for ${title}.`,
    to,
    badge: 'State',
  });
  if (isShared) {
    // The list of places answers, largest first.
  } else if (topAnswer?.isOfState) {
    bestMatch = asBest(topAnswer);
  } else if (stateMatches[0]?.exact) {
    bestMatch = asState(stateMatches[0]);
  } else if (ownVote && !isNamedFully) {
    // No page answers that, so the link to the election office comes first and nothing is called the best match.
  } else if (topAnswer && !isNamedFully && isAlsoASubject) {
    bestMatch = asBest(topAnswer);
  } else if (countyMatches[0] && countyMatches[0].exactRank > 0) {
    bestMatch = {
      kind: 'County profile',
      title: countyMatches[0].title,
      subtitle: `Compare ${countyMatches[0].title} against similar counties across mail ballots, removals, and wait times.`,
      to: countyMatches[0].to,
      badge: 'County',
    };
  } else if (vcuMatches[0]?.exact) {
    bestMatch = {
      kind: 'City or town election office',
      title: vcuMatches[0].title,
      subtitle: vcuMatches[0].subtitle,
      to: vcuMatches[0].to,
      badge: vcuMatches[0].badge,
    };
  } else if (allMatchedTopics[0]?.exact) {
    bestMatch = {
      kind: 'Topic',
      title: allMatchedTopics[0].name,
      subtitle: allMatchedTopics[0].shortDesc,
      to: allMatchedTopics[0].to,
      badge: 'Topic',
    };
  } else if (datasetMatches[0] && datasetMatches[0].exactRank > 0) {
    bestMatch = {
      kind: 'Data table',
      title: datasetMatches[0].title,
      subtitle: datasetMatches[0].description || `Open ${datasetMatches[0].alias} in the data library.`,
      to: `/data/${datasetMatches[0].alias}`,
      badge: LAYER_LABELS[datasetMatches[0].layer as LayerKey]?.name ?? datasetMatches[0].layer,
    };
  } else if (jargonQuestion) {
    const jqPath = safeQuestionPath(jargonQuestion.slug);
    if (jqPath) {
      bestMatch = {
        kind: 'Big question',
        title: jargonQuestion.title,
        subtitle: jargonQuestion.shortDesc,
        to: jqPath,
        badge: 'Question',
      };
    }
  } else if (jargonTopic) {
    bestMatch = {
      kind: 'Topic',
      title: jargonTopic.name,
      subtitle: jargonTopic.shortDesc,
      to: jargonTopic.to,
      badge: 'Topic',
    };
  } else if (stateMatches[0] && !stateMatches[1]) {
    bestMatch = asState(stateMatches[0]);
  } else if (stateMatches[0]) {
    // "Carolina" is two states, and the list of places has both.
  } else if (countyMatches[0] && !isByName) {
    bestMatch = {
      kind: 'County profile',
      title: countyMatches[0].title,
      subtitle: `Compare ${countyMatches[0].title} against similar counties across mail ballots, removals, and wait times.`,
      to: countyMatches[0].to,
      badge: 'County',
    };
  } else if (vcuMatches[0] && !isByName) {
    bestMatch = {
      kind: 'City or town election office',
      title: vcuMatches[0].title,
      subtitle: vcuMatches[0].subtitle,
      to: vcuMatches[0].to,
      badge: vcuMatches[0].badge,
    };
  } else if (districtMatches[0]) {
    bestMatch = {
      kind: 'Congressional district',
      title: districtMatches[0].title,
      subtitle: `See mail ballots, removals, provisional ballots, and turnout estimates for ${districtMatches[0].title}.`,
      to: districtMatches[0].to,
      badge: districtMatches[0].shortCode,
    };
  } else if (topAnswer) {
    bestMatch = asBest(topAnswer);
  } else if (topTopic) {
    bestMatch = {
      kind: 'Topic',
      title: topTopic.name,
      subtitle: topTopic.shortDesc,
      to: topTopic.path,
      badge: 'Topic',
    };
  } else if (allMatchedTopics[0]) {
    bestMatch = {
      kind: 'Topic',
      title: allMatchedTopics[0].name,
      subtitle: allMatchedTopics[0].shortDesc,
      to: allMatchedTopics[0].to,
      badge: 'Topic',
    };
  } else if (findings[0]) {
    bestMatch = {
      kind: findings[0].kindLabel,
      title: findings[0].title,
      subtitle: findings[0].plainSentence,
      to: `/findings/${findings[0].id}`,
      badge: checksWords(findings[0]),
    };
  } else if (places[0]) {
    bestMatch = {
      kind: places[0].badge,
      title: places[0].title,
      subtitle: places[0].subtitle,
      to: places[0].to,
      badge: places[0].badge,
    };
  } else if (measures[0]) {
    bestMatch = {
      kind: 'Measure',
      title: measures[0].title,
      subtitle: measures[0].subtitle,
      to: measures[0].to,
      badge: measures[0].officialCode,
    };
  } else if (datasets[0]) {
    bestMatch = {
      kind: 'Data table',
      title: datasets[0].title,
      subtitle: datasets[0].description || `Open ${datasets[0].alias} in the data library.`,
      to: `/data/${datasets[0].alias}`,
      badge: LAYER_LABELS[datasets[0].layer as LayerKey]?.name ?? datasets[0].layer,
    };
  }

  const subjectCount = topics.length + findings.length + questions.length + measures.length + datasets.length;
  // Entries with only some of the words are a fallback, so they step aside where a page has them all.
  // For a state's name alone, a chart with "North" in it is no answer to "North Dakota".
  const isStateOnly = !split && isStateSearch;
  const shownAnswers = isPartOnly && (isStateOnly || findings.length + questions.length + topics.length + measures.length > 0) ? [] : answers;
  const wordsNote =
    isPartOnly && shownAnswers.length > 0
      ? 'No page has all of these words. These have some of them. For a city, use its ZIP code.'
      : split && subjectCount + shownAnswers.length === 0
        ? `Nothing else here matched “${split.rest}”. If that is a city, try its ZIP code.`
        : null;

  return {
    query,
    wordsNote,
    ownVote,
    jargonNote: jargon?.note ?? null,
    placesNote: isShared || (isByName && !bestMatch) ? CITY_BY_ZIP : null,
    bestMatch,
    groups: { places, answers: shownAnswers.filter((a) => a.to !== bestMatch?.to || a.title !== bestMatch.title), topics, findings, questions, measures, datasets },
    totalCount: places.length + shownAnswers.length + subjectCount,
  };
}
