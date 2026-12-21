#!/usr/bin/env sh
# Claude Code-қа MCP серверді қосу (бір рет). Жолдарды өзіңіздікімен ауыстырыңыз.
# Құпия кілттер MCP конфигіне жазылмайды: сервер RECRUITER_ENV_FILE көрсететін жеке .env-ті оқиды.
claude mcp add courier-recruiting-agent \
  --env RECRUITER_ENV_FILE=/ABSOLUTE/PATH/TO/aiwork/.env \
  -- /ABSOLUTE/PATH/TO/aiwork/.venv/bin/recruiter-mcp
