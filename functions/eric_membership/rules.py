"""Bitemporal ERIC membership timeline loader and cycle-level classifier.

Pure stdlib + pandas + pyarrow rules over the public ERIC timeline CSV (zero network/R2/PII);
entrypoints: load_eric_timeline, derive_eric_cycle_membership, federal_general_election_day.
Derived from MIT-licensed eavs_clc (b670ddbd07); see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

from collections.abc import Sequence
import csv
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from pathlib import Path
import re

import pandas as pd
import pyarrow as pa

ERIC_TIMELINE_PATH: Path = Path(__file__).resolve().parent / "eric_membership_timeline.csv"

# 50 states + DC + 5 territories covered by EAVS (exact parity with eavs.fips.EAVS_STATE_ABBRS).
EAVS_STATE_ABBRS: frozenset[str] = frozenset(
    {
        "AK",
        "AL",
        "AR",
        "AS",
        "AZ",
        "CA",
        "CO",
        "CT",
        "DC",
        "DE",
        "FL",
        "GA",
        "GU",
        "HI",
        "IA",
        "ID",
        "IL",
        "IN",
        "KS",
        "KY",
        "LA",
        "MA",
        "MD",
        "ME",
        "MI",
        "MN",
        "MO",
        "MP",
        "MS",
        "MT",
        "NC",
        "ND",
        "NE",
        "NH",
        "NJ",
        "NM",
        "NV",
        "NY",
        "OH",
        "OK",
        "OR",
        "PA",
        "PR",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VA",
        "VI",
        "VT",
        "WA",
        "WI",
        "WV",
        "WY",
    }
)

ERIC_TIMELINE_COLUMNS: tuple[str, ...] = (
    "state_abbr",
    "state_fips",
    "membership_spell",
    "join_date",
    "join_date_precision",
    "exit_announced_date",
    "exit_effective_date",
    "exit_operational_date",
    "primary_source_url",
    "notes",
)
ERIC_DERIVED_COLUMNS: tuple[str, ...] = (
    "eric_member_election_day",
    "eric_member_intercycle",
    "eric_membership_spell",
    "eric_join_date",
    "eric_exit_announced_date",
    "eric_exit_effective_date",
    "eric_exit_operational_date",
)
ERIC_INTERCYCLE_STATUSES: tuple[str, ...] = (
    "exited_mid_cycle",
    "full_cycle_member",
    "joined_mid_cycle",
    "non_member",
    "rejoined_mid_cycle",
)
_VALID_JOIN_PRECISIONS: frozenset[str] = frozenset({"day", "month", "year"})
_FIPS2_RE: re.Pattern[str] = re.compile(r"\A[0-9]{2}\Z")
_INT_RE: re.Pattern[str] = re.compile(r"[+-]?[0-9]+")
_DIGITS_RE: re.Pattern[str] = re.compile(r"[0-9]+")
_EXTRA = object()
_MISSING = object()

_ERIC_TIMELINE_SCHEMA: pa.Schema = pa.schema(
    [
        (col, pa.int64() if col == "membership_spell" else pa.string())
        for col in ERIC_TIMELINE_COLUMNS
    ]
)
_ERIC_CYCLE_SCHEMA: pa.Schema = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("eric_member_election_day", pa.bool_()),
        ("eric_member_intercycle", pa.string()),
        ("eric_membership_spell", pa.int64()),
        ("eric_join_date", pa.string()),
        ("eric_exit_announced_date", pa.string()),
        ("eric_exit_effective_date", pa.string()),
        ("eric_exit_operational_date", pa.string()),
    ]
)


def federal_general_election_day(year: int) -> date:
    """Return Tuesday after the first Monday in November for even `year` (e.g. 2024-11-05)."""
    if not isinstance(year, int) or isinstance(year, bool) or year % 2 != 0:
        raise ValueError(f"Federal general election year must be an even integer, got {year!r}.")
    return date(year, 11, 2 + (7 - date(year, 11, 1).weekday()) % 7)


def _unwrap_scalar(raw: object) -> object:
    return raw.as_py() if isinstance(raw, pa.Scalar) else raw


def _parse_iso(val: object, *, field: str, label: str) -> date | None:
    unwrapped = _unwrap_scalar(val)
    if unwrapped is None:
        return None
    if not pd.api.types.is_scalar(unwrapped):
        raise ValueError(f"Invalid ISO date {val!r} for {field} ({label}).")
    if pd.isna(unwrapped):
        return None
    text = str(unwrapped).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO date {text!r} for {field} ({label}).") from exc


@dataclass(frozen=True)
class _EricSpell:
    spell: int
    join_dt: date
    exit_ann: date | None
    exit_eff: date | None
    exit_op: date | None

    @classmethod
    def from_row(cls, row: dict[str, object], *, spell_num: int, label: str) -> _EricSpell:
        join_dt = _parse_iso(row["join_date"], field="join_date", label=label)
        if join_dt is None:
            raise ValueError(f"Missing required join_date for {label}.")
        fields = ("exit_announced_date", "exit_effective_date", "exit_operational_date")
        ann, eff, op = (_parse_iso(row[f], field=f, label=label) for f in fields)
        return cls(spell=spell_num, join_dt=join_dt, exit_ann=ann, exit_eff=eff, exit_op=op)

    def meta_tuple(self) -> tuple[int, str, str | None, str | None, str | None]:
        exits = (self.exit_ann, self.exit_eff, self.exit_op)
        return (
            self.spell,
            self.join_dt.isoformat(),
            *(d.isoformat() if d else None for d in exits),
        )


def _rows_to_arrow_frame(
    rows: list[tuple[object, ...]],
    schema: pa.Schema,
) -> pd.DataFrame:
    arrays = [
        pa.array([row[idx] for row in rows], type=field.type) for idx, field in enumerate(schema)
    ]
    return pa.Table.from_arrays(arrays, schema=schema).to_pandas(types_mapper=pd.ArrowDtype)


def _coerce_state(raw: object) -> str:
    val = _unwrap_scalar(raw)
    if val is None or not pd.api.types.is_scalar(val) or pd.isna(val) or not isinstance(val, str):
        raise ValueError(f"Invalid, null or blank state_abbr {raw!r}.")
    text = val.strip().upper()
    if not text:
        raise ValueError(f"Invalid, null or blank state_abbr {raw!r}.")
    return text


def _coerce_year(raw: object) -> int:
    val = _unwrap_scalar(raw)
    err = f"Federal general election year must be an even integer, got {raw!r}."
    if (
        val is None
        or not pd.api.types.is_scalar(val)
        or pd.isna(val)
        or isinstance(val, bool)
        or pd.api.types.is_bool(val)
        or pd.api.types.is_float(val)
    ):
        raise ValueError(err)
    if pd.api.types.is_integer(val):
        return int(val)
    if isinstance(val, str) and _INT_RE.fullmatch(text := val.strip()):
        return int(text)
    raise ValueError(err)


def _coerce_positive_spell(raw: object, *, label: str) -> int:
    val = _unwrap_scalar(raw)
    err = f"Invalid membership_spell {raw!r} for {label}."
    if (
        val is None
        or not pd.api.types.is_scalar(val)
        or pd.isna(val)
        or isinstance(val, bool)
        or pd.api.types.is_bool(val)
        or pd.api.types.is_float(val)
    ):
        raise ValueError(err)
    if pd.api.types.is_integer(val):
        spell_num = int(val)
    elif isinstance(val, str) and _DIGITS_RE.fullmatch(text := val.strip()):
        spell_num = int(text)
    else:
        raise ValueError(err)
    if spell_num < 1:
        raise ValueError(err)
    return spell_num


def _validate_spell_chronology(sp: _EricSpell, *, label: str) -> None:
    if any(dt is not None and dt < sp.join_dt for dt in (sp.exit_ann, sp.exit_eff, sp.exit_op)):
        raise ValueError(f"Exit date precedes join_date ({sp.join_dt}) for {label}.")
    if sp.exit_eff and (
        (sp.exit_ann and sp.exit_ann > sp.exit_eff) or (sp.exit_op and sp.exit_op > sp.exit_eff)
    ):
        raise ValueError(f"Announced/operational exit exceeds exit_effective_date for {label}.")


def _validate_state_spells(by_state: dict[str, list[_EricSpell]]) -> None:
    for st, spells in by_state.items():
        ordered = sorted(spells, key=lambda s: s.spell)
        for prev, curr in pairwise(ordered):
            if (
                prev.exit_eff is None
                or prev.exit_eff > curr.join_dt
                or (prev.exit_op is not None and prev.exit_op > curr.join_dt)
            ):
                raise ValueError(f"Overlapping ERIC spells for {st}: {prev.spell} vs {curr.spell}.")


def load_eric_timeline(path: Path = ERIC_TIMELINE_PATH) -> pd.DataFrame:
    """Load and validate the audited bitemporal ERIC membership interval CSV."""
    csv_path = Path(path)
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f, restkey=_EXTRA, restval=_MISSING)
        if tuple(reader.fieldnames or ()) != ERIC_TIMELINE_COLUMNS:
            raise ValueError(f"ERIC timeline {csv_path} columns != {ERIC_TIMELINE_COLUMNS}.")
        rows = list(reader)
    if not rows:
        raise ValueError(f"ERIC timeline {csv_path} contains no membership spells.")

    cleaned_rows: list[tuple[object, ...]] = []
    seen_keys: set[tuple[str, int]] = set()
    fips_by_state: dict[str, str] = {}
    by_state: dict[str, list[_EricSpell]] = {}

    for i, raw in enumerate(rows, start=2):
        if _EXTRA in raw or any(v is _MISSING for v in raw.values()):
            raise ValueError(f"ERIC timeline {csv_path} row {i} has wrong column count.")
        st = (raw["state_abbr"] or "").strip().upper()
        if st not in EAVS_STATE_ABBRS:
            raise ValueError(f"Invalid or unknown state_abbr {raw['state_abbr']!r} at row {i}.")
        fips = (raw["state_fips"] or "").strip()
        if not _FIPS2_RE.match(fips):
            raise ValueError(f"Invalid 2-digit state_fips {fips!r} for {st} row {i}.")
        if fips_by_state.setdefault(st, fips) != fips:
            raise ValueError(f"Inconsistent state_fips for {st}: {fips_by_state[st]} vs {fips}.")
        spell_num = _coerce_positive_spell(raw["membership_spell"], label=f"{st} row {i}")
        if (st, spell_num) in seen_keys:
            raise ValueError(f"Duplicate ERIC timeline primary key ({st!r}, {spell_num}) row {i}.")
        seen_keys.add((st, spell_num))

        label = f"{st} spell {spell_num}"
        sp = _EricSpell.from_row(raw, spell_num=spell_num, label=label)
        precision = (raw["join_date_precision"] or "").strip().lower()
        if precision not in _VALID_JOIN_PRECISIONS:
            raise ValueError(f"Invalid join_date_precision {precision!r} for {label}.")
        _validate_spell_chronology(sp, label=label)
        source_url = (raw["primary_source_url"] or "").strip()
        if not source_url.startswith("https://"):
            raise ValueError(f"primary_source_url must start with https:// for {label}.")

        by_state.setdefault(st, []).append(sp)
        meta = sp.meta_tuple()
        notes = (raw["notes"] or "").strip() or None
        cleaned_rows.append((st, fips, meta[0], meta[1], precision, *meta[2:], source_url, notes))

    _validate_state_spells(by_state)
    return _rows_to_arrow_frame(cleaned_rows, _ERIC_TIMELINE_SCHEMA)


def derive_eric_cycle_membership(
    timeline_df: pd.DataFrame | None = None,
    *,
    years: Sequence[int] = (2012, 2014, 2016, 2018, 2020, 2022, 2024, 2026),
    states: Sequence[str] | None = None,
    use_operational_exit: bool = True,
    timeline_path: Path = ERIC_TIMELINE_PATH,
) -> pd.DataFrame:
    """Derive cycle-level ERIC membership for each `(Year, State_Abbr)` from bitemporal spells.

    Evaluates `(t_start, t_end]` between consecutive federal general election days, using
    `exit_operational_date` when `use_operational_exit=True` and non-null else
    `exit_effective_date`. Note: `eric_exit_*` dates are spell-level metadata carried on
    every cycle row overlapping that spell; filter on
    `eric_member_intercycle == "exited_mid_cycle"` to identify mid-cycle exits.
    """
    if not isinstance(use_operational_exit, bool):
        raise TypeError(f"use_operational_exit must be a bool, got {use_operational_exit!r}.")
    if isinstance(states, (str, bytes)):
        raise TypeError("states must be a sequence of state codes, not a single string.")
    timeline = load_eric_timeline(timeline_path) if timeline_df is None else timeline_df
    req = set(ERIC_TIMELINE_COLUMNS[:8]) - {"state_fips", "join_date_precision"}
    if missing := sorted(req - set(timeline.columns)):
        raise ValueError(f"ERIC timeline DataFrame missing required column(s): {missing}")

    year_windows = [
        (y, federal_general_election_day(y - 2), federal_general_election_day(y))
        for y in dict.fromkeys(_coerce_year(y) for y in years)
    ]
    target_states = (
        sorted(EAVS_STATE_ABBRS)
        if states is None
        else list(dict.fromkeys(_coerce_state(s) for s in states))
    )

    parsed_records: list[tuple[str, int, dict[str, object]]] = []
    seen_keys: set[tuple[str, int]] = set()
    for i, row in enumerate(timeline.to_dict(orient="records"), start=1):
        st = _coerce_state(row["state_abbr"])
        spell_num = _coerce_positive_spell(row["membership_spell"], label=f"{st} row {i}")
        if (st, spell_num) in seen_keys:
            raise ValueError(
                "ERIC timeline contains duplicate (state_abbr, membership_spell) rows."
            )
        seen_keys.add((st, spell_num))
        parsed_records.append((st, spell_num, row))

    spells_by_state: dict[str, list[tuple[_EricSpell, date | None]]] = {}
    raw_spells_by_state: dict[str, list[_EricSpell]] = {}
    for st, spell_num, row in sorted(parsed_records, key=lambda item: (item[0], item[1])):
        label = f"{st} spell {spell_num}"
        sp = _EricSpell.from_row(row, spell_num=spell_num, label=label)
        _validate_spell_chronology(sp, label=label)
        eff_end = sp.exit_op if (use_operational_exit and sp.exit_op is not None) else sp.exit_eff
        spells_by_state.setdefault(st, []).append((sp, eff_end))
        raw_spells_by_state.setdefault(st, []).append(sp)

    _validate_state_spells(raw_spells_by_state)

    out_rows: list[tuple[object, ...]] = []
    for year, t_start, t_end in year_windows:
        for st in target_states:
            pairs = spells_by_state.get(st, ())
            active = [sp for sp, e in pairs if sp.join_dt <= t_end and (e is None or e > t_end)]
            if len(active) > 1:
                raise ValueError(f"Multiple overlapping ERIC spells active for {st} on {t_end}.")
            if active:
                rel: _EricSpell | None = active[0]
                member_ed = True
                intercycle = (
                    "full_cycle_member"
                    if rel.join_dt <= t_start
                    else ("rejoined_mid_cycle" if rel.spell >= 2 else "joined_mid_cycle")
                )
            else:
                member_ed = False
                exited = [
                    sp
                    for sp, e in pairs
                    if sp.join_dt <= t_end and e is not None and t_start < e <= t_end
                ]
                intercycle, rel = (
                    ("exited_mid_cycle", exited[-1]) if exited else ("non_member", None)
                )

            meta = rel.meta_tuple() if rel else (None, None, None, None, None)
            out_rows.append((year, st, member_ed, intercycle, *meta))

    out = _rows_to_arrow_frame(out_rows, _ERIC_CYCLE_SCHEMA)
    return out.sort_values(["Year", "State_Abbr"], kind="mergesort").reset_index(drop=True)
