-- Numbers of local offices that are far from the same office's other surveys, where nothing shows that they are wrong.
-- They stay in every rate and total. A number that is marked as inconsistent, or read as no answer, isn't here.
WITH cells AS (
  SELECT j.eavs_row_id, j."Year", j."State_Abbr", t."FIPSCode" AS office_code, t."Jurisdiction_Name" AS place_name, j.canonical_geo_id AS place_id, j.turnout_allmail,
         unnest(make_array({each number in timeseries: named_struct('question', '$c', 'number', j.$c)})) AS cell
  FROM jurisdictions j
  JOIN timeseries t ON t.eavs_row_id = j.eavs_row_id
  WHERE t."FIPSCode" IS NOT NULL
), numbers AS (
  SELECT cells.*, cell['question'] AS question, cell['number'] AS number
  FROM cells
  LEFT JOIN (SELECT DISTINCT eavs_row_id, question FROM survey_inconsistent_numbers WHERE level = 'office') marked
    ON marked.eavs_row_id = cells.eavs_row_id AND marked.question = cell['question']
  -- What a question about "other" kinds holds changes from one survey to the next.
  WHERE cell['number'] >= 0 AND marked.question IS NULL AND NOT regexp_like(cell['question'], '_oth[0-9]*$')
), typical AS (
  -- The state's typical office that year, so that a year with more of everything stays comparable.
  SELECT question, "State_Abbr", "Year", median(ln(number + 0.5)) AS size
  FROM numbers WHERE number > 0 GROUP BY question, "State_Abbr", "Year" HAVING count(*) >= 10
), sized AS (
  SELECT n.*, ln(n.number + 0.5) - t.size AS size
  FROM numbers n
  JOIN typical t ON t.question = n.question AND t."State_Abbr" = n."State_Abbr" AND t."Year" = n."Year"
), offices AS (
  SELECT question, "State_Abbr", office_code, count(*) AS surveys, array_sort(array_agg(size)) AS sizes, array_sort(array_agg(number)) AS counts
  FROM sized GROUP BY question, "State_Abbr", office_code HAVING count(*) >= 6
), compared AS (
  -- Only a number at either end can be far from all the others. The others are then the rest of the sorted list.
  SELECT s.*, o.surveys, o.sizes, o.counts,
         CASE WHEN s.size = o.sizes[o.surveys] AND s.number = o.counts[o.surveys] THEN 0
              WHEN s.size = o.sizes[1] AND s.number = o.counts[1] THEN 1 END AS below,
         CAST(floor(o.surveys / 2.0) AS BIGINT) AS lower_place, CAST(floor((o.surveys - 1) / 2.0) AS BIGINT) + 1 AS upper_place
  FROM sized s
  JOIN offices o ON o.question = s.question AND o."State_Abbr" = s."State_Abbr" AND o.office_code = s.office_code
), others AS (
  SELECT *,
         counts[1 + below] AS lowest_other, counts[surveys - 1 + below] AS highest_other,
         sizes[1 + below] AS smallest_size, sizes[surveys - 1 + below] AS largest_size,
         (sizes[lower_place + below] + sizes[upper_place + below]) / 2 AS usual_size,
         (counts[lower_place + below] + counts[upper_place + below]) / 2 AS usual_number
  FROM compared
), judged AS (
  SELECT *,
         coalesce(CASE below
           WHEN 0 THEN number >= 100 AND number >= 2 * (highest_other + 1) AND size - usual_size >= ln(5) AND size - largest_size >= ln(2)
           WHEN 1 THEN usual_number >= 100 AND 2 * (number + 1) <= lowest_other AND usual_size - size >= ln(5) AND smallest_size - size >= ln(2)
         END, false) AS is_far
  FROM others
), states AS (
  SELECT question, "State_Abbr", "Year", count(*) AS offices, sum(CASE WHEN is_far THEN 1 ELSE 0 END) AS far
  FROM judged GROUP BY question, "State_Abbr", "Year"
)
SELECT j.eavs_row_id, j.question, j."Year", j."State_Abbr", j.place_id, j.place_name, j.number, j.usual_number, j.lowest_other, j.highest_other,
       j.surveys - 1 AS other_surveys,
       'The office''s ' || CAST(j.surveys - 1 AS VARCHAR) || ' other surveys with a usable number have ' || with_commas(j.lowest_other)
         || CASE WHEN j.lowest_other = j.highest_other THEN '' ELSE ' to ' || with_commas(j.highest_other) END || '.' AS evidence
FROM judged j
JOIN states s ON s.question = j.question AND s."State_Abbr" = j."State_Abbr" AND s."Year" = j."Year"
-- Where three offices and a twentieth of the state jump at once, the state did something else that year, such as voting by mail.
WHERE j.is_far AND (s.far < 3 OR 20 * s.far < s.offices)
-- An office that filed its voters under the question for elections by mail has few left for the other two.
  AND NOT (j.below = 1 AND j.question IN ('turnout_mail', 'turnout_ed') AND coalesce(j.turnout_allmail, 0) > 0)
