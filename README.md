# AI Deal Radar

Личный радар бесплатных акций на **Claude Opus 5.5+** и **GPT Astra 6.2+**: кредиты, триалы, бесплатные токены, промокоды.

## Как работает

GitHub Actions (`.github/workflows/radar.yml`) по расписанию:

1. `cloud.py bot` — отвечает владельцу в Telegram (`/list`, `/status`, `/help`) и принимает жалобы «Акция не работает».
2. `cloud.py collect` — собирает источники и пишет `docs/catalog.json`.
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
| `cloud.py` | Каталог, бот, рассылка |
| `overrides.json` | Ручные поправки по конкретным акциям (например, «нужно пополнение») |
| `blocked.json` | Акции, убранные кнопкой «Не работает» |
| `digest.json` | Что уже отправлено и позиция чтения сообщений Telegram |

Целевые модели и минимальные версии задаются в `detect.py` → `TARGETS`.

Секреты репозитория: `TELEGRAM_BOT_TOKEN`, `RADAR_CHAT_ID` (id личного чата владельца).

Тесты: `python3 -m unittest -v`.
