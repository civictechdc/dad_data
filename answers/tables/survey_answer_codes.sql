-- Why the survey table has no number: the code that the office gave instead, for the counts that the website's rates
-- use. The federal file has such codes since 2020. The survey table keeps numbers only, so without this table an office
-- that a question doesn't apply to looks like one that left it blank. A blank answer has no code here either, and nor
-- has a number that the survey table took from another office's row.
SELECT t.eavs_row_id, t."Year", t."State_Abbr", t."FIPSCode", t."Jurisdiction_Name" AS place_name,
       {each number in timeseries: CASE WHEN t.$c IS NULL THEN c.$c END AS $c}
FROM timeseries_codes c
JOIN timeseries t ON t.eavs_row_id = c.eavs_row_id
