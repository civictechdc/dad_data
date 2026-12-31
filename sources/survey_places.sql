WITH answered AS (
  SELECT place_id, CAST("Year" AS VARCHAR) AS years, "State_Abbr",
    registered_voters_wrong AS registered_voters, ballots_wrong AS ballots
  FROM survey_corrections WHERE level = 'row'
  UNION ALL
  SELECT place_id, years, "State_Abbr", rule = 'registered_voters_fit', rule = 'ballots_fit'
  FROM survey_answers
),
-- The state's own count, where it takes the place of the survey's. It has to fit as well.
official AS (
  SELECT survey_row, max(official_ballots) AS ballots FROM survey_corrections
  WHERE official_ballots IS NOT NULL GROUP BY survey_row
),
-- Some places answer in several rows. Their counts are added up.
places AS (
  SELECT counts."Year", code.place_id, counts."State_Abbr",
    min(counts.office_name) AS office_name, min(code.county_fips_2022) AS county_fips_2022,
    -- Presidential returns use the eight old Connecticut counties, even in 2024.
    CASE WHEN counts."State_Abbr" = 'CT' AND counts."Year" % 4 = 0
         THEN min(code.county_fips_2020) ELSE min(code.county_fips_2022) END AS vote_county_fips,
    sum(counts.registered_voters) AS registered_voters,
    sum(coalesce(official.ballots, counts.ballots)) AS ballots
  FROM survey_counts counts
  JOIN survey_place_codes code ON code.eavs_row_id = counts.eavs_row_id
  LEFT JOIN official ON official.survey_row = regexp_replace(counts.eavs_row_id, '[|][0-9]+$', '')
  WHERE code.place_id IS NOT NULL
  GROUP BY 1, 2, 3
),
known AS (
  SELECT place."Year", place.place_id,
    coalesce(bool_or(answered.registered_voters), false) AS registered_voters_answered,
    coalesce(bool_or(answered.ballots), false) AS ballots_answered
  FROM places place
  LEFT JOIN answered ON answered."State_Abbr" = place."State_Abbr"
    AND answered.place_id IN (place.place_id, 'all')
    AND answered.years IN (CAST(place."Year" AS VARCHAR), 'all')
  GROUP BY 1, 2
),
-- A count with an answer says nothing about the counts around it.
usable AS (
  SELECT place."Year", place.place_id, place."State_Abbr",
    CASE WHEN NOT known.registered_voters_answered THEN place.registered_voters END
      AS registered_voters,
    CASE WHEN NOT known.ballots_answered THEN place.ballots END AS ballots
  FROM places place
  JOIN known ON known."Year" = place."Year" AND known.place_id = place.place_id
),
near_voters AS (
  SELECT place."Year", place.place_id,
    median(CAST(other.registered_voters AS DOUBLE)) AS registered_voters
  FROM places place
  JOIN usable other ON other.place_id = place.place_id AND other."Year" <> place."Year"
    AND abs(other."Year" - place."Year") <= 4
  GROUP BY 1, 2
  HAVING count(other.registered_voters) >= 2
),
same_kind AS (
  SELECT place."Year", place.place_id, median(CAST(other.ballots AS DOUBLE)) AS ballots
  FROM places place
  JOIN usable other ON other.place_id = place.place_id AND other."Year" <> place."Year"
    AND (other."Year" - place."Year") % 4 = 0
  GROUP BY 1, 2
  HAVING count(other.ballots) >= 2
),
-- How far the state's typical place moved in that election.
moved AS (
  SELECT place."Year", place."State_Abbr", exp(median(ln(place.ballots / near.ballots))) AS times
  FROM usable place
  JOIN same_kind near ON near."Year" = place."Year" AND near.place_id = place.place_id
  WHERE place.ballots IS NOT NULL
  GROUP BY 1, 2
)
SELECT
  place."Year",
  place.place_id,
  place."State_Abbr",
  place.office_name,
  place_key(place.office_name) AS place_key,
  place.county_fips_2022,
  place.vote_county_fips,
  CAST(place.registered_voters AS BIGINT) AS registered_voters,
  CAST(place.ballots AS BIGINT) AS ballots,
  near_voters.registered_voters AS registered_voters_expected,
  same_kind.ballots * coalesce(moved.times, 1) AS ballots_expected,
  known.registered_voters_answered,
  known.ballots_answered
FROM places place
JOIN known ON known."Year" = place."Year" AND known.place_id = place.place_id
LEFT JOIN near_voters
  ON near_voters."Year" = place."Year" AND near_voters.place_id = place.place_id
LEFT JOIN same_kind ON same_kind."Year" = place."Year" AND same_kind.place_id = place.place_id
LEFT JOIN moved ON moved."Year" = place."Year" AND moved."State_Abbr" = place."State_Abbr"
