import React, { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { countyPath, statePath } from '../../places';
import type {
  CureGapDumbbellRow, EricExitStateSparkline, RankedCountyMailExposure,
} from '../../server/mail-roll-essay';
import { SortableTable } from './SortableTable';
import { ShowNumbersToggle } from './UiPrimitives';

export const pct = (v: number | null, digits = 1) =>
  v === null || !Number.isFinite(v) ? 'Not reported' : `${(v * 100).toFixed(digits)}%`;
export const count = (v: number | null) => v === null ? 'Not reported' : v.toLocaleString('en-US');
export const dropBox = (available: boolean | null) => available === null
  ? 'Drop-box access not reported' : available ? 'Drop boxes available' : 'Office reported zero drop boxes';

export function CountyLink({ row }: { row: RankedCountyMailExposure }) {
  return <Link to={countyPath(row.stateAbbr, row.countyFips)}>{row.countyName}, {row.stateAbbr}</Link>;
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

export function CountyNumbers({ rows, caption }: { rows: readonly RankedCountyMailExposure[]; caption: string }) {
  return (
    <Numbers caption={caption}>
      <SortableTable caption={caption} rows={[...rows]} columns={[
        { label: 'County', value: r => r.countyName },
        { label: 'Score', value: r => r.exposureScore },
        { label: 'Residents over 50 miles from a plant', value: r => r.rtoGt50MiShare },
        { label: 'Share voting by mail', value: r => r.mailBallotShare },
        { label: 'Drop boxes', value: r => dropBox(r.hasDropboxAccess) },
        { label: 'Mail ballots returned', value: r => r.mailReturnedCount },
        { label: 'Rejected as late', value: r => r.mailLateRejectedCount },
        { label: 'Signature did not match', value: r => r.mailSignatureRejectedCount },
      ]}>
        {r => (
          <tr key={r.countyFips}>
            <th scope="row"><CountyLink row={r} /></th>
            <td>{pct(r.exposureScore, 2)}</td><td>{pct(r.rtoGt50MiShare, 2)}</td><td>{pct(r.mailBallotShare, 2)}</td>
            <td>{dropBox(r.hasDropboxAccess)}</td><td>{count(r.mailReturnedCount)}</td>
            <td>{count(r.mailLateRejectedCount)}</td><td>{count(r.mailSignatureRejectedCount)}</td>
          </tr>
        )}
      </SortableTable>
    </Numbers>
  );
}

export function RaceNumbers({ rows, adjusted }: { rows: readonly CureGapDumbbellRow[]; adjusted: boolean }) {
  const caption = 'North Carolina mail ballot fixes by self-reported race, unsuppressed counties only';
  return (
    <Numbers caption={caption}>
      <SortableTable caption={caption} rows={[...rows]} columns={[
        { label: 'Self-reported race', value: r => r.groupLabel },
        { label: 'Counties shown', value: r => r.unsuppressedCountyCount },
        { label: 'Ballots fixed', value: r => r.curedCount },
        { label: 'Ballots flagged', value: r => r.flaggedCount },
        { label: 'Share fixed', value: r => r.unadjustedCureRate },
        ...(adjusted ? [{ label: 'Share after adjustment', value: (r: CureGapDumbbellRow) => r.controlledCureRate }] : []),
      ]} empty="No groups to show.">
        {r => (
          <tr key={r.race}>
            <th scope="row">{r.groupLabel}</th><td>{r.unsuppressedCountyCount}</td>
            <td>{count(r.curedCount)}</td><td>{count(r.flaggedCount)}</td><td>{pct(r.unadjustedCureRate, 2)}</td>
            {adjusted && <td>{pct(r.controlledCureRate, 2)}</td>}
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
        { label: 'Unanswered notices', value: r => r.pairedUnretNum ?? null },
        { label: 'Sent by offices reporting both counts', value: r => r.pairedUnretDen ?? null },
        { label: 'Taken off after moving', value: r => r.movedRemovals },
        { label: 'Counties reporting moves in both years', value: r => r.movedMatchedCountyCount ?? null },
        { label: 'Counties in either year', value: r => r.movedTotalCountyCount ?? null },
      ]} empty="No states have comparable reports.">
        {r => (
          <tr key={`${r.year}-${r.stateAbbr}`}>
            <th scope="row"><Link to={statePath(r.stateAbbr)}>{r.stateName}</Link></th>
            <td>{r.year}</td><td>{count(r.registeredVoters)}</td><td>{count(r.confnotcTot)}</td>
            <td>{count(r.pairedUnretNum ?? null)}</td><td>{count(r.pairedUnretDen ?? null)}</td>
            <td>{count(r.movedRemovals)}</td><td>{count(r.movedMatchedCountyCount ?? null)}</td>
            <td>{count(r.movedTotalCountyCount ?? null)}</td>
          </tr>
        )}
      </SortableTable>
    </Numbers>
  );
}
