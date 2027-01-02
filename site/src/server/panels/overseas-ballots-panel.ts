/**
 * `/questions/uocava`: how many ballots from the military and abroad were rejected in each election since 2008,
 * from the table `overseas-ballots-state`. Empty until a release has the table.
 */
import { statePath } from '../../places.js';
import { percent } from '../../percent.js';
import { boolVal, cleanNumeric, computeQuantiles, MIN_PEERS, str } from '../analytics.js';
import { is50StateOrDc, type CoreStore } from '../core-store.js';
import { countStates, perHundred, perHundredShort, yearSpan } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel } from '../types.js';

export const OVERSEAS_BALLOTS_TABLE = 'overseas-ballots-state';
const COLUMNS = [
  'Year',
  'State_Abbr',
  'overseas_ballots_counted',
  'overseas_ballots_rejected',
  'rejected_not_needed',
  'rejection_rate',
  'is_outcome_unclear',
];
const FIRST_STATES = 10;

function formatBackupNote(year: number, notNeeded: number): string {
  if (notNeeded <= 0) return '';
  if (notNeeded >= 100) {
    const rounded = (Math.round(notNeeded / 100) * 100).toLocaleString('en-US');
    return `Of the ballots rejected in ${year}, about ${rounded} were backups of voters whose regular ballot came and was counted, so those votes weren’t lost. `;
  }
  const exact = Math.round(notNeeded);
  if (exact <= 0) return '';
  return exact === 1
    ? `Of the ballots rejected in ${year}, 1 was a backup of a voter whose regular ballot came and was counted, so that vote wasn’t lost. `
    : `Of the ballots rejected in ${year}, ${exact.toLocaleString('en-US')} were backups of voters whose regular ballot came and was counted, so those votes weren’t lost. `;
}

export async function overseasBallotsPanels(
  store: CoreStore,
  load: (alias: string, columns: string[]) => Promise<Array<Record<string, unknown>>> = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const rows = (await load(OVERSEAS_BALLOTS_TABLE, COLUMNS))
    .map((r) => {
      const counted = cleanNumeric(r.overseas_ballots_counted);
      const rejected = cleanNumeric(r.overseas_ballots_rejected);
      return {
        year: cleanNumeric(r.Year) ?? 0,
        state: str(r.State_Abbr).toUpperCase(),
        ballots: counted !== null && rejected !== null ? counted + rejected : null,
        notNeeded: cleanNumeric(r.rejected_not_needed) ?? 0,
        rate: cleanNumeric(r.rejection_rate, { maxRate: 1 }),
        unclear: boolVal(r.is_outcome_unclear) === true,
      };
    })
    .filter((r) => r.year > 0 && Number.isInteger(r.year) && is50StateOrDc(store, r.state));
  const at = new Map(rows.map((r) => [`${r.year}:${r.state}`, r]));
  const states = [...new Set(rows.map((r) => r.state))];

  // Elections for president only: far fewer people vote from abroad in between, and the two kinds would zigzag.
  const elections = [...new Set(rows.map((r) => r.year))].filter((year) => year % 4 === 0).sort((a, b) => a - b);
  const clearRate = (year: number, state: string) => {
    const r = at.get(`${year}:${state}`);
    return r && !r.unclear ? r.rate : null;
  };
  // The same states in every election. Other states each time would move the typical one by themselves.
  const same = states.filter((state) => elections.every((year) => clearRate(year, state) !== null));
  if (elections.length < 2 || same.length < MIN_PEERS) return [];

  const typical = (year: number, among: string[]) => computeQuantiles(among.map((state) => clearRate(year, state)))!.median;
  const points = elections.map((year) => ({ year, value: typical(year, same), detail: `the typical one of ${countStates(same)}` }));
  const [first, latest] = [points[0]!, points.at(-1)!];
  const lowest = points.reduce((low, p) => (p.value < low.value ? p : low));
  const all = states.filter((state) => clearRate(latest.year, state) !== null);
  const notNeeded = rows.filter((r) => r.year === latest.year).reduce((sum, r) => sum + r.notNeeded, 0);
  const nameOf = (abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
  const shown = [...elections].reverse();
  const newest = (state: string) => at.get(`${latest.year}:${state}`);
  const rankOf = (state: string) => {
    const r = newest(state);
    if (!r || r.rate === null) return { group: 2, rate: -1 };
    return r.unclear ? { group: 1, rate: r.rate } : { group: 0, rate: r.rate };
  };

  return [
    {
      id: 'overseas-ballots-since',
      eyebrow: `Federal election survey, ${yearSpan(elections)}`,
      heading: 'Are fewer of these ballots rejected than before?',
      text:
        `In ${first.year}, the typical state rejected ${perHundred(first.value)} ballots that came back from the military and abroad. In ${latest.year} it was ${perHundredShort(latest.value)}. ` +
        (lowest.value < first.value && lowest.value < latest.value ? `The lowest was ${perHundredShort(lowest.value)}, in ${lowest.year}. ` : '') +
        `This compares the same states every time: ${countStates(same)} with clear numbers for all of these elections.` +
        (all.length > same.length ? ` In all ${countStates(all)} with clear numbers for ${latest.year}, the typical one rejected ${perHundredShort(typical(latest.year, all))}.` : ''),
      trend: [
        {
          label: 'Ballots rejected',
          text: 'Ballots rejected, as a share of those counted or rejected, in the typical state. Elections for president only.',
          lines: [{ label: 'Rejected', points }],
        },
      ],
      table: {
        firstRows: FIRST_STATES,
        columns: ['State', ...shown.map((year) => `Rejected, ${year}`), `Ballots, ${latest.year}`],
        rows: states
          .sort((a, b) => {
            const ra = rankOf(a);
            const rb = rankOf(b);
            return ra.group - rb.group || rb.rate - ra.rate || nameOf(a).localeCompare(nameOf(b));
          })
          .map((state) => {
            const latestRow = newest(state);
            const latestBallots = latestRow && latestRow.rate !== null && latestRow.ballots !== null ? latestRow.ballots : null;
            return [
              { text: nameOf(state), to: statePath(state) },
              ...shown.map((year) => {
                const r = at.get(`${year}:${state}`);
                return r === undefined || r.rate === null
                  ? { text: 'No number', missing: true as const }
                  : { text: `${percent(r.rate, 1)}${r.unclear ? ', unclear' : ''}`, sort: r.rate };
              }),
              latestBallots !== null
                ? { text: latestBallots.toLocaleString('en-US'), sort: latestBallots }
                : { text: 'No number', missing: true as const },
            ];
          }),
      },
      note:
        'These shares include federal write-in ballots, a backup voters can send when their ballot doesn’t reach them in time (up to 2016 the survey counted both kinds together), and divide rejections by ballots counted plus rejected rather than ballots returned, so a state can have a different share here than on the map. ' +
        formatBackupNote(latest.year, notNeeded) +
        '“No number” means that offices with less than 80% of the ballots sent out gave both counts. “Unclear” means that the ballots counted and rejected are more than a quarter above or below those that came back, so one of the numbers may be wrong.',
      link: { label: 'See all numbers, midterm elections included', to: `/data/${OVERSEAS_BALLOTS_TABLE}` },
    },
  ];
}
