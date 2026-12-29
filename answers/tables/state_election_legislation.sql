-- State and federal election legislation counts from LegiScan GAITS Pro (2007-2027, CC BY 4.0)
-- joined transparently alongside NCSL state election bill counts (2001-2026) via FULL OUTER JOIN
-- so unmatched years, prefile sessions, and federal Congress rows are preserved without coalescing
-- missing counts to zero. Federal Congress (state_id = 52) keeps State_Abbr NULL and jurisdiction_code = 'US'.
WITH ls_bills AS (
  SELECT CAST("Year" AS BIGINT) AS "Year",
         jurisdiction_code,
         max("State_Abbr") AS "State_Abbr",
         bool_or(is_federal_congress) AS is_federal_congress,
         CAST(count(DISTINCT session_id) AS BIGINT) AS legiscan_session_count,
         CAST(sum(bill_count) AS BIGINT) AS legiscan_bill_count,
         CAST(sum(enacted_count) AS BIGINT) AS legiscan_enacted_count,
         CAST(sum(rollcall_bill_count) AS BIGINT) AS legiscan_rollcall_bill_count,
         CAST(sum(html_text_count) AS BIGINT) AS legiscan_html_text_bill_count,
         CAST(coalesce(sum(bill_count) FILTER (WHERE primary_sponsor_party = 'D'), 0) AS BIGINT) AS legiscan_dem_sponsor_bill_count,
         CAST(coalesce(sum(bill_count) FILTER (WHERE primary_sponsor_party = 'R'), 0) AS BIGINT) AS legiscan_rep_sponsor_bill_count
  FROM legiscan_election_bills_summary
  GROUP BY CAST("Year" AS BIGINT), jurisdiction_code
), ls_rollcalls AS (
  SELECT CAST("Year" AS BIGINT) AS "Year",
         jurisdiction_code,
         CAST(count(*) AS BIGINT) AS legiscan_rollcall_count
  FROM legiscan_election_rollcalls
  GROUP BY CAST("Year" AS BIGINT), jurisdiction_code
), ls_texts AS (
  SELECT CAST("Year" AS BIGINT) AS "Year",
         jurisdiction_code,
         CAST(count(*) AS BIGINT) AS legiscan_bill_text_doc_count,
         CAST(count(*) FILTER (WHERE is_non_pdf_html) AS BIGINT) AS legiscan_bill_text_html_doc_count
  FROM legiscan_bill_texts_2025_2026_index
  GROUP BY CAST("Year" AS BIGINT), jurisdiction_code
), ncsl AS (
  SELECT CAST("Year" AS BIGINT) AS "Year",
         "State_Abbr" AS jurisdiction_code,
         "State_Abbr",
         CAST(ncsl_bill_count AS BIGINT) AS ncsl_bill_count,
         CAST(ncsl_enacted_count AS BIGINT) AS ncsl_enacted_count
  FROM ncsl_bills
), combined AS (
  SELECT coalesce(b."Year", n."Year") AS "Year",
         coalesce(b.jurisdiction_code, n.jurisdiction_code) AS jurisdiction_code,
         CASE WHEN coalesce(b.jurisdiction_code, n.jurisdiction_code) = 'US'
              THEN NULL
              ELSE coalesce(b."State_Abbr", n."State_Abbr") END AS "State_Abbr",
         (coalesce(b.jurisdiction_code, n.jurisdiction_code) = 'US') AS is_federal_congress,
         b.legiscan_session_count,
         b.legiscan_bill_count,
         b.legiscan_enacted_count,
         b.legiscan_rollcall_bill_count,
         b.legiscan_html_text_bill_count,
         b.legiscan_dem_sponsor_bill_count,
         b.legiscan_rep_sponsor_bill_count,
         n.ncsl_bill_count,
         n.ncsl_enacted_count,
         CASE WHEN b.legiscan_bill_count IS NOT NULL AND n.ncsl_bill_count IS NOT NULL
              THEN b.legiscan_bill_count - n.ncsl_bill_count END AS legiscan_vs_ncsl_bill_diff,
         CASE WHEN b.legiscan_enacted_count IS NOT NULL AND n.ncsl_enacted_count IS NOT NULL
              THEN b.legiscan_enacted_count - n.ncsl_enacted_count END AS legiscan_vs_ncsl_enacted_diff,
         CASE WHEN b.legiscan_bill_count IS NOT NULL AND n.ncsl_bill_count IS NOT NULL THEN 'both'
              WHEN b.legiscan_bill_count IS NOT NULL THEN 'legiscan_only'
              ELSE 'ncsl_only' END AS source_coverage
  FROM ls_bills b
  FULL OUTER JOIN ncsl n
    ON n."Year" = b."Year" AND n.jurisdiction_code = b.jurisdiction_code
)
SELECT c."Year",
       c.jurisdiction_code,
       c."State_Abbr",
       c.is_federal_congress,
       c.legiscan_session_count,
       c.legiscan_bill_count,
       c.legiscan_enacted_count,
       c.legiscan_rollcall_bill_count,
       c.legiscan_html_text_bill_count,
       c.legiscan_dem_sponsor_bill_count,
       c.legiscan_rep_sponsor_bill_count,
       r.legiscan_rollcall_count,
       t.legiscan_bill_text_doc_count,
       t.legiscan_bill_text_html_doc_count,
       c.ncsl_bill_count,
       c.ncsl_enacted_count,
       c.legiscan_vs_ncsl_bill_diff,
       c.legiscan_vs_ncsl_enacted_diff,
       c.source_coverage
FROM combined c
LEFT JOIN ls_rollcalls r ON r."Year" = c."Year" AND r.jurisdiction_code = c.jurisdiction_code
LEFT JOIN ls_texts t ON t."Year" = c."Year" AND t.jurisdiction_code = c.jurisdiction_code
