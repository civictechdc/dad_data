// Every read-only address under /api, in one place. The server answers requests with it, the static
// build saves its answers as files, and the static site runs it in the browser for the rest.

import {
  exportExploreCsv,
  exportFindingCsv,
  exportPostReleaseReviewsCsv,
  getAllStatesSummary,
  getCoreStore,
  getCountyDetail,
  getDataLibrary,
  getDistrictDetail,
  getDistricts,
  getElectionResults,
  getExploreData,
  getFindingById,
  getFindingsList,
  getHomeSummary,
  getMethodPayload,
  getPostReleaseReviews,
  getQuestionDetail,
  getSearchIndex,
  getStateDetail,
  getStateVcus,
  getTableDetail,
  getTopicDetail,
  getTownDetail,
  getVcuList,
  getWaitTimesPayload,
  getZipArea,
  searchAll,
} from './data-service.js';
import { defaultDdkSearchClient, isLiveDdkSearchEnabled } from './ddk-search-client.js';
import { evaluateFacetCohortGuard, isVoterPanelK11Dataset } from './k11-facet-cohort-guard.js';
import { withOfficeNames } from './errata-list.js';
import { withoutCounties } from './mail-roll-essay.js';
import { FIRST_ERRATA } from './thresholds.js';

export type ApiResult =
  | { status: 200; json: unknown }
  | { status: 200; csv: string; filename: string }
  | { status: 400; error: string; reason?: string }
  | { status: 403; error: string; reason?: string }
  | { status: 404; error: string };

type Handler = (args: string[], query: URLSearchParams) => Promise<ApiResult>;

const ok = (json: unknown): ApiResult => ({ status: 200, json });
const orNotFound = (json: unknown, what: string): ApiResult =>
  json ? ok(json) : { status: 404, error: `${what} not found` };

const text = (q: URLSearchParams, key: string) => q.get(key)?.trim() || undefined;
const flag = (q: URLSearchParams, key: string) => ['1', 'true', 'yes'].includes(q.get(key) ?? '');
function int(q: URLSearchParams, key: string): number | undefined {
  const n = Number.parseInt(q.get(key) ?? '', 10);
  return Number.isFinite(n) ? n : undefined;
}
function strictInt(q: URLSearchParams, key: string): number | undefined {
  const raw = q.get(key);
  if (raw === null || raw.trim() === '') return undefined;
  return /^-?\d+$/.test(raw.trim()) ? Number(raw.trim()) : Number.NaN;
}

const exploreFilters = (q: URLSearchParams) => ({
  measure: text(q, 'measure'),
  compareWith: text(q, 'compareWith'),
  level: q.get('level') === 'state' ? ('state' as const) : q.get('level') === 'town' ? ('town' as const) : ('county' as const),
  year: int(q, 'year'),
  state: text(q, 'state'),
  q: text(q, 'q'),
  hideErrata: flag(q, 'hideErrata'),
  minCoverage80: flag(q, 'minCoverage80'),
  sortBy: text(q, 'sortBy'),
  sortDir: q.get('sortDir') === 'asc' ? ('asc' as const) : ('desc' as const),
});

/** The first pattern that fits wins. `:x` stands for one part of the address. */
const ROUTES: Array<[pattern: string, handler: Handler]> = [
  ['/api/ddk/summary', async () => ok(await getHomeSummary())],
  [
    '/api/ddk/search',
    async (_, q) => {
      const dateField = text(q, 'date_field');
      const dateFrom = text(q, 'date_from');
      const dateTo = text(q, 'date_to');
      const dateRange =
        dateField || dateFrom || dateTo ? { field: dateField, from: dateFrom, to: dateTo } : undefined;
      const dataset = text(q, 'dataset');
      const filters: Record<string, string[]> = Object.create(null) as Record<string, string[]>;
      for (const raw of q.getAll('filter')) {
        const sep = raw.indexOf(':');
        if (sep <= 0) {
          return {
            status: isVoterPanelK11Dataset(dataset) ? 403 : 400,
            reason: 'invalid_filter_param',
            error: `Invalid filter parameter: ${raw}`,
          };
        }
        const k = raw.slice(0, sep).trim();
        const v = raw.slice(sep + 1).trim();
        if (Object.hasOwn(filters, k)) filters[k]!.push(v);
        else filters[k] = [v];
      }
      const page = strictInt(q, 'page');
      const matching = text(q, 'matching');
      const cohortId = text(q, 'cohort');
      const hasFilters = Object.keys(filters).length > 0;
      const guard = evaluateFacetCohortGuard({
        dataset,
        query: q.get('q') ?? '',
        filters: hasFilters ? filters : undefined,
        cohortId,
        dateRange,
        matching,
        page,
      });
      if (!guard.allowed) return { status: 403, reason: guard.reason, error: guard.error };
      return ok(
        await defaultDdkSearchClient().searchRows({
          query: q.get('q') ?? '',
          dataset,
          limit: int(q, 'limit'),
          page,
          matching,
          cohortId,
          filters: hasFilters ? filters : undefined,
          dateRange,
          method: q.get('method')?.toUpperCase() === 'POST' ? 'POST' : 'GET',
        }),
      );
    },
  ],
  [
    '/api/ddk/resolve',
    async (_, q) => {
      const keys = q.getAll('key').filter((v) => v.length > 0);
      return ok(
        await defaultDdkSearchClient().resolveExactKey({
          dataset: text(q, 'dataset') ?? '',
          indexName: text(q, 'indexName'),
          key: keys.length > 1 ? keys : (keys[0] ?? ''),
          keyEncoding: text(q, 'keyEncoding'),
          limit: int(q, 'limit'),
        }),
      );
    },
  ],
  [
    '/api/ddk/graph',
    async (_, q) => {
      const edgeIds = q.getAll('edgeId').filter((v) => v.length > 0);
      return ok(
        await defaultDdkSearchClient().graphNeighbors({
          node: {
            dataset: text(q, 'dataset') ?? '',
            key: q.getAll('key').filter((v) => v.length > 0),
          },
          direction: text(q, 'direction'),
          edgeIds: edgeIds.length > 0 ? edgeIds : undefined,
          currentOnly: q.has('currentOnly') ? flag(q, 'currentOnly') : undefined,
          asOfYear: strictInt(q, 'asOfYear'),
          limit: int(q, 'limit'),
          cursor: text(q, 'cursor') ?? null,
        }),
      );
    },
  ],
  [
    '/api/findings',
    async (_, q) => ok({ findings: await getFindingsList({ question: text(q, 'question'), topic: text(q, 'topic') }) }),
  ],
  [
    '/api/findings/:id/export.csv',
    async ([id]) => {
      const file = await exportFindingCsv(id!);
      return file ? { status: 200, ...file } : { status: 404, error: 'Finding not found' };
    },
  ],
  ['/api/findings/:id', async ([id]) => orNotFound(await getFindingById(id!), 'Finding')],
  ['/api/questions/:slug', async ([slug]) => orNotFound(await getQuestionDetail(slug!.toLowerCase()), 'Question')],
  [
    '/api/topics/:slug',
    async ([slug]) => {
      const topic = await getTopicDetail(slug!.toLowerCase());
      return orNotFound(topic?.mailEssay ? { ...topic, mailEssay: withoutCounties(topic.mailEssay) } : topic, 'Topic');
    },
  ],
  ['/api/topics/mail-voting/counties', async () => ok({ counties: (await getTopicDetail('mail-voting'))?.mailEssay?.counties ?? [] })],
  ['/api/data', async () => ok(await getDataLibrary())],
  ['/api/data/:alias', async ([alias]) => orNotFound(await getTableDetail(alias!), 'Table')],
  [
    '/api/background/president',
    async (_, q) => orNotFound(await getElectionResults(int(q, 'year'), text(q, 'state')), 'Results'),
  ],
  ['/api/places/zips/:prefix', async ([prefix]) => orNotFound(await getZipArea(prefix!), 'ZIP code area')],
  ['/api/places/districts', async () => ok({ districts: await getDistricts() })],
  [
    '/api/places/district/:state/:code',
    async ([state, code], q) => orNotFound(await getDistrictDetail(state!, code!, int(q, 'year')), 'District'),
  ],
  ['/api/places/states', async (_, q) => ok(await getAllStatesSummary(int(q, 'year'), text(q, 'measure')))],
  [
    '/api/places/state/:abbr/vcus',
    async ([abbr], q) => orNotFound(await getStateVcus(abbr!, int(q, 'year'), text(q, 'county')), 'State'),
  ],
  [
    '/api/places/state/:abbr',
    async ([abbr], q) => orNotFound(await getStateDetail(abbr!, int(q, 'year'), text(q, 'measure')), 'State'),
  ],
  ['/api/places/county/:fips', async ([fips], q) => orNotFound(await getCountyDetail(fips!, int(q, 'year')), 'County')],
  ['/api/places/town/:id', async ([id], q) => orNotFound(await getTownDetail(id!, int(q, 'year')), 'City or town')],
  [
    '/api/vcu',
    async (_, q) =>
      ok(await getVcuList({ state: text(q, 'state'), county: text(q, 'county'), year: int(q, 'year') })),
  ],
  [
    '/api/explore',
    async (_, q) => ok(await getExploreData({ ...exploreFilters(q), page: int(q, 'page'), pageSize: int(q, 'pageSize') })),
  ],
  ['/api/explore/export.csv', async (_, q) => ({ status: 200, ...(await exportExploreCsv(exploreFilters(q))) })],
  ['/api/wait-times', async () => ok(await getWaitTimesPayload())],
  [
    '/api/method',
    async () => {
      const { errata, ...method } = await getMethodPayload();
      const errataCount = { all: errata.length, judged: errata.filter((e: Record<string, string>) => e.basis === 'judgment').length };
      return ok({ ...method, errata: errata.slice(0, FIRST_ERRATA), errataCount });
    },
  ],
  [
    '/api/method/errata',
    async () => ok({ errata: withOfficeNames((await getMethodPayload()).errata, (await getCoreStore()).officesByStateYear) }),
  ],
  ['/api/post-release-reviews', async () => ok(await getPostReleaseReviews())],
  ['/api/post-release-reviews.json', async () => ok(await getPostReleaseReviews())],
  ['/api/post-release-reviews.csv', async () => ({ status: 200, ...(await exportPostReleaseReviewsCsv()) })],
  [
    '/api/search',
    async (_, q) => {
      const queryText = q.get('q') ?? '';
      const base = await searchAll(queryText);
      if (!isLiveDdkSearchEnabled()) return ok(base);
      return ok(
        await defaultDdkSearchClient().searchWithFallback(base, {
          query: queryText,
          dataset: text(q, 'dataset'),
          limit: int(q, 'limit'),
        }),
      );
    },
  ],
  ['/api/search-index', async () => ok(await getSearchIndex())],
];

/** The parts of an address that a pattern leaves open, or null when it doesn't fit. */
function matchPath(pattern: string, path: string): string[] | null {
  const want = pattern.split('/');
  let have: string[];
  try {
    have = path.split('/').map(decodeURIComponent);
  } catch {
    return null; // Not a well-formed address.
  }
  if (want.length !== have.length) return null;
  const args: string[] = [];
  for (const [i, part] of want.entries()) {
    if (part.startsWith(':')) args.push(have[i]!);
    else if (part !== have[i]) return null;
  }
  return args;
}

/** Answers one address, or returns null when it isn't one of ours. */
export async function handleApi(path: string, query: URLSearchParams): Promise<ApiResult | null> {
  for (const [pattern, handler] of ROUTES) {
    const args = matchPath(pattern, path);
    if (args) return handler(args, query);
  }
  return null;
}
