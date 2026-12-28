-- Known errors that affect one town or city in one year.
SELECT "Year", "State_Abbr", fips_10_digit,
       bool_or(array_has(marks, 'error')) AS any_error,
       bool_or(array_has(marks, 'registration') AND NOT coalesce(is_whole_county, false)) AS registration_error
FROM known_errors
WHERE NOT is_statewide AND fips_10_digit IS NOT NULL
GROUP BY "Year", "State_Abbr", fips_10_digit
