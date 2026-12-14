# Серверы и выкладка

Только в своём приватном репозитории: `scripts/publish.sh` убирает этот файл из публичного снимка. Паролей и ключей
здесь нет и не должно быть: секреты — в `.env` на серверах, вход — ssh-ключами машины, с которой работает Леонид.

## Где что стоит

Что выложено — ветки `max` и `diman` своего репозитория (снимки `release-*`, они же теги). Код у обоих один, отличаются
`.env` и база знаний на сервере.

## Макс — GameNonStop и PREMIUM MARKET

- РФ-VPS `194.87.76.198`, напрямую не пускает — только через зарубежный сервер Макса:
  `ssh -J root@149.33.47.226 root@194.87.76.198`. Папка `/root/avito-agent`, `docker-compose.prod.yml`, какие сервисы
  поднимать — `DEPLOY_SERVICES` в `.env`.
- Два магазина на одном сервере: `dialog`, `gateway`… — GameNonStop; `dialog2`, `gateway2`… — PREMIUM (`DB_NS=2`, свои
  схемы `gateway2`, `crm2`, `catalog2`…). Таблица правил `dialog.rules` общая.
- Резервная нейросеть — ChatGPT через прокси на `149.33.47.226` (только CONNECT до api.openai.com): из РФ OpenAI не
  пускает. Yandex у Макса не используем (дорого).
- Почта для кодов: `codes.podpiskatut.store` (MX → этот сервер, порт 25 открыт в ufw) → служба `mailin`, письма в `mail.inbox`. Проверять приём снаружи — только с ноутбука: зарубежный сервер и сервер Димана исходящий 25 не выпускают.
- База знаний на сервере новее git (её правят правила владельца) — выкладка сохраняет серверную.
- Проверки на настоящей нейросети — временная копия кода в работающем контейнере (`cp -r /app/. /tmp/new`, свои файлы
  поверх, `PYTHONPATH=/tmp/new`), после — удалить. Прогон по удалённым владельцем ответам —
  `scripts/bench_deleted.py` там же.

## Диман — XBOXGARANT

- Timeweb VPS `147.45.246.242`, напрямую таймаут — через ноутбук: `ssh -J leoni@100.100.133.94 root@147.45.246.242`
  (если рвёт — `-J root@149.33.47.226`). Папка `/root/avito-agent`, сервисы `db gateway dialog owner-bot nightly nocodb
  caddy`, 2 ГБ памяти.
- Правила и база знаний — с сервера Макса раз в 15 мин (`scripts/rules_sync.sh pull`, cron, лог `/root/rules_sync.log`).
- Розыгрыша нет. Резервная нейросеть — Yandex, но `LLM_BACKUP_FOLDER` пуст: при сбое DeepSeek бот молчит.
- Настройки входа на сервер Димана менять только с его согласия.

## Ноутбук Леонида — исходники

- Windows, Tailscale: `ssh leoni@100.100.133.94`, папка `C:\Users\leoni\Авито агент`, ветка разработки — `avito-gateway`
  (в своём репозитории — `main`). Тесты: `python -m pytest -q tests`.
- Пуш на GitHub по ssh-сессии не работает (менеджер паролей Windows) — пушит Леонид сам.

## Выкладка

1. Через публичный GitHub (Gamenonstop33/Avito-Agent — источник `deploy.sh` на серверах): на ноутбуке
   `sh scripts/publish.sh`, на сервере `sh scripts/deploy.sh`.
2. Без GitHub — снимок bundle (так выкладывали с 20.11):
   - на ноутбуке: `git commit-tree <дерево HEAD:> -p <прошлый release> -F <сообщение>` →
     `git branch -f release-ДДММx <коммит>` → `git bundle create rel.bundle <прошлый release>..release-ДДММx`;
   - на сервере: `git fetch <bundle> release-ДДММx:refs/heads/release-ДДММx`, дальше шаги `deploy.sh` с
     `git reset --hard release-ДДММx` вместо `origin/main`.
   - До `publish.sh` выложенное так не совпадает с GitHub: `deploy.sh` на сервере откатит на версию из GitHub.
3. После выкладки: `git branch -f max <release>` (и/или `diman`) и `sh scripts/own_repo.sh` — свой репозиторий
   показывает, что где стоит.
