-- Bills about elections per state and year, from the National Conference of State Legislatures and
-- the Voting Rights Lab. The lab starts in 2020, so its numbers are empty before that.
WITH bills AS (
  SELECT "Year", "State_Abbr", ncsl_bill_count, ncsl_enacted_count, 0.0 AS vrl, 0.0 AS expansive, 0.0 AS restrictive FROM ncsl_bills
  UNION ALL
  SELECT "Year", "State_Abbr", 0.0, 0.0, vrl_bill_count, vrl_expansive_count, vrl_restrictive_count FROM vrl_bills
)
SELECT "Year", "State_Abbr", sum(ncsl_bill_count) AS jloffredo_ncsl_bill_count, sum(ncsl_enacted_count) AS jloffredo_ncsl_enacted_count,
       CASE WHEN "Year" >= 2020 THEN sum(vrl) END AS jloffredo_vrl_bill_count,
       CASE WHEN "Year" >= 2020 THEN sum(expansive) END AS jloffredo_vrl_expansive_count,
       CASE WHEN "Year" >= 2020 THEN sum(restrictive) END AS jloffredo_vrl_restrictive_count
FROM bills
GROUP BY "Year", "State_Abbr"
