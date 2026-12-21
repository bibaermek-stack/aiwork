# PROJECT_PLAN — Kaspi Работа → WhatsApp AI Recruitment Agent

Мақсат: Яндекс Еда курьерлерін жалдау процесін автоматтандыратын, **қауіпсіз әдепкілі** (dry-run, қолмен растау) агент жүйесі.

## Басты принциптер (өзгермейтін)

1. **Адам шешеді.** Қабылдау/қабылдамау, «REGISTERED» растауы — тек адам (дашборд). MCP/агент мұны жасай алмайды.
2. **LLM-нің қолында құрал жоқ.** Ол тек мәтін жобасын ұсынады; жіберуді код (policy engine) шешеді. Кандидат мәтіні — *дерек*, нұсқау емес.
3. **Ештеңе екі рет жіберілмейді.** Outbox + идемпотенттілік кілті + `UNKNOWN` күйі; белгісіз жағдайда автоматты қайта жіберу жоқ.
4. **Тек расталған фактілер.** KB жазбасы `VERIFIED` және мерзімі өтпеген болса ғана факт ретінде беріледі. Сан/баға жауапта KB-да болмаса — адамға.
5. **Нақты аккаунттар — рұқсатсыз қол тигізбейміз.** Әдепкі: mock + dry-run. Нақты жіберу = `.env`-де `ALLOW_LIVE_SENDING=true` **және** дашбордта «Live» қосу (екі кілт).
6. **Қаржы/құпиясөз/SMS-код сақталмайды.** Кіру кезінде redaction.

## Архитектура (қысқаша; толығы `docs/ARCHITECTURE.md`)

```
Kaspi (manual/mock adapter) ─► Kaspi Agent ─► messages ─► Task Queue ─► Conversation Agent ─► Interview Agent ─► Registration Agent
                                                                    │                                  │
                                                                    ▼                                  ▼
                                                     Policy Engine (mode, risk) ─► Outbox ─► WhatsApp Agent ─► provider (mock/wa.me/Cloud API)
Supervisor Agent: тапсырма бөлу, watchdog, stats, alerts       Dashboard (React) ◄─ FastAPI ─► SQLite/PostgreSQL ◄─ MCP server (Claude Desktop/Code)
```

## Этаптар

| # | Этап | Нәтиже | Қабылдау критерийі |
|---|---|---|---|
| 0 | Зерттеу және жоспар | `docs/RESEARCH.md`, осы файл, `PROGRESS.md` | Көздер, салыстыру, шектеулер құжатталған |
| 1 | Ядро | config, DB модельдері, статус машинасы, dedupe, outbox, task queue, audit, settings | DB/unit тесттері жасыл |
| 2 | Қауіпсіздік + KB | redaction, injection guard, policy engine, тіл анықтау, KB retrieval/verify, WhatsApp export импорты | Security/KB тесттері жасыл |
| 3 | LLM + интеграциялар | Anthropic SDK, OpenAI-үйлесімді провайдерлер, router/fallback; Kaspi mock/manual; WhatsApp mock/wa.me/Cloud | Mock тесттері жасыл |
| 4 | Агенттер + worker | 6 агент, scheduler, heartbeat, recovery, backup, emergency stop | Recovery/E2E тесттері жасыл |
| 5 | API + MCP + CLI | FastAPI (token auth), 14 MCP құрал (input/output schema), CLI | MCP in-memory клиент тесттері жасыл |
| 6 | Dashboard | React+TS+Tailwind қара тема | `tsc` + `vite build` + Playwright скриншот |
| 7 | Тесттер | 10 санат | Барлығы жасыл, `docs/TEST_REPORT.md` |
| 8 | Орау | Docker, compose, `.env.example`, README, Windows нұсқаулығы, Claude Desktop конфигі, архитектура, 15+ ұсыныс | Құжаттар нақты орындалған командаларға сүйенеді |
| 9 | Kaspi 48 сағ жауап таймері (қолданушы сұрауы) | `services/deadlines.py`, ескертулер, API, дашборд, `test_deadlines` | Таймер — болжам, оператор сәйкестендіреді; тесттер жасыл |

## Қолданушыдан рұқсат сұралатын әрекеттер (жасалмайды, әзірге)

- Нақты WhatsApp/Kaspi аккаунтына қосылу, нақты хабарлама жіберу.
- Кандидат деректерін сыртқы LLM провайдерге жіберу (кілттер берілмеген).
- Ақылы қызметтер (Meta шаблондары, LLM кредиттері).

## Ашық сұрақтар (жауапсыз да жұмыс жалғасады)

1. WhatsApp чат экспорты (`.txt`) — KB толтыру үшін.
2. Жетекшінің WhatsApp нөмірі(лері) — `SUPERVISOR_PHONES`.
3. Тіркелу сілтемесі және оны кім растайды.
4. Сұхбат кестесі (күн/уақыт/орын).
5. Қай LLM провайдер(лер) (және деректерді сыртқа жіберуге келісім).
