-- Survey rows for a state's shares, without an office's numbers that are marked as wrong. The state's totals keep them.
SELECT * REPLACE ({each number in timeseries: unless(regexp_like('$c', wrong_answer), $c) AS $c}) FROM state_rows
