import React, { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { percent } from '../../percent';
import { countyPath, statePath } from '../../places';
import type {
  CureGroup, EricExitStateSparkline, CountyMailTrip,
} from '../../server/mail-roll-essay';
import { SortableTable } from './SortableTable';
import { ShowNumbersToggle } from './UiPrimitives';

export const pct = (v: number | null, digits = 1) =>
  v === null || !Number.isFinite(v) ? 'Not reported' : `${(v * 100).toFixed(digits)}%`;
export const capital = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
export const count = (v: number | null) => v === null ? 'Not reported' : v.toLocaleString('en-US');
export const dropBox = (available: boolean | null) => available === null
  ? 'Drop-box access not reported' : available ? 'Drop boxes available' : 'Office reported zero drop boxes';

export function CountyLink({ row }: { row: CountyMailTrip }) {
  return <Link className="text-[var(--blue)] underline underline-offset-2" to={countyPath(row.stateAbbr, row.countyFips)}>{row.countyName}, {row.stateAbbr}</Link>;
}

function Numbers({ caption, children }: { caption: string; children: React.ReactNode }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  return (
    <div className="min-w-0 space-y-3">
      <ShowNumbersToggle open={open} onToggle={() => setOpen(!open)} controlsId={id} />
      <div hidden={!open} id={id} role="region" aria-label={caption} tabIndex={0} className="table-scroll">
        {children}
      </div>
    </div>
  );
}

export function RaceNumbers({ groups }: { groups: readonly CureGroup[] }) {
  const caption = 'North Carolina mail ballots fixed, by county and by the race voters reported';
  return (
    <Numbers caption={caption}>
      <SortableTable caption={caption} rows={groups.flatMap(g => g.counties)} columns={[
        { label: 'County', value: r => r.countyName },
        { label: 'Voters', value: r => capital(r.voters) },
        { label: 'Fixed', value: r => r.own.fixed },
        { label: 'Flagged', value: r => r.own.flagged },
        { label: 'Share fixed', value: r => r.own.fixed / r.own.flagged },
        { label: 'White voters, fixed', value: r => r.white.fixed },
        { label: 'White voters, flagged', value: r => r.white.flagged },
        { label: 'White voters, share fixed', value: r => r.white.fixed / r.white.flagged },
      ]} empty="No groups to show.">
        {r => (
          <tr key={`${r.countyName}-${r.voters}`}>
            <th scope="row">{r.countyName}</th><td>{capital(r.voters)}</td>
            {[r.own, r.white].flatMap((b, i) => [
              <td key={`fixed-${i}`}>{count(b.fixed)}</td>, <td key={`flagged-${i}`}>{count(b.flagged)}</td>, <td key={`share-${i}`}>{percent(b.fixed / b.flagged, 1)}</td>,
            ])}
          </tr>
        )}
      </SortableTable>
    </Numbers>
  );
}

export function ExitNumbers({ rows }: { rows: readonly EricExitStateSparkline[] }) {
  const caption = 'Address checks and people taken off the voter list after moving in states that left ERIC';
  const reports = rows.flatMap(s => [s.before, s.after]);
  return (
    <Numbers caption={caption}>
      <SortableTable caption={caption} rows={reports} columns={[
        { label: 'State', value: r => r.stateName },
        { label: 'Year', value: r => r.year },
        { label: 'Registered voters', value: r => r.registeredVoters },
        { label: 'Notices sent', value: r => r.confnotcTot },
        { label: 'At least this many because a voter may have moved or hadn’t voted', value: r => r.movedOrNotVotedNotices ?? null },
        { label: 'Unanswered notices', value: r => r.pairedUnretNum ?? null },
        { label: 'Sent by offices reporting both counts', value: r => r.pairedUnretDen ?? null },
        { label: 'Taken off after moving', value: r => r.movedRemovals },
        { label: 'Counties reporting moves in both years', value: r => r.movedMatchedCountyCount ?? null },
        { label: 'Counties in either year', value: r => r.movedTotalCountyCount ?? null },
      ]} empty="No states have comparable reports.">
        {r => (
          <tr key={`${r.year}-${r.stateAbbr}`}>
            <th scope="row"><Link className="text-[var(--blue)] underline underline-offset-2" to={statePath(r.stateAbbr)}>{r.stateName}</Link></th>
            <td>{r.year}</td><td>{count(r.registeredVoters)}</td><td>{count(r.confnotcTot)}</td>
            <td>{count(r.movedOrNotVotedNotices ?? null)}</td>
            <td>{count(r.pairedUnretNum ?? null)}</td><td>{count(r.pairedUnretDen ?? null)}</td>
            <td>{count(r.movedRemovals)}</td><td>{count(r.movedMatchedCountyCount ?? null)}</td>
            <td>{count(r.movedTotalCountyCount ?? null)}</td>
          </tr>
        )}
      </SortableTable>
    </Numbers>
  );
}
