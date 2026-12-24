-- The survey gives only the whole city's numbers, so they count in the county where most of its people
-- live. `total_is_off` marks a county whose total that puts more than 1% out, counted in people.
WITH parts AS (
  SELECT 'WI_' || right(city_fips, 5) AS place_id, county_fips_2022, city_name, people,
         sum(people) OVER (PARTITION BY county_fips_2022) AS county_people
  FROM city_counties
  WHERE left(city_fips, 2) = '55'
), offices AS (
  SELECT p.*, sum(p.people) OVER (PARTITION BY p.place_id) AS city_people,
         row_number() OVER (PARTITION BY p.place_id ORDER BY p.people DESC) = 1 AS is_main
  FROM parts p
  JOIN (SELECT DISTINCT place_id FROM survey_place_codes WHERE county_fips_2022 IS NULL) c ON c.place_id = p.place_id
  WHERE p.people > 0
)
SELECT place_id, county_fips_2022, upper(regexp_replace(city_name, ' (city|village)( \(pt\.\))?$', '')) AS city_name,
       CAST(people AS DOUBLE) / city_people AS share_of_people, is_main,
       abs(sum(CASE WHEN is_main THEN city_people - people ELSE -people END) OVER (PARTITION BY county_fips_2022))
         > 0.01 * county_people AS total_is_off
FROM offices
UNION ALL
-- Until 2018, Aurora, Illinois, had an election office of its own for the part of the city in Kane County.
SELECT 'IL_BOARD_AURORA', '17089', 'AURORA', 1.0, true, false
