# Windows-та орнату

> **Ашық айту:** бұл нұсқаулық Windows-та **орындалып тексерілмеген** (даму ортасы — Linux). Командалар Linux-та
> тексерілген баламаларына негізделген (`README.md` «Жылдам бастау»). Бірінші орнатуда қате шықса, оны маған жіберіңіз — түзетеміз.

Жүйенің нақты WhatsApp/Kaspi-ге қосылуы **әдепкіде өшірулі** (mock + dry-run). Орнатудан кейін ештеңе сыртқа жіберілмейді.

## 1. Не керек

| Құрал | Нұсқа | Қайдан |
|---|---|---|
| Python | 3.11+ (Linux-та 3.13 тексерілген) | https://www.python.org/downloads/ — орнатқанда **«Add python.exe to PATH»** белгісін қойыңыз |
| Node.js | 22 LTS (дашбордты құрастыру үшін, бір рет) | https://nodejs.org/ |
| Git | кез келген | https://git-scm.com/download/win |
| Claude Desktop (қосымша, MCP үшін) | соңғы нұсқа | https://claude.ai/download |
| Docker Desktop (қосымша, баламалы жол) | WSL2 backend | https://www.docker.com/products/docker-desktop/ |

## 2. Орнату (PowerShell)

```powershell
cd C:\
git clone https://github.com/bibaermek-stack/aiwork.git recruiter
cd C:\recruiter

# Python орта
py -3 -m venv .venv
# PowerShell скрипт орындауға рұқсат бермесе (тек осы терезе үшін):
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
pip install -e backend

# Құпия баптаулар
copy .env.example .env
recruiter gen-token
```

`recruiter gen-token` шығарған ұзын жолды көшіріп, `.env` файлындағы `API_TOKEN=` қатарына қойыңыз (`notepad .env`).
**`.env` — жеке файл: оны GitHub-қа, чатқа, скриншотқа салмаңыз.**

```powershell
# Дашбордты бір рет құрастыру
cd frontend
npm ci
npm run build
cd ..

# Дерекқор және бос білім қоры плейсхолдерлері
recruiter init-db
recruiter kb-seed

# Жетекші нөмірін allowlist-ке қосу (E.164 форматы, мысалы +77001234567)
recruiter supervisors add --name "Аты Жөні" --phone "+77001234567" --city "Almaty"
```

> Командаларды әрқашан **репо түбірінен** (`C:\recruiter`) іске қосыңыз: `.env` және `.\data` жолдары соған қатысты.

## 3. Іске қосу (екі терезе)

Терезе 1 — API + дашборд:
```powershell
cd C:\recruiter ; .\.venv\Scripts\Activate.ps1
recruiter serve
```
Терезе 2 — фондық worker:
```powershell
cd C:\recruiter ; .\.venv\Scripts\Activate.ps1
recruiter worker
```
Браузерде http://127.0.0.1:8000 ашып, `API_TOKEN` мәнін және өз есіміңізді енгізіңіз. API тек `127.0.0.1`-де тыңдайды (интернеттен көрінбейді).

Жүйені тексеру: `recruiter health` (шығу коды 0 = дұрыс).

## 4. Claude Desktop-қа MCP қосу

1. Claude Desktop → Settings → Developer → Edit Config (файл: `%APPDATA%\Claude\claude_desktop_config.json`).
2. `deploy\claude_desktop_config.example.json` мазмұнын осы файлға қосыңыз (жолдарды өз орнатуыңызға түзетіңіз; JSON-да `\` екі рет жазылады):
```json
{
  "mcpServers": {
    "courier-recruiting-agent": {
      "command": "C:\\recruiter\\.venv\\Scripts\\recruiter-mcp.exe",
      "args": [],
      "env": { "RECRUITER_ENV_FILE": "C:\\recruiter\\.env" }
    }
  }
}
```
3. Claude Desktop-ты толық жауып, қайта ашыңыз. Құралдар тізімінде 14 құрал көрінуі керек.

**Неге `RECRUITER_ENV_FILE`:** MCP сервер, API және worker **бір `.env`-ті** оқиды. Кілттерді Claude конфигіне жазудың қажеті жоқ,
және MCP басқа баптаумен (мысалы, `mock`) жұмыс істеп, хабарламаны жалған «жіберілді» етіп белгілемейді.

> MCP-де хабарламаны бекіту/KB растау/тіркелуді растау құралдары **жоқ** — бұл тек адамға (дашборд). Бұл әдейі жасалған.

## 5. Docker Desktop арқылы (баламалы жол)

```powershell
copy .env.example .env      # API_TOKEN-ды толтырыңыз
docker compose up -d --build
```
Дашборд: http://127.0.0.1:8000. Деректер `recruiter-data` аталған томда (Windows папкасын bind-mount жасамаңыз — SQLite WAL үшін сенімсіз).
`docker compose config` Linux-та тексерілген; **образды құрастыру және контейнерлерді іске қосу тексерілмеген** (даму ортасында Docker daemon болмады).

## 6. Компьютер қосылғанда автоматты іске қосу (тексерілмеген)

Task Scheduler → «Create Task» → Trigger: *At log on* → Action: `C:\recruiter\.venv\Scripts\recruiter.exe`, Arguments: `serve`, Start in: `C:\recruiter` (және worker үшін екінші тапсырма: `worker`).
Компьютер ұйықтаса/өшсе, worker тоқтайды; қайта қосылғанда ол өзі қалпына келеді (дубликатсыз), бірақ тоқтап тұрған уақытта хабарламалар өңделмейді.

## 7. Мәселелер

| Белгі | Шешімі |
|---|---|
| `API_TOKEN is empty` | `.env`-де `API_TOKEN=` толтырыңыз |
| `Another worker is already running… fresh heartbeat` | Басқа worker бар (немесе жақында жабылды): ~45 с күтіңіз. Бұл қорғаныс — екі worker бір хабарламаға жауап бермейді |
| `recruiter` командасы табылмады | `.\.venv\Scripts\Activate.ps1` орындалғанын тексеріңіз |
| Дашборд ақ бет / 404 | `frontend\dist` жоқ: `cd frontend; npm ci; npm run build` |
| Кириллица/қазақ әріптері «???» | PowerShell-де `chcp 65001` |
