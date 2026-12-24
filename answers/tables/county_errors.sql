-- Known errors that affect one county in one year. When only one of its towns has wrong voter list
-- numbers, the county's counts leave the town out, but its rates still can't be compared over time.
SELECT "Year", "State_Abbr", county_fips_2022, true AS any_error,
       bool_or(array_has(marks, 'registration') AND right(fips_10_digit, 5) = '00000') AS registration_error,
       bool_or(array_has(marks, 'registration')) AS voter_roll_error,
       bool_or(array_has(marks, 'mail')) AS mail_swap,
       bool_or(array_has(marks, 'pollworkers')) AS pollworker_swap,
       bool_or(array_has(marks, 'turnout')) AS turnout_error
FROM known_errors
WHERE fips_10_digit IS NOT NULL
GROUP BY "Year", "State_Abbr", county_fips_2022
