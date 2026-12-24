"""Продажи: заказы, реквизиты по кругу банков, склад аккаунтов для выдачи."""
import logging
import re
from datetime import datetime, timedelta, timezone

import asyncpg

from shared import crm
from shared.config import NS, STORE, env, env_list

log = logging.getLogger("sales")

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS sales;
-- Банки для переводов по СБП: выдаются по кругу (sort). Номер и получатель — свои у банка (VK «💳 Способ оплаты» →
-- «Изменить реквизиты карт», 18.11), пусто — PAY_PHONE / PAY_RECIPIENT из .env. Таблица общая на оба аккаунта Avito.
CREATE TABLE IF NOT EXISTS sales.banks (
    name   text PRIMARY KEY,
    sort   int NOT NULL,
    active boolean NOT NULL DEFAULT true
);
-- с 07.10 по кругу только эти четыре (Ozon и Райффайзен на сервере выключены: active=false)
INSERT INTO sales.banks (name, sort) VALUES ('Альфа-Банк',1), ('Т-Банк',2), ('ОТП Банк',3), ('Газпромбанк',4)
    ON CONFLICT DO NOTHING;
"""

# Склад учёток общий для всех аккаунтов Avito (28.10): создаёт и меняет его только основная копия бота (без DB_NS)
STOCK_SCHEMA = """
-- Склад учёток с подпиской (реестр ведёт владелец в VK «📦 Аккаунты»). Консольная учётка — на двух клиентов:
-- первый делает её домашней, второй входит в неё при каждом включении. Кто на учётке — sales.orders.stock_id/slot.
CREATE TABLE IF NOT EXISTS sales.accounts (
    id         bigserial PRIMARY KEY,
    product    text NOT NULL,                  -- catalog.products.code: console | pc | personal
    months     int NOT NULL,                   -- срок подписки на учётке (2, 4, 6 мес)
    email      text,
    login      text,
    password   text,
    note       text,
    status     text NOT NULL DEFAULT 'free',   -- free (есть место) | full | off (списана: подписка кончилась)
    order_id   bigint,
    issued_at  timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE sales.accounts ADD COLUMN IF NOT EXISTS recovery_email text;
ALTER TABLE sales.accounts ADD COLUMN IF NOT EXISTS activated_at timestamptz;   -- с внесения в реестр идёт срок
ALTER TABLE sales.accounts ADD COLUMN IF NOT EXISTS expires_at timestamptz;     -- активация + срок; дальше — списание
-- Учётки владелец ведёт и в таблице (NocoDB, роль sheet — права ниже) — как свою Google-таблицу (15.10): строка —
-- учётка, места «Основа» (slot1: 1-я инструкция, делает домашней), «Доп» (slot2: 2-я) и «ПК» (slot3: ещё клиент на ПК,
-- бот туда не сажает): имя, с какого числа, на сколько месяцев, до (считается), чат Avito (заполняет бот при выдаче).
-- С 20.10 ничего не обязательно и не проверяется: пробелы в почте и пароле убираются, пустой срок — 2 мес, без даты
-- активации — сегодня, у места без «с» — сегодня (или дата из текста «Иван 20.10 6 мес»), срок места не указан — из
-- текста; конец срока учётки и мест считается всегда. Платформа и срок для таблицы — platform и term (enum), бот
-- работает с product и months — триггер держит их одинаковыми. Галочка written_off («Списана») и status='off' — одно и
-- то же; иначе status free, пока боту есть куда посадить клиента (консоль — пустая основа или доп, ПК-учётка — основа);
-- free_slots — какие места пустые. sheet_row — строка в Google-таблице владельца (scripts/import_accounts_sheet.py)
ALTER TABLE sales.accounts ADD COLUMN IF NOT EXISTS written_off boolean DEFAULT false;
DO $do$ BEGIN
    CREATE TYPE sales.platform AS ENUM ('консоль', 'пк');
EXCEPTION WHEN duplicate_object THEN NULL;
END $do$;
DO $do$ BEGIN
    CREATE TYPE sales.term AS ENUM ('1', '2', '3', '4', '5', '6', '7', '8', '9', '10', '11', '12');
EXCEPTION WHEN duplicate_object THEN NULL;
END $do$;
ALTER TABLE sales.accounts ADD COLUMN IF NOT EXISTS platform sales.platform, ADD COLUMN IF NOT EXISTS term sales.term,
    ADD COLUMN IF NOT EXISTS slot1_client text, ADD COLUMN IF NOT EXISTS slot1_from date,
    ADD COLUMN IF NOT EXISTS slot1_months int, ADD COLUMN IF NOT EXISTS slot1_until date,
    ADD COLUMN IF NOT EXISTS slot1_chat text,
    ADD COLUMN IF NOT EXISTS slot2_client text, ADD COLUMN IF NOT EXISTS slot2_from date,
    ADD COLUMN IF NOT EXISTS slot2_months int, ADD COLUMN IF NOT EXISTS slot2_until date,
    ADD COLUMN IF NOT EXISTS slot2_chat text,
    ADD COLUMN IF NOT EXISTS slot3_client text, ADD COLUMN IF NOT EXISTS slot3_from date,
    ADD COLUMN IF NOT EXISTS slot3_months int, ADD COLUMN IF NOT EXISTS slot3_until date,
    ADD COLUMN IF NOT EXISTS free_slots text, ADD COLUMN IF NOT EXISTS sheet_row int;
-- Замены и долг (06.12, шаг 2 учёта): основание места — продажа | замена | диман | без оплаты (пусто — продажа; места
-- Димана в долг клиентам не входят), off_at — когда учётку списали: раньше срока — сгорела, её клиентам нужна замена
ALTER TABLE sales.accounts ADD COLUMN IF NOT EXISTS slot1_basis text, ADD COLUMN IF NOT EXISTS slot2_basis text,
    ADD COLUMN IF NOT EXISTS slot3_basis text, ADD COLUMN IF NOT EXISTS off_at timestamptz;
-- журнал замен: кого с какого места пересадили и куда (выдаёт бот — кабинет «Замены» или VK «🔁»)
CREATE TABLE IF NOT EXISTS sales.replacements (
    id          bigserial PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT now(),
    old_account bigint,
    old_slot    int,
    new_account bigint NOT NULL,
    new_slot    int NOT NULL,
    client      text,
    chat_id     text,
    until       date,             -- до какого числа клиенту положено (как было)
    months      int,              -- срок выданной учётки
    shop        text,
    who         text
);
CREATE INDEX IF NOT EXISTS replacements_old ON sales.replacements (old_account, old_slot);
-- NOT NULL NocoDB считает обязательным полем — значения подставляет триггер
ALTER TABLE sales.accounts ALTER COLUMN product SET DEFAULT 'console', ALTER COLUMN months SET DEFAULT 2,
    ALTER COLUMN activated_at SET DEFAULT now(),
    ALTER COLUMN product DROP NOT NULL, ALTER COLUMN months DROP NOT NULL, ALTER COLUMN status DROP NOT NULL,
    ALTER COLUMN written_off DROP NOT NULL, ALTER COLUMN created_at DROP NOT NULL;
ALTER TABLE sales.accounts DROP CONSTRAINT IF EXISTS accounts_values;   -- 15–20.10 проверки мешали заполнять таблицу
DROP INDEX IF EXISTS sales.accounts_email;
DROP TABLE IF EXISTS sales.stock_in;   -- «Новые учётки» (20.10) убраны: учётки заводят прямо в склад
DROP FUNCTION IF EXISTS sales.stock_in_sync();
DROP FUNCTION IF EXISTS sales.stock_in_delete();
CREATE OR REPLACE FUNCTION sales.slot_day(txt text) RETURNS date LANGUAGE plpgsql STABLE AS $f$
DECLARE
    m text[];
    d date;
BEGIN
    m := regexp_match(txt, '(?:^|[^0-9.])([0-9]{1,2})\\s*\\.\\s*\\.?\\s*([0-9]{1,2})(?:\\.([0-9]{2,4}))?');
    IF m IS NULL THEN
        RETURN NULL;
    END IF;
    BEGIN
        d := make_date(CASE WHEN m[3] IS NULL THEN extract(year FROM now() AT TIME ZONE 'Europe/Moscow')::int
                            WHEN length(m[3]) = 2 THEN 2000 + m[3]::int ELSE m[3]::int END, m[2]::int, m[1]::int);
    EXCEPTION WHEN others THEN
        RETURN NULL;
    END;
    IF m[3] IS NULL AND d > (now() AT TIME ZONE 'Europe/Moscow')::date + 3 THEN
        d := (d - interval '1 year')::date;
    END IF;
    RETURN d;
END $f$;
CREATE OR REPLACE FUNCTION sales.slot_months(txt text) RETURNS int LANGUAGE sql IMMUTABLE AS $f$
    SELECT (regexp_match(txt, '(?:^|[^0-9.,])([0-9]{1,2})\\s*(?:мес|мекс|m(?![a-z])|м(?![а-я]))'))[1]::int
$f$;
CREATE OR REPLACE FUNCTION sales.accounts_sheet() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
BEGIN
    -- скопировано с пробелом («почта@outlook.com ») — проверка формата почты не пропускала (20.10)
    NEW.email := nullif(regexp_replace(NEW.email, '\\s', '', 'g'), '');
    NEW.recovery_email := nullif(regexp_replace(NEW.recovery_email, '\\s', '', 'g'), '');
    NEW.password := nullif(btrim(NEW.password), '');
    NEW.product := coalesce(NEW.product, 'console');
    IF TG_OP = 'INSERT' AND NEW.platform IS NOT NULL OR TG_OP = 'UPDATE' AND NEW.platform IS DISTINCT FROM OLD.platform THEN
        NEW.product := CASE NEW.platform WHEN 'пк' THEN 'pc' ELSE 'console' END;
    END IF;
    NEW.platform := CASE NEW.product WHEN 'pc' THEN 'пк' ELSE 'консоль' END::sales.platform;
    IF TG_OP = 'INSERT' AND NEW.term IS NOT NULL OR TG_OP = 'UPDATE' AND NEW.term IS DISTINCT FROM OLD.term THEN
        NEW.months := NEW.term::text::int;
    END IF;
    NEW.months := coalesce(NEW.months, 2);
    NEW.term := CASE WHEN NEW.months BETWEEN 1 AND 12 THEN NEW.months::text::sales.term END;
    NEW.activated_at := coalesce(NEW.activated_at, now());
    NEW.expires_at := NEW.activated_at + make_interval(months => NEW.months);
    NEW.slot1_client := nullif(btrim(NEW.slot1_client), '');
    NEW.slot2_client := nullif(btrim(NEW.slot2_client), '');
    NEW.slot3_client := nullif(btrim(NEW.slot3_client), '');
    NEW.slot1_chat := nullif(btrim(NEW.slot1_chat), '');
    NEW.slot2_chat := nullif(btrim(NEW.slot2_chat), '');
    IF NEW.slot1_client IS NULL THEN   -- место освободили
        NEW.slot1_from := NULL; NEW.slot1_months := NULL; NEW.slot1_chat := NULL; NEW.slot1_basis := NULL;
    ELSE
        NEW.slot1_from := coalesce(NEW.slot1_from, sales.slot_day(NEW.slot1_client),
                                    (now() AT TIME ZONE 'Europe/Moscow')::date);
        NEW.slot1_months := coalesce(NEW.slot1_months, sales.slot_months(NEW.slot1_client));
    END IF;
    NEW.slot1_until := (NEW.slot1_from + make_interval(months => NEW.slot1_months))::date;
    IF NEW.slot2_client IS NULL THEN   -- место освободили
        NEW.slot2_from := NULL; NEW.slot2_months := NULL; NEW.slot2_chat := NULL; NEW.slot2_basis := NULL;
    ELSE
        NEW.slot2_from := coalesce(NEW.slot2_from, sales.slot_day(NEW.slot2_client),
                                    (now() AT TIME ZONE 'Europe/Moscow')::date);
        NEW.slot2_months := coalesce(NEW.slot2_months, sales.slot_months(NEW.slot2_client));
    END IF;
    NEW.slot2_until := (NEW.slot2_from + make_interval(months => NEW.slot2_months))::date;
    IF NEW.slot3_client IS NULL THEN   -- место освободили
        NEW.slot3_from := NULL; NEW.slot3_months := NULL; NEW.slot3_basis := NULL;
    ELSE
        NEW.slot3_from := coalesce(NEW.slot3_from, sales.slot_day(NEW.slot3_client),
                                    (now() AT TIME ZONE 'Europe/Moscow')::date);
        NEW.slot3_months := coalesce(NEW.slot3_months, sales.slot_months(NEW.slot3_client));
    END IF;
    NEW.slot3_until := (NEW.slot3_from + make_interval(months => NEW.slot3_months))::date;
    NEW.written_off := coalesce(NEW.written_off, false);
    IF NEW.status = 'off' AND (TG_OP = 'INSERT' OR OLD.status IS DISTINCT FROM 'off') THEN
        NEW.written_off := true;   -- списал бот: срок учётки кончился (WRITE_OFF) или VK «🗑 списать»
    END IF;
    -- когда списали (06.12): раньше конца срока — учётка сгорела, клиентам с неё сразу нужна замена
    IF NEW.written_off AND (TG_OP = 'INSERT' OR NOT coalesce(OLD.written_off, false)) THEN
        NEW.off_at := coalesce(NEW.off_at, now());
    ELSIF NOT NEW.written_off THEN
        NEW.off_at := NULL;
    END IF;
    NEW.status := CASE WHEN NEW.written_off THEN 'off'
        WHEN NEW.slot1_client IS NULL OR NEW.product = 'console' AND NEW.slot2_client IS NULL THEN 'free' ELSE 'full' END;
    NEW.free_slots := CASE WHEN NEW.written_off THEN '—' ELSE coalesce(nullif(concat_ws(', ',
        CASE WHEN NEW.slot1_client IS NULL THEN 'основа' END,
        CASE WHEN NEW.product = 'console' AND NEW.slot2_client IS NULL THEN 'доп' END,
        CASE WHEN NEW.product = 'console' AND NEW.slot3_client IS NULL THEN 'пк' END), ''), '—') END;
    NEW.created_at := coalesce(NEW.created_at, now());
    RETURN NEW;
END $f$;
CREATE OR REPLACE TRIGGER accounts_sheet BEFORE INSERT OR UPDATE ON sales.accounts
    FOR EACH ROW EXECUTE FUNCTION sales.accounts_sheet();
UPDATE sales.accounts SET platform = CASE product WHEN 'pc' THEN 'пк' ELSE 'консоль' END::sales.platform
    WHERE platform IS NULL OR free_slots IS NULL OR term IS NULL AND months <= 12;   -- новые колонки старых строк
                                                                                     -- считает триггер
"""
# места Димана (06.12) — по имени, как их пишет Макс («Тип от Димана», «Андрей garant», «Юрий гарант икс бокс»)
DIMAN = r"(от|с)\s+диман|garant|гарант"
SCHEMA += "" if NS else STOCK_SCHEMA
SCHEMA += """
-- Заказы: что и на какой срок купил клиент, какие реквизиты выданы, какой аккаунт выдан
CREATE TABLE IF NOT EXISTS sales.orders (
    id           bigserial PRIMARY KEY,
    chat_id      text NOT NULL,
    account_id   bigint NOT NULL,              -- аккаунт Avito
    client_id    bigint,                       -- avito user id клиента
    product      text NOT NULL,
    months       int NOT NULL,
    amount       int NOT NULL,
    bank         text NOT NULL,
    status       text NOT NULL DEFAULT 'awaiting',   -- awaiting | checking | paid | cancelled
    created_at   timestamptz NOT NULL DEFAULT now(),
    claimed_at   timestamptz,                  -- клиент сообщил об оплате
    paid_at      timestamptz,                  -- владелец подтвердил
    confirmed_by text,
    stock_id     bigint REFERENCES sales.accounts,
    expires_at   timestamptz                   -- конец подписки (от даты оплаты)
);
CREATE INDEX IF NOT EXISTS orders_chat ON sales.orders (chat_id, status);
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS slot int;            -- место на учётке: 1 — делает домашней, 2 — второй
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS issued_months int;   -- срок выданной учётки; меньше заказанного —
                                                                       -- нужного срока на складе не было
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS discount int NOT NULL DEFAULT 0;   -- скидка за отзыв в сумме, ₽
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS connected_at timestamptz;   -- консоль: инструкция после входа по коду;
                                                                             -- ПК: клиенту ушли данные учётки
-- card — перевод по номеру (банки по кругу, поступление проверяет владелец); ip — СБП на ИП через шлюз Альфа-Банка
-- (оплату видит бот и выдаёт сам, хоть ночью); pay_id/pay_url — заказ в шлюзе и ссылка СБП
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS method text NOT NULL DEFAULT 'card';
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS pay_id text;
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS pay_url text;
-- ip-заказ: чей шлюз (alfa | platega, 25.11) и до когда живёт ссылка (у Platega ~15 мин — потом выпускаем новую)
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS pay_gate text NOT NULL DEFAULT 'alfa';
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS pay_until timestamptz;
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS sku text;   -- PS Plus (product='ps'): позиция ps.skus (24.12)
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS test boolean NOT NULL DEFAULT false;   -- ALFA_TEST_CLIENTS: склад
                                                                                        -- и CRM не трогаем
-- заказы не висят вечно (решение 21.10): ждёт оплату сутки — cancelled; «на проверке» сутки — одно напоминание
-- владельцу (reminded_at), три дня — unconfirmed (оплату так и не подтвердили)
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS reminded_at timestamptz;
-- ссылка СБП не открывается (02.12): спросили «всё ли в порядке», прислали ссылку второй раз, спросили, открылась ли, —
-- снова нет: счёт на карту (card_at — у заказа со ссылкой, он отменён)
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS asked_at timestamptz;
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS relinked_at timestamptz;
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS asked2_at timestamptz;
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS card_at timestamptz;
-- Настройки продаж из VK: pay_mode — способ оплаты mix | ip | card (кнопка «💳 Способ оплаты»; нет записи — card),
-- auto_issue — автовыдача creds | self | off (кнопка «🤖 Автовыдача», 22–23.10; нет записи — SALES_AUTO_ISSUE)
CREATE TABLE IF NOT EXISTS sales.settings (
    key        text PRIMARY KEY,
    value      text NOT NULL,
    updated_by text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
"""
SCHEMA += "" if NS else """
-- 20.10 перенесённые места склеивали в одну ячейку («Ольга 01.12 12 мес»), в тот же день вернули раздельные колонки —
-- разово отрезаем дату и срок обратно (метка в sales.settings, чтобы позже не трогать то, что пишет владелец)
DO $do$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM sales.settings WHERE key = 'slots_split_2010') THEN
        UPDATE sales.accounts SET slot1_client = left(slot1_client, length(slot1_client) - length(' ' || to_char(slot1_from, 'DD.MM') || coalesce(' ' || slot1_months || ' мес', '')))
            WHERE sheet_row IS NOT NULL AND slot1_from IS NOT NULL AND slot1_client LIKE '%' || (' ' || to_char(slot1_from, 'DD.MM') || coalesce(' ' || slot1_months || ' мес', ''));
        UPDATE sales.accounts SET slot2_client = left(slot2_client, length(slot2_client) - length(' ' || to_char(slot2_from, 'DD.MM') || coalesce(' ' || slot2_months || ' мес', '')))
            WHERE sheet_row IS NOT NULL AND slot2_from IS NOT NULL AND slot2_client LIKE '%' || (' ' || to_char(slot2_from, 'DD.MM') || coalesce(' ' || slot2_months || ' мес', ''));
        UPDATE sales.accounts SET slot3_client = left(slot3_client, length(slot3_client) - length(' ' || to_char(slot3_from, 'DD.MM') || coalesce(' ' || slot3_months || ' мес', '')))
            WHERE sheet_row IS NOT NULL AND slot3_from IS NOT NULL AND slot3_client LIKE '%' || (' ' || to_char(slot3_from, 'DD.MM') || coalesce(' ' || slot3_months || ' мес', ''));
        INSERT INTO sales.settings (key, value, updated_by) VALUES ('slots_split_2010', 'done', 'schema');
    END IF;
END $do$;
-- места Димана — разово отмечаем основанием «диман» (06.12); дальше Макс ставит основание сам
DO $do$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM sales.settings WHERE key = 'basis_diman_0612') THEN
        UPDATE sales.accounts SET slot1_basis = 'диман' WHERE slot1_basis IS NULL AND slot1_client ~* '""" + DIMAN + """';
        UPDATE sales.accounts SET slot2_basis = 'диман' WHERE slot2_basis IS NULL AND slot2_client ~* '""" + DIMAN + """';
        UPDATE sales.accounts SET slot3_basis = 'диман' WHERE slot3_basis IS NULL AND slot3_client ~* '""" + DIMAN + """';
        INSERT INTO sales.settings (key, value, updated_by) VALUES ('basis_diman_0612', 'done', 'schema');
    END IF;
END $do$;
"""

# Кому какая учётка выдана — один реестр (порядок полей от заказчика, 08.10: имя, последний чат, логин, пароль,
# резервная почта, срок, когда подключили, остальное). source: склад — выдал бот со склада; вручную — заказ бота,
# учётку дал Макс (разбор его сообщения); история — покупки по шаблонам Макса (до бота и мимо бота).
# Консоль из истории — часто без логина: клиенту давали код, а не пароль. Зависит от gateway, crm.purchases
# (их создают другие сервисы) — создаётся, когда они уже есть; добавлен и в SCHEMA разбора покупок.
ISSUED_VIEW = """
DO $do$ BEGIN
IF to_regclass('gateway.messages') IS NOT NULL AND to_regclass('crm.customers') IS NOT NULL AND EXISTS (
   SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('crm.purchases') AND attname = 'recovery_email'
   AND NOT attisdropped) AND to_regclass('sales.orders') IS NOT NULL
   AND to_regclass('gateway.ignored') IS NOT NULL THEN
DROP VIEW IF EXISTS sales.issued;
CREATE VIEW sales.issued AS
WITH x AS (
    SELECT o.client_id, o.chat_id, coalesce(a.login, a.email) AS login, a.password, a.recovery_email, o.expires_at,
           coalesce(o.connected_at, o.paid_at) AS connected_at, 'склад' AS source, o.product, o.months,
           o.issued_months, o.slot, o.amount, o.discount, o.bank, o.id AS order_id, NULL::bigint AS purchase_id,
           a.id AS stock_id, a.status AS account_status, a.expires_at AS account_expires_at
    FROM sales.orders o JOIN sales.accounts a ON a.id = o.stock_id WHERE o.status = 'paid'
    UNION ALL
    SELECT p.client_id, p.chat_id, p.login, p.password, p.recovery_email, p.expires_at, p.paid_at,
           CASE p.source WHEN 'order' THEN 'вручную' ELSE 'история' END, p.product, p.months, NULL, NULL,
           o.amount, o.discount, o.bank, o.id, p.id, NULL, NULL, NULL
    FROM crm.purchases p
    LEFT JOIN sales.orders o ON p.source = 'order' AND o.chat_id = p.chat_id AND o.status = 'paid'
                            AND o.paid_at = p.paid_at
    WHERE coalesce(p.product, '?') NOT IN ('none', 'other') AND o.stock_id IS NULL   -- со склада — выше
      AND NOT EXISTS (SELECT 1 FROM gateway.ignored i WHERE i.client_id = p.client_id)
), last_chat AS (
    SELECT DISTINCT ON (g.client_id) g.client_id, g.id
    FROM gateway.chats g JOIN LATERAL (SELECT max(created_at) AS at FROM gateway.messages m WHERE m.chat_id = g.id) l
         ON true
    WHERE g.client_id IS NOT NULL ORDER BY g.client_id, l.at DESC NULLS LAST
)
SELECT coalesce(cu.name, ch.client_name) AS client_name,
       'https://www.avito.ru/profile/messenger/channel/' || coalesce(lc.id, x.chat_id) AS last_chat_url,
       x.login, x.password, x.recovery_email, x.expires_at, x.connected_at,
       x.source, x.product, x.months, x.issued_months, x.slot, x.amount, x.discount, x.bank, x.order_id,
       x.purchase_id, x.stock_id, x.account_status, x.account_expires_at, x.client_id, x.chat_id AS purchase_chat_id
FROM x
LEFT JOIN crm.customers cu ON cu.avito_user_id = x.client_id
LEFT JOIN gateway.chats ch ON ch.id = x.chat_id
LEFT JOIN last_chat lc ON lc.client_id = x.client_id;
END IF;
END $do$;
"""
SCHEMA += ISSUED_VIEW

# Таблица для владельца (NocoDB, только на сервере): роль sheet создаёт scripts/sheet_setup.sh. Видит и правит только
# склад учёток; реестр sales.issued из таблицы убран (15.10: вид, править нечего).
SHEET_GRANTS = """
DO $do$ BEGIN
IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sheet') THEN
    GRANT USAGE ON SCHEMA sales TO sheet;
    -- с 20.10 без ограничений по колонкам: расчётные (срок, «Свободно», status) триггер всё равно перезапишет
    GRANT SELECT, INSERT, UPDATE, DELETE ON sales.accounts TO sheet;
    GRANT USAGE ON SEQUENCE sales.accounts_id_seq TO sheet;
    IF to_regclass('sales.issued') IS NOT NULL THEN
        REVOKE SELECT ON sales.issued FROM sheet;
    END IF;
END IF;
END $do$;
"""
SCHEMA += "" if NS else SHEET_GRANTS + """
ALTER TABLE sales.banks ADD COLUMN IF NOT EXISTS phone text;
ALTER TABLE sales.banks ADD COLUMN IF NOT EXISTS recipient text;
ALTER TABLE sales.banks ADD COLUMN IF NOT EXISTS updated_by text;
ALTER TABLE sales.banks ADD COLUMN IF NOT EXISTS updated_at timestamptz;
"""

ROUNDS = int(env("PAY_ROUNDS", "4"))   # кругов по банкам в сутки; дальше — предупреждение в VK
# Автовыдача аккаунта со склада после оплаты; выключена — после оплаты владелец подключает клиента сам.
# Переключается в VK «🤖 Автовыдача» (sales.settings auto_issue), пока не нажимали — SALES_AUTO_ISSUE.
AUTO_ISSUE = env("SALES_AUTO_ISSUE") == "1"
# Реквизиты не заданы (PAY_PHONE / PAY_RECIPIENT) — заказ не оформляем, оплату ведёт владелец (алерт в VK)
PAY_READY = bool(env("PAY_PHONE") and env("PAY_RECIPIENT"))   # .env; реквизиты банков из VK — pay_ready()
BANK_REQ: dict[str, tuple[str, str]] = {}   # банк → (номер, получатель) из sales.banks; обновляет load_banks
OPEN = ("awaiting", "checking")

# Оплата на ИП — СБП через шлюз Альфа-Банка (shared/alfa.py). Способ оплаты выбирает владелец в VK
# (sales.settings pay_mode): mix — по правилу pay_method, ip — всё на ИП, card — всё на карты (по умолчанию).
# Тестовые клиенты/чаты — всегда ИП на ALFA_TEST_AMOUNT ₽
ALFA_READY = bool(env("ALFA_USER") and env("ALFA_PASSWORD"))
# Platega (shared/platega.py, 25.11) — режим «⚡ Только Platega»: ссылка СБП QR, оплату тоже видит бот.
# В заказе — тот же method 'ip' (оплата по ссылке, проверка автоматически), шлюз — pay_gate
PLATEGA_READY = bool(env("PLATEGA_MERCHANT_ID") and env("PLATEGA_SECRET"))
ALFA_TEST_CLIENTS = {int(x) for x in env_list("ALFA_TEST_CLIENTS") if x.isdigit()}
ALFA_TEST_CHATS = set(env_list("ALFA_TEST_CHATS"))   # то же по чату Avito (u2i-…)
ALFA_TEST_AMOUNT = int(env("ALFA_TEST_AMOUNT") or 10)
IP_MONTHS = 6                    # до 6 мес — на ИП, от 8 мес — на карты (решение 09.10; 7 мес в прайсе нет)
IP_BANK = "СБП (ИП)"             # в sales.orders.bank для заказов на ИП
PLATEGA_BANK = "СБП (Platega)"   # … и для заказов через Platega
GATES = {"alfa": "шлюз Альфа-Банка", "platega": "Platega"}
IP_TTL = timedelta(hours=24)     # жизнь заказа и ссылки в шлюзе


PAY_MODES = {
    "mix": ("🔀 Микс", f"сроки до {IP_MONTHS} мес — по ссылке СБП на ИП (бот сам видит оплату и выдаёт учётку, "
                      f"хоть ночью), от 8 мес — на карты по кругу банков; после {ROUNDS} кругов по картам за день — "
                      "тоже на ИП"),
    "ip": ("🏦 Только ИП", "все сроки — по ссылке СБП на ИП, бот сам видит оплату и выдаёт учётку, хоть ночью"),
    "platega": ("⚡ Только Platega", "все сроки — по ссылке СБП (QR) через Platega, бот сам видит оплату и выдаёт "
                                    "учётку, хоть ночью"),
    "card": ("💳 Только карты", "все оплаты — переводом на карту по кругу банков, поступление подтверждает "
                               "владелец кнопкой «✅ Оплата пришла»"),
}


def gate(mode: str) -> str:
    """Чей шлюз даёт ссылку СБП в этом режиме: «⚡ Только Platega» — platega, остальные — alfa."""
    return "platega" if mode == "platega" else "alfa"


def gate_ready(name: str) -> bool:
    return PLATEGA_READY if name == "platega" else ALFA_READY


def ip_mode(client_id: int | None, chat_id: str, mode: str) -> str | None:
    """Как принимать оплату по ссылке СБП: live — по правилу (микс), only — всё по ссылке (ИП или Platega),
    test — тестовый клиент/чат (всегда ссылка, тестовая сумма), None — только карты (или не задан доступ к шлюзу)."""
    if not gate_ready(gate(mode)):
        return None
    if client_id in ALFA_TEST_CLIENTS or chat_id in ALFA_TEST_CHATS:
        return "test"
    return {"mix": "live", "ip": "only", "platega": "only"}.get(mode)


async def pay_mode(db) -> str:
    mode = await db.fetchval("SELECT value FROM sales.settings WHERE key='pay_mode'")
    return mode if mode in PAY_MODES else "card"


async def set_pay_mode(db, mode: str, who: str) -> None:
    await db.execute("INSERT INTO sales.settings (key, value, updated_by) VALUES ('pay_mode', $1, $2) "
                     "ON CONFLICT (key) DO UPDATE SET value=$1, updated_by=$2, updated_at=now()", mode, who)


ISSUE_MODES = {   # 23.10: creds — консоли тоже логин и пароль, self — вход по коду делает владелец, off — выдаёт он
    "creds": ("✅ ВКЛ — логин и пароль", "бот сам выдаёт учётку из таблицы и отправляет клиенту почту, пароль, "
                                       "резервную почту, шаги входа и инструкцию его места; Вам ничего не приходит "
                                       "(сколько выдано — в утренней сводке), только если что-то не так"),
    "self": ("✅ ВКЛ — подключаете сами", "бот сам выдаёт учётку из таблицы, клиенту — шаги для кода; когда он "
                                         "пришлёт код, Вы входите этой учёткой и жмёте «📨 Отправить инструкцию»"),
    "off": ("⛔ ВЫКЛ", "бот пишет клиенту «оплату получили», учётку выдаёте Вы (или «🔑 Выдать учётку»)"),
}


async def auto_issue(db) -> str:
    """Режим автовыдачи: creds | self | off (ISSUE_MODES); «1»/«0» — записи до 23.10."""
    mode = await db.fetchval("SELECT value FROM sales.settings WHERE key='auto_issue'")
    mode = {"1": "self", "0": "off"}.get(mode, mode)
    return mode if mode in ISSUE_MODES else "self" if AUTO_ISSUE else "off"


async def set_auto_issue(db, mode: str, who: str) -> None:
    await db.execute("INSERT INTO sales.settings (key, value, updated_by) VALUES ('auto_issue', $1, $2) "
                     "ON CONFLICT (key) DO UPDATE SET value=$1, updated_by=$2, updated_at=now()", mode, who)


def auto_issue_text(mode: str) -> str:
    lines = [f"🤖 Автовыдача сейчас: {ISSUE_MODES[mode][0]}", "", "После оплаты (кнопка «✅ Оплата пришла» или оплата "
             "по ссылке СБП на ИП):"]
    lines += [f"{'▶️' if m == mode else '▫️'} {name} — {about}." for m, (name, about) in ISSUE_MODES.items()]
    lines.append("\nНа ПК клиент всегда получает почту и пароль. «🔑 Выдать учётку» в режиме «логин и пароль» тоже "
                 "отправляет консольному клиенту почту и пароль, в остальных — шаги для кода и инструкцию места.")
    return "\n".join(lines)


def shown_modes(mode: str) -> dict:
    """Режимы для кнопок VK: без ключей Platega её режима не показываем (у магазина её нет), если он не выбран."""
    return {m: v for m, v in PAY_MODES.items() if m != "platega" or PLATEGA_READY or mode == "platega"}


def pay_mode_text(mode: str) -> str:
    lines = [f"💳 Способ оплаты сейчас: {PAY_MODES[mode][0]}", ""]
    lines += [f"{'✅' if m == mode else '▫️'} {name} — {about}." for m, (name, about) in shown_modes(mode).items()]
    if not ALFA_READY:
        lines.append("\n⚠️ Логин и пароль Альфа-Банка не заданы — оплата на ИП не работает, только карты.")
    if not PLATEGA_READY and mode == "platega":
        lines.append("\n⚠️ Ключи Platega не заданы (PLATEGA_MERCHANT_ID / PLATEGA_SECRET) — режим Platega не работает.")
    lines.append("\nУже выданные ссылки СБП бот проверяет при любом режиме.")
    return "\n".join(lines)


def pay_method(months: int, cards_today: int, limit: int, ip: str | None) -> str:
    """live (микс): ip — сроки до 6 мес; от 8 мес — card, пока за сутки не прошли ROUNDS кругов по банкам, дальше
    тоже ip. only/test — всегда ip, None — всегда card."""
    if ip in ("only", "test") or (ip == "live" and (months <= IP_MONTHS or cards_today >= limit)):
        return "ip"
    return "card"


def next_bank(banks: list[str], last: str | None) -> str:
    """Следующий банк после последнего выданного; после конца списка — снова с начала."""
    if last not in banks:
        return banks[0]
    return banks[(banks.index(last) + 1) % len(banks)]


DISCOUNT = 100   # скидка за отзыв: новым клиентам, доп. аккаунт и ПК (не личный аккаунт)


def valid_amount(price: int | None, amount: int, new: bool) -> bool:
    """Цена из прайса; новому клиенту — минус до 100 ₽ за отзыв."""
    return price is not None and (amount == price or (new and price - DISCOUNT <= amount < price))


def order_amount(price: int, product: str, new: bool) -> int:
    """Сумма счёта: новому клиенту скидка за отзыв сразу (решение 07.10), не только по просьбе."""
    return price - DISCOUNT if new and product not in NO_DISCOUNT else price


def bank_req(bank: str) -> tuple[str, str]:
    """Номер и получатель для перевода в этот банк: свои из VK, иначе общие из .env."""
    phone, recipient = BANK_REQ.get(bank) or ("", "")
    return phone or env("PAY_PHONE"), recipient or env("PAY_RECIPIENT")


def pay_ready() -> bool:
    return PAY_READY or bool(BANK_REQ) and all(p and r for p, r in BANK_REQ.values())


async def load_banks(db) -> list:
    """Включённые банки по порядку; заодно обновляет BANK_REQ (реквизиты мог поменять owner-bot)."""
    rows = await db.fetch("SELECT * FROM sales.banks WHERE active ORDER BY sort, name")
    BANK_REQ.clear()
    BANK_REQ.update({r["name"]: (r.get("phone") or "", r.get("recipient") or "") for r in map(dict, rows)})
    return rows


def requisites(bank: str, amount: int, discounted: bool = False) -> str:
    phone, recipient = bank_req(bank)
    return (f"Номер: {phone}\nПолучатель: {recipient}\n"
            f"Сумма: {amount} ₽{' (со скидкой за отзыв)' if discounted else ''}\nБанк: {bank}")


# ---------- реквизиты карт из VK (18.11, Макс: карты отлетают — менять банк и номер самому) ----------
REQ_PHONE = re.compile(r"(?<![\d+])(\+?\s*[78][\s()\-]*(?:\d[\s()\-]*){9}\d)(?!\d)")


def bank_lines(rows) -> str:
    """Список для правки: «Банк | номер | получатель», по одному банку в строке."""
    return "\n".join(f"{r['name']} | {bank_req(r['name'])[0] or '—'} | {bank_req(r['name'])[1] or '—'}" for r in rows)


def parse_banks(text: str) -> tuple[list[tuple[str, str, str]], list[str]]:
    """«Банк | номер | получатель» по строкам (разделитель | ; — или просто пробелы вокруг номера) →
    ([(банк, номер, получатель)], ошибки)."""
    out, errors, seen = [], [], set()
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = REQ_PHONE.search(line)
        if not m:
            errors.append(f"«{line}» — не нашёл номер телефона (+7… или 8…)")
            continue
        clean = lambda x: re.sub(r"^[\s|;:,—–-]+|[\s|;:,—–-]+$", "", x)
        bank, recipient = clean(line[:m.start()]), clean(line[m.end():])
        digits = re.sub(r"\D", "", m.group(1))
        phone = "+7" + digits[1:]
        if not bank or not recipient:
            errors.append(f"«{line}» — нужно: банк | номер | получатель")
            continue
        if bank.lower() in seen:
            errors.append(f"«{line}» — банк {bank} уже есть выше")
            continue
        seen.add(bank.lower())
        out.append((bank, phone, recipient))
    return out, errors


def describe_banks(new: list[tuple[str, str, str]], old_rows) -> str:
    old = {r["name"].lower(): r["name"] for r in old_rows}
    lines = [f"{i}. {b} | {p} | {r}" for i, (b, p, r) in enumerate(new, 1)]
    off = [name for key, name in old.items() if key not in {b.lower() for b, _, _ in new}]
    return "\n".join(lines) + (f"\n\nВыключатся (бот перестанет их давать): {', '.join(off)}" if off else "")


async def set_banks(db, new: list[tuple[str, str, str]], who: str) -> None:
    """Список из VK: эти банки — по кругу в этом порядке со своими реквизитами, остальные выключены."""
    async with db.acquire() as con, con.transaction():
        await con.execute("SELECT pg_advisory_xact_lock(hashtext('sales.bank'))")   # не посреди выдачи реквизитов
        names = {r["name"].lower(): r["name"] for r in await con.fetch("SELECT name FROM sales.banks")}
        keep = []
        for i, (bank, phone, recipient) in enumerate(new, 1):
            name = names.get(bank.lower(), bank)   # «альфа-банк» — тот же Альфа-Банк, круг и история заказов те же
            keep.append(name)
            await con.execute(
                "INSERT INTO sales.banks (name, sort, active, phone, recipient, updated_by, updated_at) "
                "VALUES ($1,$2,true,$3,$4,$5,now()) ON CONFLICT (name) DO UPDATE SET sort=$2, active=true, phone=$3, "
                "recipient=$4, updated_by=$5, updated_at=now()", name, i, phone, recipient, who)
        await con.execute("UPDATE sales.banks SET active=false, updated_by=$2, updated_at=now() "
                          "WHERE active AND NOT (name = ANY($1::text[]))", keep, who)
    await load_banks(db)


def pay_text(order) -> str:
    """Как оплатить заказ: на ИП — ссылка СБП (текстом, для копирования), на карту — реквизиты."""
    if order["method"] != "ip":
        return requisites(order["bank"], order["amount"], order["discount"] > 0)
    return (f"Оплата по СБП — откройте ссылку на телефоне и выберите свой банк:\n{order['pay_url']}\n"
            f"Сумма: {order['amount']} ₽{' (со скидкой за отзыв)' if order['discount'] > 0 else ''}")


PAY_AFTER = {"card": "Как оплатите — пришлите, пожалуйста, скрин 🙏",
             "ip": "Оплата проверится автоматически — доступ пришлю сразу после неё 🙏"}
# Макс 25.11: «люди покупали подписку, а консоль древняя — 360, и только в ходе подключения понимали, что не подходит» —
# перед оплатой консоли (и личного аккаунта) — строка, на каких консолях работает. В pay_text её нет: по pay_text
# код узнаёт, что реквизиты уже отправлены
CONSOLE_NOTE = "Подписка работает на Xbox One и Xbox Series S|X — на Xbox 360 не работает."


def pay_after(order) -> str:
    """Что после реквизитов: на консоль — строка о консолях, потом «пришлите скрин» / «проверится автоматически»."""
    tail = PAY_AFTER[order["method"]]
    return tail if order["product"] in ("pc", "ps") else f"{CONSOLE_NOTE}\n\n{tail}"
# У qr.nspk.ru сертификат Минцифры: Chrome, Safari и многие телефоны пишут «подключение не защищено… сайт может
# имитировать qr.nspk.ru» (02.12, Макс: «часто ссылки на оплату не открываются»). Яндекс Браузер этому сертификату доверяет
PAY_ASK = "Подскажите, всё ли в порядке с оплатой? Если ссылка не открывается — напишите, пришлю ещё раз 🙏"
PAY_ASK2 = "Получилось открыть ссылку и оплатить? Если нет — пришлю реквизиты для перевода 🙏"


def relink_text(order) -> str:
    """Ссылка СБП второй раз — с подсказкой, как открыть."""
    return ("Отправляю ссылку ещё раз. Если браузер пишет «подключение не защищено» или страница не открывается — "
            "скопируйте ссылку и откройте её в Яндекс Браузере: он открывает страницу СБП без ошибки.\n\n"
            f"{pay_text(order)}\n\nНе получится — напишите, пришлю реквизиты для перевода.")


def card_text(order) -> str:
    """Ссылка не открылась и второй раз — реквизиты карты (02.12, Леонид: «если опять нет, то реквизиты карты»)."""
    return f"Тогда можно оплатить переводом по реквизитам:\n\n{pay_text(order)}\n\n{PAY_AFTER['card']}"


PAY_CHECKING = "Спасибо! Проверяю поступление, минуту 🙏"
PAY_RECHECK = "Проверяю ещё раз — как только оплата поступит, сразу напишу 🙏"   # «я же оплатил!» — не тишина


# Просьба об отзыве — в конце инструкции после подключения; за скидку напоминаем, размер не называем (07.10)
REVIEW_HOW = "Отзыв можно оставить в нашем профиле → «Отзывы» → «Оставить отзыв»."
REVIEW_ASK = f"Если всё получилось — будем очень благодарны за отзыв 🙏 {REVIEW_HOW}"
REVIEW_ASK_DISCOUNT = f"Если всё получилось — оставьте, пожалуйста, отзыв 🙏 Скидку мы сделали как раз за него. {REVIEW_HOW}"


def review_ask(discounted: bool) -> str:
    return REVIEW_ASK_DISCOUNT if discounted else REVIEW_ASK


PAY_NOT_FOUND = ("Пока не вижу Вашего перевода 🙏 Проверьте, пожалуйста, реквизиты и прошла ли оплата:\n\n{req}\n\n"
                 "Если всё верно — пришлите, пожалуйста, скрин или чек, ещё раз проверю.")
PAID = "Оплату получили, спасибо! 🙏"
# Шаблон Макса после оплаты (консоль): клиент присылает код, Макс входит выданным аккаунтом
CONSOLE_STEPS = ("1) Нажмите кнопку Xbox на джойстике и ведите вправо до конца\n"
                 "2) Нажмите: Добавить или сменить → Добавить новое\n"
                 "3) Нажмите «Использовать другое устройство» — там будет код, напишите его в чат и ожидайте")
SLOTS = {"console": 2}   # клиентов на одну учётку (остальные типы — по одному); «ПК» на консольной — вне счёта
TZ = timezone(timedelta(hours=int(env("OWNER_UTC_OFFSET", "3"))))   # дата посадки на место — по Москве
CHAT_URL = "https://www.avito.ru/profile/messenger/channel/"
# Инструкции заказчика после входа владельца по коду: первому клиенту на учётке (делает её домашней) и второму
INSTR_FIRST = """далее
пишите любой тег и жмете далее
нет спасибо
далее
далее
Без ограничений
пропустить
сделать домашней
далее
далее
у меня нет
4. Выходим из моего аккаунта
 • Нажмите кнопку Xbox → Профиль и система → Выйти.
 • ❗ Не удаляйте аккаунт.

5. Входим в свой аккаунт
 • Подписка и онлайн уже активны.
 • Проверьте наличие игр в полной библиотеке!"""
INSTR_SECOND = """далее
спасибо не надо
без ограничений
пропустить
не изменять
у меня нет
3️⃣ Переключаемся на свой аккаунт
 • Сразу после входа нажмите кнопку Xbox → Профиль и система → выберите свой аккаунт.
 • Проверьте наличие игр в Полной библиотеке 🎮

4️⃣ Использование
 • При каждом включении консоли сначала заходите в мой аккаунт.
 • Сразу переключайтесь на свой аккаунт и играйте."""


def instruction(slot: int | None, discounted: bool = False) -> str:
    # Первоначальная настройка независима от места. Пустые места не доказывают, что аккаунт новый.
    setup = ("Если появится создание игрового тега — напишите любой тег и нажмите «Далее». "
             "На дополнительных экранах нажимайте «Далее», «Нет, спасибо». "
             "Если этих экранов нет, переходите к шагам ниже.\n\n")
    first_short = ("далее\nспасибо не надо\nбез ограничений\nпропустить\nсделать домашней\nу меня нет\n"
                   + "4. Выходим" + INSTR_FIRST.split("4. Выходим", 1)[1])
    second = INSTR_SECOND.replace("не изменять", "не изменять (если вместо этого есть «Возможно позднее» — выберите его)")
    return setup + (second if slot and slot > 1 else first_short) + "\n\n" + review_ask(discounted)


NAMES = {"console": "консоль", "pc": "ПК", "personal": "личный аккаунт", "ps": "PS Plus"}
NO_STOCK = {"personal"}   # подписку на аккаунт клиента подключает владелец сам, склад не нужен
NO_DISCOUNT = {"personal"}   # скидка за отзыв — только доп. аккаунт и ПК, на личный аккаунт её нет
PERSONAL_PAID = f"{PAID} Сейчас подключим подписку на Ваш аккаунт — напишем Вам здесь."


def issue_messages(product: str, stock: dict | None, discounted: bool = False, creds: bool = False,
                   slot: int | None = None) -> list[str]:
    """Сообщения клиенту после подтверждения оплаты, по порядку. creds — консоли тоже данные учётки (23.10).
    С данными — три отдельных (владелец 04.11): Avito не пропускал одно длинное, где почты рядом с шагами
    («❌ Сообщение не отправлено» — все три выдачи утра 04.11), а потом не пропускал те же данные и от владельца.
    «Оплату получили» → только логин и пароль, как владелец шлёт сам («без резервной и без слова почта»; ПК — и
    резервная: её спрашивает вход в Microsoft Store) → инструкция места или вход на ПК и просьба об отзыве."""
    if product in NO_STOCK:
        return [PERSONAL_PAID]
    if not stock:
        return [f"{PAID} Сейчас подготовлю доступ, пару минут."]
    if product == "console" and not creds:
        return [f"{PAID}\n\n{CONSOLE_STEPS}"]
    data = [f"Логин: {stock['email'] or stock['login']}", f"Пароль: {stock['password']}"]
    if product != "console" and stock.get("recovery_email"):
        data.append(f"Резервная почта: {stock['recovery_email']}")
    steps = (CREDS_SECOND if slot and slot > 1 else CREDS_FIRST) if product == "console" else PC_STEPS
    return [PAID, "\n".join(data), f"{steps}\n\n{review_ask(discounted)}"]


# Консоль, режим «логин и пароль»: клиент входит сам по логину и паролю — инструкции владельца 04.11 по месту
# (вход по коду и «📨» — по-прежнему instruction, решение Леонида 04.11)
# Код подтверждения с почты (02.12, Леонид: «Да, делай»): клиент пишет «код» — так почта кодов понимает, кто из
# клиентов учётки сейчас входит (services/mailin: код — писавшему за 30 мин)
CODE_STEP = ("Если попросит подтвердить вход — напишите сюда «код» и выберите отправку кода на почту. "
             "Код придёт в этот чат за 1–2 минуты.")
CREDS_LOGIN = """1. Нажмите кнопку Xbox на джойстике и ведите вправо до конца
2. Нажимаете: Добавить или сменить → Добавить новое
3. Вводите логин и пароль от аккаунта.
 • """ + CODE_STEP + """
 • Дальше по инструкции:"""
CREDS_FIRST = CREDS_LOGIN + """
далее
пишите любой тег и жмёте далее
нет спасибо
далее
далее
без ограничений
пропустить
сделать домашней
далее
далее
у меня нет
4. Выходим из моего аккаунта
 • Нажмите кнопку Xbox → Профиль и система → Выйти.
 • ❗ Не удаляйте аккаунт.
5. Входим в свой аккаунт
 • Подписка и онлайн уже активны.
 • Проверьте наличие игр в полной библиотеке!"""
CREDS_SECOND = CREDS_LOGIN + """
далее
спасибо не надо
без ограничений
пропустить
не изменять (или «возможно позднее»)
у меня нет
4. Переключаемся на свой аккаунт
 • Сразу после входа нажмите кнопку Xbox → Профиль и система → Добавить или сменить → выберите свой аккаунт.
 • Проверьте наличие игр в Полной библиотеке 🎮
5. Использование
 • При каждом включении консоли сначала заходите в мой аккаунт.
 • Сразу переключайтесь на свой аккаунт и играйте."""


# Аренда учётки на ПК — как войти (текст согласован с заказчиком 07.10)
PC_STEPS = """Как войти:
1) Сначала войдите в Microsoft Store с этой почтой.
2) После ввода почты Microsoft предложит подтвердить вход по почте — ниже будет кнопка «Использовать пароль». Нажмите её и введите пароль.
3) Если попросит подтвердить почту — введите резервную почту (она выше).
4) Если придёт запрос кода безопасности — напишите сюда «код» и выберите отправку кода на резервную почту. Код придёт в этот чат за 1–2 минуты.
5) Затем войдите в приложение Xbox тем же аккаунтом."""


async def last_paid(db, chat_id: str, days: int = 7):
    """Свежий оплаченный заказ чата с выданной учёткой — чтобы бот понимал, что клиент уже на этапе входа."""
    return await db.fetchrow(
        "SELECT o.*, a.email, a.password, a.recovery_email, a.months AS acc_months FROM sales.orders o "
        "LEFT JOIN sales.accounts a ON a.id = o.stock_id WHERE o.chat_id=$1 AND o.status='paid' "
        "AND o.paid_at > now() - make_interval(days => $2) ORDER BY o.id DESC LIMIT 1", chat_id, days)


MAIL_DOMAIN = env("MAIL_DOMAIN", "codes.podpiskatut.store").lower()


async def mail_code_account(db, chat_id: str):
    """Учётка клиента этого чата, коды которой приходят на нашу почту (резервная — @MAIL_DOMAIN): последний оплаченный
    заказ бота или место в таблице со ссылкой на этот чат. Нет — None (код передаёт владелец, как раньше)."""
    return await db.fetchrow(
        "SELECT a.id, a.product FROM sales.accounts a WHERE lower(btrim(a.recovery_email)) LIKE '%@' || $2 AND ("
        "a.id = (SELECT o.stock_id FROM sales.orders o WHERE o.chat_id=$1 AND o.status='paid' AND o.stock_id IS NOT NULL "
        "ORDER BY o.id DESC LIMIT 1) OR concat_ws(' ', a.slot1_chat, a.slot2_chat, a.slot1_client, a.slot2_client, "
        "a.slot3_client) LIKE '%' || $1 || '%') ORDER BY a.issued_at DESC NULLS LAST, a.id DESC LIMIT 1",
        chat_id, MAIL_DOMAIN)


def add_months(at: datetime, months: int) -> datetime:
    m = at.month - 1 + months
    y, m = at.year + m // 12, m % 12 + 1
    for day in range(at.day, 27, -1):  # 31 января + 1 мес → 28/29 февраля
        try:
            return at.replace(year=y, month=m, day=day)
        except ValueError:
            continue
    return at.replace(year=y, month=m)   # день ≤ 27 есть в любом месяце


def day_start(now: datetime, tz) -> datetime:
    local = now.astimezone(tz)
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


async def open_order(db, chat_id: str):
    return await db.fetchrow("SELECT * FROM sales.orders WHERE chat_id=$1 AND status = ANY($2::text[]) "
                             "ORDER BY id DESC LIMIT 1", chat_id, list(OPEN))


# Для авитологов (30.11): у покупки — магазин, номер и название объявления, сумма и способ оплаты. Колонки добавляет
# purchases.SCHEMA (broadcast); пока их нет — ad_fill только пишет в лог. chat_id — только этот чат.
# Способы — как просил Леонид 30.11: «переводы, ИП, крипта (платега)»; сумма — «реквизиты всегда есть: если не бот
# прислал, он (владелец) сделал это сам — проанализируй чаты»: оплаченный заказ бота, иначе последние реквизиты в чате.
AD_COLS = """
ALTER TABLE crm.purchases ADD COLUMN IF NOT EXISTS shop text;          -- магазин (STORE_NAME копии)
ALTER TABLE crm.purchases ADD COLUMN IF NOT EXISTS item_id bigint;     -- номер объявления Avito
ALTER TABLE crm.purchases ADD COLUMN IF NOT EXISTS item_title text;
ALTER TABLE crm.purchases ADD COLUMN IF NOT EXISTS amount int;         -- ₽: заказ бота или реквизиты в чате
ALTER TABLE crm.purchases ADD COLUMN IF NOT EXISTS pay text;           -- PAY_TYPES
ALTER TABLE crm.purchases ADD COLUMN IF NOT EXISTS pay_src text;       -- откуда сумма и способ (для проверки)
"""
PAY_TYPES = ("Перевод", "ИП", "Крипта (Platega)", "Не найдено")
PAY_FOUND = list(PAY_TYPES[:3])
PAY_CASE = ("CASE WHEN o.method='ip' AND o.pay_gate='platega' THEN 'Крипта (Platega)' WHEN o.method='ip' THEN 'ИП' "
            "ELSE 'Перевод' END")
AD_FILL = (
    """UPDATE crm.purchases p SET shop=$1, item_id=c.item_id, item_title=c.item_title FROM gateway.chats c
       WHERE c.id=p.chat_id AND ($2::text IS NULL OR p.chat_id=$2)
         AND (p.shop IS DISTINCT FROM $1 OR p.item_id IS DISTINCT FROM c.item_id
              OR p.item_title IS DISTINCT FROM c.item_title)""",
    # оплаченный заказ бота ±1 день; «вручную» (учётку выдали кнопкой VK, сумма в заказе — по прайсу) — по чату
    f"""UPDATE crm.purchases p SET amount=m.amount, pay=m.pay, pay_src=m.src FROM (
          SELECT DISTINCT ON (p2.id) p2.id, o.amount, {PAY_CASE} AS pay, 'заказ бота №' || o.id AS src
          FROM crm.purchases p2 JOIN sales.orders o ON o.chat_id=p2.chat_id AND o.status='paid' AND NOT o.test
           AND o.bank <> 'вручную' AND o.paid_at BETWEEN p2.paid_at - interval '1 day' AND p2.paid_at + interval '1 day'
          WHERE (p2.pay IS NULL OR NOT (p2.pay = ANY($3::text[]))) AND ($2::text IS NULL OR p2.chat_id=$2)
          ORDER BY p2.id, abs(extract(epoch FROM o.paid_at - p2.paid_at))) m
       WHERE p.id=m.id AND $1::text IS NOT NULL""",
)
REQ_WINDOW = timedelta(days=7)   # реквизиты ищем не раньше 7 дней до оплаты и не раньше прошлой покупки в чате
REQ_MARK = re.compile(r"(?i)максим\s+и\b|номер\s+(тот\s+же|те\s+же)|банк\s+друг|переводом|на\s+карту|"
                      r"usdt|trc-?20|bybit|байбит|binance|крипт|platega|qr\.nspk")
CRYPTO = re.compile(r"(?i)usdt|trc-?20|erc-?20|bybit|байбит|binance|крипт|tether|platega")
CARD_NO = re.compile(r"(?<!\d)(?:\d{4}[ \-]?){3}\d{4}(?!\d)")
PHONE_10 = re.compile(r"(?<!\d)9\d{9}(?!\d)")   # «9995172739» — номер без 8
MONEY = re.compile(r"(?<![\d.,])(\d{1,3}(?:[ \u00a0]\d{3})+|\d{3,6})(?![\d.,])")
PRICE_FOR = re.compile(r"(?i)(?:\bза|сумма|итого|к\s+оплате)\s*[:\-]?\s*(\d[\d \u00a0]{2,7})")   # «14 мес за 4990»
URL = re.compile(r"https?://\S+")
PRICE_ONLY = re.compile(r"(?i)^\s*(?:сумма|итого|к\s+оплате|за)?\s*[:\-]?\s*\d[\d \u00a0]{2,7}\s*(?:₽|р\.?|руб\.?)?\s*$")


def money(text: str) -> int | None:
    """Сумма из текста реквизитов: без телефона и номера карты, первое число от 100 до 300 000 ₽."""
    t = PHONE_10.sub(" ", CARD_NO.sub(" ", REQ_PHONE.sub(" ", URL.sub(" ", text or ""))))   # «qr.nspk.ru/AS20005…»
    for m in MONEY.finditer(t):
        n = int(re.sub(r"\D", "", m.group(1)))
        if 100 <= n <= 300_000:
            return n
    return None


def is_requisites(text: str) -> bool:
    return bool(REQ_PHONE.search(text or "") or PHONE_10.search(text or "") or CARD_NO.search(text or "")
                or REQ_MARK.search(text or ""))


def order_pay(order) -> str:
    if order["method"] == "ip":
        return "Крипта (Platega)" if order.get("pay_gate") == "platega" else "ИП"
    return "Перевод"


BOT_REQ = re.compile(r"(?i)сумма:\s*(\d[\d \u00a0]{2,8})\s*₽")   # текст sales.pay_text / requisites


def pay_from_chat(msgs: list, orders: list, list_price: int | None = None) -> tuple[int | None, str, str]:
    """Сумма, способ и источник по переписке до оплаты: msgs — (origin, text, created_at) по времени, orders — заказы
    бота этого отрезка (dict: id, amount, method, pay_gate, bank, created_at). Последние реквизиты, которые клиент
    видел, — заказа бота (кроме «вручную») или владельца; у владельца сумма в том же сообщении, иначе — в его
    сообщении-цене рядом (15 мин), иначе — у клиента рядом (30 мин), иначе — в заказе «вручную»."""
    owner = [m for m in msgs if m[0] == "owner" and is_requisites(m[1])]
    bot = [o for o in orders if o["bank"] != "вручную"]
    last_o, last_m = (bot[-1] if bot else None), (owner[-1] if owner else None)
    if last_o and (not last_m or last_o["created_at"] >= last_m[2]):
        return last_o["amount"], order_pay(last_o), f"заказ бота №{last_o['id']}"
    if not last_m:   # заказа в окне нет, но реквизиты бота в переписке есть
        req = [m for m in msgs if m[0] == "bot" and BOT_REQ.search(m[1] or "")]
        if req:
            t = req[-1][1]
            return (money(BOT_REQ.search(t).group(1)), "ИП" if re.search(r"(?i)qr\.nspk|сбп", t) else "Перевод",
                    f"реквизиты бота {req[-1][2].astimezone(TZ):%d.%m %H:%M}")
        return None, "Не найдено", ""
    text, at = last_m[1], last_m[2]
    pay = ("Крипта (Platega)" if CRYPTO.search(text) else
           "ИП" if re.search(r"(?i)qr\.nspk", text) else "Перевод")
    src = f"реквизиты владельца {at.astimezone(TZ):%d.%m %H:%M}"
    amount = money(text)
    if amount is None:   # «<тел> | Максим И. | 13 840», следом ещё раз «Максим И.» — сумма в соседних реквизитах
        near = sorted((m for m in owner[:-1] if abs((m[2] - at).total_seconds()) <= 900 and money(m[1])),
                      key=lambda m: abs((m[2] - at).total_seconds()))
        amount = money(near[0][1]) if near else None
    if amount is None:   # «1 090 ₽» или «14 мес за 4990» его сообщением рядом (ссылку СБП Макс шлёт отдельно)
        near = sorted((m for m in msgs if m[0] in ("owner", "bot") and abs((m[2] - at).total_seconds()) <= 900
                       and (PRICE_ONLY.match(m[1] or "") or PRICE_FOR.search(m[1] or ""))),
                      key=lambda m: abs((m[2] - at).total_seconds()))
        if near:
            f = PRICE_FOR.search(near[0][1])
            amount = money(f.group(1)) if f else money(near[0][1])
        if amount is None:
            near = sorted((m for m in msgs if m[0] == "client" and abs((m[2] - at).total_seconds()) <= 1800
                           and money(m[1])), key=lambda m: abs((m[2] - at).total_seconds()))
            amount = money(near[0][1]) if near else None
            src += " (сумма — из сообщения клиента)" if amount else ""
        else:
            src += " (сумма — соседнее сообщение)"
    if amount is None and orders:   # реквизиты без суммы: сумма заказа бота в этом разговоре (и «вручную» — прайс)
        amount = orders[-1]["amount"]
        src += f" (сумма — из заказа №{orders[-1]['id']})"
    if amount is None and list_price:
        amount = list_price
        src += " (сумма — по прайсу)"
    if amount is None:
        src += " (сумма не найдена)"
    return amount, pay, src


UNPAID = """SELECT p.id, p.chat_id, p.paid_at,
       (SELECT max(q.paid_at) FROM crm.purchases q WHERE q.chat_id=p.chat_id AND q.paid_at < p.paid_at
           AND q.product IS DISTINCT FROM 'none') AS prev,   -- поддержка (product 'none') — не граница
       (SELECT price_rub FROM catalog.prices c WHERE c.product=p.product AND c.months=p.months) AS list_price
  FROM crm.purchases p WHERE p.product IS DISTINCT FROM 'none' AND (p.pay IS NULL OR NOT (p.pay = ANY($1::text[])))
   AND ($2::text IS NULL OR p.chat_id=$2) AND ($3::int IS NULL OR p.paid_at > now() - make_interval(days => $3))"""


async def ad_fill(db, chat_id: str | None = None, days: int | None = 45) -> None:
    """Магазин и объявление — всем покупкам; сумма и способ — из заказа бота, иначе по реквизитам в чате (покупки за
    последние days дней; None — все, разовая загрузка)."""
    try:
        for sql in AD_FILL:
            await db.execute(sql, STORE, chat_id, *([PAY_FOUND] if "$3" in sql else []))
        for r in await db.fetch(UNPAID, PAY_FOUND, chat_id, days):
            start = max(r["paid_at"] - REQ_WINDOW, r["prev"] + timedelta(minutes=1)) if r["prev"] else \
                r["paid_at"] - REQ_WINDOW
            end = r["paid_at"] + timedelta(minutes=10)
            msgs = [(m["origin"], m["text"], m["created_at"]) for m in await db.fetch(
                # ссылку СБП владелец шлёт сообщением-ссылкой: текста нет, адрес — в content
                "SELECT origin, CASE WHEN type='link' THEN content #>> '{link,url}' ELSE text END AS text, created_at "
                "FROM gateway.messages WHERE chat_id=$1 AND (coalesce(text, '') <> '' OR type='link') "
                "AND created_at BETWEEN $2 AND $3 ORDER BY created_at", r["chat_id"], start, end)]
            orders = [dict(o) for o in await db.fetch(
                "SELECT id, amount, method, pay_gate, bank, created_at FROM sales.orders WHERE chat_id=$1 AND NOT test "
                "AND created_at BETWEEN $2 AND $3 ORDER BY created_at", r["chat_id"], start, end)]
            amount, pay, src = pay_from_chat(msgs, orders, r["list_price"])
            await db.execute("UPDATE crm.purchases SET amount=$2, pay=$3, pay_src=$4 WHERE id=$1",
                             r["id"], amount, pay, src or None)
    except (asyncpg.UndefinedColumnError, asyncpg.UndefinedTableError) as e:   # колонки ещё не добавлены
        log.warning("покупки по объявлениям не заполнены: %s", e)


async def paid_by_hand(db, order) -> bool:
    """Макс принял оплату и подключил клиента сам в Avito, не нажав «✅ Оплата пришла»: после заказа в чате есть
    его шаблоны подключения — заказ закрываем как оплаченный вручную (09.10: картинка клиента через 3 ч после
    подключения ушла Максу как «скрин оплаты»). Покупку в crm.purchases запишет nightly по тем же шаблонам."""
    rows = await db.fetch("SELECT text, created_at FROM gateway.messages WHERE chat_id=$1 AND origin='owner' "
                          "AND created_at > $2 ORDER BY created_at", order["chat_id"], order["created_at"])
    at = next((r["created_at"] for r in rows if crm.is_purchase_msg(r["text"])), None)
    if not at:
        return False
    await db.execute("UPDATE sales.orders SET status='paid', paid_at=$2, confirmed_by='avito', expires_at=$3 "
                     "WHERE id=$1 AND status = ANY($4::text[])", order["id"], at, add_months(at, order["months"]),
                     list(OPEN))
    return True


async def create_order(db: asyncpg.Pool, chat_id: str, account_id: int, client_id: int | None,
                       product: str, months: int, amount: int, tz, discount: int = 0, ip: str | None = None,
                       pay_gate: str = "alfa") -> tuple[asyncpg.Record, int, int]:
    """Новый заказ. Куда платить — pay_method (ip — режим ip_mode, None — только карты). На карту банк — тот же,
    что за сутки уже давали в этом чате без оплаты (клиент передумал со сроком, отказался от скидки — реквизиты
    не меняются), иначе следующий по кругу. Возвращает (заказ, номер оплаты на карты за сутки, лимит в сутки)."""
    async with db.acquire() as con, con.transaction():
        await con.execute("SELECT pg_advisory_xact_lock(hashtext('sales.bank'))")   # круг банков без гонок
        same = await con.fetchval("SELECT bank FROM sales.orders WHERE chat_id=$1 AND status IN ('awaiting','cancelled') "
                                  "AND method='card' AND created_at > now() - interval '1 day' ORDER BY id DESC LIMIT 1",
                                  chat_id)
        await con.execute("UPDATE sales.orders SET status='cancelled' WHERE chat_id=$1 AND status='awaiting'",
                          chat_id)
        banks = [r["name"] for r in await load_banks(con)]   # и свежие реквизиты банков (могли сменить в VK)
        last = await con.fetchval("SELECT bank FROM sales.orders WHERE method='card' ORDER BY id DESC LIMIT 1")
        cards = await con.fetchval("SELECT count(*) FROM sales.orders WHERE method='card' AND created_at >= $1",
                                   day_start(datetime.now(timezone.utc), tz))
        limit = ROUNDS * len(banks)
        method = pay_method(months, cards, limit, ip)
        order = await con.fetchrow(
            "INSERT INTO sales.orders (chat_id, account_id, client_id, product, months, amount, bank, discount, "
            "method, test, pay_gate) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) RETURNING *",
            chat_id, account_id, client_id, product, months, amount,
            (PLATEGA_BANK if pay_gate == "platega" else IP_BANK) if method == "ip"
            else same if same in banks else next_bank(banks, last), discount, method, ip == "test", pay_gate)
    return order, cards + (method == "card"), limit


async def set_pay(db, order_id: int, pay_id: str, url: str, until: datetime | None = None) -> asyncpg.Record:
    return await db.fetchrow("UPDATE sales.orders SET pay_id=$2, pay_url=$3, pay_until=$4 WHERE id=$1 RETURNING *",
                             order_id, pay_id, url, until)


async def claim(db, order_id: int) -> asyncpg.Record | None:
    """Клиент пишет, что оплатил: заказ «на проверке» — только если ещё ждал оплату. Оплату подтверждают шлюз ИП
    или владелец; оплаченный заказ отметка не трогает (05.11: «оплатил» и шлюз в одну секунду — бот вернул
    оплаченный заказ «на проверку», шлюз увидел оплату ещё раз и выдал учётку второй раз). None — уже не ждёт."""
    return await db.fetchrow("UPDATE sales.orders SET status='checking', claimed_at=now() "
                             "WHERE id=$1 AND status='awaiting' RETURNING *", order_id)


async def reject(db, order_id: int) -> bool:
    """«❌ Не пришла» — только пока заказ на проверке (шлюз мог успеть подтвердить оплату)."""
    return await db.fetchval("UPDATE sales.orders SET status='awaiting' WHERE id=$1 AND status='checking' "
                             "RETURNING true", order_id) or False


# Учётка под заказ: срок — заказанный или ближайший меньший (нет 6 — 4, нет 4 — 2); место ($3) — как в прошлый раз
# (клиент привык к своей инструкции), нет такого — владельцу; новым — первое свободное;
# $4 — только пустая (клиент спрашивал «каждый раз входить?», ему ответили «нет»); строку из таблицы владельца, где
# ещё нет почты или пароля (заполняет по ячейке), не выдаём. Занятость мест — колонки slot1/slot2 (status считает
# триггер), место «ПК» (slot3) бот не трогает.
# Пауза (02.12, Леонид: «выдал учётку, 30 минут пауза, только потом можно выдать её ещё другому человеку как 2/3
# место»): код с резервной почты уходит клиенту учётки, который сейчас пишет в чат, — два новых клиента на одной
# учётке в одни полчаса получили бы чужие коды. issued_at ставит каждая выдача бота (автовыдача и VK «🔑»)
REISSUE_PAUSE = 30   # минут
PAUSE_SQL = f"(a.issued_at IS NULL OR a.issued_at < now() - interval '{REISSUE_PAUSE} minutes')"
PICK_ANY = """SELECT * FROM sales.accounts a
WHERE a.product = $1 AND a.status = 'free' AND a.months <= $2 AND (a.expires_at IS NULL OR a.expires_at > now())
  AND coalesce(a.email, '') <> '' AND coalesce(a.password, '') <> ''
  AND (NOT $4 OR (coalesce($3::int, 1) = 1 AND a.slot1_client IS NULL AND a.slot2_client IS NULL))
  AND CASE $3::int WHEN 1 THEN a.slot1_client IS NULL WHEN 2 THEN a.slot2_client IS NULL ELSE true END
  AND {pause}
ORDER BY a.months DESC, a.created_at ASC NULLS LAST, a.id ASC LIMIT 1"""
PICK = PICK_ANY.format(pause=PAUSE_SQL)
PICK_PAUSED = PICK_ANY.format(pause="NOT " + PAUSE_SQL).replace(   # подходящая, но на паузе: какая освободится первой
    "ORDER BY a.months DESC, a.created_at ASC NULLS LAST, a.id ASC", "ORDER BY a.issued_at ASC")


# Жизнь учётки (06.12, шаг 3 учёта, Макс п.12: «перед тем как посадить клиента, бот проверяет, сколько осталось жить
# учётке; если не хватает больше недели до его срока — берёт другую»). «Его срок» на этой учётке — купленный срок, но не
# дольше срока самой учётки (остаток закрывает замена, Макс п.11). Свежих нет — даём ту, что проживёт дольше всех, а
# владельцу пишем, что замена понадобится раньше: клиент без доступа хуже, чем ранняя замена.
PICK_LIST = PICK.replace("LIMIT 1", "LIMIT 200")
LIFE_SLACK = timedelta(days=7)


def fresh(stock, months: int, now: datetime) -> bool:
    """Учётка проживёт положенный клиенту на ней срок (без недели)."""
    exp = stock["expires_at"]
    return exp is None or exp >= add_months(now, min(months, stock["months"] or months)) - LIFE_SLACK


def choose(rows, months: int, now: datetime):
    """Из подходящих учёток (порядок PICK: длиннее, потом раньше заведённая) — первая свежая, иначе живущая дольше."""
    rows = list(rows)
    for r in rows:
        if fresh(r, months, now):
            return r
    return max(rows, key=lambda r: r["expires_at"]) if rows else None


async def pick(con, product: str, months: int, want: int | None, solo: bool):
    return choose(await con.fetch(PICK_LIST, product, months, want, solo), months, datetime.now(timezone.utc))


async def paused_note(con, product: str, months: int, want: int | None, solo: bool) -> str:
    """Подходящая учётка есть, но её только что выдали другому клиенту — через сколько минут освободится."""
    row = await con.fetchrow(PICK_PAUSED, product, months, want, solo)
    if not row:
        return ""
    left = max(1, REISSUE_PAUSE - int((datetime.now(timezone.utc) - row["issued_at"]).total_seconds() // 60))
    return (f"⏳ Учётку №{row['id']} выдали другому клиенту меньше {REISSUE_PAUSE} мин назад — пауза, чтобы коды "
            f"с почты не перепутались. Освободится через {left} мин.\n")
WRITE_OFF = "UPDATE sales.accounts SET status='off' WHERE status <> 'off' AND expires_at < now()"


async def wants_empty(con, chat_id: str) -> bool:
    """Клиент спрашивал, нужно ли каждый раз входить, — бот ответил «нет» (dialog.chats.want_empty)."""
    return bool(await con.fetchval("SELECT want_empty FROM dialog.chats WHERE chat_id=$1", chat_id))


async def prev_slot(con, client_id: int | None) -> int | None:
    """Каким клиент был на учётке в прошлый раз — по самой последней инструкции (02.11, владелец: «бывает, что у
    него и две инструкции… бот всегда берёт самую последнюю»): выдача бота или инструкция в переписке («сделать
    домашней» — первый, «не изменять» — второй), что позже. Не подключался — None."""
    if not client_id:
        return None
    return await con.fetchval(LAST_SLOT, client_id)


LAST_SLOT = """SELECT slot FROM (
  SELECT slot, paid_at AS at FROM sales.orders WHERE client_id=$1 AND status='paid' AND slot IS NOT NULL
  UNION ALL
  SELECT CASE WHEN m.text ILIKE '%сделать домашней%' THEN 1 ELSE 2 END, m.created_at FROM gateway.messages m
  JOIN gateway.chats g ON g.id = m.chat_id WHERE g.client_id=$1 AND m.origin IN ('owner','bot')
    AND (m.text ILIKE '%сделать домашней%' OR m.text ILIKE '%не изменять%')) x
ORDER BY at DESC LIMIT 1"""


def free_slot(stock, want: int | None) -> int:
    """Прежнее место обязательно, новому — первое свободное."""
    free = [k for k in range(1, SLOTS.get(stock["product"], 1) + 1) if not stock[f"slot{k}_client"]]
    if want is not None and want not in free:
        raise ValueError("Привычное место занято — требуется ручная выдача")
    return want if want is not None else free[0]


async def confirm(db: asyncpg.Pool, order_id: int, who: str, issue: bool = False
                  ) -> tuple[asyncpg.Record, asyncpg.Record | None, bool]:
    """Оплата подтверждена: фиксируем срок, выдаём место на учётке. Возвращает (заказ, учётка|None, впервые ли);
    у заказа slot — какой по счёту клиент на учётке, issued_months — срок выданной учётки.
    Тестовый заказ — без склада и CRM. issue — выдавать ли учётку (автовыдача включена или VK «🔑 Выдать учётку»)."""
    now = datetime.now(timezone.utc)
    async with db.acquire() as con, con.transaction():
        order = await con.fetchrow("SELECT * FROM sales.orders WHERE id=$1 FOR UPDATE", order_id)
        if order["status"] == "paid":   # повторное нажатие кнопки / шлюз и владелец одновременно
            stock = await con.fetchrow("SELECT * FROM sales.accounts WHERE id=$1", order["stock_id"])
            return order, stock, False
        stock, slot = None, None
        if issue and not order["test"] and order["product"] not in NO_STOCK:
            await con.execute("SELECT pg_advisory_xact_lock(hashtext('sales.stock'))")   # два подтверждения сразу
            await con.execute(WRITE_OFF)
            solo = order["product"] == "console" and await wants_empty(con, order["chat_id"])
            want = ((await prev_slot(con, order["client_id"])) or (1 if solo else None)
                    if order["product"] == "console" else None)
            stock = await pick(con, order["product"], order["months"], want, solo)
            if stock:
                slot = free_slot(stock, want)
                name = await con.fetchval(
                    "SELECT coalesce(cu.name, ch.client_name) FROM gateway.chats ch "
                    "LEFT JOIN crm.customers cu ON cu.avito_user_id = ch.client_id WHERE ch.id=$1", order["chat_id"])
                stock = await con.fetchrow(   # клиент — на место в таблице владельца (status пересчитает триггер)
                    f"UPDATE sales.accounts SET slot{slot}_client=$2, slot{slot}_from=$3, slot{slot}_months=$4, "
                    f"slot{slot}_chat=$5, slot{slot}_basis='продажа', issued_at=now() WHERE id=$1 RETURNING *", stock["id"],
                    name or f"клиент {order['client_id'] or order['chat_id']}", now.astimezone(TZ).date(),
                    order["months"], CHAT_URL + order["chat_id"])
        order = await con.fetchrow(
            "UPDATE sales.orders SET status='paid', paid_at=$2, confirmed_by=$3, stock_id=$4, expires_at=$5, "
            "slot=$6, issued_months=$7 WHERE id=$1 RETURNING *", order_id, now, who, stock and stock["id"],
            add_months(now, order["months"]), slot, stock and stock["months"])
        if order["client_id"] and not order["test"]:   # покупка для напоминания о продлении (broadcast/purchases.py)
            await con.execute(
                "INSERT INTO crm.purchases (client_id, chat_id, paid_at, product, months, expires_at, source, "
                "checked_at) VALUES ($1,$2,$3,$4,$5,$6,'order',$3) ON CONFLICT DO NOTHING",
                order["client_id"], order["chat_id"], now, order["product"], order["months"], order["expires_at"])
    if order["client_id"] and not order["test"]:
        await crm.mark_purchased(db, order["client_id"], now, "order")
        await ad_fill(db, order["chat_id"])
    return order, stock, True


# у клиента нет своего аккаунта Xbox (03.12, голосовое Макса): подписку продал бот, пустую учётку даёт владелец;
# «точно ли нет личного аккаунта» бот спрашивает здесь — до оплаты вопрос сбивал бы продажу
ACC_AFTER = ("Личный аккаунт, с которого будете играть, {when}. "
             "Подскажите, у Вас точно нет своего аккаунта Xbox, на котором играете?")


async def settle(db: asyncpg.Pool, order_id: int, who: str, wait_text: str | None = None, manual: bool = False,
                 told: bool = False) -> tuple[asyncpg.Record, asyncpg.Record | None, list[str] | None]:
    """Оплата пришла (владелец нажал «✅ Оплата пришла» или шлюз ИП увидел оплату): выдача учётки, сообщения клиенту,
    отчёт владельцу строками. wait_text — клиенту, когда учётку выдаёт человек (по умолчанию «пару минут»).
    told — отчёт сразу читает владелец (кнопка в VK): про пустую учётку отдельно не зовём, только напомним.
    manual — VK «🔑 Выдать учётку»: выдаём и при выключенной автовыдаче, консольному клиенту сразу и инструкцию его
    места (владелец подключает сам, кнопки «📨 Отправить инструкцию» не будет — решение 20.10).
    Уже подтверждён раньше — (заказ, учётка, None): ничего не отправляем повторно."""
    if await db.fetchval("SELECT product FROM sales.orders WHERE id=$1", order_id) == "ps":
        from shared import ps_sale   # PS Plus: склад и учёт — в кабинете PS, выдача сразу (24.12)
        return await ps_sale.settle(db, order_id, who, wait_text)
    mode = await auto_issue(db)
    auto, creds = manual or mode != "off", mode == "creds"
    order, stock, new = await confirm(db, order_id, who, issue=auto)
    if not new:
        return order, stock, None

    queued = 0

    async def send(text: str) -> None:   # по порядку, с паузой 2 с: выдача — несколько сообщений подряд (04.11)
        nonlocal queued
        await db.execute("INSERT INTO gateway.outbox (account_id, chat_id, text, send_after) "
                         "VALUES ($1,$2,$3, now() + make_interval(secs => $4))",
                         order["account_id"], order["chat_id"], text, 2 * queued)
        queued += 1

    wait = wait_text or "Сейчас подготовлю доступ, пару минут."
    for text in ([f"{PAID} {wait}"] if not stock and order["product"] not in NO_STOCK else
                 issue_messages(order["product"], stock and dict(stock), order["discount"] > 0, creds, order["slot"])):
        await send(text)
    if stock and manual and order["product"] == "console" and not creds:
        await send(instruction(order["slot"], order["discount"] > 0))
    if stock and (manual or creds or order["product"] != "console"):   # данные ушли клиенту; консоль — по коду
        order = await db.fetchrow("UPDATE sales.orders SET connected_at=now() WHERE id=$1 RETURNING *", order["id"])
    # список игр в подарок после оплаты сам не шлём (правило владельца 149, 07.11: «чтобы не отправлял список игр,
    # если не спросит» — Макс удалял его в чатах); спросит — список даёт LLM по GIFT_DUE_HINT (метка {подарки})
    need = not order["test"] and order["product"] in ("console", "personal") and await db.fetchval(
        "SELECT no_account FROM dialog.chats WHERE chat_id=$1", order["chat_id"])
    if need and order["product"] == "console":   # на личный владелец и так запрашивает данные в чате
        await send(ACC_AFTER.format(when="пришлём сюда утром, после 8:00" if wait_text else "пришлём сюда отдельным сообщением"))
        await db.execute("UPDATE dialog.chats SET acc_need_at=now(), acc_pings=$2 WHERE chat_id=$1", order["chat_id"],
                         int(manual or told))
    lines = [f"✅ Оплата по заказу №{order['id']} подтверждена, подписка до {order['expires_at']:%d.%m.%Y}."]
    if need:
        lines.append("👤 Своего аккаунта Xbox у клиента нет — создайте пустую учётку и пришлите ему в чат.")
    if order["test"]:
        lines.append("🧪 Тестовый заказ: склад и база клиентов не тронуты.")
    if order["product"] in NO_STOCK:
        lines.append("👤 Подключите подписку на личный аккаунт клиента — данные аккаунта запросите в чате. "
                     "Клиенту написал «сейчас подключим, напишем здесь».")
    elif not auto or order["test"]:
        lines.append(f"👤 Подключите клиента сами (автовыдача со склада выключена). Клиенту написал «{wait}».")
    elif not stock:
        solo = order["product"] == "console" and await wants_empty(db, order["chat_id"])
        previous = await prev_slot(db, order["client_id"]) if order["product"] == "console" else None
        lines.append(await paused_note(db, order["product"], order["months"], previous or (1 if solo else None), solo)
                     + (f"⚠️ Привычное место №{previous} недоступно на подходящих учётках. "
                      "Способ подключения не меняем — подключите клиента вручную.\n" if previous else "")
                     + f"⚠️ Нет {'пустой' if solo else 'свободной'} подходящей учётки: "
                     f"{NAMES.get(order['product'], order['product'])} {order['months']} мес и меньше. "
                     f"Клиенту написал «{wait}» — выдайте вручную."
                     + ("\nКлиент спрашивал, нужно ли каждый раз входить, — ответили «нет»: дайте учётку, "
                        "где он будет первым." if solo else ""))
    else:
        slots = SLOTS.get(order["product"], 1)
        lines.append(f"Выдана учётка №{stock['id']}, {stock['months']} мес"
                     + (f" (до {stock['expires_at']:%d.%m.%Y})" if stock["expires_at"] else "")
                     + (f", место {order['slot']} из {slots}" if slots > 1 else "") + ":\n"
                     + "\n".join(x for x in (stock["email"], stock["password"],
                                             stock["recovery_email"] and f"резервная: {stock['recovery_email']}") if x))
        if stock["expires_at"] and not fresh(stock, order["months"], order["paid_at"]):
            lines.append(f"⚠️ Свежей учётки нет — дал ту, что проживёт дольше всех: до "
                         f"{stock['expires_at'].astimezone(TZ):%d.%m.%Y}. Клиенту замена понадобится раньше — она "
                         "будет в «🔁 Замены».")
        if order["issued_months"] and order["issued_months"] < order["months"]:
            lines.append(f"⚠️ Учёток на {order['months']} мес нет — выдана на {order['issued_months']} мес "
                         "(отмечено в заказе), остаток срока — за Вами.")
        place = f"{order['slot'] or 1}-го клиента ({'сделать домашней' if (order['slot'] or 1) == 1 else 'не изменять'})"
        lines.append("Клиенту отправлены данные для входа." if order["product"] != "console" else
                     f"Клиенту отправлены логин, пароль и инструкция {place} — отдельными сообщениями." if creds else
                     f"Клиенту отправлены шаги для кода и инструкция {place}. Пришлёт код — войдите этой учёткой."
                     if manual else
                     "Клиенту отправлены шаги для кода. Когда пришлёт код — войдите этой учёткой и нажмите "
                     "«📨 Отправить инструкцию».")
    return order, stock, lines


async def manual_issue(db: asyncpg.Pool, chat_id: str, product: str, months: int, who: str
                       ) -> tuple[str | None, list[str]]:
    """VK «🔑 Выдать учётку» (20.10): владелец подключает клиента сам — чат, консоль/ПК, срок. Всё как автовыдача после
    оплаты (учётка по тем же правилам, клиент — в таблицу, клиенту — «оплату получили», шаги и инструкция места,
    владельцу — данные учётки); открытый заказ чата закрывается оплаченным, нет заказа — заводится по прайсу.
    Нет свободной учётки — ничего не меняем и клиенту не пишем. Возвращает (что не так | None, строки отчёта)."""
    chat = await db.fetchrow("SELECT account_id, client_id FROM gateway.chats WHERE id=$1", chat_id)
    if not chat:
        return "Не нашёл такой чат 🤷 Проверьте ссылку.", []
    async with db.acquire() as con:   # есть ли что выдать — до любых изменений
        await con.execute(WRITE_OFF)
        solo = product == "console" and await wants_empty(con, chat_id)
        want = ((await prev_slot(con, chat["client_id"])) or (1 if solo else None)
                if product == "console" else None)
        if not await pick(con, product, months, want, solo):
            return (await paused_note(con, product, months, want, solo) + f"⚠️ Нет {'пустой' if solo else 'свободной'} учётки: {NAMES.get(product, product)} {months} мес "
                    "и меньше. Добавьте учётку в таблицу и пришлите запрос ещё раз." +
                    ("\nКлиент спрашивал, нужно ли каждый раз входить, — нужна учётка, где он будет первым."
                     if solo else "")), []
    order = await open_order(db, chat_id)
    price = await db.fetchval("SELECT price_rub FROM catalog.prices WHERE product=$1 AND months=$2", product, months)
    if order:   # срок выдали другой — и сумма по прайсу этого срока (со скидкой, если она была в заказе)
        await db.execute("UPDATE sales.orders SET product=$2, months=$3, amount=coalesce($4 - discount, amount) "
                         "WHERE id=$1", order["id"], product, months, price)
    else:
        order = await db.fetchrow(
            "INSERT INTO sales.orders (chat_id, account_id, client_id, product, months, amount, bank) "
            "VALUES ($1,$2,$3,$4,$5,$6,'вручную') RETURNING *", chat_id, chat["account_id"], chat["client_id"],
            product, months, price or 0)
    order, stock, lines = await settle(db, order["id"], who, manual=True)
    if lines is None:
        return "Этот заказ уже подтвердили — учётка выдана раньше.", []
    return None, [f"🔑 {CHAT_URL}{chat_id}"] + lines


# ---------- реестр учёток (VK «📦 Аккаунты») ----------
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ACCOUNT_FORMAT = "почта пароль резервная_почта срок [дата активации]"
ACCOUNT_EXAMPLE = "mail@outlook.com Пароль123 reserve@mail.ru 2 03.11"
DATE = re.compile(r"^\d{1,2}\.\d{1,2}(\.\d{2,4})?$")


def account_date(text: str, today: datetime) -> datetime:
    """«03.11», «3.11.2026», «03.11.26» → дата активации (год двумя цифрами — 20xx). ValueError, если не дата."""
    if not DATE.match(text):
        raise ValueError(text)
    d, m, *y = (int(x) for x in text.split("."))
    year = (y[0] + 2000 if y[0] < 100 else y[0]) if y else today.year
    return today.replace(year=year, month=m, day=d)


def account_problem(t: list[str], today: datetime) -> str | None:
    """Что не так в строке учётки (слова без «пк»/«мес») — чтобы владелец сразу видел, чего не хватает (04.11:
    ночью четыре раза присылал дату вместо срока, бот отвечал только «не разобрал»). None — строка в порядке."""
    if not t or not EMAIL.match(t[0]):
        return "первой должна идти почта учётки"
    if len(t) < 2 or EMAIL.match(t[1]):
        return "нет пароля: он идёт сразу после почты"
    rest = t[2:]
    recovery = bool(rest) and bool(EMAIL.match(rest[0]))
    term = rest[1 if recovery else 0] if len(rest) > recovery else None
    after = "резервной почты" if recovery else "пароля"
    if term is None:
        return f"нет срока: после {after} нужно число месяцев, например 2"
    if not term.isdigit():
        if DATE.match(term):
            return f"нет срока: после {after} нужно число месяцев, например 2, а дата «{term}» идёт уже после срока"
        num = re.match(r"\d+", term)
        if num:
            return f"срок пишите просто числом: {int(num.group())}, а не «{term}»"
        return f"«{term}» на месте срока: после {after} нужно число месяцев, например 2"
    if not 1 <= int(term) <= 24:
        return f"срок {term} мес: бывает от 1 до 24"
    date = rest[2 if recovery else 1] if len(rest) > 1 + recovery else None
    if date:
        try:
            account_date(date, today)
        except ValueError:
            return f"дата «{date}»: не понял, нужно ДД.ММ или ДД.ММ.ГГГГ"
    return None


def parse_accounts(text: str, today: datetime) -> tuple[list[dict], list[str]]:
    """Строки «почта пароль резервная_почта 6 [01.10]»; «пк» в строке — учётка для ПК. Без даты — активирована сегодня."""
    rows, errors = [], []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        t = [x for x in re.split(r"[\s;|]+", re.sub(r"(?i)\s*мес\w*", " ", line)) if x]
        product = "pc" if any(x.lower() in ("пк", "pc") for x in t) else "console"
        t = [x for x in t if x.lower() not in ("пк", "pc", "консоль")]
        problem = account_problem(t, today)
        if problem:
            errors.append(f"«{line}» — {problem}")
            continue
        email, password, *rest = t
        recovery = rest.pop(0) if EMAIL.match(rest[0]) else None
        months = int(rest.pop(0))
        activated = account_date(rest[0], today) if rest else today
        rows.append({"product": product, "email": email, "password": password, "recovery_email": recovery,
                     "months": months, "activated_at": activated, "expires_at": add_months(activated, months)})
    return rows, errors


async def add_accounts(db, rows: list[dict], who: str) -> tuple[int, list[str]]:
    """Добавляет учётки; уже действующие (та же почта) пропускает. Возвращает (добавлено, пропущенные почты)."""
    added, skipped = 0, []
    for r in rows:
        if await db.fetchval("SELECT 1 FROM sales.accounts WHERE lower(email)=lower($1) AND status <> 'off'",
                             r["email"]):
            skipped.append(r["email"])
            continue
        await db.execute("INSERT INTO sales.accounts (product, months, email, login, password, recovery_email, "
                         "activated_at, expires_at, note) VALUES ($1,$2,$3,$3,$4,$5,$6,$7,$8)",
                         r["product"], r["months"], r["email"], r["password"], r["recovery_email"],
                         r["activated_at"], r["expires_at"], f"добавил {who}")
        added += 1
    return added, skipped


async def write_off(db, emails: list[str]) -> int:
    rows = await db.fetch("UPDATE sales.accounts SET status='off' WHERE lower(email) = ANY($1::text[]) "
                          "AND status <> 'off' RETURNING id", [e.lower() for e in emails])
    return len(rows)


async def stock_text(db) -> str:
    """Остатки по срокам и список действующих учёток (кто на них — по заказам)."""
    await db.execute(WRITE_OFF)
    rows = await db.fetch("SELECT a.*, (a.slot1_client IS NOT NULL)::int + (a.product = 'console' AND "
                          "a.slot2_client IS NOT NULL)::int AS used FROM sales.accounts a WHERE a.status <> 'off' "
                          "ORDER BY a.product, a.months, a.expires_at NULLS LAST, a.id")
    if not rows:
        return "📦 Действующих учёток нет. Нажмите «➕ Добавить»."
    by: dict[tuple, list] = {}
    for r in rows:
        by.setdefault((r["product"], r["months"]), []).append(r)
    head = [f"• {NAMES.get(p, p)}, {m} мес: учёток {len(v)}, свободных мест "
            f"{sum(max(SLOTS.get(p, 1) - r['used'], 0) for r in v if r['status'] == 'free')}"
            for (p, m), v in by.items()]
    items = [f"№{r['id']} {r['email']} — {r['months']} мес"
             + (f" до {r['expires_at']:%d.%m.%Y}" if r["expires_at"] else "")
             + f", занято {r['used']}/{SLOTS.get(r['product'], 1)}" for r in rows[:40]]
    more = f"\n…и ещё {len(rows) - 40}" if len(rows) > 40 else ""
    return "📦 Склад учёток\n\n" + "\n".join(head) + "\n\n" + "\n".join(items) + more
