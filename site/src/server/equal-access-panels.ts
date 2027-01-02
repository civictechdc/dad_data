/**
 * Equal-access topic overview, panels, language-name normalization, and county tribal-land
 * formatting carved out of `topic-pages.ts` and `data-service.ts` (`CODE_STYLE.md#7`).
 */
import { percent } from '../percent.js';
import { computeQuantiles, formatMeasureValue } from './analytics.js';
import { metricsByState, str, type CoreStore, type CountyYearRecord } from './core-store.js';
import { countOf, joinWords, yearSpan } from './narrative.js';
import type { Kpis } from './question-pages.js';
import { earlierGapYears, howRoughTheGapIs, mayHaveNoGap } from './survey-estimates.js';
import { groupSum } from './topic-panels.js';
import type { DataPanel } from './types.js';

const MAX_ROWS = 10;
const n = (v: number) => Math.round(v).toLocaleString('en-US');
const pct = (v: number | null) => formatMeasureValue(v, 'percent');
const statePath = (abbr: string) => `/places/${abbr.toLowerCase()}`;
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;

/** One entry of the Census list that stands for several languages. */
export const OTHER_TRIBES = /^All other American Indian tribes/i;

/** The Census names language groups in legal terms. This keeps the name a reader would use. */
export function plainLanguage(label: string): string {
  return label
    .replace(/ alone or in combination/gi, '')
    .replace(/^Hispanic$/i, 'Spanish')
    .replace(OTHER_TRIBES, 'Other American Indian languages');
}

/** Where a county has to offer voting help in another language, from the access table (`mart_7`). */
export const LANGUAGE_HELP_COLUMNS = ['vra_sec203_scope', 'vra_sec203_covered_mcd_count', 'vra_sec203_languages', 'vra_sec203_covered_places'];

/** The cities and towns of a county that must offer help, or whole-county language details from `mart_7`. */
export interface LanguageTowns {
  scope: string;
  count: number;
  /** Empty in a release that gives only the count, or when the whole county is covered or uncovered. */
  places: string[];
  languages: string[];
}

const listOf = (v: unknown) => str(v).split(';').map((s) => s.trim()).filter(Boolean);

/** Null where the table says nothing, as before the first list we have. */
export function languageTowns(row: Record<string, any>): LanguageTowns | null {
  const scope = str(row.vra_sec203_scope);
  if (!scope) return null;
  const some = scope === 'mcd_subset';
  const whole = scope === 'county';
  return {
    scope,
    count: some ? Number(row.vra_sec203_covered_mcd_count) || 0 : 0,
    places: some ? listOf(row.vra_sec203_covered_places) : [],
    languages: some || whole ? [...new Set(listOf(row.vra_sec203_languages).map(plainLanguage))] : [],
  };
}

/** "Boston city" in the Census list is the city of Boston to a reader, and "Methuen Town city" the city of Methuen. */
const placeWords = (name: string) =>
  name.replace(/^(.+?)(?: Town)? (city|town|village)$/, 'the $2 of $1').replace(/ township$/, ' Township');

/** What federal law asks of a county: help in all of it, only in some of its cities and towns, or none. */
export function countyLanguageHelp(store: CoreStore, rec: CountyYearRecord): { value: string | null; detail: string } {
  const towns = rec.languageTowns;
  if (!towns) return { value: null, detail: '' };
  const whole = new Set(
    towns.scope === 'county' && towns.languages.length > 0
      ? towns.languages
      : store.languageHelp
          .filter((r) => r.LEVEL === 'County' && `${r.ST}${r.CNTY}` === rec.fips)
          .map((r) => plainLanguage(String(r.LANGUAGE))),
  );
  if (whole.size > 0) return { value: joinWords([...whole]), detail: 'Federal law, for the whole county' };
  if (towns.count === 0) return { value: 'Not required', detail: 'Federal law' };
  const { count, places, languages } = towns;
  return {
    value:
      places.length > 0 && places.length <= 3
        ? `Only in ${joinWords(places.map(placeWords))}`
        : `Only in ${count === 1 ? 'one' : n(count)} of its cities and towns`,
    detail:
      languages.length > 0
        ? `Federal law requires help in ${joinWords(languages.map((l) => l.replace(/^Other /, '')))} there, not in the whole county`
        : 'Federal law, for part of the county',
  };
}

/**
 * Plain-English county tribal-land value that never rounds `< 1%` shares up to `1%`
 * and distinguishes zero-land water-boundary overlaps from missing shares.
 */
export function formatTribalLandValue(
  hasTribalLand: boolean | null,
  tribalLandShare: number | null,
): string | null {
  if (hasTribalLand === null) return null;
  if (!hasTribalLand) return 'None';
  if (tribalLandShare === null || tribalLandShare < 0) return 'Yes';
  if (tribalLandShare === 0) return 'Water boundary only';
  if (tribalLandShare < 0.001) return 'Under 0.1% of the land';
  if (tribalLandShare < 0.01) {
    const tenths = Math.min(9, Math.floor(tribalLandShare * 1000 + 1e-12));
    return `${(tenths / 10).toFixed(1)}% of the land`;
  }
  return `${percent(tribalLandShare)} of the land`;
}

function disabilityGaps(store: CoreStore, yr: number) {
  return [...metricsByState(store, yr, 'disability_turnout_gap')]
    .flatMap(([abbr, { value }]) => (value === null ? [] : [{ abbr, name: nameOf(store, abbr), value }]))
    .sort((a, b) => b.value - a.value);
}

export function equalAccessOverview(
  store: CoreStore,
  yr: number,
  counties: CountyYearRecord[],
): { intro: string; kpis: Kpis } {
  const gaps = disabilityGaps(store, yr);
  const typical = computeQuantiles(gaps.map((s) => s.value))?.median ?? null;
  const lower = gaps.filter((s) => s.value > 0).length;
  const help = store.languageHelp;
  const places = new Set(help.map((r) => `${r.LEVEL}|${r.ST}|${r.NAMELSAD}`)).size;
  const namedLanguages = new Set(help.map((r) => str(r.LANGUAGE)).filter((l) => !OTHER_TRIBES.test(l))).size;
  const mapped = counties.filter((c) => c.hasTribalLand !== null);
  return {
    intro:
      typical !== null
        ? `In ${yr}, turnout was lower for people with disabilities in ${lower} of the ${gaps.length} states with a number, counting D.C. In the typical state, the gap was ${formatMeasureValue(typical, 'points')}. ${howRoughTheGapIs(store, yr)}`.trim()
        : 'See where some groups of voters had a harder time than others.',
    kpis: [
      {
        label: 'Turnout gap, disability',
        value: formatMeasureValue(typical, 'points'),
        detail: `Lower for people with disabilities, in the typical state, ${yr}`,
        technical: `Median of ${gaps.length}, counting D.C. as a state; CPS raked to official turnout`,
      },
      {
        label: 'Places that must offer language help',
        value: n(places),
        detail: `Counties, towns and states on the Census list from ${yearSpan(help.map((r) => Number(r.determination_year)))}`,
        technical: 'Voting Rights Act Section 203 determinations',
      },
      {
        label: 'Named languages covered',
        value: n(namedLanguages),
        detail: 'Named on the same Census list. Some places must also help in other American Indian languages',
        technical: 'Distinct LANGUAGE values, without "All other American Indian tribes"',
      },
      {
        label: 'Counties with tribal land',
        value: n(mapped.filter((c) => c.hasTribalLand).length),
        detail: `Of the ${n(mapped.length)} we have a number for. Any part of a county counts, however small`,
        technical: 'has_aiannh_overlap = true',
      },
    ],
  };
}

export function equalAccessPanels(
  store: CoreStore,
  yr: number,
  counties: CountyYearRecord[],
): DataPanel[] {
  const gaps = disabilityGaps(store, yr).sort((a, b) => a.name.localeCompare(b.name));
  const priorYear = earlierGapYears(store, yr).at(-1);
  const gapOf = (abbr: string, year = yr) => store.disabilityByStateYear.get(`${year}:${abbr}`);
  const margined = gaps.flatMap((s) => {
    const margin = gapOf(s.abbr)?.margin;
    return margin !== null && margin !== undefined && margin > 0 ? [{ ...s, margin }] : [];
  });
  const withMargin = margined.length;
  const maybeNone = margined.filter((s) => mayHaveNoGap(s.value, s.margin)).length;
  const hasDcMargin = margined.some((s) => s.abbr === 'DC');
  const marginScope = `the ${countOf(withMargin, 'state')}${withMargin < gaps.length ? ' with a margin' : ''}${hasDcMargin ? ', counting D.C.' : ''}`;
  const languages = groupSum(store.languageHelp, (r) => str(r.LANGUAGE), () => 1);
  const [shown, rest] = [languages.slice(0, MAX_ROWS), languages.slice(MAX_ROWS)];
  const namedTotal = languages.filter((l) => !OTHER_TRIBES.test(l.key)).length;
  const namedShown = shown.filter((l) => !OTHER_TRIBES.test(l.key)).length;
  const hasGroupedOther = shown.some((l) => OTHER_TRIBES.test(l.key));
  const restNamed = rest.filter((l) => !OTHER_TRIBES.test(l.key));
  const languageNote =
    restNamed.length > 0 || hasGroupedOther
      ? [
          `${n(namedShown)} of the ${n(namedTotal)} named languages appear above${hasGroupedOther ? ', along with one entry for all other American Indian languages' : ''}.`,
          restNamed[0]
            ? `The other ${n(restNamed.length)} named ${restNamed.length === 1 ? 'language is' : 'languages are'} on the list for ${countOf(restNamed[0].sum, 'place')} or fewer.`
            : '',
        ]
          .filter(Boolean)
          .join(' ')
      : undefined;

  const tribal = counties.filter((c) => c.hasTribalLand);
  const withShare = (list: CountyYearRecord[], least: number) =>
    list.filter((c) => (c.tribalLandShare ?? 0) >= least).length;
  const known = new Set(counties.filter((c) => c.hasTribalLand !== null).map((c) => c.stateAbbr));
  const missingStatesNote = (present: ReadonlySet<string>, inCensusSurvey = false): string => {
    const unknown = [...store.statesByAbbr.values()].filter((s) => !s.isTerritory && !present.has(s.abbr));
    const unknownNames = (asOne: boolean) =>
      unknown
        .filter((s) => (s.eavsReportingGrain === 'statewide') === asOne)
        .map((s) => s.name)
        .sort((a, b) => a.localeCompare(b));
    const [asOne, others] = [unknownNames(true), unknownNames(false)];
    return (
      (asOne.length > 0
        ? ` ${joinWords(asOne)} ${asOne.length === 1 ? "isn't" : "aren't"} listed${
            inCensusSurvey
              ? `. The survey covers ${asOne.length === 1 ? 'it' : 'them'}, but our table goes by county, and elections there aren't run by county.`
              : `, because ${asOne.length === 1 ? 'it reports' : 'they report'} as one office for the whole state.`
          }`
        : '') +
      (others.length > 0 ? ` We have no number for ${joinWords(others)}.` : '')
    );
  };

  return [
    {
      id: 'disability-gap',
      eyebrow: `Census voting survey, ${priorYear ? `${priorYear} and ${yr}` : yr}`,
      heading: 'How large is the turnout gap for people with disabilities in each state?',
      text: 'Estimated turnout for people with and without a disability, listed alphabetically rather than ranked.',
      table: {
        columns: ['State', 'With a disability', 'Without one', priorYear ? `${yr} gap` : 'Gap', ...(withMargin ? ['Give or take'] : []), ...(priorYear ? [`${priorYear} gap`] : [])],
        rows: gaps.map((s) => {
          const d = gapOf(s.abbr)!;
          const prev = priorYear ? (gapOf(s.abbr, priorYear)?.gap ?? null) : null;
          const noNumber = { text: 'No number', missing: true as const };
          return [
            { text: s.name, to: statePath(s.abbr) },
            { text: pct(d.withDisability), sort: d.withDisability },
            { text: pct(d.without), sort: d.without },
            { text: formatMeasureValue(s.value, 'points'), sort: s.value },
            ...(withMargin ? [d.margin !== null && d.margin > 0 ? { text: formatMeasureValue(d.margin, 'points'), sort: d.margin } : noNumber] : []),
            ...(priorYear ? [prev !== null ? { text: formatMeasureValue(prev, 'points'), sort: prev } : noNumber] : []),
          ];
        }),
      },
      note: `A minus sign means that people with a disability voted more often. These are rough survey estimates from a small sample in each state, so a state’s gap often swings several points from one election to the next.${
        withMargin
          ? ` “Give or take” is a 95% margin worked out from the survey’s sample: the real gap is likely that close to the number. In ${n(maybeNone)} of ${marginScope}, the margin is as large as the gap or larger, so there may be no gap. The survey picks whole households in sampled neighborhoods, which makes the real margin a little wider.`
          : ''
      }${gaps.length > 0 ? missingStatesNote(new Set(gaps.map((s) => s.abbr)), true) : ''}`,
    },
    {
      id: 'languages',
      eyebrow: `Census list, ${yearSpan(store.languageHelp.map((r) => Number(r.determination_year)))}`,
      heading: 'Which languages must places offer help in?',
      text: 'Federal law makes some places offer ballots and help in a second language. This is how many places must do so for each one.',
      bars: shown.map((l) => ({ label: plainLanguage(l.key), value: l.sum, formatted: countOf(l.sum, 'place') })),
      ...(languageNote ? { note: languageNote } : {}),
    },
    {
      id: 'tribal-land',
      eyebrow: 'Census maps',
      heading: 'Which states have the most counties with tribal land?',
      text: `Voters on tribal land can face long drives and homes without a street address. We count a county when any part of it is tribal land. In ${n(tribal.length - withShare(tribal, 0.01))} of the ${n(tribal.length)} counties, that part is less than 1% of the land.`,
      table: {
        columns: ['State', 'Any tribal land', 'At least 1% of the land', 'At least half of the land'],
        rows: groupSum(tribal, (c) => c.stateAbbr, () => 1).map((s) => [
          { text: nameOf(store, s.key), to: statePath(s.key) },
          { text: countOf(s.sum, 'county', 'counties'), sort: s.sum },
          ...[0.01, 0.5].map((least) => ({ text: n(withShare(s.rows, least)), sort: withShare(s.rows, least) })),
        ]),
      },
      note:
        "The maps also show Hawaiian home lands and, in Oklahoma, the areas where tribes had reservations before statehood. States with no tribal land aren't shown." +
        missingStatesNote(known),
    },
  ];
}
