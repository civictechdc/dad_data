-- Survey rows for a county's shares, without an office's numbers that are marked as wrong, such as a 0 that means
-- no answer. The county's totals keep them.
SELECT * REPLACE ({each number in timeseries: unless(regexp_like('$c', wrong_answer), $c) AS $c}) FROM county_rows
