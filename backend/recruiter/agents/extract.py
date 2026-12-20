"""Deterministic extraction of intent and candidate fields (name / city / vehicle) from Russian/Kazakh chat text.

This is the always-available baseline. An LLM may add suggestions on top (conversation.py), but LLM-extracted
values are only accepted when they literally occur in the candidate's message — a model cannot invent a name,
and instructions hidden in a message cannot smuggle values into the candidate record.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_SUFFIXES = (
    "", "а", "е", "у", "ы", "и", "ой", "ом", "ем", "да", "де", "та", "те", "дан", "ден", "тан", "тен", "ға", "ге",
    "қа", "ке", "ыда", "ыдан", "ыға", "ада", "аға", "еде", "еден", "ге", "нан", "нен",
)

# canonical -> stems (lowercase, ё->е). A token matches when token == stem + one of _SUFFIXES.
CITIES: dict[str, list[str]] = {
    "Астана": ["астан", "нур-султан", "нурсултан", "нұр-сұлтан", "нұрсұлтан", "акмол"],
    "Алматы": ["алмат", "алма-ат", "алмат"],
    "Шымкент": ["шымкент", "чимкент"],
    "Караганда": ["караганд", "қарағанд"],
    "Актобе": ["актобе", "ақтөбе", "актюбинск"],
    "Тараз": ["тараз", "джамбул"],
    "Павлодар": ["павлодар"],
    "Усть-Каменогорск": ["усть-каменогорск", "уст-каменогорск", "өскемен", "оскемен", "устькаменогорск"],
    "Семей": ["семей", "семипалатинск"],
    "Атырау": ["атырау", "гурьев"],
    "Костанай": ["костанай", "қостанай", "костанае"],
    "Кызылорда": ["кызылорд", "қызылорд"],
    "Уральск": ["уральск", "орал"],
    "Петропавловск": ["петропавловск", "петропавл"],
    "Актау": ["актау", "ақтау"],
    "Темиртау": ["темиртау"],
    "Туркестан": ["туркестан", "түркістан"],
    "Кокшетау": ["кокшетау", "көкшетау"],
    "Талдыкорган": ["талдыкорган", "талдықорған"],
    "Экибастуз": ["экибастуз", "екібастұз"],
    "Рудный": ["рудный", "рудн"],
    "Жезказган": ["жезказган", "жезқазған"],
    "Конаев": ["конаев", "қонаев", "капшагай", "қапшағай"],
}

VEHICLES: dict[str, list[str]] = {
    "FOOT": ["пешком", "пеший", "пешая", "пешком", "жаяу"],
    "BIKE": ["велосипед", "велик", "вело"],
    "KICK_SCOOTER": ["самокат", "электросамокат", "электрик самокат"],
    "MOPED": ["мопед", "скутер", "мотоцикл", "мото"],
    "CAR": ["авто", "автомобил", "машин", "легков", "көлік", "көліг", "жеңіл көлік", "жеңіл"],
}
VEHICLE_LABELS_RU = {"FOOT": "пешком", "BIKE": "велосипед", "KICK_SCOOTER": "самокат", "MOPED": "мопед", "CAR": "авто"}

_GREETINGS = {
    "здравствуйте", "здравствуй", "привет", "приветствую", "добрый день", "добрый вечер", "доброе утро", "салем",
    "сәлем", "салам", "сәлеметсіз бе", "салеметсиз бе", "ассалаумалейкум", "ассалау магалейкум", "саламатсыз ба",
    "hello", "hi",
}
_AFFIRM = {"да", "ага", "актуально", "интересно", "хорошо", "ок", "окей", "ладно", "конечно", "иә", "ия", "қызық", "жақсы", "болады", "ok"}
_DECLINE = re.compile(
    r"(?i)(не\s+интересн|не\s+актуальн|неактуальн|уже\s+не\s+надо|не\s+надо|не\s+хочу|передумал[а]?\s+(работать|устраиваться|быть)|отказыва|"
    r"наш[её]л[а]?\s+(другую\s+)?работ|қызық\s+емес|керек\s+емес|бас\s+тарт|ойым\s+өзгерді|басқа\s+жұмыс)"
)
_REG_CLAIM = re.compile(
    r"(?i)(?<!не\s)(зарегистрировал(ся|ась|ся)?|прошел\s+регистрацию|прошёл\s+регистрацию|прошла\s+регистрацию|"
    r"регистрация\s+(пройдена|завершена|готова)|уже\s+зарегистрирован|тіркелдім|тіркеліп\s+қойдым|тіркеуден\s+өттім)"
)
_QUESTION_WORDS = re.compile(
    r"(?i)\b(как|какой|какая|какие|какое|сколько|когда|где|куда|что|чем|почему|зачем|нужн[оаы]\s+ли|можно\s+ли|есть\s+ли|"
    r"ли\b|қанша|қалай|қашан|қайда|неге|не\s+үшін|қандай|бар\s+ма|керек\s+пе|болады\s+ма)\b"
)

_NAME_INTRO = re.compile(
    r"(?i)(?:меня\s+зовут|моё\s+имя|мое\s+имя|имя|фио|ф\.\s?и\.\s?о\.?|менің\s+атым|атым|аты-жөнім|аты\s+жөнім)\s*[:\-—]?\s*"
    r"([A-Za-zА-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі\-]{2,}(?:\s+[A-Za-zА-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі\-]{2,}){0,3})"
)
_NAME_WORD = re.compile(r"^[A-Za-zА-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі][A-Za-zА-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі\-]+$")
_NOT_NAME = _GREETINGS | _AFFIRM | {"нет", "не", "жоқ", "спасибо", "рақмет", "рахмет", "пожалуйста", "когда", "сколько", "как", "где", "вакансия"}


def _norm(text: str) -> str:
    return text.casefold().replace("ё", "е")


def _tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[^\w\-]+", _norm(text)) if t]


def find_city(text: str) -> str | None:
    toks = _tokens(text)
    joined = " ".join(toks)
    for canon, stems in CITIES.items():
        for stem in stems:
            if " " in stem or "-" in stem:
                if stem in joined:
                    return canon
            for t in toks:
                if any(t == stem + suf for suf in _SUFFIXES):
                    return canon
    return None


def find_vehicle(text: str) -> str | None:
    toks = _tokens(text)
    for code, stems in VEHICLES.items():
        for stem in stems:
            for t in toks:
                if t == stem or (len(stem) >= 4 and t.startswith(stem)):
                    return code
    return None


def _title(name: str) -> str:
    return " ".join("-".join(p.capitalize() for p in w.split("-")) for w in name.split())


def find_name(text: str, *, awaiting: bool = False) -> str | None:
    """Explicit introduction always counts; a bare short reply counts only when we just asked for the name."""
    m = _NAME_INTRO.search(text)
    if m:
        cand = m.group(1).strip()
        toks = cand.split()
        # cut trailing non-name words ("Айдос Нуров из Астаны" -> "Айдос Нуров")
        keep: list[str] = []
        for t in toks:
            if _norm(t) in _NOT_NAME or find_city(t) or find_vehicle(t) or _norm(t) in {"из", "в", "по", "я", "и", "мне", "лет", "жастамын"}:
                break
            keep.append(t)
        if keep and all(_NAME_WORD.match(t) for t in keep):
            return _title(" ".join(keep))
    if awaiting:
        clean = re.sub(r"[.,;!]+$", "", text.strip())
        toks = clean.split()
        if 1 <= len(toks) <= 4 and all(_NAME_WORD.match(t) for t in toks) and not any(_norm(t) in _NOT_NAME for t in toks):
            if not find_city(clean) and not find_vehicle(clean):
                return _title(clean)
    return None


def find_phone(text: str) -> str | None:
    from ..safety import normalize_phone

    for m in re.finditer(r"(?<!\w)\+?\d[\d\-\s()]{8,}\d", text):
        p = normalize_phone(m.group(0))
        if p:
            return p
    return None


def is_greeting_only(text: str) -> bool:
    t = re.sub(r"[^\w\s]", " ", _norm(text)).strip()
    t = " ".join(t.split())
    return t in _GREETINGS or any(t.startswith(g + " ") and len(t.split()) <= len(g.split()) + 1 for g in _GREETINGS)


def is_affirmative(text: str) -> bool:
    return " ".join(re.sub(r"[^\w\s]", " ", _norm(text)).split()) in _AFFIRM


def is_question(text: str) -> bool:
    return "?" in text or bool(_QUESTION_WORDS.search(text))


@dataclass
class Analysis:
    intent: str = "UNKNOWN"  # DECLINE | REGISTRATION_CLAIM | QUESTION | INFO | GREETING | AFFIRM | UNKNOWN
    name: str | None = None
    city: str | None = None
    vehicle: str | None = None
    phone: str | None = None
    extras: dict[str, str] = field(default_factory=dict)


def analyze(text: str, *, awaiting: str | None = None) -> Analysis:
    a = Analysis()
    a.city = find_city(text)
    a.vehicle = find_vehicle(text)
    a.phone = find_phone(text)
    a.name = find_name(text, awaiting=(awaiting == "name"))
    if awaiting == "city" and not a.city:
        free = _free_city(text)
        if free:
            a.city = free
    if _DECLINE.search(text):
        a.intent = "DECLINE"
    elif _REG_CLAIM.search(text):
        a.intent = "REGISTRATION_CLAIM"
    elif is_question(text) and not (a.name or a.city or a.vehicle):
        a.intent = "QUESTION"
    elif a.name or a.city or a.vehicle or a.phone:
        a.intent = "QUESTION" if is_question(text) else "INFO"
    elif is_greeting_only(text):
        a.intent = "GREETING"
    elif is_affirmative(text):
        a.intent = "AFFIRM"
    return a


def _free_city(text: str) -> str | None:
    """When we just asked 'which city?', accept a short place-like reply that is not in our list (operator verifies)."""
    clean = re.sub(r"(?i)^(я\s+)?(из|в|живу\s+в|нахожусь\s+в|қалам|мен)\s+", "", text.strip()).strip(" .!,")
    toks = clean.split()
    if 1 <= len(toks) <= 3 and all(_NAME_WORD.match(t) for t in toks) and not is_question(text):
        if any(_norm(t) in _NOT_NAME for t in toks) or find_vehicle(clean):
            return None
        return _title(clean)
    return None
