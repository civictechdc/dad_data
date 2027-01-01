-- Numbers of one office that are far from its other surveys. `odd_numbers` puts them together with the zeros that stand out.
WITH typical AS (
  -- The state's typical office that year, so that a year with more of everything stays comparable.
  SELECT question, "State_Abbr", "Year", median(ln(number + 0.5)) AS size
  FROM usable_numbers WHERE number > 0 GROUP BY question, "State_Abbr", "Year" HAVING count(*) >= 10
), national_typical AS (
  -- Fallback for small jurisdictions (< 10 offices: AK, DC, DE, HI, territories, or sparse questions).
  SELECT question, "Year", median(ln(number + 0.5)) AS size
  FROM usable_numbers WHERE number > 0 GROUP BY question, "Year" HAVING count(*) >= 10
), sized AS (
  SELECT n.*, ln(n.number + 0.5) - coalesce(t.size, nt.size, 0.0) AS size,
         (t.size IS NOT NULL OR nt.size IS NOT NULL) AS has_year_typical
  FROM usable_numbers n
  LEFT JOIN typical t ON t.question = n.question AND t."State_Abbr" = n."State_Abbr" AND t."Year" = n."Year"
  LEFT JOIN national_typical nt ON nt.question = n.question AND nt."Year" = n."Year"
), offices AS (
  -- National/state year medians already normalize presidential vs midterm levels (cycle_group = -1).
  -- When neither exists, group by election type (Year % 4) with a >= 4 survey floor so midterms (5 cycles 2006..2022) remain checkable.
  SELECT question, "State_Abbr", office_code,
         CASE WHEN has_year_typical THEN -1 ELSE "Year" % 4 END AS cycle_group,
         count(*) AS surveys, array_sort(array_agg(size)) AS sizes, array_sort(array_agg(number)) AS counts
  FROM sized
  GROUP BY question, "State_Abbr", office_code, CASE WHEN has_year_typical THEN -1 ELSE "Year" % 4 END
  HAVING count(*) >= CASE WHEN CASE WHEN has_year_typical THEN -1 ELSE "Year" % 4 END = -1 THEN 6 ELSE 4 END
), compared AS (
  -- Only a number at either end can be far from all the others. The others are then the rest of the sorted list.
  SELECT s.*, o.surveys, o.sizes, o.counts,
         CASE WHEN s.size = o.sizes[o.surveys] AND s.number = o.counts[o.surveys] THEN 0
              WHEN s.size = o.sizes[1] AND s.number = o.counts[1] THEN 1 END AS below,
         CAST(floor(o.surveys / 2.0) AS BIGINT) AS lower_place, CAST(floor((o.surveys - 1) / 2.0) AS BIGINT) + 1 AS upper_place
  FROM sized s
  JOIN offices o ON o.question = s.question AND o."State_Abbr" = s."State_Abbr" AND o.office_code = s.office_code
    AND o.cycle_group = CASE WHEN s.has_year_typical THEN -1 ELSE s."Year" % 4 END
), others AS (
  SELECT *,
         counts[1 + below] AS lowest_other, counts[surveys - 1 + below] AS highest_other,
         sizes[1 + below] AS smallest_size, sizes[surveys - 1 + below] AS largest_size,
         (sizes[lower_place + below] + sizes[upper_place + below]) / 2 AS usual_size,
         (counts[lower_place + below] + counts[upper_place + below]) / 2 AS usual_number,
         -- Smaller numbers come and go. Polling places, drop boxes and poll workers are few, but change little.
         CASE WHEN regexp_like(question, '^pollplace_') THEN 5 WHEN regexp_like(question, '^(precinct|pworker|dropbox)_') THEN 20 ELSE 100 END AS enough
  FROM compared
), judged AS (
  SELECT *,
         coalesce(CASE below
           WHEN 0 THEN number >= enough AND number >= 2 * (highest_other + 1) AND size - usual_size >= ln(5) AND size - largest_size >= ln(2)
           WHEN 1 THEN usual_number >= enough AND 2 * (number + 1) <= lowest_other AND usual_size - size >= ln(5) AND smallest_size - size >= ln(2)
         END, false) AS is_far
  FROM others
), states AS (
  SELECT question, "State_Abbr", "Year", count(*) AS offices, sum(CASE WHEN is_far THEN 1 ELSE 0 END) AS far
  FROM judged GROUP BY question, "State_Abbr", "Year"
), far_from_all AS (
  SELECT j.*
  FROM judged j
  JOIN states s ON s.question = j.question AND s."State_Abbr" = j."State_Abbr" AND s."Year" = j."Year"
  -- Where three offices and a twentieth of the state jump at once, the state did something else that year, such as voting by mail.
  WHERE j.is_far AND (s.far < 3 OR 20 * s.far < s.offices)
  -- Five times off in plain numbers too, not only next to the state's typical office.
    AND (j.number >= 5 * j.usual_number OR 5 * j.number <= j.usual_number)
  -- An office that filed its voters under the question for elections by mail has few left for the other two.
    AND NOT (j.below = 1 AND j.question IN ('turnout_mail', 'turnout_ed') AND coalesce(j.turnout_allmail, 0) > 0)
  -- In 2020 COVID expanded mail and early voting nearly everywhere (matching unusual_states.sql).
    AND NOT (j."Year" = 2020 AND (j.question LIKE 'mail_%' OR (j.below = 0 AND j.question IN ('turnout_mail', 'turnout_ev'))))
)
SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, place_name, number, usual_number, lowest_other, highest_other, surveys - 1 AS other_surveys,
       'far_from_other_surveys' AS reason,
       'The office''s ' || CAST(surveys - 1 AS VARCHAR) || ' other surveys with a usable number have ' || with_commas(lowest_other)
         || CASE WHEN lowest_other = highest_other THEN '' ELSE ' to ' || with_commas(highest_other) END || '.' AS evidence
FROM far_from_all
