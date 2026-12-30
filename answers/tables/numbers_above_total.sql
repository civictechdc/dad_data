-- Answers of one office where a part is far above its total, for odd_numbers. Most of them are small numbers, so they
-- aren't far from the office's other surveys.
WITH kinds AS (
  SELECT q.question, totals.total, q.question = totals.total AS is_total
  FROM (SELECT DISTINCT question FROM usable_numbers) q
  JOIN survey_totals totals ON totals.total = q.question OR regexp_like(q.question, totals.parts)
), sized AS (
  SELECT n.eavs_row_id, kinds.total, max(CASE WHEN kinds.is_total THEN n.number END) AS in_all, max(CASE WHEN NOT kinds.is_total THEN n.number END) AS largest
  FROM usable_numbers n
  JOIN kinds ON kinds.question = n.question
  GROUP BY n.eavs_row_id, kinds.total
), pairs AS (
  SELECT sized.eavs_row_id, sized.total, part.question AS part,
         count(*) OVER (PARTITION BY sized.eavs_row_id, sized.total) AS above_it, count(*) OVER (PARTITION BY sized.eavs_row_id, part.question) AS below_it
  FROM sized
  JOIN kinds ON kinds.total = sized.total AND NOT kinds.is_total
  JOIN usable_numbers part ON part.eavs_row_id = sized.eavs_row_id AND part.question = kinds.question
  WHERE sized.largest >= greatest(1.5 * sized.in_all, sized.in_all + 5) AND part.number >= greatest(1.5 * sized.in_all, sized.in_all + 5)
)
SELECT n.eavs_row_id, n.question, n."Year", n."State_Abbr", n.place_id, n.place_name, n.number
FROM (
  -- Of two answers that don't fit, the one that fits fewer of the office's other answers. Both where that is equal.
  SELECT eavs_row_id, total AS question FROM pairs WHERE above_it >= below_it
  UNION
  SELECT eavs_row_id, part FROM pairs WHERE below_it >= above_it
) one
JOIN usable_numbers n ON n.eavs_row_id = one.eavs_row_id AND n.question = one.question
