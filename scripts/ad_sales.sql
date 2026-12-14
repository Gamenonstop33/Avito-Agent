-- Выручка по объявлениям за период (30.11, для авитологов): магазин (строка «Всего») → топ-10 объявлений по выручке
-- + «Остальные»; столбцы — способ оплаты: Перевод / ИП / Крипта (Platega). Сумма и способ — из crm.purchases
-- (sales.ad_fill: оплаченный заказ бота, иначе последние реквизиты в чате — бота или владельца; откуда — pay_src).
-- «Не найдено» — покупок без реквизитов в чате (их сумма в выручку не входит). Чаты без номера — по названию.
-- Запуск (сервер Макса, оба магазина — вид crm.ad_sales):
--   docker compose -f docker-compose.prod.yml exec -T db psql -U agent -A -F ' | '
--     -v from=2026-11-01 -v to=2026-12-01 < scripts/ad_sales.sql
WITH s AS (
  SELECT shop, paid_at, coalesce(amount, 0) AS amount, pay, coalesce(item_id::text, '—') AS item_no,
         coalesce(item_id::text, 't:' || coalesce(item_title, '')) AS item, coalesce(item_title, '—') AS title
    FROM crm.ad_sales
   WHERE paid_at >= (:'from')::timestamp AT TIME ZONE 'Europe/Moscow'
     AND paid_at <  (:'to')::timestamp AT TIME ZONE 'Europe/Moscow'
),
per_item AS (
  SELECT shop, item, max(item_no) AS item_no, (array_agg(title ORDER BY paid_at DESC))[1] AS title, count(*) AS n,
         coalesce(sum(amount) FILTER (WHERE pay = 'Перевод'), 0) AS tr,
         coalesce(sum(amount) FILTER (WHERE pay = 'ИП'), 0) AS ip,
         coalesce(sum(amount) FILTER (WHERE pay = 'Крипта (Platega)'), 0) AS cr,
         count(*) FILTER (WHERE pay IS NULL OR pay = 'Не найдено') AS nf
    FROM s GROUP BY shop, item
),
ranked AS (
  SELECT *, tr + ip + cr AS total, row_number() OVER (PARTITION BY shop ORDER BY tr + ip + cr DESC, n DESC) AS rn
    FROM per_item
),
grouped AS (
  SELECT shop, least(rn, 11) AS rn, CASE WHEN rn <= 10 THEN item_no ELSE 'Остальные' END AS item_no,
         CASE WHEN rn <= 10 THEN title ELSE (count(*) OVER (PARTITION BY shop, rn > 10)) || ' объявл.' END AS title,
         n, tr, ip, cr, nf, total
    FROM ranked
)
SELECT shop AS "Магазин", 0 AS "№", 'Всего' AS "Объявление", '' AS "Название", sum(n) AS "Продаж",
       sum(tr) AS "Перевод", sum(ip) AS "ИП", sum(cr) AS "Крипта (Platega)", sum(nf) AS "Не найдено, шт",
       sum(total) AS "Итого"
  FROM per_item JOIN (SELECT shop, item, tr + ip + cr AS total FROM per_item) t USING (shop, item) GROUP BY shop
UNION ALL
SELECT shop, rn, item_no, title, sum(n), sum(tr), sum(ip), sum(cr), sum(nf), sum(total)
  FROM grouped GROUP BY shop, rn, item_no, title
ORDER BY 1, 2;
