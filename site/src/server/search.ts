// Search over a small index: names of places, topics, findings, questions, measures and tables.
// The index is one small file, so the static site can search without the full data.

import { expandSearchQuery } from './analytics.js';
import { checksWords } from '../checks-words.js';
import { MEASURE_SPECS } from './measure-specs.js';
import { formatVcuAdminGrain, STATE_ABBR_BY_NAME, STATE_NAME_BY_ABBR, townPath } from '../places.js';
import { LAYER_LABELS, safeQuestionPath, safeTopicOfQuestion, type LayerKey } from './topics.js';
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
  findings: Array<{ card: FindingCardSummary; text: string }>;
  questions: QuestionOverview[];
  datasets: Array<{ alias: string; name: string; layer: string; rows: number; description: string }>;
}

/** Most cities have no election office of their own, so a city's name finds counties and towns that share it. */
export const CITY_BY_ZIP = 'Found by name. For a city, use its ZIP code.';

/** Registered voters from which a town that is alone with its name is taken to be the one meant. */
const MIN_CITY_VOTERS = 25_000;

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

export function searchIndex(index: SearchIndex, rawQuery: string): SearchResponse {
  const query = rawQuery.trim();
  const parsedDistrict = parseDistrictQuery(query);
  const jargonQuery = query.replace(/_/g, ' ');
  const { jargon: rawJargon } = expandSearchQuery(jargonQuery);
  const qLower = query.replace(/[\u2018\u2019]/g, "'").toLowerCase();
  const qNorm = normalizeExact(query);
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

  const matchesText = (haystack: string): boolean => {
    const h = haystack.toLowerCase();
    if (h.includes(qLower)) return true;
    return rawTokens.length > 0 && rawTokens.every((t) => h.includes(t));
  };

  // Places: states, congressional districts, counties, and latest-year VCUs (sort exact before slicing!)
  const stateMatches = index.states
    .map((s) => {
      const exact = s.abbr.toLowerCase() === qNorm || normalizeExact(s.name) === qNorm;
      const matched = exact || matchesText(`${s.name} ${s.abbr}`);
      return matched
        ? {
            title: s.name,
            subtitle: `State overview · ${s.abbr}`,
            to: `/places/${s.abbr.toLowerCase()}`,
            badge: 'State',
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
      const matched = matchesText(`${d.name} ${shortCode} ${d.stateAbbr}-${d.code} ${d.stateAbbr} congressional district`);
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
      const matched = exactRank > 0 || matchesText(`${c.name} ${stateName} ${c.stateAbbr} ${c.fips}`);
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
      const matched = exact || matchesText(`${v.surveyName ?? v.name} ${v.base} ${vcuStateName} ${v.stateAbbr} ${v.geoId}`);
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
  for (const p of namesakes) pushPlace(p);
  for (const s of stateMatches) pushPlace(s);
  for (const d of districtMatches.slice(0, 8)) pushPlace(d);
  for (const c of countyMatches.slice(0, 8)) pushPlace(c);
  for (const v of vcuMatches.slice(0, 8)) pushPlace(v);
  const places = combinedPlaces.slice(0, 18);
  // "Dallas" is the name of five counties and of a city that has no office of its own. No one of them is the best match.
  const isStateSearch = Boolean(stateMatches[0]?.exact);
  const isNamedFully = isStateSearch || namesakes.some((p) => p.qualified);
  // One county is an answer, and so is one city. One small town may only share a big city's name: "Atlanta" finds a town in Wisconsin.
  const isShared = !isNamedFully && (namesakes.length > 1 || namesakes.some((p) => p.badge !== 'County' && p.voters < MIN_CITY_VOTERS));
  const isByName = !isNamedFully && (isShared || countyMatches.length + vcuMatches.length > 1);

  const findings = index.findings
    .filter(
      (f) =>
        matchesText(f.text) ||
        (jargon?.questionSlug
          ? f.card.questionSlug === jargon.questionSlug
          : Boolean(jargonTopicSlug && f.card.topicSlug === jargonTopicSlug)),
    )
    .map((f) => f.card);

  const questions = index.questions.filter(
    (q) =>
      safeQuestionPath(q.slug) !== null &&
      (matchesText(`${q.title} ${q.shortDesc} ${q.sourceLabel}`) ||
        Boolean(jargon?.questionSlug && q.slug === jargon.questionSlug)),
  );

  const qSlug = qNorm.replace(/[\s_]+/g, '-');
  const allMatchedTopics = (index.topics ?? [])
    .map((t) => {
      const exact =
        t.slug.toLowerCase() === qSlug ||
        normalizeExact(t.name) === qNorm ||
        normalizeExact(t.title) === qNorm;
      const matched =
        exact ||
        matchesText(`${t.slug} ${t.slug.replace(/-/g, ' ')} ${t.name} ${t.title} ${t.shortDesc} ${t.sources}`) ||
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
    .sort((a, b) => Number(b.exact) - Number(a.exact));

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
        matchesText(`${m.label} ${m.description} ${m.eavsItems} ${m.formula}`) ||
        Boolean(jargonTopicSlug && m.topicSlug === jargonTopicSlug),
    )
    .map((m) => ({
      key: m.key,
      title: m.label,
      subtitle: m.description,
      to: `/explore?measure=${m.key}`,
      officialCode: m.eavsItems,
    }));

  const qAlias = qLower.replace(/_/g, '-');
  const datasetMatches = index.datasets
    .map((d) => {
      const exactRank =
        qAlias && d.alias.toLowerCase() === qAlias
          ? 2
          : normalizeExact(d.name) === qNorm
            ? 1
            : 0;
      const matched =
        exactRank > 0 || matchesText(`${d.alias} ${d.alias.replace(/-/g, '_')} ${d.name} ${d.description}`);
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
  let bestMatch: SearchResponse['bestMatch'] = null;
  if (isShared) {
    // The list of places answers, largest first.
  } else if (stateMatches[0]?.exact) {
    bestMatch = {
      kind: 'State overview',
      title: stateMatches[0].title,
      subtitle: `See ${index.yearSpan} election records, county comparisons, and rules for ${stateMatches[0].title}.`,
      to: stateMatches[0].to,
      badge: 'State',
    };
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

  return {
    query,
    jargonNote: jargon?.note ?? null,
    placesNote: isShared || (isByName && !bestMatch) ? CITY_BY_ZIP : null,
    bestMatch,
    groups: { places, topics, findings, questions, measures, datasets },
    totalCount:
      places.length + topics.length + findings.length + questions.length + measures.length + datasets.length,
  };
}
