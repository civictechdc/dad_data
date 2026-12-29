"""Curated non-PDF Silver-to-Gold builders: OpenElections, TX 2024 VTD, and 4-state Excel turnout.

Dependency tier: DuckDB (memory_limit='1536MB', threads=1, preserve_insertion_order=false) +
PyArrow + ``gold_bridge``. Pure local-file builders with zero network I/O.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any

import pyarrow.parquet as pq

from r2_silver_intake.cli.silver_gold_curated_builders_core import (
    open_curated_duckdb,
    table_from_rows,
)
from r2_silver_intake.cli.silver_gold_curated_schemas import (
    OPENELECTIONS_COUNTY_SUMMARY_SCHEMA,
    STATE_PRECINCT_TURNOUT_EXCEL_SCHEMA,
    TX_2024_VTD_COUNTY_SUMMARY_SCHEMA,
    coerce_precinct_id,
    is_non_contest_office,
    is_non_geo_vtd_bucket,
    is_subtotal_label,
    normalize_office_canonical,
    normalize_party_canonical,
    parse_clean_votes,
    validate_curated_topic_parquet,
)
from r2_silver_intake.cli.silver_gold_rollup_io import _sql_str, _write_table_deterministic
from r2_silver_intake.intake.gold_bridge_geo_tables import _lookup_county_fips
from r2_silver_intake.intake.gold_bridge_trust import infer_source_trust

_OE_MEMBER_RE = re.compile(r"^(20\d{2})\d{4}__([a-z]{2})__(.+?)\.csv$", re.IGNORECASE)
_JCERVAS_MEMBER_RE = re.compile(r"^([A-Z]{2})_(20\d{2})_house_precinct\.csv$")
_WI_MUNI_PREFIX_RE = re.compile(r"^(.*?)\s+(?:Town|City|Village)\s+of\b", re.IGNORECASE)


def _parse_openelections_member(
    source_member: str, fallback_state: str = ""
) -> tuple[int, str, str, str, str] | None:
    """Return ``(year, state_abbr, election_key, election_type, grain)`` or None if non-data."""
    leaf = (source_member or "").replace("\\", "/").rsplit("/", 1)[-1]
    low = leaf.lower()
    if (
        not leaf
        or low.startswith("_")
        or "sources.csv" in low
        or "readme" in low
        or "pooled_units" in low
        or "bymode" in low
    ):
        return None
    m_jc = _JCERVAS_MEMBER_RE.fullmatch(leaf)
    if m_jc:
        st, yr = m_jc.group(1).upper(), int(m_jc.group(2))
        return yr, st, f"{yr}_general_house", "general", "precinct"
    m_oe = _OE_MEMBER_RE.fullmatch(leaf)
    if m_oe:
        yr = int(m_oe.group(1))
        st = m_oe.group(2).upper()
        rest = m_oe.group(3).lower()
        date_prefix = leaf[:8]
        etype = "special" if "special" in rest else ("primary" if "primary" in rest else "general")
        grain = "precinct" if "precinct" in rest else "county"
        return yr, st, f"{date_prefix}_{st}_{etype}", etype, grain
    if fallback_state and len(fallback_state.strip()) == 2:
        m_yr = re.search(r"(20\d{2})", source_member)
        if m_yr:
            return int(m_yr.group(1)), fallback_state.strip().upper(), leaf, "general", "precinct"
    return None


def _classify_openelections_trust(source_r2_key: str, pq_name: str) -> str:
    """Classify OpenElections / jcervas tar bundles cleanly as civic_or_academic_reference."""
    combined = f"{source_r2_key} {pq_name}".lower()
    if any(tok in combined for tok in ("openelections", "openelex", "jcervas")):
        return "civic_or_academic_reference"
    return infer_source_trust(source_r2_key or pq_name)


def build_openelections_county_summary(
    tar_bundle_paths: Sequence[Path], out_path: Path
) -> dict[str, Any]:
    """Build cleaned, deduplicated OpenElections + House county summary from curated tar_bundles."""
    seen_leaf_members: set[str] = set()
    buckets: dict[tuple[Any, ...], dict[str, Any]] = {}

    with open_curated_duckdb() as con:
        for pq_path in sorted(tar_bundle_paths, key=lambda p: p.name):
            cols = {f.name for f in pq.read_schema(pq_path)}
            has_state = "state" in cols
            has_source_name = "source_name" in cols
            has_join_rule = "join_rule_to_crosswalk" in cols
            is_jcervas = "jcervas" in pq_path.name.lower()

            where_parts = [
                "COALESCE(TRIM(office), '') <> ''",
                "COALESCE(TRIM(votes), '') <> ''",
            ]
            if has_source_name:
                where_parts.append("COALESCE(TRIM(source_name), '') = ''")
            if has_join_rule:
                where_parts.append("COALESCE(TRIM(join_rule_to_crosswalk), '') = ''")

            st_expr = "COALESCE(TRIM(state), '')" if has_state else "''"
            r2_expr = "COALESCE(TRIM(source_r2_key), '')" if "source_r2_key" in cols else "''"
            mem_expr = "COALESCE(TRIM(source_member), '')" if "source_member" in cols else "''"
            cty_expr = "COALESCE(TRIM(county), '')" if "county" in cols else "''"
            pty_expr = "COALESCE(TRIM(party), '')" if "party" in cols else "''"
            sql = f"""
                SELECT
                    {r2_expr}, {mem_expr}, {st_expr}, {cty_expr},
                    TRIM(office), {pty_expr}, TRIM(votes), COUNT(*)
                FROM read_parquet({_sql_str(str(pq_path))})
                WHERE {" AND ".join(where_parts)}
                GROUP BY 1, 2, 3, 4, 5, 6, 7
            """
            file_leaves_seen: set[str] = set()
            for src_r2, src_mem, raw_st, raw_cty, raw_off, raw_pty, raw_v, n_rows in con.execute(
                sql
            ).fetchall():
                leaf = str(src_mem).replace("\\", "/").rsplit("/", 1)[-1].lower()
                if leaf and leaf in seen_leaf_members:
                    continue
                parsed = _parse_openelections_member(str(src_mem), fallback_state=str(raw_st))
                if parsed is None:
                    continue
                if leaf:
                    file_leaves_seen.add(leaf)
                yr, st, ekey, etype, grain = parsed
                if is_non_contest_office(raw_off):
                    continue
                cty_clean = re.sub(r"[_]+", " ", str(raw_cty or ""))
                cty_clean = re.sub(r"\s+", " ", cty_clean).strip()
                if (
                    not cty_clean
                    or is_subtotal_label(cty_clean)
                    or cty_clean in {"0", "ethncity_desc"}
                ):
                    continue
                cty_norm = re.sub(
                    r"\s+(?:County|Parish|Borough)$", "", cty_clean, flags=re.I
                ).upper()
                if st == "TX" and cty_norm == "LASALLE":
                    cty_norm = "LA SALLE"
                votes_int = parse_clean_votes(raw_v)
                if votes_int is None:
                    continue
                tot_v = votes_int * int(n_rows)
                bkey = (
                    yr,
                    st,
                    ekey,
                    etype,
                    cty_norm,
                    grain,
                    normalize_office_canonical(raw_off),
                    normalize_party_canonical(raw_pty),
                    _classify_openelections_trust(str(src_r2), pq_path.name),
                    is_jcervas,
                )
                cur = buckets.get(bkey)
                if cur is None:
                    buckets[bkey] = {
                        "votes": tot_v,
                        "members": {str(src_mem)},
                        "r2_keys": {str(src_r2) or pq_path.name},
                    }
                else:
                    cur["votes"] += tot_v
                    cur["members"].add(str(src_mem))
                    cur["r2_keys"].add(str(src_r2) or pq_path.name)
            seen_leaf_members.update(file_leaves_seen)

    county_grain_present = {
        (k[0], k[1], k[2], k[4]) for k in buckets if k[5] == "county" and not k[9]
    }
    oe_general_house_present = {
        (k[0], k[1], k[4]) for k in buckets if not k[9] and k[3] == "general" and k[6] == "US_HOUSE"
    }
    final_agg: dict[tuple[int, str, str, str, str, str], dict[str, Any]] = {}
    for bkey, info in buckets.items():
        yr, st, ekey, etype, cty_norm, grain, off_can, pty_can, trust, is_jc = bkey
        if not is_jc and grain == "precinct" and (yr, st, ekey, cty_norm) in county_grain_present:
            continue
        if (
            is_jc
            and etype == "general"
            and off_can == "US_HOUSE"
            and (yr, st, cty_norm) in oe_general_house_present
        ):
            continue
        pk = (yr, st, cty_norm, off_can, pty_can, trust)
        cur = final_agg.setdefault(
            pk,
            {
                "general_votes": 0,
                "primary_votes": 0,
                "special_votes": 0,
                "total_votes": 0,
                "elections": set(),
                "members": set(),
                "r2_keys": set(),
            },
        )
        v = int(info["votes"])
        cur[f"{etype}_votes" if etype in ("general", "primary") else "special_votes"] += v
        cur["total_votes"] += v
        cur["elections"].add(ekey)
        cur["members"].update(info["members"])
        cur["r2_keys"].update(info["r2_keys"])

    out_rows = [
        {
            "Year": pk[0],
            "State_Abbr": pk[1],
            "county_name": pk[2],
            "office_canonical": pk[3],
            "party_canonical": pk[4],
            "source_trust": pk[5],
            "general_votes": int(info["general_votes"]),
            "primary_votes": int(info["primary_votes"]),
            "special_votes": int(info["special_votes"]),
            "total_votes": int(info["total_votes"]),
            "n_elections": len(info["elections"]),
            "n_source_members": len(info["members"]),
            "source_r2_key_count": len(info["r2_keys"]),
        }
        for pk, info in sorted(final_agg.items())
    ]
    tbl = table_from_rows(out_rows, OPENELECTIONS_COUNTY_SUMMARY_SCHEMA)
    _write_table_deterministic(tbl, out_path, OPENELECTIONS_COUNTY_SUMMARY_SCHEMA)
    return validate_curated_topic_parquet("silver_openelections_county_summary", out_path)


def build_tx_2024_vtd_county_summary(src_path: Path, out_path: Path) -> dict[str, Any]:
    """Aggregate TX 2024 General VTD returns separating geo vs non-geo/early/mail VTDs."""
    with open_curated_duckdb() as con:
        rows = con.execute(
            f"""
            SELECT
                TRIM(fips), TRIM(vtd), TRIM(COALESCE(vtdkeyvalue, '')),
                TRIM(office), TRIM(COALESCE(party, '')), TRIM(COALESCE(name, '')), TRIM(votes)
            FROM read_parquet({_sql_str(str(src_path))})
            WHERE _source_member = '2024_General_Election_Returns.csv'
              AND COALESCE(TRIM(office), '') <> ''
            """
        ).fetchall()

    agg: dict[tuple[str, str, str], dict[str, Any]] = {}
    for raw_fips, raw_vtd, vkv, raw_off, raw_pty, cand, raw_v in rows:
        votes_int = parse_clean_votes(raw_v)
        if votes_int is None:
            continue
        digits = re.sub(r"\D+", "", str(raw_fips or ""))
        if not digits:
            continue
        county_fips = (
            digits if len(digits) == 5 and digits.startswith("48") else f"48{digits.zfill(3)}"
        )
        if not re.fullmatch(r"48\d{3}", county_fips):
            continue
        pk = (county_fips, normalize_office_canonical(raw_off), normalize_party_canonical(raw_pty))
        cur = agg.setdefault(
            pk,
            {
                "geo_vtd_votes": 0,
                "non_geo_early_mail_votes": 0,
                "geo_vtds": set(),
                "non_geo_vtds": set(),
                "candidates": set(),
            },
        )
        if is_non_geo_vtd_bucket(raw_vtd, vkv):
            cur["non_geo_early_mail_votes"] += votes_int
            cur["non_geo_vtds"].add(str(raw_vtd))
        else:
            cur["geo_vtd_votes"] += votes_int
            cur["geo_vtds"].add(str(raw_vtd))
        if cand:
            cur["candidates"].add(str(cand))

    out_rows = [
        {
            "Year": 2024,
            "State_Abbr": "TX",
            "county_fips_2022": pk[0],
            "office_canonical": pk[1],
            "party_canonical": pk[2],
            "geo_vtd_votes": int(info["geo_vtd_votes"]),
            "non_geo_early_mail_votes": int(info["non_geo_early_mail_votes"]),
            "total_votes": int(info["geo_vtd_votes"]) + int(info["non_geo_early_mail_votes"]),
            "n_geo_vtds": len(info["geo_vtds"]),
            "n_non_geo_vtds": len(info["non_geo_vtds"]),
            "n_candidates": max(1, len(info["candidates"])),
        }
        for pk, info in sorted(agg.items())
    ]
    tbl = table_from_rows(out_rows, TX_2024_VTD_COUNTY_SUMMARY_SCHEMA)
    _write_table_deterministic(tbl, out_path, TX_2024_VTD_COUNTY_SUMMARY_SCHEMA)
    return validate_curated_topic_parquet("silver_tx_2024_vtd_county_summary", out_path)


def _parse_int_or_none(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, float):
        return None if (raw != raw or raw < 0) else int(round(raw))
    text = str(raw).strip().replace(",", "")
    if not text or text.lower() in {"na", "n/a", "none", "null", "-"}:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return None if val < 0 else int(round(val))


def _wi_meta_from_key(source_r2_key: str) -> tuple[int, str] | None:
    low = (source_r2_key or "").lower()
    for pat, meta in (
        ("wi_2024g", (2024, "general")),
        ("2024_11", (2024, "general")),
        ("wi_2026g", (2026, "general")),
        ("wi_2026_11", (2026, "general")),
        ("wi_2025_02", (2025, "spring_primary")),
        ("wi_2025_04", (2025, "spring_general")),
        ("wi_2026_04", (2026, "spring_general")),
        ("wi_2026_08", (2026, "partisan_primary")),
    ):
        if pat in low:
            return meta
    return None


def _clean_county_name(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(raw or "").strip())
    return re.sub(r"\s+County$", "", cleaned, flags=re.IGNORECASE).upper()


def build_state_precinct_turnout_excel(
    excel_paths: Sequence[Path], out_path: Path
) -> dict[str, Any]:
    """Aggregate curated 4-state Excel turnout (CO, WI, ID, CA El Dorado) with dedup & cleaning."""
    seen_sha256: dict[str, int] = {}
    dedup_counts: dict[tuple[int, str, str], int] = {}
    agg: dict[tuple[int, str, str, str], dict[str, Any]] = {}

    def _add_county(
        yr: int,
        etype: str,
        st: str,
        county: str,
        *,
        precincts: int,
        reg: int | None,
        ballots: int,
        r2_key: str,
    ) -> None:
        if is_subtotal_label(county) or ballots < 0:
            return
        cname = _clean_county_name(county)
        if not cname or is_subtotal_label(cname):
            return
        pk = (yr, etype, st, cname)
        cur = agg.get(pk)
        if cur is None:
            agg[pk] = {
                "n_precincts": precincts,
                "reg": reg,
                "ballots": ballots,
                "r2_keys": {r2_key},
            }
        else:
            cur["n_precincts"] += precincts
            if reg is not None:
                cur["reg"] = (cur["reg"] or 0) + reg
            cur["ballots"] += ballots
            cur["r2_keys"].add(r2_key)

    with open_curated_duckdb() as con:
        for pq_path in sorted(excel_paths, key=lambda p: p.name):
            cols = {f.name for f in pq.read_schema(pq_path)}
            meta_row = con.execute(
                "SELECT MIN(source_r2_key), MIN(source_sha256) "
                f"FROM read_parquet({_sql_str(str(pq_path))})"
            ).fetchone()
            src_r2 = str(meta_row[0] or pq_path.name) if meta_row else pq_path.name
            src_sha = str(meta_row[1] or "") if meta_row else ""
            leaf_low = src_r2.rsplit("/", 1)[-1].lower()
            if "az07_" in leaf_low or "vote_centers" in leaf_low:
                continue

            if "2024generalprecinctvoterturnout" in leaf_low or (
                "active_voters" in cols and "total_voter_turnout" in cols
            ):
                rows = con.execute(
                    "SELECT county, precinct, total_voters, ballots_cast "
                    f"FROM read_parquet({_sql_str(str(pq_path))}) "
                    "WHERE county IS NOT NULL AND TRIM(CAST(county AS VARCHAR)) <> ''"
                ).fetchall()
                by_cty: dict[str, list[tuple[str, int, int]]] = {}
                for cty, prec, tot_v, b_cast in rows:
                    if is_subtotal_label(cty):
                        continue
                    pid = coerce_precinct_id(prec)
                    b_int = _parse_int_or_none(b_cast)
                    if not pid or is_subtotal_label(pid) or b_int is None:
                        continue
                    by_cty.setdefault(_clean_county_name(str(cty)), []).append(
                        (pid, _parse_int_or_none(tot_v) or 0, b_int)
                    )
                for cname, items in by_cty.items():
                    _add_county(
                        2024,
                        "general",
                        "CO",
                        cname,
                        precincts=len({i[0] for i in items}),
                        reg=sum(i[1] for i in items),
                        ballots=sum(i[2] for i in items),
                        r2_key=src_r2,
                    )
                continue

            if "eldorado" in leaf_low or ("voters_cast" in cols and "registered_voters" in cols):
                rows = con.execute(
                    "SELECT precinct, registered_voters, voters_cast "
                    f"FROM read_parquet({_sql_str(str(pq_path))}) "
                    "WHERE source_sheet = 'Sheet1'"
                ).fetchall()
                cur_prec: str | None = None
                seen_pm: set[tuple[str, str]] = set()
                reg_by_prec: dict[str, int] = {}
                ballots_tot = 0
                for raw_p, raw_reg, raw_cast in rows:
                    p_str = coerce_precinct_id(raw_p)
                    if raw_reg is None and raw_cast is None:
                        cur_prec = p_str if (p_str and not is_subtotal_label(p_str)) else None
                        continue
                    if cur_prec is None or is_subtotal_label(p_str):
                        continue
                    if p_str in ("Mail", "Vote Center", "Election Day", "Provisional"):
                        if (cur_prec, p_str) in seen_pm:
                            continue
                        seen_pm.add((cur_prec, p_str))
                        b_int = _parse_int_or_none(raw_cast)
                        r_int = _parse_int_or_none(raw_reg)
                        if b_int is not None:
                            ballots_tot += b_int
                        if cur_prec not in reg_by_prec and r_int is not None:
                            reg_by_prec[cur_prec] = r_int
                if reg_by_prec:
                    _add_county(
                        2024,
                        "general",
                        "CA",
                        "EL DORADO",
                        precincts=len(reg_by_prec),
                        reg=sum(reg_by_prec.values()),
                        ballots=ballots_tot,
                        r2_key=src_r2,
                    )
                continue

            if "turnout_precinct_general" in leaf_low or "turnout_precinct_primary" in leaf_low:
                etype = "general" if "general" in leaf_low else "primary"
                reg_col = (
                    "registered_voters"
                    if "registered_voters" in cols
                    else "total_registered_voters"
                )
                rows = con.execute(
                    f'SELECT county, precinct, "{reg_col}", ballots_cast '
                    f"FROM read_parquet({_sql_str(str(pq_path))}) "
                    "WHERE county IS NOT NULL AND TRIM(CAST(county AS VARCHAR)) <> ''"
                ).fetchall()
                by_id: dict[str, list[tuple[str, int, int]]] = {}
                for cty, prec, reg_v, b_v in rows:
                    if is_subtotal_label(cty):
                        continue
                    pid = coerce_precinct_id(prec)
                    b_int = _parse_int_or_none(b_v)
                    if not pid or is_subtotal_label(pid) or b_int is None:
                        continue
                    by_id.setdefault(_clean_county_name(str(cty)), []).append(
                        (pid, _parse_int_or_none(reg_v) or 0, b_int)
                    )
                for cname, items in by_id.items():
                    _add_county(
                        2024,
                        etype,
                        "ID",
                        cname,
                        precincts=len({i[0] for i in items}),
                        reg=sum(i[1] for i in items),
                        ballots=sum(i[2] for i in items),
                        r2_key=src_r2,
                    )
                continue

            wi_meta = _wi_meta_from_key(src_r2)
            if wi_meta is None:
                continue
            yr_wi, etype_wi = wi_meta
            if src_sha:
                if src_sha in seen_sha256:
                    seen_sha256[src_sha] += 1
                    dedup_counts[(yr_wi, etype_wi, "WI")] = (
                        dedup_counts.get((yr_wi, etype_wi, "WI"), 0) + 1
                    )
                    continue
                seen_sha256[src_sha] = 1

            if {"page_sheet", "choice_or_metric", "raw_value"} <= cols:
                rows = con.execute(
                    "SELECT choice_or_metric, raw_value "
                    f"FROM read_parquet({_sql_str(str(pq_path))}) "
                    "WHERE page_sheet = 'Sheet2' AND choice_or_metric LIKE '% | col_2'"
                ).fetchall()
                cur_cty: str | None = None
                by_wi: dict[str, list[int]] = {}
                for metric_lbl, raw_val in rows:
                    lbl = str(metric_lbl or "").rsplit(" | col_2", 1)[0].strip()
                    if not lbl or is_subtotal_label(lbl) or "total" in lbl.lower():
                        continue
                    m_pref = _WI_MUNI_PREFIX_RE.match(lbl)
                    if m_pref and m_pref.group(1).strip():
                        cur_cty = _clean_county_name(m_pref.group(1).strip())
                    b_int = _parse_int_or_none(raw_val)
                    if cur_cty and b_int is not None:
                        by_wi.setdefault(cur_cty, []).append(b_int)
                for cname, vals in by_wi.items():
                    _add_county(
                        yr_wi,
                        etype_wi,
                        "WI",
                        cname,
                        precincts=len(vals),
                        reg=None,
                        ballots=sum(vals),
                        r2_key=src_r2,
                    )
            elif "unnamed:_0" in cols and "unnamed:_1" in cols:
                val_col = "total_votes_cast" if "total_votes_cast" in cols else "unnamed:_2"
                if val_col not in cols:
                    continue
                rows = con.execute(
                    f'SELECT "unnamed:_0", "unnamed:_1", "{val_col}" '
                    f"FROM read_parquet({_sql_str(str(pq_path))}) "
                    "WHERE source_sheet = 'Sheet2'"
                ).fetchall()
                cur_cty = None
                by_w: dict[str, list[int]] = {}
                for c0, c1, raw_val in rows:
                    c0s, c1s = str(c0 or "").strip(), str(c1 or "").strip()
                    if c0s and not is_subtotal_label(c0s) and "total" not in c0s.lower():
                        cur_cty = _clean_county_name(c0s)
                    if (
                        not c1s
                        or is_subtotal_label(c1s)
                        or "total" in c1s.lower()
                        or "total" in c0s.lower()
                    ):
                        continue
                    b_int = _parse_int_or_none(raw_val)
                    if cur_cty and b_int is not None:
                        by_w.setdefault(cur_cty, []).append(b_int)
                for cname, vals in by_w.items():
                    _add_county(
                        yr_wi,
                        etype_wi,
                        "WI",
                        cname,
                        precincts=len(vals),
                        reg=None,
                        ballots=sum(vals),
                        r2_key=src_r2,
                    )

    out_rows = []
    for (yr, etype, st, cname), info in sorted(agg.items()):
        reg, ballots = info["reg"], int(info["ballots"])
        rate = (
            round(ballots / reg, 6)
            if (reg is not None and reg > 0 and 0 <= ballots <= reg)
            else None
        )
        lookup = _lookup_county_fips(st, cname)
        fips = lookup[0] if lookup is not None else None
        out_rows.append(
            {
                "Year": yr,
                "election_type": etype,
                "State_Abbr": st,
                "county_name": cname,
                "county_fips_2022": fips,
                "n_precincts_or_wards": int(info["n_precincts"]),
                "registered_voters": int(reg) if reg is not None else None,
                "ballots_cast": ballots,
                "turnout_rate": rate,
                "source_r2_key_count": len(info["r2_keys"]),
                "deduplicated_duplicate_files": dedup_counts.get((yr, etype, st), 0),
            }
        )
    tbl = table_from_rows(out_rows, STATE_PRECINCT_TURNOUT_EXCEL_SCHEMA)
    _write_table_deterministic(tbl, out_path, STATE_PRECINCT_TURNOUT_EXCEL_SCHEMA)
    return validate_curated_topic_parquet("silver_state_precinct_turnout_excel", out_path)
