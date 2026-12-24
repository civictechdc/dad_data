-- Survey rows for adding up a state, without the numbers that would make its total wrong.
SELECT * REPLACE ({each number in timeseries: unless(regexp_like('$c', wrong_state), $c) AS $c}), coalesce(regist_tot, regist_actv, turnout_tot) AS voters FROM jurisdictions
