# PROGRESS

Соңғы жаңарту: 2026-12-20

| Этап | Күйі |
|---|---|
| 0. Зерттеу және жоспар | ✅ аяқталды (`docs/RESEARCH.md`, `PROJECT_PLAN.md`) |
| 1. Ядро (config/DB/state machine/dedupe/outbox/queue) | ✅ аяқталды (21 тест) |
| 2. Қауіпсіздік + Knowledge Base | ✅ аяқталды (36 тест, барлығы 57) |
| 3. LLM + интеграциялар | ✅ аяқталды (+68 тест, барлығы 124) |
| 4. Агенттер + worker | ✅ аяқталды (+85 тест, барлығы 209) |
| 5. API + MCP + CLI | ✅ аяқталды (+40 тест, барлығы 249) |
| 6. Dashboard | ⬜ |
| 7. Тесттер | ⬜ |
| 8. Docker/құжаттар/финал | ⬜ |

## Журнал

- **0**: Репозиторий бос екені анықталды. WhatsApp чат экспорты берілмеген → KB толтырылмайды, импорттаушы жасалады. Kaspi Работа үшін жария API табылмады → `manual`/`mock` адаптер. Орта: Python 3.13, Node 22, mcp 2.4 (`MCPServer`), anthropic 2.23.
- **1**: SQLAlchemy модельдері, WAL SQLite, state machine (REGISTERED — тек адам), dedupe (аты бойынша автобіріктіру жоқ), outbox (idempotency, атомарлы claim, UNKNOWN күйі қайта жіберілмейді), task queue. 21 тест.
- **2**: Policy engine (`policy.py`), grounding (KB-да жоқ сандар → автожіберу жоқ), KB сервисі (DRAFT→VERIFIED тек адам, `valid_until`, gap queue), script-тер (kk/ru, фактсіз), WhatsApp экспорт импорттаушысы (тек DRAFT, телефон/құпия маскаланады, injection өткізіп жіберіледі). Табылған қате: құпиясөз regex-і ескерту мәтінін де «құпия» деп санады → `strict` режимі бөлінді. 36 тест.
- **3**: LLM: Claude (ресми `anthropic` SDK, effort=low, structured output, refusal өңдеу, server-side fallback), OpenRouter/DeepSeek/OpenAI/Ollama (OpenAI-үйлесімді httpx), router (circuit breaker, сыртқы провайдерге PII жіберілмейді, барлығы құласа → rule-based). Kaspi: `manual` (inbox JSON/қолмен) және `mock` адаптерлері — ресми API жоқ. WhatsApp: `mock`, `click_to_chat`, `cloud_api` (SENT/FAILED/UNKNOWN дәл ажыратылады, 131047 → template, HMAC вебхук). `delivery.py`: тоқтату/тыныш сағат/rate limit/allowlist/растау дәлелі/екі кілт (dry-run)/атомарлы claim/UNKNOWN қайта жіберілмейді. 68 жаңа тест (httpx.MockTransport, фейк SDK клиенті, 6 параллель ағын жарысы).
- **4**: Агенттер: `extract.py` (kk/ru ниет, аты/қала/көлік; ойдан ештеңе қоспайды), `conversation.py` (тек VERIFIED KB; жауап жоқ → gap + адамға; төлем/залог тақырыбы → әрқашан адамға; құпия → ескерту; injection → бекітусіз кетпейді; «тіркелдім» ≠ REGISTERED; бас тарту → CLOSED), `registration.py` (сілтеме тек адам бекіткен болса; есеп тек адам растаған соң, бір рет), `supervisor.py` (қалпына келтіру, жауапсыз кандидат, follow-up лимитімен, еске салу, статистика, pending tasks), `services/{interviews,ingest,health,stats}.py`, `worker/runner.py` (job оқшаулау + экспоненциалды backoff, PAUSED/STOPPED/emergency, бір ғана worker, task queue, backup ротациясы, heartbeat). Қатарынан E2E: NEW → … → SUPERVISOR_NOTIFIED (барлық адам-қақпалары). Табылған қателер: тегі қазақша әріпті («Серіков») орысша жазған кандидатқа қазақша жауап кететін (тіл анықтау түзетілді); «передумал» шатасуы (қайта қызыққанды бас тартты деп жабатын) түзетілді; `auto_confidence` синтетикалық KB-да калибрленді (0.75 → 0.6, `tests/test_kb_calibration.py`); follow-up қабаттасып жиналатын қате.
- **5**: `services/ops.py` (API мен MCP-ке ортақ көрініс/операция қабаты: телефон маскаланады, MCP-ге кандидат мәтіні «сенімсіз» деп белгіленеді), `api.py` (FastAPI: `API_TOKEN`-сіз іске қосылмайды, Bearer/`X-API-Key`, `X-Operator` → адам актері, тек конфигурацияланған CORS, қауіпсіздік тақырыптары, қателер 403/404/409/422-ге бейнеленеді; кандидаттар, approvals, KB, баптаулар, supervisors, start/pause/stop/emergency-stop, backup, WhatsApp вебхук — HMAC міндетті, тек жеткізу статустары қолданылады, кіріс WhatsApp мәтіні әдейі еленбейді), `mcp_server/server.py` (дәл 14 құрал, input+output схема; `update_candidate_status` тек CONTACTED/REGISTRATION_PENDING/NEEDS_HUMAN_REVIEW; `send_approved_*` тек адам бекіткен жолды жібереді; MCP-де approve мүмкіндігі жоқ), `cli.py` (init-db, gen-token, kb-seed, kb-import [әдепкі dry-run], backup, health, supervisors, purge-pii [dry-run, `--yes`], serve [127.0.0.1 ғана, токенсіз бас тартады], worker). Табылған қате: `prepare_report` расталмаған тіркеуге BLOCKED жол сақтап, worker оны қайта-қайта жасай беретін еді → енді расталмағанда тек превью (ештеңе сақталмайды), жоғалған supervisor болса — pending task `report_missing` + alert; есеп бір курьерге тек бір рет. 40 жаңа тест (API 18, MCP 16, CLI 9, агент +2).
