# PROGRESS

Соңғы жаңарту: 2026-12-20

| Этап | Күйі |
|---|---|
| 0. Зерттеу және жоспар | ✅ аяқталды (`docs/RESEARCH.md`, `PROJECT_PLAN.md`) |
| 1. Ядро (config/DB/state machine/dedupe/outbox/queue) | ✅ аяқталды (21 тест) |
| 2. Қауіпсіздік + Knowledge Base | ✅ аяқталды (36 тест, барлығы 57) |
| 3. LLM + интеграциялар | ✅ аяқталды (+68 тест, барлығы 124) |
| 4. Агенттер + worker | ⏳ жұмыста |
| 5. API + MCP + CLI | ⬜ |
| 6. Dashboard | ⬜ |
| 7. Тесттер | ⬜ |
| 8. Docker/құжаттар/финал | ⬜ |

## Журнал

- **0**: Репозиторий бос екені анықталды. WhatsApp чат экспорты берілмеген → KB толтырылмайды, импорттаушы жасалады. Kaspi Работа үшін жария API табылмады → `manual`/`mock` адаптер. Орта: Python 3.13, Node 22, mcp 2.4 (`MCPServer`), anthropic 2.23.
- **1**: SQLAlchemy модельдері, WAL SQLite, state machine (REGISTERED — тек адам), dedupe (аты бойынша автобіріктіру жоқ), outbox (idempotency, атомарлы claim, UNKNOWN күйі қайта жіберілмейді), task queue. 21 тест.
- **2**: Policy engine (`policy.py`), grounding (KB-да жоқ сандар → автожіберу жоқ), KB сервисі (DRAFT→VERIFIED тек адам, `valid_until`, gap queue), script-тер (kk/ru, фактсіз), WhatsApp экспорт импорттаушысы (тек DRAFT, телефон/құпия маскаланады, injection өткізіп жіберіледі). Табылған қате: құпиясөз regex-і ескерту мәтінін де «құпия» деп санады → `strict` режимі бөлінді. 36 тест.
- **3**: LLM: Claude (ресми `anthropic` SDK, effort=low, structured output, refusal өңдеу, server-side fallback), OpenRouter/DeepSeek/OpenAI/Ollama (OpenAI-үйлесімді httpx), router (circuit breaker, сыртқы провайдерге PII жіберілмейді, барлығы құласа → rule-based). Kaspi: `manual` (inbox JSON/қолмен) және `mock` адаптерлері — ресми API жоқ. WhatsApp: `mock`, `click_to_chat`, `cloud_api` (SENT/FAILED/UNKNOWN дәл ажыратылады, 131047 → template, HMAC вебхук). `delivery.py`: тоқтату/тыныш сағат/rate limit/allowlist/растау дәлелі/екі кілт (dry-run)/атомарлы claim/UNKNOWN қайта жіберілмейді. 68 жаңа тест (httpx.MockTransport, фейк SDK клиенті, 6 параллель ағын жарысы).
