# Kaspi Работа → WhatsApp AI Recruitment Agent

Яндекс Еда курьерлерін жалдау процесін жеңілдететін **адам бақылайтын** AI көмекші: Kaspi Работа кандидаттарының
хабарламаларын өңдейді, жауап жобасын (қазақша/орысша) жасайды, сұхбат тағайындауға көмектеседі, тіркелу күйін қадағалайды
және **адам растаған** тіркелген курьер туралы жетекшіге WhatsApp есебін дайындайды.

```
Зарегистрирован курьер ✅

ФИО: [Аты-жөні]

Город: [Қала]
```

> **Негізгі принцип: әдепкіде ештеңе сыртқа жіберілмейді.** Жүйе mock + dry-run режимінде іске қосылады. Нақты жіберу үшін екі
> бөлек кілт қажет (`.env` + дашборд), ал қабылдау/қабылдамау, «тіркелді» растауы, білім қорын растау — тек адамның қолында.

## Нақты күй (тексерілгені және тексерілмегені)

| | Күйі |
|---|---|
| Backend, агенттер, worker, Outbox, MCP (14 құрал), CLI, дашборд | ✅ жазылған; **313 тест өтті, coverage 91 %** (`docs/TEST_REPORT.md`) |
| Дашборд нақты браузерде (Chromium, Playwright smoke) | ✅ бір сценарий: токен, бекіту, AUTO/Live растаулары, XSS инертті |
| MCP сервер stdio процесі ретінде (бөлек cwd, ортақ `.env`) | ✅ тестпен |
| Kaspi Работа | ⚠️ **ресми API жоқ.** `manual` (оператор хабарламаны қояды / inbox JSON) және `mock` ғана. Нақты Kaspi-мен жұмыс істеген емес. Android/UI автоматтандыру әдейі жасалмаған (банк қосымшасы, шарттар) |
| WhatsApp Meta Cloud API | ⚠️ код бар, **тек mock-пен тексерілген**; нақты аккаунт/шаблонмен сыналмаған |
| LLM провайдерлері (Claude, OpenRouter, DeepSeek, OpenAI, Ollama) | ⚠️ код бар, **тек fake/mock-пен тексерілген**; кілт жоқ; қазақша жауап сапасы өлшенбеген. Кілтсіз `rule_based` режимі жұмыс істейді |
| Білім қоры (KB) | ⚠️ **бос.** WhatsApp чат экспорты берілмегендіктен ештеңе ойдан қосылмаған; импорттаушы DRAFT жасайды, supervisor растайды |
| Docker | ⚠️ `docker compose config` өтті; **образ құрастырылмаған** (ортада Docker daemon жоқ) |
| Windows | ⚠️ нұсқаулық бар, **Windows-та орындалмаған** |

## Жылдам бастау (Linux / macOS)

Талап: Python 3.11+ (3.13 тексерілген), Node 22 (дашборд құрастыру үшін).

```bash
git clone https://github.com/bibaermek-stack/aiwork.git && cd aiwork
python3 -m venv .venv && . .venv/bin/activate
pip install -e backend                 # тесттер үшін: pip install -e "backend[dev]"

cp .env.example .env                   # .env-ті ЕШҚАШАН git-ке салмаңыз (.gitignore жабады)
recruiter gen-token                    # шыққан жолды .env ішіндегі API_TOKEN= қатарына қойыңыз

(cd frontend && npm ci && npm run build)   # дашборд (бір рет)

recruiter init-db
recruiter kb-seed                      # бос KB плейсхолдерлері (фактілер жоқ — supervisor толтырады)
recruiter supervisors add --name "Аты Жөні" --phone "+77001234567" --city Almaty

recruiter serve                        # терминал 1: API + дашборд → http://127.0.0.1:8000
recruiter worker                       # терминал 2: фондық worker
recruiter health                       # жүйені тексеру (0 = дұрыс)
```

Командаларды репо түбірінен іске қосыңыз (`.env` пен `./data` соған қатысты). `recruiter serve` токенсіз іске қосылмайды және тек `127.0.0.1`-де тыңдайды.

Demo (синтетикалық деректер, тек бос DB-ге; нақты деректі ешқашан араластырмаңыз):
```bash
KASPI_ADAPTER=mock WHATSAPP_PROVIDER=mock DATA_DIR=./data/demo DATABASE_URL=sqlite:///./data/demo/demo.db \
  python backend/scripts/seed_demo.py
```

### Docker

```bash
cp .env.example .env     # API_TOKEN-ды толтырыңыз:  docker compose run --rm api recruiter gen-token
docker compose up -d --build                       # дашборд: http://127.0.0.1:8000
docker compose --profile ollama up -d              # қосымша: жергілікті LLM (деректер сыртқа шықпайды)
```
Порт тек хосттың `127.0.0.1`-інде жарияланады; деректер `recruiter-data` аталған томда; `.env` және `data` образға кірмейді. **Образ бұл ортада құрастырылып тексерілмеген.**

### Windows

`docs/INSTALL_WINDOWS.md` (орындалып тексерілмеген).

## Бірінші іске қосудан кейін не істеу керек (чек-парақ)

1. **Баптаулар** бетінде supervisor нөмірін қосыңыз (есеп тек allowlist-ке кетеді).
2. **Білім қоры**: чат экспортыңыз болса — `recruiter kb-import чат.txt --staff "Аты1,Аты2"` (алдымен dry-run, `--apply` — сақтау). Барлық жазба **DRAFT** болады: әрқайсысын оқып, дұрыс болса «растау» басыңыз. Расталмаған және мерзімі өткен факт кандидатқа ешқашан берілмейді. Баға/табыс — тек сіз растаған күйінде.
3. **Тіркелу сілтемесін** орнатыңыз және оны кім растайтынын белгілеңіз (сілтеме адам бекітпейінше кандидатқа берілмейді).
4. **Сұхбат слоттарын** енгізіңіз.
5. Режимді таңдаңыз (төменде). Әдепкі — `MANUAL`.
6. LLM таңдаңыз (`LLM_PROVIDER_CHAIN`). Әдепкі `rule_based` (LLM-сіз, шаблон негізінде). Сыртқы провайдерге кандидаттың жеке деректері **жіберілмейді** (`LLM_SEND_PII_TO_EXTERNAL=false`); кілт қосуды өзіңіз шешесіз.

## Күнделікті жұмыс

1. Kaspi Работа-дағы жаңа хабарламаны **Кандидаттар → хабарлама қою** арқылы енгізіңіз (немесе `data/inbox/*.json` ішіне тастаңыз):
   ```json
   {"external_id": "kaspi-123", "name": "Аты Жөні", "city": "Алматы", "text": "Сәлем, жұмыс туралы білгім келеді"}
   ```
   Өріс: `text` немесе `name` міндетті; `external_id` қайталанса, хабарлама екінші рет сақталмайды.
2. Worker жауап жобасын дайындайды → **Бекіту** бетінде көресіз (мәтін толық көрінеді; өңдеп бекітуге болады).
3. Бекіткен соң, Kaspi хабарламасы үшін мәтінді **Kaspi чатына өзіңіз көшіріп** жіберіп, «жіберілді» деп белгілейсіз (Kaspi-ге автоматты жіберу жоқ).
4. Сұхбат: кандидат слотты таңдайды → растау хабары бекітіледі → сосын ғана «сұхбат тағайындалды». Келді/келмеді — сіз белгілейсіз.
5. Тіркелу: кандидат «тіркелдім» десе де, бұл **дәлел емес**. Нақты тексергеннен кейін кандидат карточкасында «тіркелуді растау» басасыз → supervisor есебі жобасы жасалады → сіз бекітесіз → жіберіледі (бір курьерге бір рет).
6. **Шолу** бетінде KPI, агент күйлері, ескертулер, «адам назары керек» тізімі.

**Басқару:** Start / Pause / Stop, **Emergency stop** (бір басу; тазалау — растаумен). `UNKNOWN` жеткізуді (байланыс үзілген) жүйе қайта жібермейді: WhatsApp-та өзіңіз тексеріп, «жіберілді» немесе «жіберілмеді → RESEND» дейсіз.

## Режимдер

| Режим | Мінезі |
|---|---|
| **MANUAL** (әдепкі) | AI тек жоба жазады; барлығын оператор бекітеді |
| **SEMI_AUTO** | Расталған KB бойынша қарапайым жауаптар автоматты дайындалады; маңызды шешімдер мен жаңа хабарлама түрлері бекітуді қажет етеді |
| **AUTO** | Алдын ала рұқсат етілген әрекеттер өздігінен орындалады, ерекшеліктер операторға кетеді. Қосу үшін дашбордта «AUTO» деп теру керек |

Нақты жіберу (**Live**): `.env`-де `ALLOW_LIVE_SENDING=true` **және** дашбордта Live қосу («LIVE» теру). Екеуінің бірі жоқ болса — `DRY_RUN_SENT` (ештеңе шықпайды).

## MCP (Claude Desktop / Claude Code)

```bash
# Claude Code
sh deploy/claude_code_mcp.example.sh        # алдымен ішіндегі жолдарды түзетіңіз
```
Claude Desktop: `deploy/claude_desktop_config.example.json` (Windows) немесе `deploy/claude_desktop_config.linux-mac.example.json`. Кілттер MCP конфигіне жазылмайды — сервер `RECRUITER_ENV_FILE` көрсететін жеке `.env`-ті оқиды (API/worker-мен бір баптау).

| Құрал | Не істейді |
|---|---|
| `get_new_candidates`, `get_candidate_messages` | жаңа кандидаттар / әңгіме (телефон маскаланған, кандидат мәтіні «сенімсіз» деп белгіленген) |
| `draft_candidate_reply` | жауап жобасы (жібермейді) |
| `send_approved_reply` | **тек бекітілген** жолды жеткізеді |
| `save_candidate`, `update_candidate_status` | кандидатты сақтау; тек `CONTACTED` / `REGISTRATION_PENDING` / `NEEDS_HUMAN_REVIEW` (REGISTERED/CLOSED — тек адам) |
| `schedule_interview`, `get_registration_status` | сұхбат слоты; тіркелу күйі (дәлел деңгейімен) |
| `prepare_whatsapp_report`, `send_approved_whatsapp_report` | есеп жобасы (тек расталған тіркеліске); **бекітілген** есепті жіберу |
| `get_daily_statistics`, `get_pending_tasks`, `check_system_health` | статистика, адамды күтіп тұрған істер, денсаулық |
| `search_knowledge_base` | тек VERIFIED, мерзімі өтпеген фактілер |

MCP-де бекіту/KB растау/Live қосу/тіркелуді растау құралдары **жоқ** (тестпен қорғалған).

## Тестілеу

```bash
pip install -e "backend[dev]"
cd backend
python -m pytest tests -p no:cacheprovider --cov=recruiter -q   # 313 тест, ~35 с
ruff check recruiter tests scripts
cd ../frontend && npx tsc --noEmit && npm run build
```
Браузер smoke-тесті (`test_ui_smoke`) Node + Playwright + `frontend/dist` болса ғана жүреді, әйтпесе өткізіледі. Толық нәтиже мен ашық шектеулер — `docs/TEST_REPORT.md`.

## Құрылым

```
backend/recruiter/   agents/ (conversation, registration, supervisor, extract) · services/ (outbox, delivery, pipeline, …)
                     kb/ · llm/ · integrations/ (kaspi, whatsapp) · mcp_server/ · worker/ · api.py · cli.py
backend/tests/       313 тест
frontend/            React + TypeScript + Tailwind дашборды, e2e/smoke.cjs
deploy/              Claude Desktop / Claude Code MCP конфиг үлгілері
docs/                RESEARCH · ARCHITECTURE · TEST_REPORT · IMPROVEMENTS · LICENSES · INSTALL_WINDOWS
```

## Құжаттар

| Файл | Мазмұны |
|---|---|
| `docs/RESEARCH.md` | Kaspi Работа, WhatsApp, MCP, технологиялар салыстыруы, шектеулер, көздер |
| `docs/ARCHITECTURE.md` | Диаграммалар, күй машиналары, қауіпсіздік қақпалары ↔ тесттер |
| `docs/TEST_REPORT.md` | Нақты тест нәтижелері, табылған қателер, **тексерілмегендер** |
| `docs/IMPROVEMENTS.md` | Енгізілген 30 жақсарту және 15 ұсыныс (сіздің шешіміңіз қажет) |
| `docs/LICENSES.md` | Тәуелділік лицензиялары |
| `docs/INSTALL_WINDOWS.md` | Windows орнату |
| `PROJECT_PLAN.md`, `PROGRESS.md` | Жоспар және кезең-кезеңімен журнал |

## Қауіпсіздік қысқаша

API кілттері тек `.env`-де (git-те жоқ, тест тексереді) · жеке деректер `data/`-да (git/Docker-ге түспейді) · құпиясөз/SMS-код/карта сақталмайды ·
Kaspi қаржы функцияларына қол жеткізу жоқ · кандидаттарды автоматты бағалау/ранжирлеу жоқ · чаттағы нұсқаулар агентті басқара алмайды (LLM-де құрал жоқ) ·
әрекеттер аудитке жазылады · `recruiter purge-pii --days N` — сақтау мерзімі.
