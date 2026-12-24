"""ИИ-аналитик кабинета на DeepSeek (01.12, Леонид: «диппер, который работает через LLM дипсик» — чат по данным
магазинов и сводка за день; биддер — позже, логику опишет Макс).

Нейросеть пишет SQL-запрос, кабинет выполняет его и возвращает строки, она отвечает словами. Запрос — только SELECT по
представлениям схемы ai (без почт, паролей, переписки), в транзакции «только чтение», под ролью panel_ai без прав на
остальные таблицы, не дольше 8 с, не больше 200 строк."""
import asyncio
import json
import logging
import re
from datetime import date, datetime, timedelta

import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from services.panel.analytics import MSK, SHOPS, facts, totals
from services.panel.deps import db, user
from shared.llm import LLM

log = logging.getLogger("panel.ai")
router = APIRouter(prefix="/api/ai")
ROWS, STEPS, TIMEOUT = 200, 7, "8s"
SUMMARY_AT = 11   # час МСК: сводка за вчера — после 10:00, когда purchases.sync допишет продажи, оформленные владельцем

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS ai;
CREATE OR REPLACE VIEW ai.sales AS
    SELECT shop, day, paid_at, product, months, item_id, item_title, revenue, estimated, pay, client_id, new_client,
           round(stock_cost, 2) AS stock_cost, round(acq, 2) AS acq,
           CASE WHEN pay IN ('ИП', 'Крипта (Platega)') THEN round(revenue * 0.06, 2) ELSE 0 END AS tax FROM panel.sales;
CREATE OR REPLACE VIEW ai.avito_spend AS SELECT shop, day, kind, service, amount FROM panel.avito_spend;
CREATE OR REPLACE VIEW ai.avito_daily AS SELECT shop, day, impressions, views, contacts, favorites FROM panel.avito_daily;
CREATE OR REPLACE VIEW ai.avito_items AS
    SELECT i.shop, i.day, i.item_id, a.title, i.impressions, i.views, i.contacts, i.favorites,
           (i.spend_kop / 100.0)::numeric(12,2) AS spend
      FROM panel.avito_items_daily i LEFT JOIN panel.avito_ads a USING (item_id);
CREATE OR REPLACE VIEW ai.ads AS SELECT item_id, shop, title, price, status, url FROM panel.avito_ads;
CREATE OR REPLACE VIEW ai.bids AS
    SELECT item_id, shop, mode, bid_penny / 100.0 AS bid, rec_penny / 100.0 AS rec, min_penny / 100.0 AS min_bid,
           max_penny / 100.0 AS max_bid, checked_at FROM panel.avito_bids;
CREATE OR REPLACE VIEW ai.bids_log AS SELECT item_id, day, mode, bid_penny / 100.0 AS bid FROM panel.avito_bids_log;
-- биддер (03.12: на «как биддер отработал сегодня?» аналитик ответил «0 смен ставок» — журнала он не видел, а в bids_log
-- одна строка на день; на деле было 767 смен)
CREATE OR REPLACE VIEW ai.bid_changes AS
    SELECT j.at, to_char(j.at AT TIME ZONE 'Europe/Moscow', 'HH24:MI') AS time, (j.at AT TIME ZONE 'Europe/Moscow')::date AS day, extract(hour FROM j.at AT TIME ZONE 'Europe/Moscow')::int AS hour,
           j.shop, j.item_id, a.title, j.who, j.old_mode, j.old_bid, j.new_mode, j.new_bid, j.rule, j.reason
      FROM (SELECT at, shop, item_id, CASE WHEN NOT ok THEN 'ошибка' WHEN rollback THEN 'откат' ELSE 'биддер' END AS who,
                   'manual' AS old_mode, old_bid::numeric AS old_bid, 'manual' AS new_mode, new_bid::numeric AS new_bid, rule,
                   CASE WHEN ok THEN reason ELSE error END AS reason FROM panel.bidder_log
            UNION ALL
            SELECT at, shop, item_id, 'вручную', old_mode, old_penny / 100.0, new_mode, new_penny / 100.0, NULL, NULL
              FROM panel.bid_changes) j LEFT JOIN panel.avito_ads a USING (item_id);
CREATE OR REPLACE VIEW ai.bidder_days AS
    WITH c AS (SELECT * FROM ai.bid_changes),
         e AS (SELECT day, shop, item_id, (array_agg(old_bid ORDER BY at))[1] AS f, (array_agg(new_bid ORDER BY at DESC))[1] AS l
                 FROM c WHERE who = 'биддер' GROUP BY 1, 2, 3),
         a AS (SELECT day, shop, round(avg(f), 2) AS f, round(avg(l), 2) AS l, count(*) FILTER (WHERE l > f) AS hi,
                      count(*) FILTER (WHERE l < f) AS lo FROM e GROUP BY 1, 2)
    SELECT c.day, c.shop, count(*) FILTER (WHERE who = 'биддер') AS changes, count(DISTINCT item_id) FILTER (WHERE who = 'биддер') AS items,
           count(*) FILTER (WHERE who = 'биддер' AND rule = 'day' AND new_bid > old_bid) AS day_up,
           count(*) FILTER (WHERE who = 'биддер' AND rule = 'day' AND new_bid < old_bid) AS day_down,
           count(*) FILTER (WHERE who = 'биддер' AND rule IN ('evening', 'night')) AS schedule_down,
           count(*) FILTER (WHERE who = 'биддер' AND rule = 'morning') AS schedule_up,
           count(*) FILTER (WHERE who = 'ошибка') AS errors, count(*) FILTER (WHERE who = 'откат') AS rollbacks,
           count(*) FILTER (WHERE who = 'вручную') AS manual, a.f AS avg_bid_first, a.l AS avg_bid_last, a.hi AS items_higher, a.lo AS items_lower
      FROM c LEFT JOIN a ON a.day = c.day AND a.shop = c.shop GROUP BY c.day, c.shop, a.f, a.l, a.hi, a.lo;
CREATE OR REPLACE VIEW ai.bidder_runs AS
    SELECT id AS run_id, at, to_char(at AT TIME ZONE 'Europe/Moscow', 'HH24:MI') AS time, (at AT TIME ZONE 'Europe/Moscow')::date AS day, extract(hour FROM at AT TIME ZONE 'Europe/Moscow')::int AS hour,
           shop, mode, (counts->>'up')::int AS up, (counts->>'down')::int AS down, (counts->>'keep')::int AS keep,
           (counts->>'skip')::int AS skip, sent, failed, round((ctx->>'demand')::numeric, 2) AS demand,
           (ctx->>'alive')::int AS recent_sales, (ctx->>'spent_today')::numeric AS spent_today, note FROM panel.bidder_runs;
CREATE OR REPLACE VIEW ai.bidder_decisions AS
    SELECT x.run_id, r.at, to_char(r.at AT TIME ZONE 'Europe/Moscow', 'HH24:MI') AS time, (r.at AT TIME ZONE 'Europe/Moscow')::date AS day, r.shop, x.item_id, a.title, x.managed, x.bid, x.new_bid,
           x.lim, x.target, x.action, x.rule, x.reason, x.views AS views14, x.sales AS sales14, x.sales30
      FROM panel.bidder_decisions x JOIN panel.bidder_runs r ON r.id = x.run_id LEFT JOIN panel.avito_ads a USING (item_id);
CREATE OR REPLACE VIEW ai.bidder_settings AS
    SELECT DISTINCT ON (shop) shop, at AS as_of, mode, cfg->>'scope' AS scope, (cfg->>'profit_per_sale')::numeric AS profit_per_sale,
           ARRAY(SELECT jsonb_array_elements_text(cfg->'exclude')::bigint) AS exclude_items,
           ARRAY(SELECT jsonb_array_elements_text(cfg->'pilot')::bigint) AS pilot_items,
           ARRAY(SELECT jsonb_array_elements_text(cfg->'push')::bigint) AS push_items, cfg->>'night' AS night_hours,
           (cfg->>'min_bid')::numeric AS min_bid, (cfg->>'max_bid')::numeric AS max_bid, (cfg->>'daily_budget')::numeric AS daily_budget,
           (cfg->>'step')::numeric * 100 AS step_percent, (cfg->>'hold_minutes')::int AS hold_minutes,
           CASE WHEN cfg->>'style' = 'low' THEN (cfg->>'low_share')::numeric * 100 END AS max_percent_of_limit
      FROM panel.bidder_runs ORDER BY shop, at DESC;
CREATE OR REPLACE VIEW ai.avito_by_time AS
    SELECT r.shop, (r.at AT TIME ZONE 'Europe/Moscow')::date AS day, to_char(r.at AT TIME ZONE 'Europe/Moscow', 'HH24:MI') AS time,
           t.views, t.contacts, t.spend
      FROM panel.avito_intraday_runs r CROSS JOIN LATERAL (
           SELECT coalesce(sum(views), 0)::int AS views, coalesce(sum(contacts), 0)::int AS contacts,
                  (coalesce(sum(spend_kop), 0) / 100.0)::numeric(12,2) AS spend
             FROM (SELECT DISTINCT ON (item_id) views, contacts, spend_kop FROM panel.avito_intraday i
                    WHERE i.shop = r.shop AND i.day = (r.at AT TIME ZONE 'Europe/Moscow')::date AND i.at <= r.at
                    ORDER BY item_id, i.at DESC) l) t;
CREATE OR REPLACE VIEW ai.expenses AS
    SELECT day, coalesce(shop, 'Общие') AS shop, category, amount, note FROM panel.expenses
    UNION ALL
    SELECT day, 'Общие', 'Закупка учёток', price::numeric(12,2), 'учётка №' || id || ', ' || months || ' мес'
      FROM panel.account_costs WHERE price IS NOT NULL
    UNION ALL
    SELECT day, shop, 'Налог 6% (ИП)', round(sum(revenue) * 0.06, 2)::numeric(12,2), 'с выручки оплат на ИП'
      FROM panel.sales WHERE pay IN ('ИП', 'Крипта (Platega)') GROUP BY day, shop
    UNION ALL
    SELECT day, shop, 'Эквайринг 0,7% (ИП)', round(sum(acq), 2)::numeric(12,2), 'комиссия банка с оплат СБП на ИП'
      FROM panel.sales WHERE acq > 0 GROUP BY day, shop;
-- деньги по дням и магазинам — как на дашборде (analytics.facts/split): общая закупка и общие расходы — по доле продаж магазина
-- в календарном месяце, месяц без продаж — поровну
CREATE OR REPLACE VIEW ai.days AS
    WITH s AS MATERIALIZED (SELECT * FROM panel.sales),
         n AS (SELECT date_trunc('month', day)::date AS m, shop, count(*)::numeric AS n FROM s GROUP BY 1, 2),
         t AS (SELECT m, sum(n) AS n FROM n GROUP BY 1),
         common AS (SELECT day, sum(price) AS stock, 0::numeric AS own FROM panel.account_costs GROUP BY 1
                    UNION ALL SELECT day, 0, sum(amount) FROM panel.expenses WHERE shop IS NULL GROUP BY 1),
         x AS (SELECT day, shop, sum(revenue)::numeric AS revenue, count(*) AS sales, count(*) FILTER (WHERE new_client) AS new_sales,
                      coalesce(sum(revenue) FILTER (WHERE estimated), 0)::numeric AS estimated, 0::numeric AS avito, 0::numeric AS stock,
                      coalesce(round(sum(revenue) FILTER (WHERE pay IN ('ИП', 'Крипта (Platega)')) * 0.06, 2), 0) AS tax,
                      round(sum(acq), 2) AS acq, 0::numeric AS own, 0::bigint AS views, 0::bigint AS contacts,
                      0::numeric AS ads_spend FROM s GROUP BY 1, 2
               UNION ALL SELECT day, shop, 0, 0, 0, 0, sum(amount), 0, 0, 0, 0, 0, 0, 0 FROM panel.avito_spend GROUP BY 1, 2
               UNION ALL SELECT day, shop, 0, 0, 0, 0, 0, 0, 0, 0, sum(amount), 0, 0, 0 FROM panel.expenses WHERE shop IS NOT NULL GROUP BY 1, 2
               UNION ALL SELECT day, shop, 0, 0, 0, 0, 0, 0, 0, 0, 0, sum(views), sum(contacts),
                                sum(spending_kop) / 100.0 FROM panel.avito_daily GROUP BY 1, 2
               UNION ALL
               SELECT c.day, v.shop, 0, 0, 0, 0, 0, c.stock * k.k, 0, 0, c.own * k.k, 0, 0, 0
                 FROM common c CROSS JOIN (VALUES ('GameNonStop'), ('PREMIUM MARKET')) v(shop)
                 LEFT JOIN t ON t.m = date_trunc('month', c.day)::date
                 LEFT JOIN n ON n.m = t.m AND n.shop = v.shop
                 CROSS JOIN LATERAL (SELECT CASE WHEN t.n IS NULL THEN 0.5 ELSE coalesce(n.n, 0) / t.n END AS k) k)
    SELECT day, shop, sum(revenue) AS revenue, sum(sales)::int AS sales, sum(new_sales)::int AS new_sales, sum(estimated) AS estimated,
           round(sum(avito), 2) AS avito, round(sum(stock), 2) AS stock, round(sum(tax), 2) AS tax, round(sum(acq), 2) AS acq,
           round(sum(own), 2) AS own, round(sum(revenue) - sum(avito) - sum(stock) - sum(tax) - sum(acq) - sum(own), 2) AS profit,
           sum(views)::int AS views, sum(contacts)::int AS contacts, round(sum(ads_spend), 2) AS ads_spend FROM x GROUP BY day, shop;
-- объявление по дням: реклама и продажи уже сведены (соединение двух таблиц нейросеть размножала строками)
CREATE OR REPLACE VIEW ai.item_days AS
    WITH s AS (SELECT shop, day, item_id, max(item_title) AS title, count(*) AS sales, sum(revenue)::numeric AS revenue,
                      round(sum(revenue - stock_cost - acq - CASE WHEN pay IN ('ИП', 'Крипта (Platega)') THEN revenue * 0.06 ELSE 0 END), 2) AS margin
                 FROM panel.sales WHERE item_id > 0 GROUP BY 1, 2, 3)
    SELECT shop, day, item_id, coalesce(a.title, s.title) AS title, coalesce(i.views, 0) AS views, coalesce(i.contacts, 0) AS contacts,
           (coalesce(i.spend_kop, 0) / 100.0)::numeric(12,2) AS spend, coalesce(s.sales, 0)::int AS sales, coalesce(s.revenue, 0) AS revenue,
           coalesce(s.margin, 0) AS margin, (coalesce(s.margin, 0) - coalesce(i.spend_kop, 0) / 100.0)::numeric(12,2) AS profit
      FROM panel.avito_items_daily i FULL JOIN s USING (shop, day, item_id)
      LEFT JOIN (SELECT item_id, title FROM panel.avito_ads) a USING (item_id);
CREATE OR REPLACE VIEW ai.accounts AS
    SELECT id, platform::text AS platform, months, (activated_at AT TIME ZONE 'Europe/Moscow')::date AS activated,
           (expires_at AT TIME ZONE 'Europe/Moscow')::date AS until, status, free_slots, coalesce(written_off, false) AS written_off,
           (slot1_client IS NOT NULL)::int + (slot2_client IS NOT NULL)::int + (slot3_client IS NOT NULL)::int AS clients
      FROM sales.accounts;
CREATE TABLE IF NOT EXISTS panel.ai_summary (day date PRIMARY KEY, text text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS panel.ai_log (
    id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), login text, question text, steps jsonb, answer text);
DO $do$ BEGIN
    CREATE ROLE panel_ai NOLOGIN;
EXCEPTION WHEN duplicate_object THEN NULL;
END $do$;
GRANT USAGE ON SCHEMA ai TO panel_ai;
GRANT SELECT ON ALL TABLES IN SCHEMA ai TO panel_ai;
GRANT panel_ai TO CURRENT_USER;
"""

TABLES = """ai.days — ДЕНЬГИ ПО ДНЯМ И МАГАЗИНАМ, как на дашборде, всё уже посчитано (строка = день и магазин): day, shop, revenue,
  sales (шт), new_sales (новых клиентов), estimated (часть выручки по прайсу), расходы avito, stock (закупка учёток), tax, acq
  (эквайринг), own (прочие свои), profit (прибыль), views, contacts, ads_spend (та же реклама
  без тарифа магазина, около 200 ₽ в день, — для ставки и сравнения с ai.avito_by_time, ai.item_days). Общие расходы уже разделены.
ai.item_days — КАЖДОЕ ОБЪЯВЛЕНИЕ ПО ДНЯМ, реклама и продажи уже сведены: shop, day, item_id, title, views, contacts, spend, sales,
  revenue, margin (выручка − закупка мест − налог − эквайринг), profit (margin − spend). Продаж без номера объявления здесь нет —
  продажи магазина считай по ai.days.
ai.sales — продажи подписок (поддержка без оплаты не входит), строка = одна покупка:
  shop ('GameNonStop' | 'PREMIUM MARKET'), day date (МСК), paid_at timestamptz, product ('console' — консоль через доп. аккаунт,
  'pc' — аренда на ПК, 'personal' — на личный аккаунт клиента), months int (срок), item_id bigint (номер объявления
  Avito, 0/NULL — неизвестно), item_title text, revenue numeric (₽), estimated bool (сумма не найдена в чате — взята
  цена по прайсу), pay ('Перевод' — на карту, 'ИП' — СБП на ИП, 'Крипта (Platega)', 'Не найдено'), client_id bigint
  (клиент Avito; повторные покупки — тот же client_id), new_client bool (первая покупка клиента в любом из магазинов),
  stock_cost (закупка проданного места), acq (эквайринг), tax (налог) — ₽ на эту продажу, только для экономики объявлений и сроков.
ai.avito_spend — расходы Avito по дням, ₽: shop, day, kind ('presence' — размещение и целевые действия/клики,
  'promotion' — продвижение, 'commission' — комиссия, 'rest' — тариф и прочее), service (код услуги), amount.
ai.avito_daily — статистика объявлений по дням: shop, day, impressions (показы), views (просмотры), contacts (контакты),
  favorites (в избранное).
ai.avito_items — статистика и расходы Avito ПО КАЖДОМУ ОБЪЯВЛЕНИЮ по дням (с 02.12.2025): shop, day, item_id, title,
  impressions, views, contacts, favorites, spend (₽ — продвижение, размещение и целевые действия этого объявления; тариф
  магазина сюда не входит). Строки только за дни, когда у объявления было хоть что-то.
ai.ads — справочник объявлений: item_id, shop, title, price (₽), status, url.
ai.bids — ставки сейчас: item_id, shop, mode ('manual' — ручная, 'auto' — автостратегия, 'none' — без продвижения),
  bid (₽ за просмотр объявления, при manual), rec (рекомендует Avito), min_bid, max_bid, checked_at.
ai.bids_log — ПОСЛЕДНЯЯ ставка за день, одна строка на объявление и день (с 02.12.2026): item_id, day, mode, bid. Смен внутри
  дня здесь нет, а за сегодня она всегда равна ai.bids — сравнивать их бессмысленно; смены — в ai.bid_changes.
ai.bid_changes — КАЖДАЯ смена ставки (биддер — с 02.12.2026, вручную — с 02.12.2026): at, time ('HH:MI' МСК), day, hour (МСК), shop, item_id,
  title, who ('биддер' | 'вручную' — поменял человек или другой сервис | 'откат' | 'ошибка' — Avito отказал, ставка не изменилась),
  old_mode, old_bid, new_mode, new_bid (₽ за просмотр), rule (почему: 'day' — дневной расчёт, 'evening' — вечернее снижение,
  'night' — ночной минимум, 'morning' — утренний подъём), reason (причина словами).
ai.bidder_days — итог биддера за день и магазин, готовый: day, shop, changes (смен ставок), items (объявлений), day_up / day_down
  (дневной расчёт: вверх / вниз), schedule_down (вечер и ночь), schedule_up (утро), errors (отказов Avito), rollbacks, manual (смен
  вручную, не биддером), avg_bid_first / avg_bid_last (средняя ставка этих объявлений до первой и после последней смены за день, ₽),
  items_higher / items_lower (у скольких к концу дня ставка выше / ниже, чем в начале).
ai.bidder_runs — каждый расчёт биддера раз в 30 мин по магазину (30 дней): run_id, at, time (МСК), day, hour, shop, mode ('auto' — работает),
  up/down/keep/skip (сколько объявлений решил поднять/снизить/оставить/не трогать), sent (смен отправлено), failed (отказов
  Avito), demand (спрос часа, 1 — средний), recent_sales (продаж за 2 ч), spent_today (₽), note.
ai.bidder_decisions — решение по каждому объявлению в каждом расчёте (30 дней, много строк — бери один run_id или считай
  в SQL): run_id, at, time (МСК), day, shop, item_id, title, managed (ведёт ли биддер), bid, new_bid, lim (предел ставки: дороже —
  прибыль с продажи меньше желаемой), target, action ('up'|'down'|'keep'|'skip'), rule, reason, views14, sales14, sales30.
ai.bidder_settings — настройки биддера сейчас: shop, mode, scope ('all' — все объявления с ручной ставкой, кроме exclude_items),
  profit_per_sale (желаемая прибыль, ₽), exclude_items (не трогает: топ-1 магазина; массив bigint), pilot_items (тест «в безубыток»: у них
  желаемая прибыль 0, а не profit_per_sale),
  push_items, night_hours, min_bid, max_bid, daily_budget (NULL — не задан), step_percent (не больше стольких % за одну смену),
  hold_minutes (не чаще), max_percent_of_limit (ставка не выше стольких % предела; NULL — до предела).
ai.avito_by_time — реклама НАКОПЛЕННО С ПОЛУНОЧИ к минуте замера, раз в 30 мин (первый замер — 03.12.2026 12:31, но и в нём цифры с 00:00): shop, day, time ('HH:MI' МСК),
  views, contacts, spend. «Сегодня к этому часу против вчера» — последний замер сегодня и последний замер вчера с time не позже;
  замеров за тот день нет — дай вчера за весь день из ai.days и скажи, что это целый день.
ai.expenses — свои расходы: day, shop ('Общие' — на оба магазина), category, amount (₽), note. Категория
  'Закупка учёток' — считается сама: каждая учётка склада в день активации по закупочному прайсу её срока (строка = учётка);
  Категория 'Налог 6% (ИП)' — тоже сама: 6% от выручки продаж с оплатой на ИП и через Platega за день по магазину;
  Категория 'Эквайринг 0,7% (ИП)' — тоже сама: 0,7% от выручки продаж с оплатой 'ИП' (Platega не входит). Остальное внесено
  вручную.
ai.accounts — склад учёток Xbox (общий на оба магазина): id, platform ('консоль'|'пк'), months (срок учётки),
  activated, until (дата), status ('free' — есть место, 'full', 'off' — списана), free_slots, written_off, clients
  (занято мест)."""

SYSTEM = f"""Ты — аналитик двух магазинов подписок Xbox Game Pass на Avito (GameNonStop и PREMIUM MARKET, один владелец).
Отвечаешь владельцу по-русски, коротко и по делу, с цифрами. Данные — только из базы через SQL (PostgreSQL 16).

Таблицы (только они доступны):
{TABLES}

Выручку, расходы и ПРИБЫЛЬ магазинов за любой период бери только из ai.days (sum по дням): там всё вычтено и поделено, совпадает с
дашбордом. Не вычитай из неё ничего второй раз и не складывай с ai.expenses, ai.avito_spend или ai.sales.stock_cost — это те же
деньги подробнее, только для вопросов «на что именно». Закупка учёток (stock) считается в день активации учётки, с комиссией 1,5% за
USDT; налог 6% — с оплат на ИП и Platega, эквайринг 0,7% — с оплат на ИП. Средний чек = выручка / продаж. Конверсия = продажи / контакты.
Стоимость продажи магазина = sum(avito) / sum(sales) по ai.days. Всё «по объявлению» считай по ai.item_days,
а не делением расходов магазина: стоимость продажи объявления = sum(spend) / sum(sales), прибыль = sum(profit), цена контакта = sum(spend) / sum(contacts), конверсия = продажи / sum(contacts). Продажи без item_id
(0/NULL) к объявлению не привязать — назови их долю. Ставка — цена ПРОСМОТРА объявления: средняя ставка за любой период =
sum(spend) / sum(views) по ai.item_days; окупаемая ставка = sum(margin) / sum(views). Расходы ai.avito_spend больше суммы ai.avito_items на тариф и прочее
общее. «Что отключить / снизить» — только среди активных (ai.ads.status = 'active'); ноль продаж меньше чем при 100 просмотрах ещё ничего не
значит (покупают 2–3 из 100 посмотревших). Даты — по Москве; «последние 30 дней» — с сегодняшним: day > сегодня − 30. Если в выручке есть оценка (estimated), скажи, какая доля.
БИДДЕР — программа кабинета, которая сама меняет ставки (mode='manual' в ai.bids — это ставка за просмотр, её и ведёт биддер;
«ручная» в названии режима Avito не значит, что ставку никто не пересматривает; 'auto' в ai.bids — автостратегия Avito, не биддер).
Держит ставку не выше предела. GameNonStop ночью с 1 до 7 — минимум: вечером ступенями вниз, утром вверх; это расписание, а не
реакция на продажи. PREMIUM MARKET круглосуточно, низкие ставки. Объявления без продвижения (mode='none') биддер не включает.
«Как отработал биддер» — обязательно: (1) ai.bidder_days за день: смен, объявлений, дневные вверх/вниз отдельно от расписания,
отказы и ручные (кто и какое объявление — ai.bid_changes); (2) средняя ставка в начале и в конце дня (у GameNonStop в полночь ставки уже снижены вечерними ступенями —
рост с полуночи к дню это в основном расписание, так и напиши); (3) что вышло, всё из ai.days: ads_spend / views — средняя
цена просмотра, views, ads_spend, contacts, sales по магазинам против вчера (сегодня — к тому же времени, нет замеров — вчера целиком, и скажи об этом словами «вчера за весь день»). Время смены и расчёта — столбец time (МСК); at — в UTC, в ответ его не бери. «Сильнее всего снизил / поднял» — по итогу дня: первая old_bid против последней new_bid объявления, а не сумма всех
снижений (ночной минимум утром возвращается). Влияние ставки на
продажи за один-два дня не доказать — не утверждай его. Менять настройки биддера советуй, только если он работает 7+ полных
дней (запущен 02.12.2026 вечером) и это видно по продажам и прибыли; раньше — «данных мало, вернуться к этому через неделю».
Чтобы ставка могла стать выше, желаемую прибыль с продажи надо УМЕНЬШИТЬ, а не поднять (предел = то, что остаётся с продажи, минус
желаемая прибыль, на просмотр); у тестовых «в безубыток» она уже 0 — выше предела только убыток.
Нет строк расходов Avito за дни — Avito в эти дни ничего не списывал (объявления не размещались), данные загружены.
Продажи, которые владелец оформил сам в чате, попадают в базу на следующий день около 10:00 — сегодняшний день неполный.

Отвечай строго JSON одним из двух видов:
{{"sql": "SELECT …", "why": "что проверяю"}} — нужен запрос (один SELECT или WITH … SELECT, без точки с запятой; группируй и
  считай в SQL, не выбирай тысячи строк);
{{"answer": "текст ответа"}} — когда данных достаточно. В ответе: главное число первым, потом 2–5 коротких пунктов
  (строки с «• »), выделение — **жирным**. Суммы — с пробелами по тысячам и «₽». Не выдумывай данные: чего нет в
  таблицах — так и скажи. Советы — только если они следуют из цифр.
  Владелец не знает базы: не называй таблицы, столбцы и коды (ai.days, rule, max_percent_of_limit, pilot_items) — пиши словами. Дни
  называй датами, «вчера» — только день перед сегодняшним.
«Ничего не было», «0», «не менялось» пиши, только если смотрел таблицу, куда такие события записываются; таблица этого не
хранит — так и скажи, а не «0». Странный ноль или пусто — проверь ещё одним запросом.
В уме не считай: средние, проценты, разницы и суммы по двум магазинам — сразу столбцами в запросе."""

# 03.12: на «как биддер отработал сегодня?» ответил «данных нет», не сделав ни одного запроса
NO_SQL = """Ты не сделал ни одного запроса в этом вопросе. Если он хоть как-то о данных (деньги, объявления, биддер, ставки, клиенты,
учётки) — не отвечай по памяти, верни {"sql": …}. Если это не о данных («спасибо», «что ты умеешь») — верни тот же {"answer": …} —
коротко, об этой проверке не упоминай."""

REVIEW = """Проверь этот ответ перед отправкой владельцу: каждая цифра есть в результатах запросов (посчитанную в уме пересчитай); выводы следуют из цифр, а не
из догадок; «не было / 0 / не менялось» — из таблицы, где такие события записываются; на вопрос отвечено целиком (магазины,
период); прибыль магазинов — из ai.days, ничего не вычтено дважды. Нет названий таблиц и
столбцов, нет советов без оснований. О проверке в ответе не пиши: владелец видит только его. Вопрос о биддере или ставках — смотрел ли ai.bid_changes. Всё верно — верни тот же {"answer": …}; есть ошибка — исправленный
{"answer": …}; не хватает данных — {"sql": …}."""

SQL_OK = re.compile(r"^\s*(select|with)\b", re.I)
SQL_BAD = re.compile(r";\s*\S|\b(insert|update|delete|drop|alter|create|grant|revoke|truncate|copy|call|do|"
                     r"set|reset|lock|vacuum|analyze|listen|notify|prepare|execute)\b\s", re.I)
# служебные функции: set_config('role', …) вернул бы права владельца базы, *_to_xml выполняет запрос из строки
SQL_FUNC = re.compile(r"\b(set_config|current_setting|pg_\w+|lo_\w+|dblink\w*|\w*_to_xml\w*|xpath\w*|"
                      r"query_to_\w+|txid_\w+|nextval|setval)\s*\(", re.I)


def check_sql(sql: str) -> str:
    sql = sql.strip().rstrip(";").strip()
    bare = re.sub(r"'[^']*'", "''", sql)
    if not SQL_OK.match(sql) or SQL_BAD.search(bare) or SQL_FUNC.search(bare.replace('"', "")):
        raise ValueError("разрешён только один запрос SELECT; слова вроде drop, set, call, do не бери даже в имена столбцов")
    return sql


def jsonable(v):
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, (int, float, str, bool)) or v is None:
        return v
    return float(v) if hasattr(v, "is_finite") else str(v)


async def run_sql(d, sql: str) -> dict:
    sql = check_sql(sql)
    async with d.acquire() as con:
        async with con.transaction(readonly=True):
            await con.execute(f"SET LOCAL statement_timeout = '{TIMEOUT}'")
            await con.execute("SET LOCAL ROLE panel_ai")
            stmt = await con.prepare(f"SELECT * FROM ({sql}) q LIMIT {ROWS + 1}")
            cols = [a.name for a in stmt.get_attributes()]
            rows = await stmt.fetch()
    return {"columns": cols, "rows": [[jsonable(v) for v in r] for r in rows[:ROWS]], "more": len(rows) > ROWS}


def compact(res: dict, limit: int = 60) -> str:
    head = res["rows"][:limit]
    tail = f"\n… ещё {len(res['rows']) - limit} строк" if len(res["rows"]) > limit else ""
    return json.dumps({"columns": res["columns"], "rows": head}, ensure_ascii=False) + tail


async def ask(d, llm: LLM, history: list[dict], today: date) -> dict:
    from services.panel import psdb
    system = psdb.ai_system() if psdb.is_ps(d) else SYSTEM   # PlayStation: те же виды над данными PS (схема ai_ps)
    msgs = [{"role": "system", "content": system + f"\nСегодня {today:%d.%m.%Y} ({today.isoformat()})."}] + history
    steps, last, draft = [], None, None
    for _ in range(STEPS):
        try:
            out = json.loads(await llm.chat(msgs, json_mode=True, temperature=0.2, max_tokens=1500))
        except (json.JSONDecodeError, TypeError):
            out = {}
        if isinstance(out, dict) and out.get("answer"):
            if draft:
                return {"answer": str(out["answer"]), "steps": steps, "table": last}
            draft = str(out["answer"])
            msgs += [{"role": "assistant", "content": json.dumps(out, ensure_ascii=False)}, {"role": "user", "content": REVIEW if steps else NO_SQL}]
            continue
        sql = isinstance(out, dict) and out.get("sql")
        if not sql:
            msgs.append({"role": "user", "content": "Ответ не по формату. Верни JSON: sql или answer."})
            continue
        msgs.append({"role": "assistant", "content": json.dumps(out, ensure_ascii=False)})
        try:
            res = await run_sql(d, str(sql))
            last = {"sql": check_sql(str(sql)), **res}
            steps.append({"sql": last["sql"], "rows": len(res["rows"])})
            msgs.append({"role": "user", "content": "Результат запроса:\n" + compact(res)})
        except (ValueError, asyncpg.PostgresError) as e:
            steps.append({"sql": str(sql), "error": str(e)[:300]})
            msgs.append({"role": "user", "content": f"Ошибка запроса: {str(e)[:300]}. Исправь запрос."})
    msgs.append({"role": "user", "content": "Хватит запросов — ответь по тому, что уже получено (answer)."})
    try:
        out = json.loads(await llm.chat(msgs, json_mode=True, temperature=0.2, max_tokens=1500))
        answer = out.get("answer") if isinstance(out, dict) else None
    except (json.JSONDecodeError, TypeError):
        answer = None
    return {"answer": answer or draft or "Не получилось посчитать — переформулируйте вопрос.", "steps": steps, "table": last}


class Question(BaseModel):
    messages: list[dict]


_llm: LLM | None = None


def llm() -> LLM:
    global _llm
    _llm = _llm or LLM(timeout=90, tries=2)
    return _llm


@router.post("/ask")
async def ask_route(body: Question, u=Depends(user), d=Depends(db)):
    hist = [{"role": "user" if m.get("role") == "user" else "assistant", "content": str(m.get("content", ""))[:4000]}
            for m in body.messages[-12:] if m.get("content")]
    if not hist or hist[-1]["role"] != "user":
        raise HTTPException(400, "нет вопроса")
    try:
        res = await ask(d, llm(), hist, datetime.now(MSK).date())
    except Exception as e:
        log.exception("аналитик")
        raise HTTPException(502, f"Нейросеть не ответила: {type(e).__name__}")
    await d.execute("INSERT INTO panel.ai_log (login, question, steps, answer) VALUES ($1,$2,$3,$4)",
                    u["login"], hist[-1]["content"], json.dumps(res["steps"], ensure_ascii=False), res["answer"])
    return res


# ---------- сводка за день ----------

def money(x: float | None) -> str:
    return "—" if x is None else f"{round(x):,}".replace(",", " ") + " ₽"


async def summary_facts(d, day: date) -> dict:
    """Цифры для сводки: вчера, среднее за 7 дней до него, месяц к дате и прошлый месяц к той же дате — по магазинам."""
    out = {}
    m0 = day.replace(day=1)
    pm_end = m0 - timedelta(days=1)
    pm0 = pm_end.replace(day=1)
    pm_to = min(pm0 + (day - m0), pm_end)
    for shop in [None] + [s[0] for s in SHOPS]:
        one = totals(await facts(d, day, day, shop))
        week = totals(await facts(d, day - timedelta(days=7), day - timedelta(days=1), shop))
        mtd = totals(await facts(d, m0, day, shop))
        pmtd = totals(await facts(d, pm0, pm_to, shop))
        pick = ("revenue", "sales", "avito", "stock", "accounts", "tax", "acq", "own", "profit", "avg_check", "contacts", "conversion",
                "estimated")
        out[shop or "Оба магазина"] = {
            "день": {k: one[k] for k in pick},
            "среднее за 7 дней до": {k: (week[k] / 7 if k in ("revenue", "sales", "avito", "stock", "accounts", "tax", "acq", "own",
                                                               "profit", "contacts", "estimated") and week[k] is not None else week[k])
                                     for k in pick},
            f"месяц с {m0:%d.%m}": {k: mtd[k] for k in pick},
            f"прошлый месяц {pm0:%d.%m}–{pm_to:%d.%m}": {k: pmtd[k] for k in pick},
        }
    return out


async def make_summary(d, day: date, model: LLM | None = None) -> str:
    data = await summary_facts(d, day)
    prompt = (f"Сводка для владельца за {day:%d.%m.%Y}. Цифры (₽; conversion — доля продаж от контактов; avito — расход "
              f"Avito, stock — закупка учёток (accounts — сколько учёток), tax — налог 6% с оплат на ИП, acq — эквайринг 0,7% с оплат на ИП, own — прочие свои расходы, estimated — часть выручки по прайсу):\n"
              f"{json.dumps(data, ensure_ascii=False, default=float)}\n\n"
              "Напиши 4–6 коротких строк «• …»: выручка и продажи за день по магазинам и в сравнении со средним за неделю, "
              "расходы Avito и прибыль, как идёт месяц к прошлому, одно-два заметных отклонения. Только факты из цифр, "
              "суммы с пробелами по тысячам. Без вступления и заключения. Верни JSON {\"text\": \"…\"}.")
    out = json.loads(await (model or llm()).chat(
        [{"role": "system", "content": "Ты — финансовый аналитик магазина. Пишешь кратко, по-русски."},
         {"role": "user", "content": prompt}], json_mode=True, temperature=0.3, max_tokens=900))
    text = str(out.get("text") or "").strip()
    if not text:
        raise ValueError("пустая сводка")
    await d.execute("INSERT INTO panel.ai_summary (day, text) VALUES ($1,$2) "
                    "ON CONFLICT (day) DO UPDATE SET text=EXCLUDED.text, created_at=now()", day, text)
    return text


async def summary_loop(d) -> None:
    while True:
        try:
            now = datetime.now(MSK)
            day = now.date() - timedelta(days=1)
            if now.hour >= SUMMARY_AT and not await d.fetchval("SELECT 1 FROM panel.ai_summary WHERE day=$1", day):
                await make_summary(d, day)
                log.info("сводка за %s готова", day)
        except Exception:
            log.exception("сводка не получилась")
        await asyncio.sleep(600)


@router.get("/summary")
async def summaries(u=Depends(user), d=Depends(db)):
    rows = await d.fetch("SELECT day, text, created_at FROM panel.ai_summary ORDER BY day DESC LIMIT 14")
    return {"items": [dict(r) for r in rows]}


@router.post("/summary")
async def summary_now(u=Depends(user), d=Depends(db)):
    day = datetime.now(MSK).date() - timedelta(days=1)
    try:
        text = await make_summary(d, day)
    except Exception as e:
        log.exception("сводка")
        raise HTTPException(502, f"Нейросеть не ответила: {type(e).__name__}")
    return {"day": day.isoformat(), "text": text}
