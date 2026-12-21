# Архитектура

Бұл құжат кодтағы нақты құрылымды сипаттайды (`backend/recruiter/`). Диаграммалар GitHub-та Mermaid ретінде көрінеді.

## 1. Жалпы көрініс

```mermaid
flowchart LR
    subgraph IN["Кіріс"]
        K["Kaspi Работа<br/>(ресми API жоқ)"]
        M["manual adapter:<br/>оператор қояды / inbox JSON"]
        MK["mock adapter:<br/>синтетикалық"]
    end
    K -. "оператор көшіреді" .-> M

    subgraph CORE["Backend (Python / FastAPI / SQLAlchemy)"]
        ING["Kaspi Agent<br/>ingest + дубликатсыз сақтау"]
        Q["Task Queue + Scheduler<br/>retry/backoff, heartbeat"]
        CONV["Conversation Agent<br/>kk/ru, тек VERIFIED KB"]
        INT["Interview Agent<br/>слот → растау хабары"]
        REG["Registration Agent<br/>сілтеме, дәлел деңгейі"]
        SUP["Supervisor Agent<br/>watchdog, stats, follow-up"]
        POL["Policy Engine<br/>режим, тәуекел, grounding"]
        OUT[("Outbox<br/>idempotency, UNKNOWN")]
        DEL["WhatsApp Agent / delivery<br/>allowlist, quiet hours, rate limit"]
        KB[("Knowledge Base<br/>DRAFT → VERIFIED (адам)")]
        LLM["LLM router<br/>ollama / anthropic / openrouter / deepseek / openai<br/>→ rule_based fallback"]
        DB[("SQLite WAL<br/>(PostgreSQL — опция)")]
    end

    M --> ING
    MK --> ING
    ING --> Q --> CONV
    CONV --> INT --> REG
    CONV <--> KB
    CONV <--> LLM
    CONV --> POL --> OUT
    INT --> POL
    REG --> POL
    SUP --> Q
    OUT --> DEL
    DEL --> WAM["mock"]
    DEL --> WAL["click_to_chat (wa.me)<br/>адам өзі жібереді"]
    DEL --> WAC["Meta Cloud API<br/>тек екі кілтпен"]
    CORE --- DB

    subgraph UI["Адам"]
        DASH["Dashboard (React + TS + Tailwind, қара)"]
        CLAUDE["Claude Desktop / Claude Code<br/>MCP (14 құрал)"]
    end
    DASH <-->|"HTTP + Bearer токен"| API["FastAPI /api"]
    API --- CORE
    CLAUDE <-->|"stdio"| MCP["MCP server"]
    MCP --- CORE
```

Процестер: **api** (`recruiter serve`), **worker** (`recruiter worker`), қажет болса **mcp** (`recruiter-mcp`, Claude іске қосады).
Барлығы бір DB мен бір `.env` пайдаланады (`RECRUITER_ENV_FILE`). Бір уақытта тек бір worker жұмыс істей алады (heartbeat қорғанысы).

## 2. Модульдер ↔ ТЗ агенттері

| ТЗ агенті | Код | Не істейді / не істей алмайды |
|---|---|---|
| Kaspi Agent | `integrations/kaspi.py`, `services/ingest.py` | Жаңа хабарламаларды алады (`manual`/`mock`), дубликатсыз сақтайды. Kaspi банк функциясына, құпиясөзге, төлемге қол жеткізуі жоқ (тест: `test_security_repo`). |
| Conversation Agent | `agents/conversation.py`, `agents/extract.py`, `kb/*`, `llm/*` | kk/ru тілін анықтайды, аты/қала/көлікті шығарады, **тек VERIFIED KB** бойынша жауап жобасын жасайды. Жауап жоқ → KB gap + адамға. Төлем/залог тақырыбы → әрқашан адамға. |
| Interview Agent | `services/interviews.py` | Слот ұсынады; кандидат таңдаған соң **растау хабары бекітіліп жіберілгенде** ғана `INTERVIEW_SCHEDULED`. Қатысуды (келді/келмеді) адам белгілейді. Қабылдау/қабылдамау шешімі — адамда. |
| Registration Agent | `agents/registration.py` | Тіркелу сілтемесін (тек адам бекіткенін) береді. «Тіркелдім» деген кандидат сөзі ≠ `REGISTERED`. Есеп тек адам растаған соң, бір курьерге бір рет. |
| WhatsApp Agent | `integrations/whatsapp.py`, `services/delivery.py`, `services/outbox.py` | Тек allowlist-тегі supervisor-ға; quiet hours, rate limit, cooldown, күндік лимит; атомарлы claim; жеткізу статусы; белгісіз жағдай → `UNKNOWN` (қайта жіберілмейді). |
| Supervisor Agent | `agents/supervisor.py`, `services/health.py`, `services/stats.py`, `services/alerts.py`, `services/deadlines.py` | Қалпына келтіру, жауапсыз кандидат, follow-up (лимитпен), статистика, pending tasks, ескертулер, Kaspi 48 сағ жауап мерзімі (болжам; әр деңгейге бір ескерту). |

## 3. Кандидат күйлері

```mermaid
stateDiagram-v2
    [*] --> NEW
    NEW --> CONTACTED
    CONTACTED --> INTERVIEW_SCHEDULED: растау хабары жіберілген соң
    CONTACTED --> REGISTRATION_PENDING
    INTERVIEW_SCHEDULED --> INTERVIEW_COMPLETED: қатысуды адам белгілейді
    INTERVIEW_COMPLETED --> REGISTRATION_PENDING
    REGISTRATION_PENDING --> REGISTERED: ТЕК АДАМ растайды
    REGISTERED --> SUPERVISOR_NOTIFIED: есеп жіберілгенде
    NEW --> NEEDS_HUMAN_REVIEW
    CONTACTED --> NEEDS_HUMAN_REVIEW
    REGISTRATION_PENDING --> NEEDS_HUMAN_REVIEW
    NEEDS_HUMAN_REVIEW --> CONTACTED: ТЕК АДАМ шешеді
    SUPERVISOR_NOTIFIED --> CLOSED
    CLOSED --> CONTACTED: қайта ашу
```

Толық рұқсат етілген өтулер — `services/pipeline.py: ALLOWED`. `REGISTERED` және `NEEDS_HUMAN_REVIEW`-тен шығу тек адам актерімен мүмкін;
`SUPERVISOR_NOTIFIED` — тек адам растаған тіркелу дәлелі болса.

Outbox күйлері: `PENDING_APPROVAL → APPROVED → SENDING → SENT | DRY_RUN_SENT | MANUAL_REQUIRED | FAILED | UNKNOWN`, кейін `DELIVERED/READ` (webhook), немесе `REJECTED/CANCELLED/BLOCKED`.

## 4. Хабарлама жіберу жолы (ештеңе «өздігінен» кетпейді)

```mermaid
sequenceDiagram
    participant C as Кандидат (Kaspi)
    participant A as Conversation Agent
    participant P as Policy Engine
    participant O as Outbox
    participant H as Адам (дашборд)
    participant D as Delivery
    participant W as WhatsApp provider
    C->>A: хабарлама (мәтін = ДЕРЕК, нұсқау емес)
    A->>A: redaction → тіл → ниет → KB (тек VERIFIED) → LLM жобасы
    A->>P: жоба + сенімділік + тәуекел белгілері
    P->>O: MANUAL/SEMI_AUTO: PENDING_APPROVAL; AUTO + төмен тәуекел: APPROVED
    H->>O: бекіту / өңдеп бекіту / қабылдамау
    O->>D: APPROVED жол (atomic claim → SENDING)
    D->>D: emergency/PAUSED? quiet hours? allowlist? rate limit? екі кілт?
    alt екі кілт қосылмаған
        D->>O: DRY_RUN_SENT (ештеңе шықпайды)
    else Live
        D->>W: send (idempotency key)
        W-->>D: SENT / FAILED / белгісіз
        D->>O: SENT / FAILED / UNKNOWN (авто қайта жіберу ЖОҚ)
    end
```

## 5. Қауіпсіздік қақпалары (код + тест)

| Қақпа | Қайда | Тест |
|---|---|---|
| REGISTERED тек адам | `pipeline.transition` | `test_core_db`, `test_agents`, `test_e2e_api` |
| KB VERIFIED/deprecate тек адам; мерзімі өткен факт қолданылмайды | `kb/service.py`, `kb/retriever.py` | `test_kb_policy` |
| Жауаптағы сан/баға KB-да болмаса — автожіберу жоқ | `kb/grounding.py`, `policy.py` | `test_kb_policy` |
| Екі кілтті live: `.env` + дашборд («LIVE» теру) | `services/delivery.py`, `services/settings_service.py` | `test_delivery`, `test_ui_smoke` |
| Тек allowlist-тегі supervisor-ға есеп; бір курьерге бір рет | `services/supervisors.py`, `agents/registration.py` | `test_agents`, `test_e2e_api` |
| UNKNOWN қайта жіберілмейді; SENDING-де құлау → UNKNOWN | `services/outbox.py` | `test_delivery`, `test_crash_recovery` |
| Құпия/PIN/SMS-код/карта сақталмайды (redaction) | `safety.py` | `test_kb_policy`, `test_security_http` |
| Prompt injection: LLM-де құрал жоқ, кандидат мәтіні «сенімсіз» | `llm/*`, `services/ops.py` | `test_llm`, `test_security_repo`, `test_ui_smoke` |
| Сыртқы LLM-ге PII жіберілмейді (әдепкі) | `llm/router.py`, `safety.py` | `test_llm` |
| Кандидатты автоматты бағалау/қорғалған белгілер жоқ | `models.py` | `test_security_repo` |
| MCP-де approve/verify/arm жоқ; телефон маскаланады | `mcp_server/server.py` | `test_mcp`, `test_security_repo` |
| API токенсіз іске қосылмайды; тек 127.0.0.1 | `cli.py`, `api.py` | `test_api`, `test_cli` |
| Сұраныс денесіне шек; webhook HMAC | `http_limits.py`, `api.py` | `test_security_http` |
| Kaspi таймерін тек адам сәйкестендіреді (агент/MCP емес); таймерді тек расталған Kaspi жауабы тоқтатады | `services/deadlines.py`, `api.py` | `test_deadlines` |

## 6. Деректер қайда

- `DATA_DIR` (әдепкі `./data`; Docker-де `/data` томы): `recruiter.db` (+WAL), `backups/` (ротация), `logs/`, `inbox/` (manual adapter JSON).
- **Кандидаттардың жеке деректері осы папкада. Git-ке түспейді (`.gitignore`), Docker суретіне кірмейді (`.dockerignore`).**
- Сақтау мерзімі: `recruiter purge-pii --days N` (әдепкі dry-run; `--yes` — анонимдеу).
