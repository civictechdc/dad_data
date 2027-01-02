-- usable_numbers and the same for the detail columns, such as turnout_prov, turnout_uocava, regnew_* and remov_voterreq,
-- so that numbers_above_total can hold them against their totals. It reads this four times, so this is a table of its own:
-- a CTE is worked out again at each use, and that took more memory than DocSpec has.
WITH detail_cells AS (
  SELECT j.eavs_row_id, j."Year", j."State_Abbr", t."Jurisdiction_Name" AS place_name, j.canonical_geo_id AS place_id,
         unnest(make_array({each number in timeseries_details: named_struct('question', '$c', 'number', d.$c)})) AS cell
  FROM jurisdictions j
  JOIN timeseries t ON t.eavs_row_id = j.eavs_row_id
  JOIN timeseries_details d ON d.eavs_row_id = j.eavs_row_id
  WHERE t."FIPSCode" IS NOT NULL
), usable_detail_numbers AS (
  SELECT c.eavs_row_id, c."Year", c."State_Abbr", c.place_id, c.place_name, cell['question'] AS question, cell['number'] AS number
  FROM detail_cells c
  LEFT JOIN (SELECT DISTINCT eavs_row_id, question FROM survey_inconsistent_numbers WHERE level = 'office') marked
    ON marked.eavs_row_id = c.eavs_row_id AND marked.question = cell['question']
  WHERE cell['number'] >= 0 AND marked.question IS NULL AND NOT regexp_like(cell['question'], '_oth[0-9]*$')
)
SELECT eavs_row_id, "Year", "State_Abbr", place_id, place_name, question, number FROM usable_numbers
UNION ALL
SELECT eavs_row_id, "Year", "State_Abbr", place_id, place_name, question, number FROM usable_detail_numbers
