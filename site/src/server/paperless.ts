/**
 * How common voting machines with no paper record are, from the federal survey. Pure function over the loaded store,
 * shared by the finding and the topic page so that both give the same share. Entry point: paperlessSeries.
 */
import { cleanNumeric } from './analytics.js';
import type { CoreStore } from './core-store.js';
import type { TimeSeriesPoint } from './types.js';

/** The share of election offices that reported such machines each year, in the 50 states and D.C. A state that left the question blank is in neither count. */
export function paperlessSeries(store: Pick<CoreStore, 'statesByAbbr' | 'mart5ByStateYear'>, years: readonly number[]): TimeSeriesPoint[] {
  return years.map((year) => {
    let using = 0;
    let all = 0;
    for (const st of store.statesByAbbr.values()) {
      if (st.isTerritory) continue;
      const row = store.mart5ByStateYear.get(`${year}:${st.abbr}`);
      const p = cleanNumeric(row?.eavs_paperless_dre_jurisdictions);
      const t = cleanNumeric(row?.eavs_jurisdiction_count);
      if (p !== null && t !== null && t > 0) {
        using += p;
        all += t;
      }
    }
    return { year, value: all > 0 ? using / all : null, peerMedian: null, peerP25: null, peerP75: null, numerator: using, denominator: all };
  });
}
