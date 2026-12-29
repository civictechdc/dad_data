-- Known errors that affect one county in one year. When only one of its towns has wrong voter list
-- numbers, the county's counts leave the town out, but its rates still can't be compared over time.
SELECT "Year", "State_Abbr", county_fips_2022, true AS any_error,
       bool_or(array_has(marks, 'registration') AND coalesce(is_whole_county, false)) AS registration_error,
       bool_or(array_has(marks, 'registration')) AS voter_roll_error,
       bool_or(array_has(marks, 'mail') AND coalesce(is_whole_county, false)) AS mail_swap,
       bool_or(array_has(marks, 'pollworkers') AND coalesce(is_whole_county, false)) AS pollworker_swap,
       bool_or(array_has(marks, 'turnout') AND coalesce(is_whole_county, false)) AS turnout_error
FROM known_errors
WHERE NOT is_statewide AND county_fips_2022 IS NOT NULL
GROUP BY "Year", "State_Abbr", county_fips_2022
