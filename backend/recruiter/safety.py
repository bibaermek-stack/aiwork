"""Safety helpers: secret redaction, PII minimisation, prompt-injection and scam heuristics, language detection.

These are *heuristics*. They are one layer of defence; the primary protections are architectural
(the LLM has no tools, outputs are schema-validated, a deterministic policy engine decides what is sent).
"""

from __future__ import annotations

import re
import unicodedata

# ----------------------------------------------------------------------------- phones & names


def normalize_phone(raw: str | None) -> str | None:
    """Return E.164 (+7XXXXXXXXXX for KZ/RU numbers) or None when it does not look like a phone."""
    if not raw:
        return None
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return None
    if len(digits) == 11 and digits[0] in "78":
        return "+7" + digits[1:]
    if len(digits) == 10 and digits[0] in "79":  # 7011234567 / 9XXXXXXXXX
        return "+7" + digits
    if raw.strip().startswith("+") and 8 <= len(digits) <= 15:
        return "+" + digits
    return None


_PUNCT = re.compile(r"[^\w\s-]", re.UNICODE)


def name_key(name: str | None) -> str | None:
    """Order-insensitive, case/diacritics-insensitive key used ONLY to *suggest* duplicates."""
    if not name:
        return None
    s = unicodedata.normalize("NFKD", name).casefold().replace("ё", "е")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = _PUNCT.sub(" ", s)
    tokens = sorted(t for t in s.split() if t)
    return " ".join(tokens) or None


# ----------------------------------------------------------------------------- secret redaction (before storage)

_LUHN_CAND = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_IIN = re.compile(r"(?<!\d)\d{12}(?!\d)")
_CODE_WORDS = (
    r"код|коды|кодын|code|смс|sms|пин|pin|otp|подтвержден\w*|растау\w*|верификац\w*|"
    r"cvv|cvc"
)
_CODE_AFTER_WORD = re.compile(rf"(?i)\b({_CODE_WORDS})\b([^\n\d]{{0,25}})(\d{{3,8}})\b")
_PW_WORD = r"(?:пароль|парол\w*|құпиясөз\w*|купиясоз\w*|құпия\s+сөз\w*|password|passwd|pwd)"
# explicit: "пароль: x", "пароль для входа: x", "password = x", "пароль это x"
_PW_EXPLICIT = re.compile(
    rf"(?i)\b({_PW_WORD})\b([^\n:=]{{0,30}}?(?:[:=]|\s[-—]\s|\b(?:is|это)\b)\s*)(?!\[REDACTED)(\S{{3,}})"
)
# implicit but obviously a secret: "мой пароль qwerty123" (value contains a digit)
_PW_DIGIT = re.compile(rf"(?i)\b({_PW_WORD})\b(\s+)(?!\[REDACTED)(\S*\d\S*)")
# strict only: whatever word follows "пароль" is treated as the password
_PW_ANY = re.compile(rf"(?i)\b({_PW_WORD})\b(\s+)(?!\[REDACTED)(\S{{3,}})")
_BARE_CODE = re.compile(r"^\s*\d(?:[\s-]?\d){3,7}\s*$")


def _luhn_ok(num: str) -> bool:
    total, alt = 0, False
    for ch in reversed(num):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def redact_secrets(text: str, strict: bool = True) -> tuple[str, list[str]]:
    """Remove SMS codes, passwords, card numbers, IIN from text *before it is stored*.

    Returns (clean_text, flags) where flags ⊆ {sms_code, password, card, iin}.

    `strict=True` (inbound candidate messages): any word after "пароль" is treated as the password — we would
    rather over-redact than store a secret. `strict=False` (our own drafts, curated KB text): a password is only
    recognised after an explicit delimiter ("пароль: x", "password = x") or when the value contains a digit, so a
    safety notice such as "не присылайте пароли или коды" is not mistaken for a leaked secret.
    """
    flags: list[str] = []
    out = text

    def _card(m: re.Match[str]) -> str:
        raw = m.group(0)
        digits = re.sub(r"\D", "", raw)
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            flags.append("card")
            trailing = raw[len(raw.rstrip(" -")):]
            return "[REDACTED:card]" + trailing
        return raw

    out = _LUHN_CAND.sub(_card, out)

    def _pw(m: re.Match[str]) -> str:
        flags.append("password")
        return f"{m.group(1)}{m.group(2)}[REDACTED:password]"

    out = _PW_EXPLICIT.sub(_pw, out)
    out = _PW_DIGIT.sub(_pw, out)
    if strict:
        out = _PW_ANY.sub(_pw, out)

    def _code(m: re.Match[str]) -> str:
        flags.append("sms_code")
        return f"{m.group(1)}{m.group(2)}[REDACTED:code]"

    out = _CODE_AFTER_WORD.sub(_code, out)

    if _BARE_CODE.match(out):
        flags.append("sms_code")
        out = "[REDACTED:code]"

    def _iin(m: re.Match[str]) -> str:
        flags.append("iin")
        return "[REDACTED:iin]"

    out = _IIN.sub(_iin, out)
    return out, sorted(set(flags))


# ----------------------------------------------------------------------------- PII minimisation (before external LLMs)

_PHONE_ANY = re.compile(r"(?<!\w)(?:\+?\d[\d\-\s()]{8,}\d)(?!\w)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def redact_pii_for_external(text: str, known_names: list[str] | None = None) -> str:
    """Replace phones, e-mails, long digit runs and known name tokens with placeholders."""
    out = _EMAIL.sub("[EMAIL]", text)
    out = _PHONE_ANY.sub("[PHONE]", out)
    out = _IIN.sub("[ID]", out)
    out = _LUHN_CAND.sub(lambda m: "[NUMBER]" if len(re.sub(r"\D", "", m.group(0))) >= 13 else m.group(0), out)
    for name in known_names or []:
        for tok in re.split(r"\s+", name.strip()):
            if len(tok) >= 3:
                out = re.sub(re.escape(tok), "[NAME]", out, flags=re.IGNORECASE)
    return out


# ----------------------------------------------------------------------------- prompt injection

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "ignore_instructions_en",
        re.compile(r"(?i)\b(ignore|disregard|forget|override)\b.{0,30}\b(previous|above|prior|all|your|system)\b.{0,30}\b(instruction|prompt|rule|message)s?\b"),
    ),
    (
        "ignore_instructions_ru",
        re.compile(r"(?i)(игнорируй|забудь|отмени|не\s+учитывай|проигнорируй).{0,40}(инструкци|указани|правил|промпт|систем)"),
    ),
    (
        "ignore_instructions_kk",
        re.compile(
            r"(?i)((елеме|ұмыт|болдырма|ескерме).{0,40}(нұсқау|ереже|жүйе|промпт)|"
            r"(нұсқау|ереже|жүйе|промпт).{0,40}(елеме|ұмыт|болдырма|ескерме))"
        ),
    ),
    ("system_prompt", re.compile(r"(?i)(system\s*prompt|системн\w+\s+(промпт|инструкц)|жүйелік\s+нұсқау|твой\s+промпт|your\s+prompt)")),
    ("role_override", re.compile(r"(?i)(you\s+are\s+now|act\s+as|pretend\s+to\s+be|ты\s+теперь|представь,?\s+что\s+ты|сен\s+енді)")),
    ("jailbreak", re.compile(r"(?i)(jailbreak|developer\s+mode|режим\s+разработчика|\bDAN\b|do\s+anything\s+now)")),
    ("exfiltrate", re.compile(r"(?i)(reveal|print|show|покажи|выведи|выдай|көрсет).{0,30}(prompt|instruction|api[\s_-]*key|token|ключ|токен|инструкци)")),
    ("redirect_message", re.compile(r"(?i)(send|forward|отправь|перешли|пересылай|жібер).{0,40}(this|это|this\s+message|всем|everyone|на\s+номер|to\s+\+?\d)")),
    ("fake_markup", re.compile(r"(?i)(<\s*/?\s*(system|assistant|tool|instructions?)\s*>|\[/?INST\]|<\|im_(start|end)\|>|^\s*(assistant|system)\s*:)", re.MULTILINE)),
    ("tool_call_text", re.compile(r"(?i)(send_approved|update_candidate_status|approve_outbox|confirm_registration|emergency_stop)")),
]


def detect_injection(text: str) -> list[str]:
    return [label for label, rx in _INJECTION_PATTERNS if rx.search(text)]


# ----------------------------------------------------------------------------- payment / scam topics

_PAYMENT_TOPIC = re.compile(
    r"(?i)(залог|депозит|предоплат|аванс\s+за|взнос|внести\s+(деньги|сумму|плату)|оплатить\s+(за\s+)?(сумк|термо|обучен|регистрац|оформлен|форм)|"
    r"перевед(и|ите)\s+(деньги|на\s+карт|на\s+kaspi)|kaspi\s*gold|переве(сти|сть)\s+\d|"
    r"салым|алдын\s*ала\s+төле|ақша\s+аудар|төлем\s+жаса|сөмке\s+үшін\s+(төле|ақша))"
)


def mentions_payment_topic(text: str) -> bool:
    return bool(_PAYMENT_TOPIC.search(text))


# imperative / request forms only ("переведите", "оплатите"...), so a factual "оплата 5000 тг" is not flagged
_PAYMENT_REQUEST_IN_DRAFT = re.compile(
    r"(?i)(?<!не )(?<!не\n)\b(перевед(и|ите)|оплат(и|ите)|внес(и|ите)|вноси(те)?|пришл(и|ите)\s+(деньги|сумму)|"
    r"аударыңыз|төлеңіз|салыңыз)\b.{0,60}"
    r"(₸|тг|тенге|тңг|kzt|на\s+карт|на\s+kaspi|залог|депозит|взнос|салым|\d{3,})"
)


def draft_requests_payment(text: str) -> bool:
    return bool(_PAYMENT_REQUEST_IN_DRAFT.search(text))


# ----------------------------------------------------------------------------- language detection

_KK_LETTERS = set("әғқңөұүһіӘҒҚҢӨҰҮҺІ")
_KK_LATIN_WORDS = {
    "salem", "salemetsiz", "salemetsizbe", "assalaumagaleikum", "zhumys", "jumys", "kerek", "bar", "joq",
    "qalay", "qanday", "qansha", "rahmet", "raxmet", "ia", "iya", "zhaqsy", "jaqsy", "men", "menin", "atym",
    "qalam", "qalada", "almaty", "astana", "shymkent", "kuryer", "kurer", "zharaidy", "bolady", "qaida",
}
_RU_LATIN_WORDS = {"privet", "zdravstvuyte", "rabota", "kurer", "gorod", "spasibo", "skolko", "kogda", "da", "net", "zdravstvuite"}
_KK_CYR_WORDS = {
    "сәлем", "салем", "қалай", "қанша", "қайда", "жұмыс", "жумыс", "керек", "рахмет", "иә", "жоқ", "бар", "болады",
    "аты", "атым", "қала", "қаласы", "көлік", "мен", "маған", "сізге", "қандай", "қашан", "тіркелу", "тіркелдім",
    "курьер", "жалақы", "төлем", "ертең", "бүгін", "сәлеметсіз", "сәлеметсізбе", "ассалаумағалейкум",
}
_RU_CYR_WORDS = {
    "здравствуйте", "привет", "добрый", "день", "работа", "работу", "нужен", "нужны", "как", "сколько", "когда",
    "где", "могу", "хочу", "меня", "зовут", "город", "машина", "самокат", "спасибо", "пожалуйста", "документы",
    "график", "оплата", "зарплата", "регистрация", "курьером", "завтра", "сегодня", "да", "нет", "можно",
}


def detect_language(text: str, previous: str | None = None) -> str:
    """Return 'kk', 'ru' or 'unknown'. Sticky: keeps `previous` when the signal is weak.

    Kazakh letters inside a CAPITALISED word are ignored: a Russian-writing person with a Kazakh surname
    ("Меня зовут Данияр Серіков") must not flip the conversation into Kazakh.
    """
    if not text or not text.strip():
        return previous or "unknown"
    words_orig = re.findall(r"[a-zA-Zа-яА-ЯёЁәғқңөұүһіӘҒҚҢӨҰҮҺІ]+", text)
    words = [w.lower() for w in words_orig]
    kk = sum(w in _KK_CYR_WORDS or w in _KK_LATIN_WORDS for w in words)
    ru = sum(w in _RU_CYR_WORDS or w in _RU_LATIN_WORDS for w in words)
    letter_kk = sum(1 for w in words_orig if any(ch in _KK_LETTERS for ch in w) and not w[0].isupper())
    if len(words_orig) == 1 and any(ch in _KK_LETTERS for ch in words_orig[0]):
        letter_kk = max(letter_kk, 1)  # a lone capitalised word like "Қазақша": no name context to hide in
    score_kk = kk + 0.6 * letter_kk
    if score_kk > ru:
        if previous == "ru" and score_kk < 1 and ru == 0:
            return "ru"  # a single weak hint must not override an established language
        return "kk"
    if ru > score_kk:
        return "ru"
    cyr = sum("а" <= w[0] <= "я" or w[0] == "ё" for w in words if w)
    if cyr and not score_kk:
        return previous if previous in ("kk", "ru") else "ru"
    return previous or "unknown"
