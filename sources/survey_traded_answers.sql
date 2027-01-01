-- Two questions of one section that hold each other's usual numbers in a few offices. `survey_traded_questions` looks at whole states.
WITH numbers AS (
  SELECT eavs_row_id, question, section, "Year", "State_Abbr", number, ln(number + 0.5) AS size, usual_size - size AS to_usual
  FROM survey_unmarked_numbers
  WHERE number > 0 AND usual_size IS NOT NULL AND section <> 'dropbox' AND NOT regexp_like(question, '_count[12]$')
),
-- How far an office usually is from its other years: a question that jumps around proves less.
-- Demographically anchored questions (remov_death, regist_tot, turnout_tot) keep a tighter 0.10 floor.
spreads AS (
  SELECT question, "State_Abbr",
    greatest(median(abs(to_usual)), CASE WHEN question IN ('remov_death', 'regist_tot', 'turnout_tot') THEN 0.10 ELSE 0.25 END) AS spread
  FROM numbers GROUP BY question, "State_Abbr"
),
deaths_bridged AS (
  SELECT CASE county_fips
           WHEN '46113' THEN '46102'
           WHEN '02270' THEN '02158'
           WHEN '51515' THEN '51019'
           ELSE county_fips
         END AS county_fips,
         "Year",
         sum(deaths) AS deaths
  FROM county_deaths
  GROUP BY 1, 2
),
died AS (
  SELECT cur.county_fips, cur."Year",
    cur.deaths + coalesce(prev.deaths, cur.deaths) AS deaths_2yr
  FROM deaths_bridged cur
  LEFT JOIN deaths_bridged prev
    ON prev.county_fips = cur.county_fips AND prev."Year" = cur."Year" - 1
  WHERE cur."Year" % 2 = 0
  UNION ALL
  SELECT county_fips, 2010 AS "Year",
    CASE WHEN count(*) FILTER (WHERE "Year" IN (2009, 2011)) = 2
         THEN sum(deaths) FILTER (WHERE "Year" IN (2009, 2011))
         WHEN count(*) FILTER (WHERE "Year" IN (2008, 2012)) = 2
         THEN sum(deaths) FILTER (WHERE "Year" IN (2008, 2012))
    END AS deaths_2yr
  FROM deaths_bridged
  WHERE "Year" IN (2008, 2009, 2011, 2012)
  GROUP BY county_fips
  HAVING count(*) FILTER (WHERE "Year" IN (2009, 2011)) = 2
      OR count(*) FILTER (WHERE "Year" IN (2008, 2012)) = 2
),
single_counties AS (
  SELECT code.eavs_row_id, CAST(split_part(code.eavs_row_id, '|', 1) AS BIGINT) AS "Year", code.county_fips_2022
  FROM survey_place_codes code
  WHERE code.county_fips_2022 IS NOT NULL
    AND split_part(code.eavs_row_id, '|', 5) = '1'
    AND NOT (split_part(code.eavs_row_id, '|', 2) = 'CT' AND CAST(split_part(code.eavs_row_id, '|', 1) AS BIGINT) < 2022)
  QUALIFY count(*) OVER (PARTITION BY split_part(code.eavs_row_id, '|', 1), code.county_fips_2022) = 1
),
-- `usual` is the size the office would have had that year, going by its other years.
odd AS (
  SELECT numbers.eavs_row_id, numbers.question, numbers.section, numbers."Year", numbers."State_Abbr", numbers.number, numbers.size,
    numbers.size + numbers.to_usual AS usual, spreads.spread, abs(numbers.to_usual) / spreads.spread AS miss
  FROM spreads JOIN numbers ON numbers.question = spreads.question AND numbers."State_Abbr" = spreads."State_Abbr"
  WHERE abs(numbers.to_usual) >= 3 * spreads.spread
),
pairs AS (
  SELECT one.eavs_row_id, one."Year", one."State_Abbr", one.question, other.question AS other_question, one.number, other.number AS other_number,
    exp(one.usual) AS usual_number, exp(other.usual) AS other_usual_number,
    least(one.miss, other.miss) AS own_miss, greatest(one.miss, other.miss) AS max_miss,
    greatest(abs(other.size - one.usual) / one.spread, abs(one.size - other.usual) / other.spread) AS traded_miss,
    one.question = 'remov_death' AND other.question = 'remov_moved' AS is_death_moved,
    died.deaths_2yr
  FROM odd one JOIN odd other ON other.eavs_row_id = one.eavs_row_id AND other.section = one.section AND other.question > one.question
  LEFT JOIN single_counties sc ON sc.eavs_row_id = one.eavs_row_id
  LEFT JOIN died ON died.county_fips = sc.county_fips_2022 AND died."Year" = one."Year"
  -- "Other" means something else each time.
  WHERE greatest(one.number, other.number) >= 20 AND NOT (regexp_like(one.question, '_oth[0-9]') AND regexp_like(other.question, '_oth[0-9]'))
),
-- When county_moves exists in other cycles for this county, normalize 1-year IRS returns to the county's 2-year remov_moved scale.
moved_move_ratios AS (
  SELECT sc.county_fips_2022, n."Year", n.number / cm.returns_that_left AS ratio
  FROM single_counties sc
  JOIN numbers n ON n.eavs_row_id = sc.eavs_row_id AND n.question = 'remov_moved'
  JOIN county_moves cm ON cm.county_fips = sc.county_fips_2022 AND cm."Year" = n."Year"
  WHERE cm.returns_that_left > 0 AND n.number > 0
),
pair_move_ratios AS (
  SELECT p.eavs_row_id, p.question, p.other_question, median(r.ratio) AS move_ratio
  FROM pairs p
  JOIN single_counties sc2 ON sc2.eavs_row_id = p.eavs_row_id
  JOIN moved_move_ratios r ON r.county_fips_2022 = sc2.county_fips_2022 AND r."Year" <> p."Year"
  WHERE p.is_death_moved
  GROUP BY p.eavs_row_id, p.question, p.other_question
),
found AS (
  SELECT pairs.*, pmr.move_ratio, cm.returns_that_left,
    count(*) OVER (PARTITION BY pairs.question, pairs.other_question, pairs."State_Abbr", pairs."Year") AS offices
  FROM pairs
  LEFT JOIN pair_move_ratios pmr
    ON pmr.eavs_row_id = pairs.eavs_row_id AND pmr.question = pairs.question AND pmr.other_question = pairs.other_question
  LEFT JOIN single_counties sc2 ON sc2.eavs_row_id = pairs.eavs_row_id
  LEFT JOIN county_moves cm ON cm.county_fips = sc2.county_fips_2022 AND cm."Year" = pairs."Year"
  WHERE traded_miss <= 1.5
)
SELECT eavs_row_id, "Year", "State_Abbr", split_part(eavs_row_id, '|', 4) AS office_name, question, other_question, number, other_number,
  usual_number, other_usual_number, own_miss, traded_miss, offices,
  -- One pair proves little: questions of two different sections, which can't have traded, fit about half as often.
  -- Three offices with the same pair don't fit by chance; for a single office, either both are >= 5 spreads off,
  -- or remov_death/remov_moved has least >= 3, greatest >= 10, AND fail-closed county_deaths confirmation
  -- (plus ratio-normalized county_moves direction when prior IRS cycles exist).
  offices >= 3 OR (
    traded_miss <= 0.75 AND (
      own_miss >= 5
      OR (
        is_death_moved AND own_miss >= 3 AND max_miss >= 10
        AND deaths_2yr > 0
        AND (number / deaths_2yr < 0.30 OR number / deaths_2yr > 1.40)
        AND other_number / deaths_2yr BETWEEN 0.45 AND 1.15
        AND (coalesce(returns_that_left, 0) <= 0 OR coalesce(move_ratio, 0) <= 0
          OR abs(ln(number + 0.5) - ln(returns_that_left * move_ratio + 0.5))
            < abs(ln(other_number + 0.5) - ln(returns_that_left * move_ratio + 0.5)))
      )
    )
  ) AS traded,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('answers_have_not_traded.', found.question) AND answer."State_Abbr" = found."State_Abbr"
      AND answer.years = CAST(found."Year" AS VARCHAR) AND answer.place_id IN ('all', split_part(found.eavs_row_id, '|', 3))
  ) AS answered
FROM found
