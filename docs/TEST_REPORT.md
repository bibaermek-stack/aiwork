# Тест есебі (Stage 7)

Күні: 2026-12-21. Барлық сандар — осы жұмыс ортасында нақты іске қосудан алынған.
Ешқандай нақты аккаунт, нақты WhatsApp/LLM/Kaspi шақырылған жоқ: барлық тест синтетикалық
кандидаттармен және mock/fake-пен жүреді (ТЗ 12-бөлімі: «алдымен синтетикалық кандидаттармен»).

## 1. Қорытынды

| Тексеру | Нәтиже |
|---|---|
| `pytest` (backend) | **313 тест өтті**, 0 сәтсіз (305 — Stage 7; +8 — Stage 8 `test_packaging`) |
| Coverage (`recruiter/`) | **91 %** (4953 жол, 435 қамтылмаған) |
| `ruff check recruiter tests scripts` | қате жоқ |
| `tsc --noEmit` (frontend) | қате жоқ |
| `npm run build` | сәтті (JS 338 kB / 101 kB gzip) |
| `bandit -r recruiter` | 0 ескерту (төменде — не түзетілді) |
| `pip-audit` | белгілі осалдық жоқ |
| `npm audit` | 0 осалдық |
| Құпия сканері (репо файлдары) | нақты кілт табылмады; `.env` және DB git-те жоқ |
| Ескертулер қатесі | `ResourceWarning` және unraisable ескертулері **қате ретінде** саналады (DB-қосылым ағып кетсе, тест құлайды) |

Іске қосу: `cd backend && python -m pytest tests -p no:cacheprovider --cov=recruiter -q` (~35 с).

## 2. ТЗ санаттары → тест файлдары

| ТЗ санаты | Файлдар | Тест |
|---|---|---|
| Unit | `test_extract` (38: kk/ru ниет, аты/қала/көлік), `test_kb_policy` (36: policy, grounding, құпия маскалау), `test_llm` (22), `test_kb_calibration` (2) | 98 |
| Integration | `test_agents` (28), `test_delivery` (26), `test_worker` (15), `test_api` (20), `test_cli` (9) | 98 |
| MCP | `test_mcp` — дәл 14 құрал, input/output схема, валидация, approve мүмкіндігі жоқ, телефон маскаланады, кандидат мәтіні «сенімсіз» | 16 |
| Database | `test_core_db` (21), `test_db_dedupe` (20: PRAGMA, FK, idempotency unique, 8 параллель жазушы, backup→restore, backup жүктеме астында) | 41 |
| WhatsApp API Mock | `test_integrations` (19: `httpx.MockTransport`, SENT/FAILED/UNKNOWN, 131047→template, HMAC), `test_delivery` | 45 |
| Duplicate Candidate | `test_db_dedupe` (6 телефон форматы → бір кандидат; аты нұсқалары флагталады, **ешқашан автобіріктірілмейді**; әртүрлі аттар флагталмайды; қос флаг жоқ), `test_core_db`, `test_agents` | 20+ |
| Error Recovery | `test_worker` (job оқшаулау, backoff, PAUSED/STOPPED/emergency, бір worker), `test_delivery` (SENDING-де құлау → UNKNOWN, қайта жіберілмейді), **`test_crash_recovery`** (нақты `worker` процесі, 1200 файл, `SIGKILL`, қайта іске қосу: әр хабарлама дәл бір рет, `integrity_check` ok) | 15+26+1 |
| Human Approval | `test_agents`, `test_delivery`, `test_api`, `test_mcp`, `test_e2e_api` (REGISTERED, KB verify, outbox approve, emergency-clear, merge, live arming — тек адам) | көп файлда |
| E2E | `test_worker` (NEW→SUPERVISOR_NOTIFIED), **`test_e2e_api`** (толық жол тек HTTP арқылы, әр қадамның адам актері аудитте), **`test_ui_smoke`** (нақты Chromium: 23 тексеру) | 3 |
| Security | **`test_security_repo`** (13), **`test_security_http`** (17), `test_kb_policy`, `test_delivery`, `test_api`, `test_mcp` | 30+ |
| Packaging (Stage 8) | **`test_packaging`** (8): `.env.example` барлық баптауды құжаттайды және артық кілті жоқ, құпиясы жоқ, әдепкілерге тең; `RECRUITER_ENV_FILE` кез келген cwd-ден; compose тек `127.0.0.1`, құпия жоқ, `cap_drop`; Dockerfile/.dockerignore `.env` мен `data`-ны суретке қоспайды; Claude Desktop үлгілерінде кілт жоқ; **нақты `recruiter-mcp` stdio процесі** (басқа cwd, ортақ `.env`) 14 құралды қайтарады | 8 |

`test_security_repo` (репо деңгейіндегі «теріс мүмкіндік» тесттері): `.env`/DB git-ignore және tracked емес;
құпия-үлгі сканері (Anthropic/OpenRouter/OpenAI/AWS/GitHub/Slack/Meta токендері, private key, меншіктелген құпиялар);
кандидатты автоматты бағалайтын/қорғалған белгілер бағандары жоқ (`duplicate_flags.score` — тек аты ұқсастығы); Kaspi
адаптерлерінде қаржы/құпиясөз мүмкіндігі жоқ; құпиясөз/SMS өрістері жоқ; UI-автоматтандыру және бейресми WhatsApp
кітапханалары импортталмайды; WhatsApp `send_*` тек `services/delivery.py` + `integrations/whatsapp.py` ішінде
(AST тексеру); LLM қабатында `tools=` жоқ; MCP кодында approve/verify/arm жоқ; хабарлама мәтіні логқа жазылмайды.

`test_security_http`: сұраныс денесінің шегі (413; Content-Length және chunked; файл жүктеу жолы жалғыз ерекшелік),
SQL-injection үлгісіндегі `q`/`status`, бұзылған JSON/id → 500 жоқ, CRLF/жалған оператор аты тазаланады,
статикалық path traversal жабық, openapi-да құпия жоқ, қате токен/схема/URL-токен қабылданбайды, XSS мәтіні
инертті JSON+`nosniff` ретінде қайтады, webhook HMAC, құпиясөз/SMS кодтары сақталмайды.

`test_ui_smoke` (Playwright + нақты uvicorn + синтетикалық деректер): қате токен, кириллица оператор аты, токен тек
`sessionStorage`-та, KPI/dry-run көрінеді, **XSS payload кандидат мәтінінде мәтін болып көрінеді және «сенімсіз» деп
белгіленеді** (`window.__xss` орындалмайды), UI арқылы бекіту жобаны кезектен шығарады, Live батырмасы
`ALLOW_LIVE_SENDING=true` жоқ кезде өшірулі, AUTO режимі терумен ғана («AUT» — өшірулі, «AUTO» — қосулы),
emergency stop баннері және тазалау растауы, RU ауыстыру, шығу токенді ұмытады, консоль қатесі және сәтсіз API
шақыруы жоқ. Node/Playwright/браузер/`frontend/dist` жоқ болса — тест автоматты **өткізіп жіберіледі**.

## 3. Мутациялық тексеру (тесттер шынымен ұстай ма?)

Әдейі бұзып көрілді — тест құлауы керек еді, құлады:
- құпия сканері: 5 жасанды бұзушылық (жалған кілт, `.env` tracked, т.б.) — барлығы табылды;
- сұраныс денесі шегі, статикалық path traversal қорғанысы, оператор атын тазалау алынды → `test_security_http` құлады;
- `dangerouslySetInnerHTML` енгізілді → UI smoke (XSS) құлады.

## 4. Тесттер тауып, түзеткен қателер

Stage 7 және алдыңғы кезеңдерде тесттер/нақты іске қосу бұларды ашты (барлығы түзетілді + регрессия тесті бар):

1. Сұраныс денесіне **ешқандай шек жоқ еді** (аутентификациясыз webhook ашық) → `BodyLimitMiddleware` (әдепкі 1 МБ, `/api/kb/import-file` — 32 МБ).
2. SQLite қосылымдары ағып жатты (36 `ResourceWarning`) → CLI тек өзі ашқан қосылымдарды жабады, тест fixture-і әр тесттен кейін DB-ны жабады, ескертулер енді қате.
3. `prepare-report` супервайзері жоқ кезде әр басқанда жаңа BLOCKED жол жасайтын → тек превью (`NO_SUPERVISOR`).
4. Оператор есімі кириллица болса, браузер `X-Operator` тақырыбын қабылдамай, барлық сұраныс құлайтын → `encodeURIComponent` + `unquote`.
5. Chromium-да kk локаль деректері жоқ («-2 min») → қолмен форматтау.
6. Бекіту бетінде есеп мәтінінің соңғы жолы кесілетін → автоөсетін textarea.
7. Тіл анықтау: қазақша әріпті тегі бар орысша жазған кандидатқа қазақша жауап кететін; «передумал» шатасуы.
8. Құпиясөз regex-і ескерту мәтінін де «құпия» деп санайтын → `strict` режимі бөлінді.
9. Follow-up қабаттасып жиналатын қате.
10. **bandit** (осы кезең): SHA-1 кілттері `usedforsecurity=False` болды (қауіпсіздік үшін емес, тек ID); екі `assert` нақты тексеруге ауыстырылды (`python -O` астында жоғалмайды); backoff jitter `random` — қауіпсіздікке қатысы жоқ екені белгіленді.

Тесттерді жазу кезіндегі өз қателерім (код емес, тест қателері): `Outbox.original_body` NOT NULL; `pytest.raises`
сессия контекстінің ішінде тұрды; жоқ күй `MANUAL_SENT`; дашборд API супервайзер нөмірін маскаламайды деген қате
болжам (оператор кімге кететінін көруі керек, маскалау тек MCP-де).

## 5. Қамтылмаған / тексерілмеген (ашық айтамыз)

- **Нақты Meta WhatsApp Cloud API** — тек `httpx.MockTransport` арқылы; нақты аккаунт, шаблон мақұлдау, жеткізу статустары тексерілмеген.
- **Нақты LLM провайдерлері** (Claude, OpenRouter, DeepSeek, OpenAI, Ollama) — тек фейк клиент/mock transport; нақты жауап сапасы, баға, тіл (қазақша) сапасы өлшенбеген. API кілті жоқ.
- **Нақты Kaspi Работа** — ресми API жоқ; `mock` және `manual` адаптерлері ғана. Нақты хабарламалармен жұмыс істеген емес.
- **Docker** — тек `docker compose config` (және `--profile ollama`) өтті; **Dockerfile құрастырылмаған, контейнерлер іске қосылмаған** (ортада Docker daemon жоқ: `/var/run/docker.sock` жоқ). Healthcheck, `USER app`, `/data` жазу құқығы практикада тексерілмеген.
- **Windows** — орнату нұсқаулығы жазылады, бірақ Windows-та орындалып көрілмеген. Орта — Linux.
- **Нақты Claude Desktop-та MCP** қосылып көрілмеген. Сервер MCP SDK-ның in-memory клиентімен (`test_mcp`) және нақты stdio процесі ретінде SDK клиентімен (`test_packaging`) тексерілген, бірақ Claude Desktop өзі емес.
- **Frontend unit-тесттері жоқ**; тек `tsc`, build және Playwright smoke (бір сценарий, Chromium ғана, Firefox/Safari/мобильді емес).
- **Coverage саңылаулары**: `services/alerts.py` 71 %, `services/outbox.py` 78 %, `services/interviews.py` 80 %, supervisor агенті 80 %, `conversation.py` 84 %, `pipeline.py` 84 %, `worker/runner.py` 85 %, `api.py` 88 %. Қамтылмаған жолдар көбіне сирек қате тармақтары.
- **Жүктеме/өнімділік тесті жоқ** (тек 1200 файлдық crash тесті және 8 параллель жазушы).
- **PostgreSQL** тексерілмеген (әдепкі SQLite WAL; профиль compose-та тек опция).
- **Синтетикалық KB**: нақты WhatsApp чат экспорты берілмегендіктен, KB импорты нақты деректермен сыналмаған; тек синтетикалық экспортта.
- Тесттердегі кандидат диалогтары — синтетикалық; нақты кандидаттардың жазу стилі (қателер, аралас тіл, сленг) толық қамтылмауы мүмкін.
