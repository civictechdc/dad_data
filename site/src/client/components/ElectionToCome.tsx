import { Link } from 'react-router-dom';
import type { SurveyToCome } from '../../server/survey-to-come';

/** When the federal survey reports on the last election, and what the site already has on it. */
export function ElectionToCome({ toCome, link }: { toCome: SurveyToCome; link: string }) {
  return (
    <>
      {toCome.text}{' '}
      <Link to="/topics/laws" className={link}>
        {toCome.year} voting rules
      </Link>
      {toCome.hasTurnout && (
        <>
          ,{' '}
          <Link to="/topics/votes#panel-newest-turnout-heading" className={link}>
            turnout in every state
          </Link>
        </>
      )}{' '}
      and some state and postal records are already on the topic pages.
    </>
  );
}
