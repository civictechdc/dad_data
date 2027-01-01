-- Survey rows for a county's shares, without an office's numbers that are marked as wrong, such as a 0 that means
-- no answer. The county's totals keep them. `blanked` lists the columns that had a value and were left out.
SELECT * REPLACE ({each number in timeseries: unless(regexp_like('$c', wrong_answer), $c) AS $c}),
       make_array({each number in timeseries: CASE WHEN regexp_like('$c', wrong_answer) AND $c IS NOT NULL THEN '$c' END}) AS blanked
FROM county_rows
