# Dashboard (React + TypeScript + Tailwind)

Қара тақырыпты операторлық панель. Backend (`backend/recruiter/api.py`) осы папканың `dist/` құрамын өзі де береді.

```bash
cd frontend
npm install
npm run dev        # http://127.0.0.1:5173 (API-ге /api проксиі → 127.0.0.1:8000)
npm run build      # tsc --noEmit && vite build → dist/
```

- Кіру: `API_TOKEN` (backend `.env`-інен) + оператор аты. Токен тек `sessionStorage`-та тұрады.
- Тіл: KK (әдепкі) / RU — жоғарғы оң жақта.
- Қауіпті әрекеттер (AUTO режим, LIVE жіберу, merge, қайта жіберу) — сөзді теріп растау арқылы.
- Тесті: қазір тек `npm run typecheck`/`npm run build` және қолмен/Playwright арқылы көзбен тексеру. Автоматты UI тесттері жоқ.
