-- Presidential votes added up from counties.
SELECT "Year", "State_Abbr",
       count(*) FILTER (WHERE medsl_matched) AS matched,
       sum(votes) AS votes
FROM eavs_medsl_presidential
GROUP BY "Year", "State_Abbr"
