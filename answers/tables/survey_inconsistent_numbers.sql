-- Every number in the federal survey that conflicts with another record, as it was filed, with the evidence. The
-- other tables keep these out of rates and totals and leave their cells empty, so this says what is behind an empty
-- cell. `corrections` names the numbers, and `upstream_errata` holds the evidence. A county's or a state's total is
-- here when its offices' inconsistent numbers throw it off.
WITH marked AS (
  -- `regist_*;turnout_tot` becomes a pattern for every name that starts with regist_, and for turnout_tot.
  SELECT c."Year", c."State_Abbr", c.level, c."FIPSCode", c."Jurisdiction_Name", c.canonical_geo_id, c.erratum_id,
         '^(' || replace(replace(c.columns, '*', '.*'), ';', '|') || ')$' AS names,
         CASE WHEN c.action = 'set' THEN c.correct_value END AS official,
         CASE WHEN c.action = 'set' THEN 'official_count' WHEN c.cause IN ('rows', 'copied', 'old_year') THEN 'other_row' ELSE 'conflicts' END AS reason,
         e.basis, e.evidence_summary AS evidence
  FROM corrections c
  JOIN upstream_errata e ON e.erratum_id = c.erratum_id
), survey AS (
  SELECT t.*, d.* EXCEPT (eavs_row_id), j.canonical_geo_id AS place_id, j.county_fips_2022
  FROM timeseries t
  JOIN timeseries_details d ON d.eavs_row_id = t.eavs_row_id
  JOIN jurisdictions j ON j.eavs_row_id = t.eavs_row_id
), marked_offices AS (
  SELECT 'office' AS level, s.eavs_row_id, s."Year", s."State_Abbr", s.place_id, s."Jurisdiction_Name" AS place_name,
         m.erratum_id, m.names, m.official, m.reason, m.basis, m.evidence,
         make_array({each number in timeseries: named_struct('question', '$c', 'filed', CAST(s.$c AS DOUBLE))}, {each number in timeseries_details: named_struct('question', '$c', 'filed', CAST(s.$c AS DOUBLE))}) AS answers
  FROM marked m
  JOIN survey s
    ON s."Year" IS NOT DISTINCT FROM m."Year" AND s."State_Abbr" IS NOT DISTINCT FROM m."State_Abbr"
   AND s."FIPSCode" IS NOT DISTINCT FROM m."FIPSCode" AND s."Jurisdiction_Name" IS NOT DISTINCT FROM m."Jurisdiction_Name"
  WHERE m.level = 'row'
), areas AS (
  SELECT 'county' AS level, "Year", "State_Abbr", county_fips_2022 AS area, {each number in timeseries: sum($c) AS $c}
  FROM survey WHERE county_fips_2022 IS NOT NULL GROUP BY "Year", "State_Abbr", county_fips_2022
  UNION ALL
  SELECT 'state', "Year", "State_Abbr", "State_Abbr" AS area, {each number in timeseries: sum($c) AS $c}
  FROM survey GROUP BY "Year", "State_Abbr"
), marked_areas AS (
  SELECT a.level, CAST(NULL AS VARCHAR) AS eavs_row_id, a."Year", a."State_Abbr", a.area AS place_id, CAST(NULL AS VARCHAR) AS place_name,
         m.erratum_id, m.names, m.official, m.reason, m.basis, m.evidence,
         make_array({each number in timeseries: named_struct('question', '$c', 'filed', CAST(a.$c AS DOUBLE))}) AS answers
  FROM marked m
  JOIN areas a
    ON a."Year" = m."Year" AND a."State_Abbr" = m."State_Abbr"
   AND a.level = CASE m.level WHEN 'county_total' THEN 'county' ELSE 'state' END
   AND a.area = CASE m.level WHEN 'county_total' THEN m.canonical_geo_id ELSE m."State_Abbr" END
  WHERE m.level <> 'row'
), numbers AS (
  SELECT * EXCEPT (answers), unnest(answers) AS answer
  FROM (SELECT * FROM marked_offices UNION ALL SELECT * FROM marked_areas) found
)
SELECT concat_ws('|', level, coalesce(eavs_row_id, concat_ws('|', "Year", place_id)), answer['question']) AS number_id,
       level, eavs_row_id, "Year", "State_Abbr", place_id, max(place_name) AS place_name,
       answer['question'] AS question,
       max(answer['filed']) AS filed_number,
       max(official) AS number,
       CASE WHEN bool_or(reason = 'official_count') THEN 'official_count' WHEN bool_or(reason = 'conflicts') THEN 'conflicts' ELSE 'other_row' END AS reason,
       CASE WHEN bool_or(basis = 'contradiction') THEN 'contradiction' ELSE 'judgment' END AS basis,
       array_to_string(array_sort(array_agg(DISTINCT evidence)), ' ') AS evidence,
       array_to_string(array_sort(array_agg(DISTINCT erratum_id)), ';') AS erratum_ids
FROM numbers
WHERE regexp_like(answer['question'], names) AND answer['filed'] IS NOT NULL
GROUP BY level, eavs_row_id, "Year", "State_Abbr", place_id, answer['question']
