-- Known errors that affect one town or city in one year.
SELECT "Year", "State_Abbr", fips_10_digit, true AS any_error,
       bool_or(array_has(marks, 'registration') AND right(fips_10_digit, 5) <> '00000') AS registration_error
FROM known_errors
WHERE fips_10_digit IS NOT NULL
GROUP BY "Year", "State_Abbr", fips_10_digit
