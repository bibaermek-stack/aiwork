# Лицензиялар

Лицензиялар **орнатылған пакеттердің метадеректерінен** оқылды (`importlib.metadata` — Python; `node_modules/*/package.json` — npm), 2026-12-21.
Бұл заңгерлік кеңес емес; коммерциялық таратар алдында тікелей тәуелділіктердің және транзитивті пакеттердің лицензиясын қайта тексеріңіз.

## Жоба коды

Жобаның өз коды үшін лицензия файлы **әлі таңдалмаған** (репоға `LICENSE` қосылмаған) — бұл иесінің шешімі. Лицензиясыз код әдепкіде барлық құқық сақталған деп саналады.

## Python (backend)

| Пакет | Нұсқа | Лицензия | Қолданылуы |
|---|---|---|---|
| fastapi | 0.168.3 | MIT | HTTP API |
| uvicorn | 0.58.0 | BSD-3-Clause | ASGI сервері |
| sqlalchemy | 2.1.10 | MIT | ORM / DB |
| pydantic | 2.14.4 | MIT | схемалар |
| pydantic-settings | 2.16.4 | MIT | `.env` конфигі |
| httpx | 0.29.0 | BSD-3-Clause | WhatsApp Cloud API, OpenAI-үйлесімді провайдерлер |
| mcp | 2.4.0 | MIT | MCP сервері |
| anthropic | 2.23.0 | Apache-2.0 | Claude (ресми SDK) |
| tzdata | 2026.6 | Apache-2.0 | уақыт белдеулері (Windows-та қажет) |
| psycopg (тек `postgres` опциясы) | 3.3.10 | **LGPL-3.0-only** | PostgreSQL драйвері — әдепкі орнатуға кірмейді; тексерілмеген |
| pytest / pytest-cov / ruff / pyyaml (dev) | 9.2.0 / 7.1.0 / 0.17.8 / 6.0.5 | MIT | тесттер, линтер |
| bandit / pip-audit (тек тексеру үшін, тәуелділік емес) | 1.9.4 / 2.10.1 | Apache-2.0 | қауіпсіздік сканері |

## npm (frontend)

| Пакет | Нұсқа | Лицензия |
|---|---|---|
| react, react-dom | 19.3.1 | MIT |
| vite | 7.3.8 | MIT |
| @vitejs/plugin-react | 5.2.0 | MIT |
| tailwindcss, @tailwindcss/vite | 4.3.5 | MIT |
| typescript | 5.9.3 | Apache-2.0 |
| @types/react, @types/react-dom | 19.3.4 / 19.3.0 | MIT |

Қосымша: Playwright (`frontend/e2e/smoke.cjs` смоук-тесті үшін, жобаның тәуелділігі емес — орта әзірлеу ортасында алдын ала орнатылған) — Apache-2.0.

## Docker суреттері (контейнерлер құрастырылып тексерілмеген)

| Сурет | Лицензия (жоғарғы деңгей) |
|---|---|
| `python:3.13-slim` | Python — PSF; Debian пакеттері — өз лицензиялары |
| `node:22-slim` (тек құрастыру кезеңі) | Node — MIT; Debian |
| `ollama/ollama` (қосымша профиль) | MIT |

## Қарастырылып, қосылмағандар

| Нұсқа | Себеп |
|---|---|
| n8n | Sustainable Use License (бастапқы код ашық, бірақ OSI «open source» емес; коммерциялық шектеулер) — ядроға қосылмады |
| whatsmeow / Baileys / whatsapp-web.js және оларға негізделген MCP | WhatsApp шарттарына қайшы, нөмір бұғатталуы мүмкін (`docs/RESEARCH.md` §2) |
| Android UI-автоматтандыру (Appium / uiautomator2 / scrcpy) Kaspi үшін | Банк қосымшасы, ToS және қауіпсіздік қаупі (`docs/RESEARCH.md` §1) |
