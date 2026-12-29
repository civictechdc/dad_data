"""Bounded DuckDB SQL builders for Wave 3B federated FEC, IRS, and FJC Gold mirrors.

Dependency tier 1: pure SQL string construction over verified local/HTTPS Parquet path lists.
All queries enforce explicit SQL residual predicates after pushdown (arxiv_2608_05441) and
project strictly non-PII columns.
"""

from __future__ import annotations

from collections.abc import Sequence

try:
    from r2_silver_intake.cli.federated_rollup_schemas import (
        CURATED_CIVIC_NTEE_PREFIXES,
        PUBLIC_DOMAIN_LICENSE,
        FederatedRollupError,
    )
except ModuleNotFoundError:  # pragma: no cover - direct CLI execution fallback
    from federated_rollup_schemas import (  # type: ignore[no-redef]
        CURATED_CIVIC_NTEE_PREFIXES,
        PUBLIC_DOMAIN_LICENSE,
        FederatedRollupError,
    )


def sql_quote(value: str) -> str:
    """Escape a single-quoted SQL string literal."""
    return "'" + value.replace("'", "''") + "'"


def parquet_list_sql(paths: Sequence[str]) -> str:
    """Build a DuckDB ``read_parquet(...)`` expression for 1 or N shards."""
    if not paths:
        raise FederatedRollupError("Empty parquet path list.")
    if len(paths) == 1:
        return f"read_parquet({sql_quote(paths[0])})"
    return "read_parquet([" + ", ".join(sql_quote(p) for p in paths) + "])"


def fec_summary_sql(
    *,
    er: str,
    ie: str,
    ec: str,
    cm: str,
    fp: str,
    osp: str,
    lm: str,
    af: str,
) -> str:
    """Build the SQL query for ``federated_fec_election_summary.parquet``."""
    return f"""
    WITH er_agg AS (
      SELECT
        CAST(source_cycle AS BIGINT) AS source_cycle,
        upper(trim(state)) AS state_abbr,
        CASE lower(trim(office))
          WHEN 'president' THEN 'P'
          WHEN 'senate' THEN 'S'
          WHEN 'house' THEN 'H'
        END AS office,
        CASE
          WHEN lower(trim(office)) IN ('president', 'senate') THEN '00'
          WHEN regexp_matches(trim(coalesce(district, '')), '^[0-9]{{1,2}}$')
            THEN lpad(trim(district), 2, '0')
          ELSE '00'
        END AS district,
        CAST(sum(CAST(votes AS BIGINT)) AS BIGINT) AS general_votes_total,
        CAST(
          sum(CAST(votes AS BIGINT)) FILTER (WHERE seat_term IN ('full', 'not_applicable'))
          AS BIGINT
        ) AS general_full_term_votes,
        CAST(
          count(
            DISTINCT coalesce(
              nullif(trim(candidate_id), ''),
              upper(trim(coalesce(candidate_name, '')))
            )
          ) FILTER (
            WHERE coalesce(
              nullif(trim(candidate_id), ''),
              upper(trim(coalesce(candidate_name, '')))
            ) <> ''
          ) AS BIGINT
        ) AS general_candidate_count
      FROM {er}
      WHERE stage = 'general' AND row_kind = 'candidate' AND vote_basis = 'ballot_line'
        AND source_cycle BETWEEN 2000 AND 2030
        AND lower(trim(office)) IN ('president', 'senate', 'house')
        AND regexp_matches(upper(trim(coalesce(state, ''))), '^[A-Z]{{2}}$')
      GROUP BY 1, 2, 3, 4
    ),
    ie_norm AS (
      SELECT
        coalesce(
          CAST(source_cycle AS BIGINT),
          CASE
            WHEN TRY_CAST(trim(candidate_election_year) AS BIGINT) BETWEEN 2000 AND 2030
              THEN TRY_CAST(trim(candidate_election_year) AS BIGINT)
            WHEN dissemination_date IS NOT NULL
              THEN CAST(extract(year FROM dissemination_date) AS BIGINT)
                + (CAST(extract(year FROM dissemination_date) AS BIGINT) % 2)
            WHEN expenditure_date IS NOT NULL
              THEN CAST(extract(year FROM expenditure_date) AS BIGINT)
                + (CAST(extract(year FROM expenditure_date) AS BIGINT) % 2)
          END
        ) AS source_cycle,
        CASE
          WHEN upper(trim(coalesce(candidate_office, ''))) = 'P'
            AND (
              NOT regexp_matches(upper(trim(coalesce(candidate_state, ''))), '^[A-Z]{{2}}$')
              OR upper(trim(coalesce(candidate_state, ''))) = 'ZZ'
            ) THEN 'US'
          ELSE upper(trim(coalesce(candidate_state, '')))
        END AS state_abbr,
        upper(trim(coalesce(candidate_office, ''))) AS office,
        CASE
          WHEN upper(trim(coalesce(candidate_office, ''))) IN ('P', 'S') THEN '00'
          WHEN regexp_matches(trim(coalesce(candidate_district, '')), '^[0-9]{{1,2}}$')
            THEN lpad(trim(candidate_district), 2, '0')
          ELSE '00'
        END AS district,
        upper(trim(coalesce(support_oppose_code, ''))) AS so_code,
        CAST(amount AS DOUBLE) AS amount_usd,
        nullif(trim(spender_native_id), '') AS spender_id
      FROM {ie}
      WHERE amount IS NOT NULL
    ),
    ie_agg AS (
      SELECT
        source_cycle, state_abbr, office, district,
        sum(amount_usd) FILTER (WHERE so_code = 'S') AS ie_support_usd,
        sum(amount_usd) FILTER (WHERE so_code = 'O') AS ie_oppose_usd,
        CAST(count(*) AS BIGINT) AS ie_filing_count,
        CAST(count(DISTINCT spender_id) AS BIGINT) AS ie_distinct_spender_count,
        coalesce(bool_or(abs(amount_usd) > 100000000.0), false) AS ie_has_extreme_outlier_filing
      FROM ie_norm
      WHERE source_cycle BETWEEN 2000 AND 2030 AND office IN ('P', 'S', 'H')
        AND regexp_matches(state_abbr, '^[A-Z]{{2}}$') AND state_abbr <> 'ZZ'
      GROUP BY 1, 2, 3, 4
    ),
    ec_agg AS (
      SELECT
        CAST(source_cycle AS BIGINT) AS source_cycle,
        CASE
          WHEN regexp_matches(upper(trim(coalesce(candidate_state, ''))), '^[A-Z]{{2}}$')
            AND upper(trim(coalesce(candidate_state, ''))) <> 'ZZ'
            THEN upper(trim(candidate_state))
          ELSE 'US'
        END AS state_abbr,
        CASE
          WHEN upper(trim(coalesce(candidate_office, ''))) IN ('P', 'S', 'H')
            THEN upper(trim(candidate_office))
          ELSE 'U'
        END AS office,
        CASE
          WHEN upper(trim(coalesce(candidate_office, ''))) = 'H'
            AND regexp_matches(trim(coalesce(candidate_district, '')), '^[0-9]{{1,2}}$')
            THEN lpad(trim(candidate_district), 2, '0')
          ELSE '00'
        END AS district,
        sum(CAST(allocated_candidate_amount AS DOUBLE)) AS ec_allocated_disbursements_usd,
        sum(CAST(amount AS DOUBLE)) AS ec_reported_disbursements_usd,
        CAST(count(*) AS BIGINT) AS ec_filing_count
      FROM {ec}
      WHERE source_cycle BETWEEN 2000 AND 2030
      GROUP BY 1, 2, 3, 4
    ),
    outside_agg AS (
      SELECT
        CAST(source_cycle AS BIGINT) AS source_cycle,
        CASE
          WHEN substr(upper(trim(candidate_id)), 1, 1) = 'P' THEN 'US'
          ELSE substr(upper(trim(candidate_id)), 3, 2)
        END AS state_abbr,
        substr(upper(trim(candidate_id)), 1, 1) AS office,
        CASE
          WHEN substr(upper(trim(candidate_id)), 1, 1) = 'H'
            AND regexp_matches(substr(upper(trim(candidate_id)), 5, 2), '^[0-9]{{2}}$')
            THEN substr(upper(trim(candidate_id)), 5, 2)
          ELSE '00'
        END AS district,
        sum(TRY_CAST(total AS DOUBLE)) FILTER (
          WHERE upper(trim(coalesce(support_oppose, ''))) = 'S'
        ) AS outside_spending_profile_support_usd,
        sum(TRY_CAST(total AS DOUBLE)) FILTER (
          WHERE upper(trim(coalesce(support_oppose, ''))) = 'O'
        ) AS outside_spending_profile_oppose_usd
      FROM {osp}
      WHERE source_cycle BETWEEN 2000 AND 2030
        AND length(trim(coalesce(candidate_id, ''))) >= 6
        AND substr(upper(trim(candidate_id)), 1, 1) IN ('P', 'S', 'H')
      GROUP BY 1, 2, 3, 4
    ),
    cand_fp_agg AS (
      SELECT
        CAST(source_cycle AS BIGINT) AS source_cycle,
        CASE
          WHEN substr(upper(trim(entity_id)), 1, 1) = 'P' THEN 'US'
          ELSE substr(upper(trim(entity_id)), 3, 2)
        END AS state_abbr,
        substr(upper(trim(entity_id)), 1, 1) AS office,
        CASE
          WHEN substr(upper(trim(entity_id)), 1, 1) = 'H'
            AND regexp_matches(substr(upper(trim(entity_id)), 5, 2), '^[0-9]{{2}}$')
            THEN substr(upper(trim(entity_id)), 5, 2)
          ELSE '00'
        END AS district,
        sum(TRY_CAST(receipts AS DOUBLE)) AS candidate_profile_receipts_usd,
        sum(TRY_CAST(disbursements AS DOUBLE)) AS candidate_profile_disbursements_usd
      FROM {fp}
      WHERE entity_kind = 'candidate' AND selection_status = 'selected'
        AND source_cycle BETWEEN 2000 AND 2030
        AND length(trim(coalesce(entity_id, ''))) >= 6
        AND substr(upper(trim(entity_id)), 1, 1) IN ('P', 'S', 'H')
      GROUP BY 1, 2, 3, 4
    ),
    cm_base AS (
      SELECT
        trim(committee_id) AS committee_id,
        upper(trim(coalesce(state, ''))) AS state_abbr,
        cycles
      FROM {cm}
      WHERE nullif(trim(committee_id), '') IS NOT NULL
        AND regexp_matches(upper(trim(coalesce(state, ''))), '^[A-Z]{{2}}$')
    ),
    state_cm_agg AS (
      SELECT
        CAST(source_cycle AS BIGINT) AS source_cycle,
        state_abbr,
        CAST(count(DISTINCT committee_id) AS BIGINT) AS state_active_committee_count
      FROM (
        SELECT committee_id, state_abbr, unnest(cycles) AS source_cycle
        FROM cm_base
        WHERE cycles IS NOT NULL AND len(cycles) > 0
      )
      WHERE source_cycle BETWEEN 2000 AND 2030
      GROUP BY 1, 2
    ),
    state_cm_fp AS (
      SELECT
        CAST(fp.source_cycle AS BIGINT) AS source_cycle,
        cm.state_abbr,
        sum(TRY_CAST(fp.receipts AS DOUBLE)) AS state_committee_receipts_usd,
        sum(TRY_CAST(fp.disbursements AS DOUBLE)) AS state_committee_disbursements_usd
      FROM {fp} fp
      JOIN cm_base cm ON trim(fp.entity_id) = cm.committee_id
      WHERE fp.entity_kind = 'committee' AND fp.selection_status = 'selected'
        AND fp.source_cycle BETWEEN 2000 AND 2030
      GROUP BY 1, 2
    ),
    audit_by_matter AS (
      SELECT trim(matter_id) AS matter_id, CAST(count(*) AS BIGINT) AS audit_finding_count
      FROM {af}
      WHERE nullif(trim(matter_id), '') IS NOT NULL
      GROUP BY 1
    ),
    lm_state_matters AS (
      SELECT
        coalesce(
          CAST(lm.reported_cycle AS BIGINT),
          CASE
            WHEN lm.report_year IS NOT NULL
              THEN CAST(lm.report_year AS BIGINT) + (CAST(lm.report_year AS BIGINT) % 2)
          END
        ) AS source_cycle,
        cm.state_abbr,
        trim(lm.matter_id) AS matter_id,
        max(
          coalesce(
            CAST(lm.final_determination_amount AS DOUBLE),
            CAST(lm.payment_amount AS DOUBLE),
            0.0
          )
        ) AS fine_amount_usd
      FROM {lm} lm
      JOIN cm_base cm ON trim(lm.committee_id) = cm.committee_id
      WHERE coalesce(lm.reported_cycle, lm.report_year) IS NOT NULL
        AND nullif(trim(lm.matter_id), '') IS NOT NULL
      GROUP BY 1, 2, 3
    ),
    state_legal_agg AS (
      SELECT
        m.source_cycle,
        m.state_abbr,
        CAST(count(*) AS BIGINT) AS state_fec_legal_matter_count,
        CAST(sum(coalesce(af.audit_finding_count, 0)) AS BIGINT) AS state_fec_audit_finding_count,
        sum(m.fine_amount_usd) AS state_fec_fine_amount_usd
      FROM lm_state_matters m
      LEFT JOIN audit_by_matter af ON m.matter_id = af.matter_id
      GROUP BY 1, 2
    ),
    all_keys AS (
      SELECT source_cycle, state_abbr, office, district FROM er_agg
      UNION SELECT source_cycle, state_abbr, office, district FROM ie_agg
      UNION SELECT source_cycle, state_abbr, office, district FROM ec_agg
      UNION
      SELECT source_cycle, state_abbr, office, district
      FROM outside_agg WHERE regexp_matches(state_abbr, '^[A-Z]{{2}}$')
      UNION
      SELECT source_cycle, state_abbr, office, district
      FROM cand_fp_agg WHERE regexp_matches(state_abbr, '^[A-Z]{{2}}$')
    )
    SELECT
      k.source_cycle, k.state_abbr AS "State_Abbr", k.office, k.district,
      er.general_votes_total, er.general_full_term_votes, er.general_candidate_count,
      ie.ie_support_usd, ie.ie_oppose_usd, ie.ie_filing_count, ie.ie_distinct_spender_count,
      coalesce(ie.ie_has_extreme_outlier_filing, false) AS ie_has_extreme_outlier_filing,
      ec.ec_allocated_disbursements_usd, ec.ec_reported_disbursements_usd, ec.ec_filing_count,
      os.outside_spending_profile_support_usd, os.outside_spending_profile_oppose_usd,
      cfp.candidate_profile_receipts_usd, cfp.candidate_profile_disbursements_usd,
      scm.state_active_committee_count, scfp.state_committee_receipts_usd,
      scfp.state_committee_disbursements_usd,
      slm.state_fec_legal_matter_count, slm.state_fec_audit_finding_count,
      slm.state_fec_fine_amount_usd
    FROM all_keys k
    LEFT JOIN er_agg er USING (source_cycle, state_abbr, office, district)
    LEFT JOIN ie_agg ie USING (source_cycle, state_abbr, office, district)
    LEFT JOIN ec_agg ec USING (source_cycle, state_abbr, office, district)
    LEFT JOIN outside_agg os USING (source_cycle, state_abbr, office, district)
    LEFT JOIN cand_fp_agg cfp USING (source_cycle, state_abbr, office, district)
    LEFT JOIN state_cm_agg scm USING (source_cycle, state_abbr)
    LEFT JOIN state_cm_fp scfp USING (source_cycle, state_abbr)
    LEFT JOIN state_legal_agg slm USING (source_cycle, state_abbr)
    WHERE k.source_cycle BETWEEN 2000 AND 2030
      AND regexp_matches(k.state_abbr, '^[A-Z]{{2}}$')
      AND k.office IN ('P', 'S', 'H', 'U')
    ORDER BY k.source_cycle, k.state_abbr, k.office, k.district
    """


def irs_stage_sql(
    *,
    bmf: str,
    f990: str,
    g990: str,
    f8871: str,
    f8872: str,
    c527: str,
    e527: str,
) -> tuple[str, str]:
    """Return ``(stage_ddl_sql, final_select_sql)`` for ``federated_irs_election_finance``."""
    ntee_preds = " OR ".join(
        f"upper(trim(coalesce(ntee_code, ''))) LIKE '{p}%'" for p in CURATED_CIVIC_NTEE_PREFIXES
    )
    stage_ddl = f"""
    CREATE OR REPLACE TEMP TABLE bmf_civic AS
    SELECT
      regexp_replace(trim(ein), '[^0-9]', '', 'g') AS ein,
      max(nullif(trim(name), '')) AS org_name,
      max(
        CASE WHEN regexp_matches(upper(trim(coalesce(state, ''))), '^[A-Z]{{2}}$')
             THEN upper(trim(state)) END
      ) AS state_abbr,
      max(nullif(trim(subsection_code), '')) AS subsection_code,
      max(nullif(upper(trim(ntee_code)), '')) AS ntee_code,
      max(CAST(revenue_amount AS DOUBLE)) AS bmf_revenue_usd,
      max(CAST(asset_amount AS DOUBLE)) AS bmf_asset_usd,
      max(TRY_CAST(left(trim(coalesce(tax_period, '')), 4) AS BIGINT)) AS bmf_tax_year,
      max(
        CASE WHEN snapshot_date IS NOT NULL
             THEN CAST(extract(year FROM snapshot_date) AS BIGINT) END
      ) AS snapshot_year
    FROM {bmf}
    WHERE length(regexp_replace(trim(coalesce(ein, '')), '[^0-9]', '', 'g')) = 9
      AND (
        regexp_replace(trim(ein), '[^0-9]', '', 'g') IN (SELECT ein FROM anchor_eins)
        OR {ntee_preds}
        OR (
          trim(coalesce(subsection_code, '')) IN ('03', '04')
          AND (
            upper(trim(coalesce(ntee_code, ''))) LIKE 'R%'
            OR upper(trim(coalesce(ntee_code, ''))) LIKE 'W%'
          )
          AND (
            name ILIKE '%ELECTION%' OR name ILIKE '%VOTING%'
            OR name ILIKE '%VOTER%' OR name ILIKE '%BALLOT%'
          )
        )
      )
    GROUP BY 1;

    CREATE OR REPLACE TEMP TABLE seed_990_eins AS
    SELECT ein, 'anchor_election_funder' AS seed_tier FROM anchor_eins
    UNION ALL
    SELECT ein, 'curated_civic_ntee' AS seed_tier
    FROM bmf_civic WHERE ein NOT IN (SELECT ein FROM anchor_eins);

    CREATE OR REPLACE TEMP TABLE seed_990_lookup AS
    SELECT ein AS ein_variant FROM seed_990_eins
    UNION SELECT substr(ein, 1, 2) || '-' || substr(ein, 3, 7) FROM seed_990_eins;

    CREATE OR REPLACE TEMP TABLE irs527_8871_meta AS
    SELECT
      regexp_replace(trim(ein), '[^0-9]', '', 'g') AS ein,
      max(nullif(trim(organization_name), '')) AS org_name,
      max(
        coalesce(
          CASE WHEN regexp_matches(
            upper(trim(coalesce(mailing_address_state, ''))), '^[A-Z]{{2}}$'
          ) THEN upper(trim(mailing_address_state)) END,
          CASE WHEN regexp_matches(
            upper(trim(coalesce(business_address_state, ''))), '^[A-Z]{{2}}$'
          ) THEN upper(trim(business_address_state)) END,
          CASE WHEN regexp_matches(
            upper(trim(coalesce(exempt_state, ''))), '^[A-Z]{{2}}$'
          ) THEN upper(trim(exempt_state)) END
        )
      ) AS state_abbr,
      CAST(count(DISTINCT form_id_number) AS BIGINT) AS form8871_filing_count
    FROM {f8871}
    WHERE length(regexp_replace(trim(coalesce(ein, '')), '[^0-9]', '', 'g')) = 9
    GROUP BY 1;

    CREATE OR REPLACE TEMP TABLE irs527_8872_agg AS
    SELECT
      regexp_replace(trim(ein), '[^0-9]', '', 'g') AS ein,
      CAST(extract(year FROM period_begin_date) AS BIGINT) AS tax_year,
      max(nullif(trim(organization_name), '')) AS org_name,
      max(
        coalesce(
          CASE WHEN regexp_matches(
            upper(trim(coalesce(mailing_address_state, ''))), '^[A-Z]{{2}}$'
          ) THEN upper(trim(mailing_address_state)) END,
          CASE WHEN regexp_matches(
            upper(trim(coalesce(business_address_state, ''))), '^[A-Z]{{2}}$'
          ) THEN upper(trim(business_address_state)) END
        )
      ) AS state_abbr,
      CAST(count(*) AS BIGINT) AS form8872_filing_count,
      sum(CAST(total_sched_a AS DOUBLE)) AS form8872_sched_a_reported_usd,
      sum(CAST(total_sched_b AS DOUBLE)) AS form8872_sched_b_reported_usd
    FROM {f8872}
    WHERE length(regexp_replace(trim(coalesce(ein, '')), '[^0-9]', '', 'g')) = 9
      AND period_begin_date IS NOT NULL
      AND extract(year FROM period_begin_date) BETWEEN 2000 AND 2026
    GROUP BY 1, 2;

    CREATE OR REPLACE TEMP TABLE seed_527_eins AS SELECT DISTINCT ein FROM irs527_8872_agg;
    CREATE OR REPLACE TEMP TABLE seed_527_lookup AS
    SELECT ein AS ein_variant FROM seed_527_eins
    UNION SELECT substr(ein, 1, 2) || '-' || substr(ein, 3, 7) FROM seed_527_eins;

    CREATE OR REPLACE TEMP TABLE seed_eins AS
    SELECT ein, seed_tier FROM seed_990_eins
    UNION ALL
    SELECT ein, 'irs527_political' AS seed_tier
    FROM seed_527_eins WHERE ein NOT IN (SELECT ein FROM seed_990_eins);

    CREATE OR REPLACE TEMP TABLE f990_dedup AS
    WITH raw_f AS (
      SELECT
        filing_id,
        regexp_replace(trim(ein), '[^0-9]', '', 'g') AS ein,
        nullif(trim(organization_name), '') AS organization_name,
        nullif(trim(return_type), '') AS return_type,
        coalesce(
          TRY_CAST(trim(tax_year) AS BIGINT),
          CAST(submission_year AS BIGINT) - 1
        ) AS tax_year,
        CAST(submission_year AS BIGINT) AS submission_year,
        CAST(revenue_usd AS DOUBLE) AS revenue_usd,
        CAST(expenses_usd AS DOUBLE) AS expenses_usd,
        CAST(grants_paid_usd AS DOUBLE) AS grants_paid_usd
      FROM {f990}
      WHERE ein IN (SELECT ein_variant FROM seed_990_lookup)
        AND regexp_replace(trim(coalesce(ein, '')), '[^0-9]', '', 'g')
          IN (SELECT ein FROM seed_990_eins)
    ),
    ranked AS (
      SELECT
        *,
        row_number() OVER (
          PARTITION BY ein, tax_year
          ORDER BY submission_year DESC NULLS LAST, filing_id DESC
        ) AS rn
      FROM raw_f
      WHERE tax_year BETWEEN 1998 AND 2026 AND ein IN (SELECT ein FROM seed_990_eins)
    )
    SELECT * FROM ranked WHERE rn = 1;

    CREATE OR REPLACE TEMP TABLE g990_agg AS
    SELECT
      f.ein, f.tax_year,
      CAST(count(*) AS BIGINT) AS form990_schedule_i_grant_count,
      sum(CAST(coalesce(g.cash_usd, 0) AS DOUBLE)) AS form990_schedule_i_cash_usd,
      sum(CAST(coalesce(g.noncash_usd, 0) AS DOUBLE)) AS form990_schedule_i_noncash_usd
    FROM {g990} g
    JOIN f990_dedup f ON g.filing_id = f.filing_id
    WHERE g.ein IN (SELECT ein_variant FROM seed_990_lookup)
      AND regexp_replace(trim(coalesce(g.ein, '')), '[^0-9]', '', 'g')
        IN (SELECT ein FROM seed_990_eins)
      AND regexp_replace(trim(coalesce(g.ein, '')), '[^0-9]', '', 'g') = f.ein
    GROUP BY 1, 2;

    CREATE OR REPLACE TEMP TABLE c527_agg AS
    SELECT
      regexp_replace(trim(ein), '[^0-9]', '', 'g') AS ein,
      CAST(extract(year FROM contribution_date) AS BIGINT) AS tax_year,
      max(nullif(trim(org_name), '')) AS org_name,
      CAST(count(*) AS BIGINT) AS irs527_contrib_count,
      sum(CAST(contribution_amount AS DOUBLE)) AS irs527_contrib_usd
    FROM {c527}
    WHERE ein IN (SELECT ein_variant FROM seed_527_lookup)
      AND regexp_replace(trim(coalesce(ein, '')), '[^0-9]', '', 'g')
        IN (SELECT ein FROM seed_527_eins)
      AND contribution_date IS NOT NULL
      AND extract(year FROM contribution_date) BETWEEN 2000 AND 2026
    GROUP BY 1, 2;

    CREATE OR REPLACE TEMP TABLE e527_agg AS
    SELECT
      regexp_replace(trim(ein), '[^0-9]', '', 'g') AS ein,
      CAST(extract(year FROM expenditure_date) AS BIGINT) AS tax_year,
      max(nullif(trim(org_name), '')) AS org_name,
      CAST(count(*) AS BIGINT) AS irs527_expend_count,
      sum(CAST(expenditure_amount AS DOUBLE)) AS irs527_expend_usd
    FROM {e527}
    WHERE ein IN (SELECT ein_variant FROM seed_527_lookup)
      AND regexp_replace(trim(coalesce(ein, '')), '[^0-9]', '', 'g')
        IN (SELECT ein FROM seed_527_eins)
      AND expenditure_date IS NOT NULL
      AND extract(year FROM expenditure_date) BETWEEN 2000 AND 2026
    GROUP BY 1, 2;
    """
    final_select = """
    WITH irs990_rows AS (
      SELECT
        f.ein, f.tax_year, 'irs990_civic' AS record_stream,
        coalesce(f.organization_name, b.org_name, nullif(a.anchor_name, ''), 'UNKNOWN')
          AS org_name,
        b.state_abbr AS "State_Abbr", s.seed_tier, b.subsection_code, b.ntee_code,
        b.bmf_revenue_usd, b.bmf_asset_usd, f.return_type AS form990_return_type,
        f.submission_year AS form990_submission_year,
        f.revenue_usd AS form990_revenue_usd, f.expenses_usd AS form990_expenses_usd,
        f.grants_paid_usd AS form990_grants_paid_usd,
        g.form990_schedule_i_grant_count, g.form990_schedule_i_cash_usd,
        g.form990_schedule_i_noncash_usd,
        CAST(NULL AS BIGINT) AS form8871_filing_count,
        CAST(NULL AS BIGINT) AS form8872_filing_count,
        CAST(NULL AS DOUBLE) AS form8872_sched_a_reported_usd,
        CAST(NULL AS DOUBLE) AS form8872_sched_b_reported_usd,
        CAST(NULL AS BIGINT) AS irs527_contrib_count,
        CAST(NULL AS DOUBLE) AS irs527_contrib_usd,
        CAST(NULL AS BIGINT) AS irs527_expend_count,
        CAST(NULL AS DOUBLE) AS irs527_expend_usd
      FROM f990_dedup f
      JOIN seed_990_eins s ON s.ein = f.ein
      LEFT JOIN bmf_civic b ON b.ein = f.ein
      LEFT JOIN anchor_eins a ON a.ein = f.ein
      LEFT JOIN g990_agg g ON g.ein = f.ein AND g.tax_year = f.tax_year
      WHERE f.ein IN (SELECT ein FROM seed_990_eins)
      UNION ALL
      SELECT
        b.ein, coalesce(b.bmf_tax_year, b.snapshot_year, 2024) AS tax_year, 'irs990_civic',
        coalesce(b.org_name, nullif(a.anchor_name, ''), 'UNKNOWN'),
        b.state_abbr, 'anchor_election_funder', b.subsection_code, b.ntee_code,
        b.bmf_revenue_usd, b.bmf_asset_usd,
        NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
        NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL
      FROM anchor_eins a
      JOIN bmf_civic b ON b.ein = a.ein
      WHERE a.ein NOT IN (SELECT DISTINCT ein FROM f990_dedup)
    ),
    irs527_keys AS (
      SELECT ein, tax_year FROM irs527_8872_agg
      UNION SELECT ein, tax_year FROM c527_agg
      UNION SELECT ein, tax_year FROM e527_agg
    ),
    irs527_rows AS (
      SELECT
        k.ein, k.tax_year, 'irs527_political' AS record_stream,
        coalesce(f2.org_name, f1.org_name, c.org_name, e.org_name, 'UNKNOWN') AS org_name,
        coalesce(f2.state_abbr, f1.state_abbr) AS "State_Abbr",
        'irs527_political' AS seed_tier, '527' AS subsection_code, NULL::VARCHAR AS ntee_code,
        NULL::DOUBLE, NULL::DOUBLE, NULL::VARCHAR, NULL::BIGINT,
        NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE,
        NULL::BIGINT, NULL::DOUBLE, NULL::DOUBLE,
        f1.form8871_filing_count, f2.form8872_filing_count,
        f2.form8872_sched_a_reported_usd, f2.form8872_sched_b_reported_usd,
        c.irs527_contrib_count, c.irs527_contrib_usd,
        e.irs527_expend_count, e.irs527_expend_usd
      FROM irs527_keys k
      LEFT JOIN irs527_8871_meta f1 ON f1.ein = k.ein
      LEFT JOIN irs527_8872_agg f2 ON f2.ein = k.ein AND f2.tax_year = k.tax_year
      LEFT JOIN c527_agg c ON c.ein = k.ein AND c.tax_year = k.tax_year
      LEFT JOIN e527_agg e ON e.ein = k.ein AND e.tax_year = k.tax_year
      WHERE k.ein IN (SELECT ein FROM seed_527_eins)
    )
    SELECT * FROM (SELECT * FROM irs990_rows UNION ALL SELECT * FROM irs527_rows) combined
    WHERE ein IN (SELECT ein FROM seed_eins) AND length(ein) = 9
    ORDER BY ein, tax_year, record_stream
    """
    return stage_ddl, final_select


def fjc_judges_sql(
    *,
    judges: str,
    appts: str,
    terms: str,
    start_year: int,
    end_year: int,
) -> str:
    """Build the SQL query for ``federated_fjc_judges.parquet`` (public domain only)."""
    return f"""
    WITH years AS (
      SELECT
        CAST(yr AS BIGINT) AS "Year",
        (yr % 2 = 0) AS is_federal_election_year,
        make_date(CAST(yr AS INTEGER), 11, 2) + CAST(
          (9 - CAST(date_part('dow', make_date(CAST(yr AS INTEGER), 11, 2)) AS INTEGER)) % 7
          AS INTEGER
        ) AS as_of_date
      FROM range({int(start_year)}, {int(end_year) + 1}) t(yr)
    ),
    presidential_party AS (
      SELECT
        nid,
        max(
          CASE
            WHEN lower(trim(coalesce(appointing_president_party_raw, ''))) = 'democratic'
              THEN 'Democratic'
            WHEN lower(trim(coalesce(appointing_president_party_raw, ''))) = 'republican'
              THEN 'Republican'
            WHEN lower(trim(coalesce(reappointing_president_party_raw, ''))) = 'democratic'
              THEN 'Democratic'
            WHEN lower(trim(coalesce(reappointing_president_party_raw, ''))) = 'republican'
              THEN 'Republican'
          END
        ) AS fallback_party
      FROM {appts}
      GROUP BY 1
    ),
    service AS (
      SELECT
        a.nid, m.court_level, m.federal_circuit, m.state_abbr,
        coalesce(a.commission_date, a.recess_appointment_date) AS start_date,
        s.senior_status_date, s.termination_date, s.vacancy_date,
        coalesce(
          CASE
            WHEN lower(trim(coalesce(a.appointing_president_party_raw, ''))) = 'democratic'
              THEN 'Democratic'
            WHEN lower(trim(coalesce(a.appointing_president_party_raw, ''))) = 'republican'
              THEN 'Republican'
          END,
          CASE
            WHEN lower(trim(coalesce(a.reappointing_president_party_raw, ''))) = 'democratic'
              THEN 'Democratic'
            WHEN lower(trim(coalesce(a.reappointing_president_party_raw, ''))) = 'republican'
              THEN 'Republican'
          END,
          pp.fallback_party, 'Other'
        ) AS party_norm
      FROM {appts} a
      JOIN {terms} s
        ON s.nid = a.nid
       AND s.appointment_id = a.appointment_id
       AND s.court_label_id = a.court_label_id
      JOIN {judges} j ON j.nid = a.nid
      JOIN fjc_court_map m ON m.court_label_id = a.court_label_id
      LEFT JOIN presidential_party pp ON pp.nid = a.nid
      WHERE coalesce(a.commission_date, a.recess_appointment_date) IS NOT NULL
    ),
    serving AS (
      SELECT
        y."Year", y.is_federal_election_year, y.as_of_date,
        s.federal_circuit, s.state_abbr, s.court_level, s.nid,
        bool_or(s.senior_status_date IS NULL OR s.senior_status_date > y.as_of_date) AS is_active,
        max(s.party_norm) AS party_norm
      FROM years y
      JOIN service s
        ON s.start_date <= y.as_of_date
       AND (s.termination_date IS NULL OR s.termination_date > y.as_of_date)
      GROUP BY 1, 2, 3, 4, 5, 6, 7
    ),
    bench AS (
      SELECT
        "Year", is_federal_election_year,
        CAST(as_of_date AS VARCHAR) AS as_of_election_day,
        federal_circuit, state_abbr, court_level,
        CAST(count(*) FILTER (WHERE is_active) AS BIGINT) AS active_judge_count,
        CAST(count(*) FILTER (WHERE NOT is_active) AS BIGINT) AS senior_judge_count,
        CAST(count(*) AS BIGINT) AS total_serving_judge_count,
        CAST(count(*) FILTER (WHERE is_active AND party_norm = 'Democratic') AS BIGINT)
          AS active_dem_appointed_count,
        CAST(count(*) FILTER (WHERE is_active AND party_norm = 'Republican') AS BIGINT)
          AS active_rep_appointed_count,
        CAST(
          count(*) FILTER (WHERE is_active AND party_norm NOT IN ('Democratic', 'Republican'))
          AS BIGINT
        ) AS active_other_party_appointed_count,
        CAST(count(*) FILTER (WHERE party_norm = 'Democratic') AS BIGINT) AS serving_dem_count,
        CAST(count(*) FILTER (WHERE party_norm = 'Republican') AS BIGINT) AS serving_rep_count
      FROM serving
      GROUP BY 1, 2, 3, 4, 5, 6
    ),
    events AS (
      SELECT
        y."Year", s.federal_circuit, s.state_abbr, s.court_level,
        CAST(
          count(*) FILTER (
            WHERE s.senior_status_date IS NOT NULL
              AND CAST(extract(year FROM s.senior_status_date) AS BIGINT) = y."Year"
          ) AS BIGINT
        ) AS senior_status_transitions_in_year,
        CAST(
          count(*) FILTER (
            WHERE (
              s.vacancy_date IS NOT NULL
              AND CAST(extract(year FROM s.vacancy_date) AS BIGINT) = y."Year"
            ) OR (
              s.vacancy_date IS NULL AND s.senior_status_date IS NOT NULL
              AND CAST(extract(year FROM s.senior_status_date) AS BIGINT) = y."Year"
            ) OR (
              s.vacancy_date IS NULL AND s.senior_status_date IS NULL
              AND s.termination_date IS NOT NULL
              AND CAST(extract(year FROM s.termination_date) AS BIGINT) = y."Year"
            )
          ) AS BIGINT
        ) AS vacancy_events_in_year,
        CAST(
          count(*) FILTER (
            WHERE CAST(extract(year FROM s.start_date) AS BIGINT) = y."Year"
          ) AS BIGINT
        ) AS new_commissions_in_year
      FROM years y
      JOIN service s ON true
      WHERE (
        s.senior_status_date IS NOT NULL
        AND CAST(extract(year FROM s.senior_status_date) AS BIGINT) = y."Year"
      ) OR (
        s.vacancy_date IS NOT NULL
        AND CAST(extract(year FROM s.vacancy_date) AS BIGINT) = y."Year"
      ) OR (
        s.termination_date IS NOT NULL
        AND CAST(extract(year FROM s.termination_date) AS BIGINT) = y."Year"
      ) OR CAST(extract(year FROM s.start_date) AS BIGINT) = y."Year"
      GROUP BY 1, 2, 3, 4
    )
    SELECT
      b."Year", b.federal_circuit, b.state_abbr AS "State_Abbr", b.court_level,
      b.is_federal_election_year, b.as_of_election_day,
      b.active_judge_count, b.senior_judge_count, b.total_serving_judge_count,
      b.active_dem_appointed_count, b.active_rep_appointed_count,
      b.active_other_party_appointed_count,
      CASE WHEN b.active_judge_count > 0
           THEN CAST(b.active_dem_appointed_count AS DOUBLE) / b.active_judge_count END
        AS active_dem_appointed_share,
      CASE WHEN b.active_judge_count > 0
           THEN CAST(b.active_rep_appointed_count AS DOUBLE) / b.active_judge_count END
        AS active_rep_appointed_share,
      CASE WHEN b.total_serving_judge_count > 0
           THEN CAST(b.serving_dem_count AS DOUBLE) / b.total_serving_judge_count END
        AS serving_dem_appointed_share,
      CASE WHEN b.total_serving_judge_count > 0
           THEN CAST(b.serving_rep_count AS DOUBLE) / b.total_serving_judge_count END
        AS serving_rep_appointed_share,
      coalesce(e.senior_status_transitions_in_year, 0) AS senior_status_transitions_in_year,
      coalesce(e.vacancy_events_in_year, 0) AS vacancy_events_in_year,
      coalesce(e.new_commissions_in_year, 0) AS new_commissions_in_year,
      {sql_quote(PUBLIC_DOMAIN_LICENSE)} AS data_license
    FROM bench b
    LEFT JOIN events e USING ("Year", federal_circuit, state_abbr, court_level)
    WHERE b."Year" BETWEEN {int(start_year)} AND {int(end_year)}
    ORDER BY b."Year", b.federal_circuit, b.state_abbr, b.court_level
    """
