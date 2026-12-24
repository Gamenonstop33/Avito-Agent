CREATE SCHEMA IF NOT EXISTS dialog;

CREATE TABLE IF NOT EXISTS dialog.chats (
    chat_id        text PRIMARY KEY,
    account_id     bigint NOT NULL,
    state          text NOT NULL DEFAULT 'bot',   -- bot | human (передан человеку, бот молчит)
    handoff_reason text,
    handoff_at     timestamptz,
    stage          text,
    updated_at     timestamptz NOT NULL DEFAULT now()
);


-- Спорные ситуации: что спросил клиент, что предлагал бот, что ответил Макс. Отвеченные — примеры для LLM
CREATE TABLE IF NOT EXISTS dialog.handoffs (
    id           bigserial PRIMARY KEY,
    chat_id      text NOT NULL,
    account_id   bigint NOT NULL,
    reason       text NOT NULL,
    summary      text,
    client_text  text,
    context      jsonb,                 -- последние реплики [[кто, текст], ...]
    bot_draft    text,                  -- что бот хотел ответить (если было)
    owner_answer text,
    answered_by  text,
    status       text NOT NULL DEFAULT 'open',   -- open | answered | resumed
    created_at   timestamptz NOT NULL DEFAULT now(),
    answered_at  timestamptz
);

-- Какие сообщения в VK — алерты по какому случаю (чтобы понять ответ свайпом)
CREATE TABLE IF NOT EXISTS dialog.alert_msgs (
    handoff_id  bigint NOT NULL REFERENCES dialog.handoffs,
    vk_peer     bigint NOT NULL,
    conv_msg_id bigint NOT NULL,
    PRIMARY KEY (vk_peer, conv_msg_id)
);

ALTER TABLE dialog.handoffs ADD COLUMN IF NOT EXISTS repinged_at timestamptz;   -- ночью: повторный алерт
ALTER TABLE dialog.handoffs ADD COLUMN IF NOT EXISTS deferred_at timestamptz;   -- ночью: клиенту «ответим утром»

-- Чат у человека (state='human'): handoff_reason='owner' — Макс сам написал в Avito, бот молчит.
-- Клиент ждёт ответа: час — «нужно время» + пинг, дальше пинг раз в час до конца дня; ночью — «ответим утром».
-- Отметки относятся к текущему ожиданию (раньше его начала — не в счёт). 8 ч без Макса — чат снова у бота.
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS owner_at timestamptz;          -- последний ответ Макса
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS wait_pinged_at timestamptz;    -- последний пинг Максу
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS wait_nudged_at timestamptz;    -- клиенту «нужно время»
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS wait_deferred_at timestamptz;  -- клиенту «ответим утром»

-- Скидка новым: один раз напомнили (молчит 5 мин после прайса или сомневается)
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS discount_nudged_at timestamptz;
-- Молчит 10 мин после «Оформляем…?» — один раз «Интересно данное предложение?)» (06.11)
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS offer_nudged_at timestamptz;
-- клиент попросил код с нашей почты (02.12): ждём, что services/mailin пришлёт его в чат; 5 мин нет — владельцу
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS code_wait_at timestamptz;
-- «понял» / «ок» до покупки — бот продолжил продажу (06.11), не чаще раза в сутки
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS ack_sold_at timestamptz;
-- Спрашивал «нужно каждый раз входить?» — ответили «нет»: после оплаты только пустая учётка (sales.PICK)
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS want_empty boolean NOT NULL DEFAULT false;
-- true — у клиента нет своего аккаунта Xbox, false — выяснили, что есть, NULL — не говорили (03.12): подписку бот продаёт сам, после оплаты владелец создаёт пустую учётку —
-- acc_need_at (оплачено, аккаунта ещё нет), acc_pings — сколько раз владельцу уже сказали (worker.account_watch)
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS no_account boolean;
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS acc_need_at timestamptz;
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS acc_pings int NOT NULL DEFAULT 0;
-- Клиент назвал срок — один раз предложили срок больше (brain.UPSELL), дальше заказ без допродажи
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS upsell_at timestamptz;
-- Клиенту показали условия аренды на ПК и прайс на личный (brain.PC_TERMS) — один раз в переписке
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS pc_terms_at timestamptz;
-- решили, что клиент ответа не ждёт (поблагодарил, всё решено): дальше напоминания — только по его новому сообщению
-- (19.10: «ну что?» после скрина оплаты в 23:09 осталось без «проверим утром» — клиент ждал до 07:05)
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS wait_quiet_at timestamptz;

-- Утренние сводки (чтобы не слать дважды)
CREATE TABLE IF NOT EXISTS dialog.digests (
    day     date PRIMARY KEY,
    sent_at timestamptz NOT NULL DEFAULT now()
);
-- чат ведёт бот PS Plus (24.12): клиент заговорил про PlayStation; заговорит про Xbox — снова NULL
ALTER TABLE dialog.chats ADD COLUMN IF NOT EXISTS ps_at timestamptz;
