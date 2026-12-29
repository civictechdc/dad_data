-- Why an office gave no number: its code for each question, such as -88 for one that doesn't apply. -66 is a question that
-- the survey didn't ask, -77 one that the office could skip, and -99 (or -99999, normalized to -99) a number that it doesn't have.
SELECT o.eavs_row_id, o."Year", o."State_Abbr", o."FIPSCode", o."Jurisdiction_Name",
       {each number in timeseries: max(CASE WHEN a.question = '$c' THEN CASE WHEN a.answer = -99999 THEN -99 ELSE a.answer END END) AS $c},
       {each number in timeseries_details: max(CASE WHEN a.question = '$c' THEN CASE WHEN a.answer = -99999 THEN -99 ELSE a.answer END END) AS $c},
       {each number in timeseries_other_answers: max(CASE WHEN a.question = '$c' THEN CASE WHEN a.answer = -99999 THEN -99 ELSE a.answer END END) AS $c}
FROM survey_offices o
LEFT JOIN survey_final_answers a ON a.line = o.line AND a.answer IN (-66, -77, -88, -99, -99999)
GROUP BY o.eavs_row_id, o."Year", o."State_Abbr", o."FIPSCode", o."Jurisdiction_Name"
