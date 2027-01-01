"""Planted-error & institutional-shock scenario runners executing real `sources/survey_*.sql` rules.

Composes `scripts/survey_check_engine.py` with:
  1. 12 stratified real-world EAVS error classes (including subtle quiet errors & coherent scale shifts),
  2. 6 realistic institutional-shock negative controls (with county-level heterogeneity, measuring false
     positives on legitimate structural shifts such as universal-mail adoption or AVR surges),
  3. High-level entrypoints for both full real-EAVS runs (`evaluate_real_survey_checks`) and fast offline
     CI fixture runs (`evaluate_survey_rules_synthetic`).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import random
import sys
from typing import Any

import duckdb


def _load_engine():
    try:
        from scripts import survey_check_engine as mod

        return mod
    except ModuleNotFoundError:
        sibling = Path(__file__).resolve().with_name("survey_check_engine.py")
        spec = importlib.util.spec_from_file_location("survey_check_engine", sibling)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules.setdefault(spec.name, mod)
        spec.loader.exec_module(mod)
        return mod


_eng = _load_engine()
CHECK_TESTS_CSV_FIELDS = _eng.CHECK_TESTS_CSV_FIELDS
DEFAULT_DATE = _eng.DEFAULT_DATE
DEFAULT_SEED = _eng.DEFAULT_SEED
DETECTION_RULES = _eng.DETECTION_RULES
ShockCase = _eng.ShockCase
SurveyPlantedCase = _eng.SurveyPlantedCase
format_check_tests_row = _eng.format_check_tests_row
run_real_survey_checks = _eng.run_real_survey_checks
summarize_benchmark = _eng.summarize_benchmark


def _make_case(
    case_id: str,
    error_class: str,
    row: dict[str, Any],
    questions: tuple[str, ...],
    *,
    partner: dict[str, Any] | None = None,
) -> SurveyPlantedCase:
    own_voters = round(float(row["regist_tot"]))
    partner_voters = round(float(partner["regist_tot"])) if partner else 0
    voters = own_voters + partner_voters
    return SurveyPlantedCase(
        case_id=case_id,
        error_class=error_class,
        eavs_row_id=str(row["eavs_row_id"]),
        state_abbr=str(row["State_Abbr"]),
        year=int(row["Year"]),
        office_code=str(row["office_code"]),
        place_id=str(row["place_id"]),
        county_fips=str(row["county_fips_2022"]),
        office_name=str(row["office_name"]),
        stratum=_eng.stratum_for_voters(own_voters),
        voters=voters,
        questions=questions,
        partner_row_id=str(partner["eavs_row_id"]) if partner else "",
        partner_place_id=str(partner["place_id"]) if partner else "",
        partner_office_name=str(partner["office_name"]) if partner else "",
    )


def _scale_balanced_notice_lists(
    con: duckdb.DuckDBPyConnection,
    eavs_row_id: str,
    scale: float,
) -> list[str]:
    """Scale `confnotc_tot` plus both additive sub-lists (`confnotc_*`, `confrsn_*`) conserving sums."""
    rows = con.execute(
        """
        SELECT question, number
        FROM survey_numbers_clean
        WHERE eavs_row_id = ?
          AND (question LIKE 'confnotc_%' OR question LIKE 'confrsn_%')
          AND number > 0
        """,
        [eavs_row_id],
    ).fetchall()
    by_q = {str(q): float(v) for q, v in rows}
    if "confnotc_tot" not in by_q:
        return []
    old_tot = by_q["confnotc_tot"]
    new_tot = float(max(1, round(old_tot * scale)))
    _eng.upsert_number(con, eavs_row_id, "confnotc_tot", new_tot)
    updated = ["confnotc_tot"]

    for prefix in ("confnotc_", "confrsn_"):
        parts = [
            (q, v) for q, v in sorted(by_q.items()) if q.startswith(prefix) and q != "confnotc_tot"
        ]
        if not parts:
            continue
        old_sum = sum(v for _, v in parts)
        scaled = [(q, float(max(1, round(v * scale)))) for q, v in parts]
        if abs(old_sum - old_tot) <= 1.0:
            residual = new_tot - sum(v for _, v in scaled)
            max_i = max(range(len(scaled)), key=lambda i: scaled[i][1])
            q_max, v_max = scaled[max_i]
            if v_max + residual >= 1.0:
                scaled[max_i] = (q_max, v_max + residual)
        for q, v in scaled:
            _eng.upsert_number(con, eavs_row_id, q, v)
            updated.append(q)
    return updated


def plant_survey_errors(
    con: duckdb.DuckDBPyConnection,
    candidates: list[dict[str, Any]],
    seed: int,
    *,
    per_class: int = 5,
) -> list[SurveyPlantedCase]:
    """Plant stratified realistic errors across 12 real-world EAVS classes with strict disjointness."""
    rng = random.Random(seed)
    shuffled = list(candidates)
    rng.shuffle(shuffled)

    by_office_year: dict[tuple[str, str, int], dict[str, Any]] = {
        (c["State_Abbr"], c["office_code"], int(c["Year"])): c for c in candidates
    }
    by_state_year: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for c in candidates:
        by_state_year.setdefault((c["State_Abbr"], int(c["Year"])), []).append(c)
    for lst in by_state_year.values():
        lst.sort(key=lambda r: (str(r["office_name"]), str(r["eavs_row_id"])))

    used_state_years: set[tuple[str, int]] = set()
    used_offices: set[tuple[str, str]] = set()
    used_counties_year: set[tuple[str, str, int]] = set()
    stratum_counts = {"small": 0, "medium": 0, "large": 0}
    target_per_stratum = max(1, (per_class * 12) // 3)

    def _is_available(c: dict[str, Any]) -> bool:
        st, yr, oc, cf = c["State_Abbr"], int(c["Year"]), c["office_code"], c["county_fips_2022"]
        return (
            (st, yr) not in used_state_years
            and (st, oc) not in used_offices
            and (st, cf, yr) not in used_counties_year
        )

    def _reserve(c: dict[str, Any]) -> None:
        st, yr, oc, cf = c["State_Abbr"], int(c["Year"]), c["office_code"], c["county_fips_2022"]
        used_state_years.add((st, yr))
        used_offices.add((st, oc))
        used_counties_year.add((st, cf, yr))

    def _pick_for_class(predicate: Any, desired_strata: list[str]) -> list[dict[str, Any]]:
        picked: list[dict[str, Any]] = []
        for want_s in desired_strata:
            chosen = None
            for strict in (True, False):
                for c in shuffled:
                    if not _is_available(c) or c in picked:
                        continue
                    s = _eng.stratum_for_voters(float(c["regist_tot"]))
                    if strict and s != want_s:
                        continue
                    if not strict and stratum_counts[s] >= target_per_stratum + 3:
                        continue
                    if predicate(c):
                        chosen = c
                        break
                if chosen is not None:
                    break
            if chosen is not None:
                _reserve(chosen)
                stratum_counts[_eng.stratum_for_voters(float(chosen["regist_tot"]))] += 1
                picked.append(chosen)
        return picked

    error_classes = (
        "part_exceeds_total",
        "list_sum_mismatch",
        "turnout_vs_votes_mismatch",
        "copy_prior_year",
        "neighbor_row_swap",
        "negative_nonsentinel",
        "column_copy_or_swap",
        "extreme_drop_or_spike",
        "zero_with_positive_parts",
        "death_removal_excess",
        "plausible_small_error",
        "consistent_scale_shift",
    )
    base_patterns = [
        ["small", "small", "medium", "medium", "large"],
        ["small", "medium", "medium", "large", "large"],
        ["small", "small", "medium", "large", "large"],
    ]

    cases: list[SurveyPlantedCase] = []
    for ci, err_cls in enumerate(error_classes):
        if per_class == 1:
            pattern = [("small", "medium", "large")[ci % 3]]
        else:
            raw_pat = base_patterns[ci % len(base_patterns)]
            pattern = (raw_pat * ((per_class // len(raw_pat)) + 1))[:per_class]

        if err_cls == "part_exceeds_total":
            chosen = _pick_for_class(
                lambda c: (c["mail_rej_tot"] or 0) >= 15 and (c["mail_rej_late"] or 0) >= 1,
                pattern,
            )
            for k, c in enumerate(chosen):
                if k % 2 == 0 and (c["pworker_tot"] or 0) >= 20 and (c["pworker_ed"] or 0) >= 1:
                    _eng.upsert_number(
                        con, c["eavs_row_id"], "pworker_ed", float(c["pworker_tot"]) + 35.0
                    )
                    qs = ("pworker_ed", "pworker_tot")
                else:
                    _eng.upsert_number(
                        con, c["eavs_row_id"], "mail_rej_late", float(c["mail_rej_tot"]) + 40.0
                    )
                    qs = ("mail_rej_late", "mail_rej_tot")
                cases.append(_make_case(f"{err_cls}_{k + 1}", err_cls, c, qs))

        elif err_cls == "list_sum_mismatch":
            chosen = _pick_for_class(
                lambda c: (
                    (c["remov_tot"] or 0) >= 150
                    and (c["remov_death"] or 0) >= 20
                    and (c["remov_moved"] or 0) >= 20
                ),
                pattern,
            )
            for k, c in enumerate(chosen):
                _eng.upsert_number(
                    con,
                    c["eavs_row_id"],
                    "remov_tot",
                    max(10.0, round(float(c["remov_tot"]) * 0.35)),
                )
                cases.append(_make_case(f"{err_cls}_{k + 1}", err_cls, c, ("remov_tot",)))

        elif err_cls == "turnout_vs_votes_mismatch":
            chosen = _pick_for_class(
                lambda c: (c["pres_votes"] or 0) >= 500 or (c["mid_votes"] or 0) >= 500,
                pattern,
            )
            for k, c in enumerate(chosen):
                factor = 0.68 if k % 2 == 0 else 1.32
                _eng.upsert_number(
                    con, c["eavs_row_id"], "turnout_tot", round(float(c["turnout_tot"]) * factor)
                )
                cases.append(_make_case(f"{err_cls}_{k + 1}", err_cls, c, ("turnout_tot",)))

        elif err_cls == "copy_prior_year":

            def _has_prior_mail(c: dict[str, Any]) -> bool:
                prev = by_office_year.get((c["State_Abbr"], c["office_code"], int(c["Year"]) - 2))
                return (
                    prev is not None
                    and (prev["mail_trans_tot"] or 0) >= 100
                    and (prev["mail_ret"] or 0) >= 80
                    and (c["mail_ret"] or 0) >= 80
                    and abs((prev["mail_ret"] or 0) - (c["mail_ret"] or 0)) >= 25
                )

            chosen = _pick_for_class(_has_prior_mail, pattern)
            for k, c in enumerate(chosen):
                prev = by_office_year[(c["State_Abbr"], c["office_code"], int(c["Year"]) - 2)]
                prev_rows = con.execute(
                    "SELECT question, number FROM survey_numbers_clean WHERE eavs_row_id = ? AND question LIKE 'mail_%'",
                    [prev["eavs_row_id"]],
                ).fetchall()
                qs = []
                for q, num in prev_rows:
                    _eng.upsert_number(con, c["eavs_row_id"], q, float(num))
                    qs.append(q)
                cases.append(_make_case(f"{err_cls}_{k + 1}", err_cls, c, tuple(qs[:6])))

        elif err_cls == "neighbor_row_swap":

            def _find_partner(c: dict[str, Any]) -> dict[str, Any] | None:
                peers = by_state_year.get((c["State_Abbr"], int(c["Year"])), [])
                try:
                    pos = next(
                        i for i, r in enumerate(peers) if r["eavs_row_id"] == c["eavs_row_id"]
                    )
                except StopIteration:
                    return None
                if pos + 1 >= len(peers):
                    return None
                nxt = peers[pos + 1]
                if (nxt["State_Abbr"], nxt["office_code"]) in used_offices:
                    return None
                if (
                    nxt["State_Abbr"],
                    nxt["county_fips_2022"],
                    int(nxt["Year"]),
                ) in used_counties_year:
                    return None
                if (nxt["mail_ret"] or 0) < 50 or (c["mail_ret"] or 0) < 50:
                    return None
                return nxt

            swap_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for want_s in pattern:
                picked_pair = None
                for strict in (True, False):
                    for c in shuffled:
                        if not _is_available(c):
                            continue
                        if strict and _eng.stratum_for_voters(float(c["regist_tot"])) != want_s:
                            continue
                        partner = _find_partner(c)
                        if partner is not None:
                            picked_pair = (c, partner)
                            break
                    if picked_pair is not None:
                        break
                if picked_pair is not None:
                    c, partner = picked_pair
                    _reserve(c)
                    used_offices.add((partner["State_Abbr"], partner["office_code"]))
                    used_counties_year.add(
                        (partner["State_Abbr"], partner["county_fips_2022"], int(partner["Year"]))
                    )
                    stratum_counts[_eng.stratum_for_voters(float(c["regist_tot"]))] += 1
                    swap_pairs.append((c, partner))

            for k, (c, partner) in enumerate(swap_pairs):
                a_vals = con.execute(
                    "SELECT question, number FROM survey_numbers_clean WHERE eavs_row_id = ? AND (question LIKE 'mail_%' OR question LIKE 'remov_%')",
                    [c["eavs_row_id"]],
                ).fetchall()
                b_vals = con.execute(
                    "SELECT question, number FROM survey_numbers_clean WHERE eavs_row_id = ? AND (question LIKE 'mail_%' OR question LIKE 'remov_%')",
                    [partner["eavs_row_id"]],
                ).fetchall()
                con.execute(
                    "DELETE FROM survey_numbers WHERE eavs_row_id IN (?, ?) AND (question LIKE 'mail_%' OR question LIKE 'remov_%')",
                    [c["eavs_row_id"], partner["eavs_row_id"]],
                )
                for q, num in b_vals:
                    con.execute(
                        "INSERT INTO survey_numbers VALUES (?, ?, ?)",
                        [c["eavs_row_id"], q, float(num)],
                    )
                for q, num in a_vals:
                    con.execute(
                        "INSERT INTO survey_numbers VALUES (?, ?, ?)",
                        [partner["eavs_row_id"], q, float(num)],
                    )
                cases.append(
                    _make_case(
                        f"{err_cls}_{k + 1}", err_cls, c, ("mail_ret", "remov_tot"), partner=partner
                    )
                )

        elif err_cls == "negative_nonsentinel":
            chosen = _pick_for_class(lambda c: (c["mail_rej_tot"] or 0) >= 10, pattern)
            for k, c in enumerate(chosen):
                _eng.upsert_number(con, c["eavs_row_id"], "mail_rej_tot", -float(215 + 137 * k))
                cases.append(_make_case(f"{err_cls}_{k + 1}", err_cls, c, ("mail_rej_tot",)))

        elif err_cls == "column_copy_or_swap":
            chosen = _pick_for_class(
                lambda c: (
                    (c["turnout_tot"] or 0) >= 300
                    and (c["regist_tot"] or 0) > (c["turnout_tot"] or 0) + 100
                ),
                pattern,
            )
            for k, c in enumerate(chosen):
                if k % 2 == 0:
                    _eng.upsert_number(con, c["eavs_row_id"], "regist_tot", float(c["turnout_tot"]))
                    qs = ("regist_tot", "turnout_tot")
                else:
                    _eng.upsert_number(con, c["eavs_row_id"], "turnout_ed", float(c["turnout_tot"]))
                    if (c["turnout_mail"] or 0) < 30:
                        _eng.upsert_number(
                            con,
                            c["eavs_row_id"],
                            "turnout_mail",
                            max(50.0, round(float(c["turnout_tot"]) * 0.12)),
                        )
                    qs = ("turnout_ed", "turnout_tot")
                cases.append(_make_case(f"{err_cls}_{k + 1}", err_cls, c, qs))

        elif err_cls == "extreme_drop_or_spike":
            chosen = _pick_for_class(
                lambda c: (c["regist_tot"] or 0) >= 1_000 and (c["remov_tot"] or 0) >= 150, pattern
            )
            for k, c in enumerate(chosen):
                if k % 2 == 0:
                    _eng.upsert_number(
                        con,
                        c["eavs_row_id"],
                        "remov_tot",
                        max(1.0, round(float(c["remov_tot"]) / 80.0)),
                    )
                    qs = ("remov_tot",)
                else:
                    _eng.upsert_number(
                        con, c["eavs_row_id"], "regist_tot", round(float(c["regist_tot"]) * 5.0)
                    )
                    qs = ("regist_tot",)
                cases.append(_make_case(f"{err_cls}_{k + 1}", err_cls, c, qs))

        elif err_cls == "zero_with_positive_parts":
            chosen = _pick_for_class(
                lambda c: (c["remov_tot"] or 0) >= 100 and (c["remov_death"] or 0) >= 25, pattern
            )
            for k, c in enumerate(chosen):
                _eng.upsert_number(con, c["eavs_row_id"], "remov_tot", 0.0)
                cases.append(_make_case(f"{err_cls}_{k + 1}", err_cls, c, ("remov_tot",)))

        elif err_cls == "death_removal_excess":
            chosen = _pick_for_class(
                lambda c: (
                    (c["county_deaths_yr"] or 0) >= 80
                    and (c["remov_death"] or 0) >= 20
                    and (c["remov_tot"] or 0) >= (c["remov_death"] or 0)
                ),
                pattern,
            )
            for k, c in enumerate(chosen):
                old_death = float(c["remov_death"])
                old_tot = float(c["remov_tot"])
                bad_deaths = float(round(float(c["county_deaths_yr"]) * 5.2 + 75))
                _eng.upsert_number(con, c["eavs_row_id"], "remov_death", bad_deaths)
                _eng.upsert_number(
                    con, c["eavs_row_id"], "remov_tot", old_tot + (bad_deaths - old_death)
                )
                cases.append(
                    _make_case(f"{err_cls}_{k + 1}", err_cls, c, ("remov_death", "remov_tot"))
                )

        elif err_cls == "plausible_small_error":
            chosen = _pick_for_class(
                lambda c: (
                    (c["mail_rej_late"] or 0) >= 20 and (c["mail_rej_novotersign"] or 0) >= 20
                ),
                pattern,
            )
            for k, c in enumerate(chosen):
                shift = max(
                    2.0,
                    round(min(float(c["mail_rej_late"]), float(c["mail_rej_novotersign"])) * 0.15),
                )
                _eng.upsert_number(
                    con, c["eavs_row_id"], "mail_rej_late", float(c["mail_rej_late"]) + shift
                )
                _eng.upsert_number(
                    con,
                    c["eavs_row_id"],
                    "mail_rej_novotersign",
                    float(c["mail_rej_novotersign"]) - shift,
                )
                cases.append(
                    _make_case(
                        f"{err_cls}_{k + 1}", err_cls, c, ("mail_rej_late", "mail_rej_novotersign")
                    )
                )

        elif err_cls == "consistent_scale_shift":
            chosen = _pick_for_class(lambda c: (c["confnotc_tot"] or 0) >= 200, pattern)
            for k, c in enumerate(chosen):
                qs = _scale_balanced_notice_lists(con, c["eavs_row_id"], 1.15)
                cases.append(_make_case(f"{err_cls}_{k + 1}", err_cls, c, tuple(qs[:6])))

    return cases


def apply_mail_shift_shock(
    con: duckdb.DuckDBPyConnection,
    kind: str,
    state_abbr: str,
    year: int,
    *,
    target_mail_share: float,
    universal_send: bool,
    seed: int,
) -> ShockCase:
    """Apply a realistic mail-voting expansion with natural county-level heterogeneity."""
    rng = random.Random(seed + 101)
    rows = con.execute(
        """
        SELECT eavs_row_id,
          max(CASE WHEN question = 'regist_actv' THEN number END) AS regist_actv,
          max(CASE WHEN question = 'turnout_tot' THEN number END) AS turnout_tot,
          max(CASE WHEN question = 'turnout_ed' THEN number END) AS turnout_ed,
          max(CASE WHEN question = 'turnout_mail' THEN number END) AS turnout_mail,
          max(CASE WHEN question = 'mail_trans_tot' THEN number END) AS mail_trans_tot,
          max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_ret,
          max(CASE WHEN question = 'mail_count' THEN number END) AS mail_count,
          max(CASE WHEN question = 'mail_rej_tot' THEN number END) AS mail_rej_tot
        FROM survey_unmarked_numbers
        WHERE "State_Abbr" = ? AND "Year" = ? AND split_part(eavs_row_id, '|', 5) = '1'
        GROUP BY eavs_row_id
        HAVING turnout_tot >= 200 AND turnout_ed >= 100 AND mail_ret >= 20 AND mail_count >= 20 AND turnout_mail >= 20 AND mail_rej_tot >= 1
        ORDER BY eavs_row_id
        """,
        [state_abbr, year],
    ).fetchall()
    modified = 0
    for rid, actv, tot, ed, tmail, mtrans, mret, mcnt, mrej in rows:
        share = min(0.75, max(0.28, target_mail_share * rng.uniform(0.84, 1.16)))
        target_mail = round(tot * share)
        delta = target_mail - tmail
        if delta <= 0 or ed - delta < 25:
            continue
        new_ed = ed - delta
        new_mcnt = mcnt + delta
        rej_share = (mrej / mret) if (mrej is not None and mret and mret > 0) else 0.01
        new_mrej = (
            round(new_mcnt * min(0.05, max(0.002, rej_share * rng.uniform(0.85, 1.18))))
            if mrej is not None
            else 0.0
        )
        new_mret = new_mcnt + new_mrej
        send_mult = rng.uniform(0.90, 0.99) if universal_send else rng.uniform(1.08, 1.28)
        new_mtrans = (
            max(round((actv or tot) * send_mult), round(new_mret * 1.10))
            if universal_send
            else max(
                round(new_mret * send_mult),
                round((mtrans or new_mret) * (new_mret / max(1.0, mret))),
            )
        )

        _eng.upsert_number(con, rid, "turnout_ed", new_ed)
        _eng.upsert_number(con, rid, "turnout_mail", target_mail)
        _eng.upsert_number(con, rid, "mail_count", new_mcnt)
        _eng.upsert_number(con, rid, "mail_ret", new_mret)
        _eng.upsert_number(con, rid, "mail_trans_tot", new_mtrans)
        if mrej is not None and mrej > 0:
            scale = new_mrej / mrej
            _eng.upsert_number(con, rid, "mail_rej_tot", new_mrej)
            rej_parts = con.execute(
                "SELECT question, number FROM survey_numbers_clean WHERE eavs_row_id = ? AND question LIKE 'mail_rej_%' AND question <> 'mail_rej_tot' AND number > 0",
                [rid],
            ).fetchall()
            if rej_parts:
                scaled_parts = [
                    (q, max(1.0, round(val * scale * rng.uniform(0.92, 1.08))))
                    for q, val in rej_parts
                ]
                diff = new_mrej - sum(v for _, v in scaled_parts)
                q0, v0 = scaled_parts[0]
                if v0 + diff >= 1:
                    scaled_parts[0] = (q0, v0 + diff)
                for q, v in scaled_parts:
                    _eng.upsert_number(con, rid, q, v)
        modified += 1
    return ShockCase(
        shock_id=f"{kind}_{state_abbr}_{year}",
        kind=kind,
        state_abbr=state_abbr,
        year=year,
        offices_modified=modified,
        description=f"Consistent {'universal-mail adoption' if universal_send else 'mail-voting surge'} across {state_abbr} {year} with county heterogeneity.",
    )


def apply_early_voting_shock(
    con: duckdb.DuckDBPyConnection, kind: str, state_abbr: str, year: int, *, seed: int
) -> ShockCase:
    rng = random.Random(seed + 202)
    rows = con.execute(
        """
        SELECT eavs_row_id,
          max(CASE WHEN question = 'turnout_tot' THEN number END) AS turnout_tot,
          max(CASE WHEN question = 'turnout_ed' THEN number END) AS turnout_ed,
          max(CASE WHEN question = 'turnout_ev' THEN number END) AS turnout_ev
        FROM survey_unmarked_numbers
        WHERE "State_Abbr" = ? AND "Year" = ? AND split_part(eavs_row_id, '|', 5) = '1'
        GROUP BY eavs_row_id
        HAVING turnout_tot >= 200 AND turnout_ed >= 150 AND turnout_ev >= 20
        ORDER BY eavs_row_id
        """,
        [state_abbr, year],
    ).fetchall()
    modified = 0
    for rid, _tot, ed, ev in rows:
        delta = min(round(ev * rng.uniform(0.9, 1.7)), round(ed * rng.uniform(0.22, 0.44)))
        if delta < 10 or ed - delta < 25:
            continue
        _eng.upsert_number(con, rid, "turnout_ev", ev + delta)
        _eng.upsert_number(con, rid, "turnout_ed", ed - delta)
        modified += 1
    return ShockCase(
        shock_id=f"{kind}_{state_abbr}_{year}",
        kind=kind,
        state_abbr=state_abbr,
        year=year,
        offices_modified=modified,
        description=f"Legitimate early-voting expansion across {state_abbr} {year} offset in election-day voting with constant total turnout.",
    )


def apply_county_growth_shock(
    con: duckdb.DuckDBPyConnection, kind: str, state_abbr: str, year: int, *, seed: int
) -> ShockCase:
    rng = random.Random(seed + 303)
    rows = con.execute(
        """
        SELECT eavs_row_id,
          max(CASE WHEN question = 'regist_tot' THEN number END) AS regist_tot,
          max(CASE WHEN question = 'regist_actv' THEN number END) AS regist_actv,
          max(CASE WHEN question = 'regist_inctv' THEN number END) AS regist_inctv
        FROM survey_unmarked_numbers
        WHERE "State_Abbr" = ? AND "Year" = ? AND split_part(eavs_row_id, '|', 5) = '1'
        GROUP BY eavs_row_id
        HAVING regist_tot >= 1000 AND regist_actv >= 500 AND regist_inctv >= 50
        ORDER BY eavs_row_id
        LIMIT 10
        """,
        [state_abbr, year],
    ).fetchall()
    modified = 0
    for rid, rtot, ractv, rinctv in rows:
        g_actv = rng.uniform(1.16, 1.32)
        g_inctv = rng.uniform(1.12, 1.35)
        new_actv = round(ractv * g_actv)
        new_inctv = round(rinctv * g_inctv)
        new_tot = (
            new_actv + new_inctv
            if abs((ractv + rinctv) - rtot) <= 5
            else round(rtot * ((g_actv + g_inctv) / 2.0))
        )
        _eng.upsert_number(con, rid, "regist_tot", new_tot)
        _eng.upsert_number(con, rid, "regist_actv", new_actv)
        _eng.upsert_number(con, rid, "regist_inctv", new_inctv)
        modified += 1
    return ShockCase(
        shock_id=f"{kind}_{state_abbr}_{year}",
        kind=kind,
        state_abbr=state_abbr,
        year=year,
        offices_modified=modified,
        description=f"Legitimate +16% to +32% county registration growth across 10 counties in {state_abbr} {year} preserving active + inactive = total.",
    )


def apply_avr_section_a_shock(
    con: duckdb.DuckDBPyConnection, kind: str, state_abbr: str, year: int, *, seed: int
) -> ShockCase:
    rng = random.Random(seed + 404)
    rows = con.execute(
        """
        SELECT eavs_row_id,
          max(CASE WHEN question = 'regist_tot' THEN number END) AS regist_tot,
          max(CASE WHEN question = 'reg_tot' THEN number END) AS reg_tot
        FROM survey_unmarked_numbers
        WHERE "State_Abbr" = ? AND "Year" = ? AND split_part(eavs_row_id, '|', 5) = '1'
        GROUP BY eavs_row_id
        HAVING regist_tot >= 500 AND reg_tot >= 50
        ORDER BY eavs_row_id
        """,
        [state_abbr, year],
    ).fetchall()
    modified = 0
    for rid, rtot, reg_tot in rows:
        target = max(round(rtot * rng.uniform(1.15, 1.55)), round(reg_tot * rng.uniform(2.1, 3.0)))
        scale = target / max(1.0, reg_tot)
        reg_rows = con.execute(
            "SELECT question, number FROM survey_numbers_clean WHERE eavs_row_id = ? AND question LIKE 'reg%' AND question NOT LIKE 'regist_%' AND number > 0",
            [rid],
        ).fetchall()
        for q, val in reg_rows:
            _eng.upsert_number(con, rid, q, round(float(val) * scale))
        modified += 1
    return ShockCase(
        shock_id=f"{kind}_{state_abbr}_{year}",
        kind=kind,
        state_abbr=state_abbr,
        year=year,
        offices_modified=modified,
        description=f"Statewide AVR Section A transaction surge across {state_abbr} {year} exceeding 1.0x registered voters across peers.",
    )


def apply_notice_campaign_shock(
    con: duckdb.DuckDBPyConnection, kind: str, state_abbr: str, year: int, *, seed: int
) -> ShockCase:
    rng = random.Random(seed + 505)
    rows = con.execute(
        """
        SELECT eavs_row_id,
          max(CASE WHEN question = 'regist_tot' THEN number END) AS regist_tot,
          max(CASE WHEN question = 'confnotc_tot' THEN number END) AS confnotc_tot
        FROM survey_unmarked_numbers
        WHERE "State_Abbr" = ? AND "Year" = ? AND split_part(eavs_row_id, '|', 5) = '1'
        GROUP BY eavs_row_id
        HAVING regist_tot >= 500 AND confnotc_tot >= 50
        ORDER BY eavs_row_id
        """,
        [state_abbr, year],
    ).fetchall()
    modified = 0
    for rid, _rtot, _ctot in rows:
        scale = rng.uniform(1.9, 2.7)
        if _scale_balanced_notice_lists(con, rid, scale):
            modified += 1
    return ShockCase(
        shock_id=f"{kind}_{state_abbr}_{year}",
        kind=kind,
        state_abbr=state_abbr,
        year=year,
        offices_modified=modified,
        description=f"Statewide statutory confirmation-notice mailing across {state_abbr} {year} scaling all notice parts coherently.",
    )


def evaluate_real_survey_checks(
    data_dir: Path,
    *,
    seed: int = DEFAULT_SEED,
    run_date: str = DEFAULT_DATE,
    git_sha: str | None = None,
    per_class: int = 5,
) -> dict[str, Any]:
    """Run real `sources/survey_*.sql` rules against a copy of the real EAVS survey corpus."""
    resolved_sha = git_sha or _eng.git_short_sha()
    con = _eng.open_bounded_duckdb()
    try:
        _eng.load_real_corpus(con, data_dir)
        # Single clean baseline pass shared across both planted-error and institutional-shock evaluations.
        baseline_violations, rule_tables, rules_checked = run_real_survey_checks(
            con, include_external=True
        )
        candidates = _eng.fetch_real_candidates(con)

        # Plant 60 stratified realistic errors and run the planted pass.
        planted_cases = plant_survey_errors(con, candidates, seed, per_class=per_class)
        after_violations, _, _ = run_real_survey_checks(con, include_external=True)
        new_violations = [
            after_violations[fp] for fp in after_violations if fp not in baseline_violations
        ]
        caught_map: dict[str, list[str]] = {c.case_id: [] for c in planted_cases}
        for rule_key, row_dict in new_violations:
            for c in planted_cases:
                if _eng.violation_matches_case(row_dict, c):
                    caught_map[c.case_id].append(rule_key)

        # Reset to clean baseline and run 6 realistic institutional-shock negative controls.
        con.execute("CREATE OR REPLACE TABLE survey_numbers AS SELECT * FROM survey_numbers_clean")
        _eng.rebuild_derived_survey_helpers(con)
        shock_cases = [
            apply_mail_shift_shock(
                con,
                "universal_mail_adoption",
                "IA",
                2020,
                target_mail_share=0.60,
                universal_send=True,
                seed=seed,
            ),
            apply_mail_shift_shock(
                con,
                "mail_voting_surge",
                "GA",
                2018,
                target_mail_share=0.44,
                universal_send=False,
                seed=seed + 1,
            ),
            apply_early_voting_shock(con, "early_voting_expansion", "KS", 2022, seed=seed),
            apply_county_growth_shock(con, "county_growth_boom", "VA", 2022, seed=seed),
            apply_avr_section_a_shock(con, "statewide_avr_section_a_surge", "WV", 2024, seed=seed),
            apply_notice_campaign_shock(
                con, "statewide_statutory_notice_campaign", "AL", 2024, seed=seed
            ),
        ]
        for s in shock_cases:
            if s.offices_modified < 5:
                raise RuntimeError(
                    f"Vacuous institutional shock {s.shock_id}: offices_modified={s.offices_modified}"
                )
        shock_states = {s.state_abbr for s in shock_cases}
        shock_after, _, _ = run_real_survey_checks(
            con, include_external=True, touched_states=shock_states
        )

        new_shock_violations = [
            shock_after[fp] for fp in shock_after if fp not in baseline_violations
        ]
        shock_fp_map: dict[str, list[str]] = {s.shock_id: [] for s in shock_cases}
        for rule_key, row_dict in new_shock_violations:
            for s in shock_cases:
                if _eng.violation_matches_shock(row_dict, s):
                    shock_fp_map[s.shock_id].append(rule_key)

        return summarize_benchmark(
            run_date=run_date,
            seed=seed,
            git_sha=resolved_sha,
            corpus_mode="real_eavs_survey",
            rule_tables=rule_tables,
            rules_checked=rules_checked,
            planted_cases=planted_cases,
            caught_map=caught_map,
            shock_cases=shock_cases,
            shock_fp_map=shock_fp_map,
        )
    finally:
        con.close()


def evaluate_survey_rules_synthetic(
    *,
    seed: int = DEFAULT_SEED,
    run_date: str = DEFAULT_DATE,
    git_sha: str | None = None,
) -> dict[str, Any]:
    """Execute the real `sources/survey_*.sql` detection rules on a fast synthetic EAVS fixture."""
    resolved_sha = git_sha or _eng.git_short_sha()
    con = _eng.open_bounded_duckdb()
    try:
        candidates = _eng.build_synthetic_eavs_db(con, seed)
        baseline_violations, rule_tables, rules_checked = run_real_survey_checks(
            con, include_external=False
        )

        planted_cases = plant_survey_errors(con, candidates, seed, per_class=1)
        after_violations, _, _ = run_real_survey_checks(con, include_external=False)
        new_violations = [
            after_violations[fp] for fp in after_violations if fp not in baseline_violations
        ]
        caught_map: dict[str, list[str]] = {c.case_id: [] for c in planted_cases}
        for rule_key, row_dict in new_violations:
            for c in planted_cases:
                if _eng.violation_matches_case(row_dict, c):
                    caught_map[c.case_id].append(rule_key)

        con.execute("CREATE OR REPLACE TABLE survey_numbers AS SELECT * FROM survey_numbers_clean")
        _eng.rebuild_derived_survey_helpers(con)
        shocks = [
            apply_mail_shift_shock(
                con,
                "universal_mail_adoption",
                "IA",
                2020,
                target_mail_share=0.58,
                universal_send=True,
                seed=seed,
            ),
            apply_early_voting_shock(con, "early_voting_expansion", "KS", 2022, seed=seed),
            apply_county_growth_shock(con, "county_growth_boom", "NE", 2022, seed=seed),
            apply_avr_section_a_shock(con, "statewide_avr_section_a_surge", "AL", 2024, seed=seed),
        ]
        shock_after, _, _ = run_real_survey_checks(con, include_external=False)
        new_shock_violations = [
            shock_after[fp] for fp in shock_after if fp not in baseline_violations
        ]
        shock_fp_map: dict[str, list[str]] = {s.shock_id: [] for s in shocks}
        for rule_key, row_dict in new_shock_violations:
            for s in shocks:
                if _eng.violation_matches_shock(row_dict, s):
                    shock_fp_map[s.shock_id].append(rule_key)

        # Positive control proving the shock evaluator is non-vacuous: broken part > total in OH 2024 MUST fire.
        con.execute("CREATE OR REPLACE TABLE survey_numbers AS SELECT * FROM survey_numbers_clean")
        ctrl_row = con.execute(
            "SELECT eavs_row_id, number FROM survey_numbers_clean WHERE question = 'mail_rej_tot' AND split_part(eavs_row_id, '|', 2) = 'OH' AND split_part(eavs_row_id, '|', 1) = '2024' LIMIT 1"
        ).fetchone()
        assert ctrl_row is not None
        _eng.upsert_number(con, ctrl_row[0], "mail_rej_late", float(ctrl_row[1]) + 250.0)
        ctrl_after, _, _ = run_real_survey_checks(con, include_external=False)
        ctrl_new = [ctrl_after[fp] for fp in ctrl_after if fp not in baseline_violations]
        ctrl_shock = ShockCase(
            "positive_control_broken_shock",
            "broken_control",
            "OH",
            2024,
            1,
            "Planted contradiction.",
        )
        ctrl_caught = sum(1 for _rk, rd in ctrl_new if _eng.violation_matches_shock(rd, ctrl_shock))

        summary = summarize_benchmark(
            run_date=run_date,
            seed=seed,
            git_sha=resolved_sha,
            corpus_mode="synthetic_fixture",
            rule_tables=rule_tables,
            rules_checked=rules_checked,
            planted_cases=planted_cases,
            caught_map=caught_map,
            shock_cases=shocks,
            shock_fp_map=shock_fp_map,
        )
        summary["shock_positive_control_caught"] = ctrl_caught
        return summary
    finally:
        con.close()
