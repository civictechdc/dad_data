"""Classify NC returns and build county and race arrival tables from aggregate counts."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
import re
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

from helpers import (
    DatasetSpec,
    RelationshipSpec,
    apply_arrow_schema,
    project_allowlist_columns,
)
from suppression import (
    suppress_nc_mail_race_k11,
)

MEREDITH_UNDERSTATEMENT_NOTE: str = (
    "Documented mail rejections understate true lost votes by mail (Meredith et al. 2024 found "
    ">=47% more lost votes than documented rejections in PA 2022); send_to_return_days includes "
    "voter home holding time and is not pure USPS transit lag."
)

NC_MAIL_ARRIVAL_COUNTY_SCHEMA: pa.Schema = pa.schema(
    [
        pa.field("Year", pa.int64(), nullable=False),
        pa.field("election_date", pa.string(), nullable=False),
        pa.field("State_Abbr", pa.string(), nullable=False),
        pa.field("county_fips_2022", pa.string(), nullable=False),
        pa.field("county_name", pa.string(), nullable=False),
        pa.field("mail_channel", pa.string(), nullable=False),
        pa.field("ballots_requested", pa.int64(), nullable=False),
        pa.field("ballots_sent", pa.int64(), nullable=False),
        pa.field("ballots_returned", pa.int64(), nullable=False),
        pa.field("ballots_accepted", pa.int64(), nullable=False),
        pa.field("ballots_cured", pa.int64(), nullable=False),
        pa.field("ballots_flagged_defect", pa.int64(), nullable=False),
        pa.field("ballots_rejected_total", pa.int64(), nullable=False),
        pa.field("rej_postal_late", pa.int64(), nullable=False),
        pa.field("rej_signature_mismatch", pa.int64(), nullable=False),
        pa.field("rej_signature_missing", pa.int64(), nullable=False),
        pa.field("rej_envelope_objective", pa.int64(), nullable=False),
        pa.field("rej_other_admin", pa.int64(), nullable=False),
        pa.field("ballots_undeliverable", pa.int64(), nullable=False),
        pa.field("ballots_spoiled_or_cancelled", pa.int64(), nullable=False),
        pa.field("ballots_substituted_in_person", pa.int64(), nullable=False),
        pa.field("returned_with_dates", pa.int64(), nullable=False),
        pa.field("arrived_le_t7", pa.int64(), nullable=False),
        pa.field("arrived_t6_to_t4", pa.int64(), nullable=False),
        pa.field("arrived_t3", pa.int64(), nullable=False),
        pa.field("arrived_t2", pa.int64(), nullable=False),
        pa.field("arrived_t1", pa.int64(), nullable=False),
        pa.field("arrived_t0", pa.int64(), nullable=False),
        pa.field("arrived_post_eday", pa.int64(), nullable=False),
        pa.field("share_arrived_by_t7", pa.float64(), nullable=True),
        pa.field("share_arrived_by_t3", pa.float64(), nullable=True),
        pa.field("share_arrived_by_t1", pa.float64(), nullable=True),
        pa.field("share_arrived_by_t0", pa.float64(), nullable=True),
        pa.field("share_arrived_post_eday", pa.float64(), nullable=True),
        pa.field("median_send_to_return_days", pa.float64(), nullable=True),
        pa.field("p90_send_to_return_days", pa.float64(), nullable=True),
        pa.field("late_rejection_rate", pa.float64(), nullable=True),
        pa.field("signature_witness_defect_rate", pa.float64(), nullable=True),
        pa.field("envelope_defect_rate", pa.float64(), nullable=True),
        pa.field("understatement_caveat", pa.string(), nullable=False),
    ]
)

NC_MAIL_ARRIVAL_COUNTY_RACE_K11_SCHEMA: pa.Schema = pa.schema(
    [
        pa.field("Year", pa.int64(), nullable=False),
        pa.field("election_date", pa.string(), nullable=False),
        pa.field("State_Abbr", pa.string(), nullable=False),
        pa.field("county_fips_2022", pa.string(), nullable=False),
        pa.field("county_name", pa.string(), nullable=False),
        pa.field("mail_channel", pa.string(), nullable=False),
        pa.field("race", pa.string(), nullable=False),
        pa.field("ethnicity", pa.string(), nullable=False),
        pa.field("race_taxonomy_vintage", pa.string(), nullable=False),
        pa.field("k_suppressed", pa.bool_(), nullable=False),
        pa.field("suppression_kind", pa.string(), nullable=False),
        pa.field("ballots_sent", pa.int64(), nullable=True),
        pa.field("ballots_returned", pa.int64(), nullable=True),
        pa.field("ballots_accepted", pa.int64(), nullable=True),
        pa.field("ballots_cured", pa.int64(), nullable=True),
        pa.field("ballots_rejected_total", pa.int64(), nullable=True),
        pa.field("rej_postal_late", pa.int64(), nullable=True),
        pa.field("rej_signature_witness_envelope", pa.int64(), nullable=True),
        pa.field("share_arrived_by_t7", pa.float64(), nullable=True),
        pa.field("share_arrived_by_t3", pa.float64(), nullable=True),
        pa.field("share_arrived_by_t1", pa.float64(), nullable=True),
        pa.field("share_arrived_by_t0", pa.float64(), nullable=True),
        pa.field("late_rejection_rate", pa.float64(), nullable=True),
        pa.field("signature_witness_defect_rate", pa.float64(), nullable=True),
    ]
)

NC_MAIL_COUNTY_SPEC = DatasetSpec(
    dataset_id="d4_nc_mail_arrival_county_agg",
    table_name="nc_mail_arrival_county_agg",
    tier="C",
    origin="rule",
    entity_grain="voter_aggregate",
    primary_key=("Year", "county_fips_2022", "mail_channel"),
    relationships=(
        RelationshipSpec(
            from_columns=("county_fips_2022",),
            to_dataset="dim_county_2022",
            to_columns=("county_fips_2022",),
            relationship_type="foreignKey",
            description="Foreign key to dim_county_2022 covering all 100 North Carolina counties.",
        ),
    ),
    concept_tags={
        "ballots_rejected_total": "mail-rejection-count",
    },
    caveats=(
        MEREDITH_UNDERSTATEMENT_NOTE,
        "Filtered strictly to NC mail absentee records (excluding Early Voting / One-Stop), "
        "separating domestic_mail from uocava_mail.",
    ),
    description=(
        "Zero-PII North Carolina county-level mail ballot arrival curves (T-7/T-3/T-1/T-0) and "
        "separated postal-lateness vs. witness/signature/envelope defect rates."
    ),
    physical_name="nc_mail_arrival_county_agg.parquet",
    tags=("mail_lifecycle", "north_carolina", "arrival_curves", "dream4"),
)

NC_MAIL_COUNTY_RACE_SPEC = DatasetSpec(
    dataset_id="d4_nc_mail_arrival_county_race_k11",
    table_name="nc_mail_arrival_county_race_k11",
    tier="C",
    origin="rule",
    entity_grain="voter_aggregate",
    primary_key=("Year", "county_fips_2022", "mail_channel", "race", "ethnicity"),
    relationships=(
        RelationshipSpec(
            from_columns=("county_fips_2022",),
            to_dataset="dim_county_2022",
            to_columns=("county_fips_2022",),
            relationship_type="foreignKey",
            description="Foreign key to dim_county_2022 covering North Carolina counties.",
        ),
    ),
    concept_tags={
        "ballots_rejected_total": "mail-rejection-count",
        "race_taxonomy_vintage": "race-taxonomy-vintage",
    },
    caveats=(
        "Rows where 1 to 10 ballots were sent, returned, or never returned undergo primary k>=11 "
        "suppression plus unconditional within-stratum complementary suppression enforcing "
        "residual - (lb_count - 1) >= 11 across all three totals (collapsing unresolvable or "
        "single-row leaky strata to ALL_SUPPRESSED). A sub-count or arrival share is hidden when "
        "it stands for 1 to 10 ballots or leaves 1 to 10 of the count it is part of, with 2D "
        "paired within-row and residual-slack closure, so that subtracting row totals, "
        "neighboring arrival shares, or county totals cannot recover [1, 10].",
        MEREDITH_UNDERSTATEMENT_NOTE,
    ),
    description=(
        "k>=11 primary and complementary suppressed North Carolina county-by-race/ethnicity "
        "mail arrival curves and late-arrival vs. witness/envelope defect rates."
    ),
    physical_name="nc_mail_arrival_county_race_k11.parquet",
    tags=("mail_lifecycle", "north_carolina", "race_disparity", "k11_suppressed", "dream4"),
)


_REJECTIONS = frozenset(
    {
        "rej_postal_late",
        "rej_signature_mismatch",
        "rej_signature_missing",
        "rej_envelope_objective",
        "rej_other_admin",
    }
)


# The state also files final decisions without a rejection prefix. Match the complete
# label here so an unfamiliar or provisional status cannot become a rejection by keyword.
_CERTIFIED_DEFECTS = frozenset(
    {
        "WITNESS INFO INCOMPLETE",
        "ASSISTANT INFO INCOMPLETE",
        "NO WITNESS INFO",
        "NOT PROPERLY NOTARIZED",
        "SIGNATURE DIFFERENT",
        "VOTER SIGNATURE MISSING",
        "RETURNED - SIGNATURE MISMATCH",
        "PHOTO ID MISSING",
        "NO PHOTO ID",
        "ID EXCEPTION NOT ACCEPTED",
        "RETURNED - NOT ACCEPTED",
        "E-TRANSMISSION FAILURE",
        "CONFLICT",
        "WRONG VOTER",
        "ENVELOPE NOT SEALED",
        "NONCOMPLIANT",
    }
)


def classify_nc_ballot_outcome(ballot_rtn_status: str) -> str:
    """Classify a final decision before assigning a reason. A defect alone can still be cured."""
    st = " ".join((ballot_rtn_status or "").upper().split())
    if not st or st == "NOT RETURNED":
        return "unreturned"
    if re.search(
        r"\b(PENDING|UNDER REVIEW|CURABLE|AWAITING|NOT REJECTED|APPLICATION REJECTED)\b", st
    ):
        return "other_unresolved"
    if st in {"ACCEPTED - CURED", "ACCEPTED-CURED", "COUNTED - CURED"}:
        return "accepted_cured"
    if st in {"ACCEPTED", "COUNTED"} or st.startswith("ACCEPTED - "):
        return "accepted"
    if re.search(r"\bSPOILED\s*-\s*EV\b", st):
        return "substituted_in_person"
    if "UNDELIVERABLE" in st:
        return "undeliverable"
    if any(tok in st for tok in ("SPOILED", "CANCELLED", "CANCELED", "NOT VOTED", "DUPLICATE")):
        return "spoiled_or_cancelled"
    if st in {"RETURNED AFTER DEADLINE", "RECEIVED AFTER DEADLINE", "AFTER DEADLINE", "LATE"}:
        return "rej_postal_late"
    if st in {"NOT CURED", "UNCURED", "NO TIME FOR CURE", "CURE REJECTED"}:
        return "rej_envelope_objective"
    if st in {"DECEASED", "FELON", "MOVED", "INELIGIBLE", "FAILED VERIFICATION", "NOT REGISTERED"}:
        return "rej_other_admin"
    if st not in _CERTIFIED_DEFECTS and not re.match(
        r"^(?:BALLOT )?(?:REJECTED|DISAPPROVED|NOT ACCEPTED)\b", st
    ):
        return "other_unresolved"
    if re.search(r"\b(LATE|AFTER DEADLINE)\b", st):
        return "rej_postal_late"
    if "SIGNATURE" in st:
        if any(tok in st for tok in ("MISMATCH", "NOT MATCH", "INVALID", "DIFFERENT")):
            return "rej_signature_mismatch"
        if "MISSING" in st or "NO SIGNATURE" in st:
            return "rej_signature_missing"
    if any(
        tok in st
        for tok in (
            "WITNESS",
            "ASSISTANT",
            "ENVELOPE",
            "PHOTO ID",
            "NO ID",
            "ID NOT PROVIDED",
            "ID EXCEPTION",
            "NOTARIZ",
            "NOTARY",
            "AFFIDAVIT",
            "CURE",
            "NONCOMPLIANT",
            "E-TRANSMISSION",
            "CONFLICT",
            "WRONG VOTER",
            "INCOMPLETE",
        )
    ):
        return "rej_envelope_objective"
    return "rej_other_admin"


class _MailArrivalAccumulator:
    """Streaming memory-bounded accumulator for NC mail-only county and race arrival curves."""

    def __init__(self) -> None:
        self.county_counts: dict[tuple[int, str, str, str, str], Counter[str]] = defaultdict(
            Counter
        )
        self.county_lags: dict[tuple[int, str, str, str, str], list[int]] = defaultdict(list)
        self.race_counts: dict[tuple[int, str, str, str, str, str, str], Counter[str]] = (
            defaultdict(Counter)
        )
        self.last_collapsed_strata: int = 0

    def add_mail_record(
        self,
        *,
        year: int,
        election_date_iso: str,
        county_fips: str,
        county_name: str,
        mail_channel: str,
        race: str,
        ethnicity: str,
        ballot_send_dt: str | None,
        ballot_rtn_dt: str | None,
        outcome: str,
        eday: date,
    ) -> None:
        ckey = (year, election_date_iso, county_fips, county_name, mail_channel)
        rkey = (year, election_date_iso, county_fips, county_name, mail_channel, race, ethnicity)
        cc = self.county_counts[ckey]
        rc = self.race_counts[rkey]

        cc["requested"] += 1
        rc["requested"] += 1
        unresolved = outcome == "other_unresolved"
        if unresolved:
            cc[outcome] += 1
            rc[outcome] += 1
        is_returned = (
            outcome in {"accepted", "accepted_cured"}
            or outcome in _REJECTIONS
            or (unresolved and ballot_rtn_dt is not None)
        )
        if (
            ballot_send_dt is not None
            or is_returned
            or outcome
            in {
                "undeliverable",
                "substituted_in_person",
                "spoiled_or_cancelled",
            }
        ):
            cc["sent"] += 1
            rc["sent"] += 1

        if is_returned:
            cc["returned"] += 1
            rc["returned"] += 1
        if outcome in {"accepted", "accepted_cured"}:
            cc["accepted"] += 1
            rc["accepted"] += 1
        if outcome == "accepted_cured":
            cc["cured"] += 1
            cc["flagged_defect"] += 1
            rc["cured"] += 1
        elif outcome in _REJECTIONS:
            cc["rejected_total"] += 1
            cc[outcome] += 1
            cc["flagged_defect"] += 1
            rc["rejected_total"] += 1
            if outcome == "rej_postal_late":
                rc["rej_postal_late"] += 1
            elif outcome in {
                "rej_signature_mismatch",
                "rej_signature_missing",
                "rej_envelope_objective",
            }:
                rc["rej_sig_wit_env"] += 1
        elif outcome == "undeliverable":
            cc["undeliverable"] += 1
        elif outcome == "substituted_in_person":
            cc["substituted_in_person"] += 1
        elif outcome == "spoiled_or_cancelled":
            cc["spoiled_or_cancelled"] += 1

        if is_returned and ballot_rtn_dt is not None:
            try:
                rtn_d = date.fromisoformat(ballot_rtn_dt)
            except ValueError:
                rtn_d = None
            if rtn_d is not None:
                delta_days = (rtn_d - eday).days
                # Guard against raw county date-entry typos (e.g., 2224-01-10 or 2204-11-05)
                if abs(delta_days) > 180:
                    cc["date_typo_excluded"] += 1
                    return
                cc["returned_with_dates"] += 1
                rc["returned_with_dates"] += 1
                if delta_days <= -7:
                    cc["arrived_le_t7"] += 1
                    rc["arrived_le_t7"] += 1
                elif delta_days <= -4:
                    cc["arrived_t6_to_t4"] += 1
                    rc["arrived_t6_to_t4"] += 1
                elif delta_days == -3:
                    cc["arrived_t3"] += 1
                    rc["arrived_t3"] += 1
                elif delta_days == -2:
                    cc["arrived_t2"] += 1
                    rc["arrived_t2"] += 1
                elif delta_days == -1:
                    cc["arrived_t1"] += 1
                    rc["arrived_t1"] += 1
                elif delta_days == 0:
                    cc["arrived_t0"] += 1
                    rc["arrived_t0"] += 1
                else:
                    cc["arrived_post_eday"] += 1
                    rc["arrived_post_eday"] += 1

                if ballot_send_dt is not None:
                    try:
                        send_d = date.fromisoformat(ballot_send_dt)
                        lag = (rtn_d - send_d).days
                        if 0 <= lag <= 180:
                            self.county_lags[ckey].append(lag)
                    except ValueError:
                        pass

    def build_county_dataframe(self) -> pd.DataFrame:
        rows: list[dict[str, Any]] = []
        for ckey in sorted(self.county_counts):
            yr, edate, fips, cname, chan = ckey
            c = self.county_counts[ckey]
            rwd = int(c["returned_with_dates"])
            ret = int(c["returned"])
            t7 = int(c["arrived_le_t7"])
            t64 = int(c["arrived_t6_to_t4"])
            t3 = int(c["arrived_t3"])
            t2 = int(c["arrived_t2"])
            t1 = int(c["arrived_t1"])
            t0 = int(c["arrived_t0"])
            post = int(c["arrived_post_eday"])
            lags = self.county_lags.get(ckey, [])
            med_lag = float(np.median(lags)) if lags else None
            p90_lag = float(np.percentile(lags, 90)) if lags else None

            rej_late = int(c["rej_postal_late"])
            rej_sig_mm = int(c["rej_signature_mismatch"])
            rej_sig_ms = int(c["rej_signature_missing"])
            rej_env = int(c["rej_envelope_objective"])
            rej_oth = int(c["rej_other_admin"])

            rows.append(
                {
                    "Year": yr,
                    "election_date": edate,
                    "State_Abbr": "NC",
                    "county_fips_2022": fips,
                    "county_name": cname,
                    "mail_channel": chan,
                    "ballots_requested": int(c["requested"]),
                    "ballots_sent": int(c["sent"]),
                    "ballots_returned": ret,
                    "ballots_accepted": int(c["accepted"]),
                    "ballots_cured": int(c["cured"]),
                    "ballots_flagged_defect": int(c["flagged_defect"]),
                    "ballots_rejected_total": int(c["rejected_total"]),
                    "rej_postal_late": rej_late,
                    "rej_signature_mismatch": rej_sig_mm,
                    "rej_signature_missing": rej_sig_ms,
                    "rej_envelope_objective": rej_env,
                    "rej_other_admin": rej_oth,
                    "ballots_undeliverable": int(c["undeliverable"]),
                    "ballots_spoiled_or_cancelled": int(c["spoiled_or_cancelled"]),
                    "ballots_substituted_in_person": int(c["substituted_in_person"]),
                    "returned_with_dates": rwd,
                    "arrived_le_t7": t7,
                    "arrived_t6_to_t4": t64,
                    "arrived_t3": t3,
                    "arrived_t2": t2,
                    "arrived_t1": t1,
                    "arrived_t0": t0,
                    "arrived_post_eday": post,
                    "share_arrived_by_t7": round(t7 / rwd, 6) if rwd > 0 else None,
                    "share_arrived_by_t3": round((t7 + t64 + t3) / rwd, 6) if rwd > 0 else None,
                    "share_arrived_by_t1": (
                        round((t7 + t64 + t3 + t2 + t1) / rwd, 6) if rwd > 0 else None
                    ),
                    "share_arrived_by_t0": (
                        round((t7 + t64 + t3 + t2 + t1 + t0) / rwd, 6) if rwd > 0 else None
                    ),
                    "share_arrived_post_eday": round(post / rwd, 6) if rwd > 0 else None,
                    "median_send_to_return_days": round(med_lag, 3)
                    if med_lag is not None
                    else None,
                    "p90_send_to_return_days": round(p90_lag, 3) if p90_lag is not None else None,
                    "late_rejection_rate": round(rej_late / ret, 6) if ret > 0 else None,
                    "signature_witness_defect_rate": (
                        round((rej_sig_mm + rej_sig_ms + rej_env) / ret, 6) if ret > 0 else None
                    ),
                    "envelope_defect_rate": round(rej_env / ret, 6) if ret > 0 else None,
                    "understatement_caveat": MEREDITH_UNDERSTATEMENT_NOTE,
                }
            )
        df = pd.DataFrame(rows)
        df = project_allowlist_columns(
            df, [f.name for f in NC_MAIL_ARRIVAL_COUNTY_SCHEMA], strict=True
        )
        return apply_arrow_schema(df, NC_MAIL_ARRIVAL_COUNTY_SCHEMA)

    def build_county_race_k11_dataframe(self) -> pd.DataFrame:
        rows: list[dict[str, Any]] = []
        for rkey in sorted(self.race_counts):
            yr, edate, fips, cname, chan, race, eth = rkey
            c = self.race_counts[rkey]
            rwd = int(c["returned_with_dates"])
            ret = int(c["returned"])
            by_t7 = int(c["arrived_le_t7"])
            by_t3 = by_t7 + int(c["arrived_t6_to_t4"]) + int(c["arrived_t3"])
            by_t1 = by_t3 + int(c["arrived_t2"]) + int(c["arrived_t1"])
            by_t0 = by_t1 + int(c["arrived_t0"])
            post_eday = int(c["arrived_post_eday"])
            rej_late = int(c["rej_postal_late"])
            rej_swe = int(c["rej_sig_wit_env"])
            rows.append(
                {
                    "Year": yr,
                    "election_date": edate,
                    "State_Abbr": "NC",
                    "county_fips_2022": fips,
                    "county_name": cname,
                    "mail_channel": chan,
                    "race": race,
                    "ethnicity": eth,
                    "race_taxonomy_vintage": "state_voter_file_legacy",
                    "ballots_sent": int(c["sent"]),
                    "ballots_returned": ret,
                    "ballots_accepted": int(c["accepted"]),
                    "ballots_cured": int(c["cured"]),
                    "ballots_rejected_total": int(c["rejected_total"]),
                    "rej_postal_late": rej_late,
                    "rej_signature_witness_envelope": rej_swe,
                    "arrived_post_eday": post_eday,
                    "returned_with_dates": rwd,
                    "share_arrived_by_t7": round(by_t7 / rwd, 6) if rwd > 0 else None,
                    "share_arrived_by_t3": round(by_t3 / rwd, 6) if rwd > 0 else None,
                    "share_arrived_by_t1": round(by_t1 / rwd, 6) if rwd > 0 else None,
                    "share_arrived_by_t0": round(by_t0 / rwd, 6) if rwd > 0 else None,
                    "late_rejection_rate": round(rej_late / ret, 6) if ret > 0 else None,
                    "signature_witness_defect_rate": round(rej_swe / ret, 6) if ret > 0 else None,
                }
            )
        raw_df = pd.DataFrame(rows)
        suppressed = suppress_nc_mail_race_k11(raw_df)
        n_collapsed = int(suppressed.attrs.get("collapsed_strata", 0))
        self.last_collapsed_strata = n_collapsed
        suppressed = suppressed.sort_values(
            ["Year", "county_fips_2022", "mail_channel", "race", "ethnicity"],
            kind="mergesort",
        ).reset_index(drop=True)
        suppressed = project_allowlist_columns(
            suppressed, [f.name for f in NC_MAIL_ARRIVAL_COUNTY_RACE_K11_SCHEMA], strict=True
        )
        typed = apply_arrow_schema(suppressed, NC_MAIL_ARRIVAL_COUNTY_RACE_K11_SCHEMA)
        typed.attrs["collapsed_strata"] = n_collapsed
        return typed
