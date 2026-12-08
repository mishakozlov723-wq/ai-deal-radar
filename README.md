# AI Deal Radar

Личный радар бесплатных акций на **Claude Opus 5.5+** и **GPT Astra 6.2+**: кредиты, триалы, бесплатные токены, промокоды.

## Как работает

**Бот** — Cloudflare Worker (`worker/index.js`): мгновенно отвечает на команды и кнопки, хранит скрытые акции и настройки в KV, отдаёт мини-аппу API. Выкладывается `.github/workflows/worker.yml` при каждом изменении `worker/`.

**Сбор** — GitHub Actions (`.github/workflows/radar.yml`) по расписанию и при изменении кода:

1. `cloud.py sync` — забирает у бота скрытые акции и настройки.
2. `cloud.py collect` — собирает источники, проверяет кандидатов через Groq (`llm.py`), пишет `docs/catalog.json`.
3. Публикует мини-апп из `docs/` на GitHub Pages.
4. `cloud.py menu` / `notify` — кнопка «Каталог» и тихое сообщение о новых бесплатных находках.

| Файл | Что делает |
|---|---|
| `detect.py` | Распознавание акций: модель + конкретная выгода + нет ограничений рядом |
| `net.py` | Загрузка страниц (только публичные HTTPS, безопасные редиректы), извлечение текста |
| `frontier.py` | Конвейер сбора: HN, релизы GitHub, ленты, страницы провайдеров, разведка сайтов |
| `discovery.py` | RSS/Atom, поиск Hacker News, список провайдеров models.dev |
| `expansion.py` | LiteLLM, PyPI, GitHub Discussions, наблюдение за pricing/models страницами |
| `scout.py` | Поиск сайтов ИИ-сервисов и чтение их pricing/promo страниц |
| `llm.py` | Вторая проверка находок моделью Groq, короткая заметка по условиям |
| `cloud.py` | Каталог, синхронизация с ботом, рассылка |
| `worker/` | Telegram-бот и API мини-аппа (Cloudflare Workers) |
| `overrides.json` | Ручные поправки по конкретным акциям (например, «нужно пополнение») |
| `blocked.json` | Копия скрытых акций (источник — бот) |
| `digest.json` | Что уже отправлено и настройки уведомлений |

Целевые модели и минимальные версии задаются в `detect.py` → `TARGETS`.

Секреты репозитория: `TELEGRAM_BOT_TOKEN`, `RADAR_CHAT_ID`, `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `GROQ_API_KEY`.

Тесты: `python3 -m unittest -v` и `node worker/test.mjs`.
