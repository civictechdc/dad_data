// Include the opening year's disclosures in the HTML for readers without JavaScript.
// React escapes the survey text. With scripts on, the place page renders the selected year instead.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { UnusualBox } from '../client/components/Inconsistent.js';
import type { UnusualNumbers } from '../server/types.js';

export interface PlaceNotes {
  year: number;
  stateName?: string;
  unusual: UnusualNumbers | null;
  unusualTotal?: UnusualNumbers | null;
}

export function placeNotes({ year, stateName, unusual, unusualTotal }: PlaceNotes): string {
  if (!unusual && !unusualTotal) return '';
  return renderToStaticMarkup(
    <MemoryRouter>
      {unusualTotal && (
        <UnusualBox
          id={unusual ? 'unusual-state-numbers' : 'unusual-numbers'}
          data={unusualTotal}
          year={year}
          stateName={stateName}
        />
      )}
      {unusual && <UnusualBox id="unusual-numbers" data={unusual} year={year} stateName={stateName} />}
    </MemoryRouter>,
  );
}
