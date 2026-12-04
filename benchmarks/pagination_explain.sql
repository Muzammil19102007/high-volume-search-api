\set ON_ERROR_STOP on
BEGIN READ ONLY;
-- Obtain a real first-page boundary using the same price ordering.
SELECT t.price AS last_price, t.id AS last_id
FROM tours t JOIN destinations d ON d.id=t.destination_id
WHERE t.is_active IS TRUE AND t.search_vector @@ websearch_to_tsquery('english','beach Goa')
ORDER BY t.price, t.id LIMIT 1 OFFSET 19 \gset
-- OFFSET above only selects the benchmark boundary; the continuation uses keyset predicates.
EXPLAIN (ANALYZE, BUFFERS)
SELECT t.id,t.tour_reference,t.title,t.category,t.destination_id,d.name AS destination_name,d.country,
 t.price,t.currency,t.duration_days,t.start_date,t.end_date,t.available_seats,t.rating,
 ts_rank_cd(t.search_vector,websearch_to_tsquery('english','beach Goa')) AS relevance
FROM tours t JOIN destinations d ON d.id=t.destination_id
WHERE t.is_active IS TRUE AND t.search_vector @@ websearch_to_tsquery('english','beach Goa')
 AND (t.price > :'last_price'::numeric OR (t.price = :'last_price'::numeric AND t.id > :'last_id'::bigint))
ORDER BY t.price,t.id LIMIT 21;
ROLLBACK;
