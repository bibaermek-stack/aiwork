"""Built-in message scripts (Kazakh / Russian).

Scripts are *wording*, not *facts*: they contain no prices, hours, percentages or promises, so they are safe to
send before a supervisor has verified anything. A supervisor can override any script by creating a VERIFIED KB
entry with `category="scripts"` and the same `key` (and language) — the dashboard KB editor does exactly that.

Placeholders use `{name}` syntax; unknown/missing placeholders render as an empty string (never raise).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..enums import KBCategory
from ..kb.service import is_usable
from ..models import KnowledgeEntry

SCRIPTS: dict[str, dict[str, str]] = {
    "greeting_ask_info": {
        "ru": (
            "Здравствуйте! Я автоматический помощник по вакансии курьера Яндекс Еда. "
            "Чтобы помочь вам, подскажите, пожалуйста:\n"
            "1) Как вас зовут (ФИО)?\n2) В каком городе вы находитесь?\n"
            "3) Каким транспортом планируете работать (пешком, велосипед, самокат, мопед, авто)?"
        ),
        "kk": (
            "Сәлеметсіз бе! Мен Яндекс Еда курьер вакансиясы бойынша автоматты көмекшімін. "
            "Сізге көмектесу үшін мына сұрақтарға жауап беріңіз:\n"
            "1) Аты-жөніңіз (толық)?\n2) Қай қалада тұрасыз?\n"
            "3) Қандай көлікпен жұмыс істемексіз (жаяу, велосипед, самокат, мопед, көлік)?"
        ),
    },
    "ask_name": {
        "ru": "Подскажите, пожалуйста, ваше ФИО.",
        "kk": "Аты-жөніңізді жазып жіберіңізші.",
    },
    "ask_city": {
        "ru": "В каком городе вы находитесь?",
        "kk": "Қай қалада тұрасыз?",
    },
    "ask_vehicle": {
        "ru": "Каким транспортом планируете работать (пешком, велосипед, самокат, мопед, авто)?",
        "kk": "Қандай көлікпен жұмыс істемексіз (жаяу, велосипед, самокат, мопед, көлік)?",
    },
    "thanks_got_info": {
        "ru": "Спасибо, {name}! Данные записал. Теперь подберу удобное время для собеседования.",
        "kk": "Рақмет, {name}! Деректеріңізді жазып алдым. Енді әңгімелесуге ыңғайлы уақыт ұсынамын.",
    },
    "info_complete_ack": {
        "ru": "Спасибо, {name}! Данные записал. Менеджер свяжется с вами по следующим шагам.",
        "kk": "Рақмет, {name}! Деректеріңізді жазып алдым. Менеджер келесі қадамдар бойынша хабарласады.",
    },
    "escalation_ack": {
        "ru": "Спасибо за вопрос! Я передал его менеджеру — он ответит вам в ближайшее время.",
        "kk": "Сұрағыңыз үшін рақмет! Оны менеджерге жібердім — жақын арада жауап береді.",
    },
    "payment_topic_ack": {
        "ru": (
            "Вопросы оплаты, залога и документов уточняет менеджер — я передал ваш вопрос. "
            "Пожалуйста, до разговора с менеджером никому ничего не переводите."
        ),
        "kk": (
            "Төлем, кепілдік және құжат мәселелерін менеджер нақтылайды — сұрағыңызды жібердім. "
            "Менеджермен сөйлескенше ешкімге ақша аудармаңыз."
        ),
    },
    "safety_notice": {
        "ru": (
            "Важно: в этом чате мы не просим переводить деньги и не просим коды из СМС, пароли или данные "
            "банковских карт. Никому их не отправляйте."
        ),
        "kk": (
            "Маңызды: бұл чатта біз ақша аударуды, СМС-кодтарды, құпия сөздерді не банк картасының "
            "деректерін сұрамаймыз. Оларды ешкімге жібермеңіз."
        ),
    },
    "interview_proposal": {
        "ru": "Предлагаю собеседование: {slots}\nНапишите номер или время, которое вам удобно.",
        "kk": "Әңгімелесуге мына уақыттарды ұсынамын: {slots}\nӨзіңізге ыңғайлысының нөмірін не уақытын жазыңыз.",
    },
    "interview_confirmation": {
        "ru": "Записал вас на собеседование: {when}. {location}Если планы изменятся — напишите заранее.",
        "kk": "Сізді әңгімелесуге жаздым: {when}. {location}Жоспар өзгерсе — алдын ала жазыңыз.",
    },
    "interview_reminder": {
        "ru": "Напоминаю: собеседование {when}. {location}Подтвердите, пожалуйста, что придёте.",
        "kk": "Еске саламын: әңгімелесу {when}. {location}Келетініңізді растаңыз.",
    },
    "registration_link": {
        "ru": (
            "Ссылка для регистрации: {link}\nПосле регистрации напишите мне «зарегистрировался» — "
            "менеджер проверит и подтвердит. Если что-то не получается, опишите проблему."
        ),
        "kk": (
            "Тіркелуге арналған сілтеме: {link}\nТіркелген соң маған «тіркелдім» деп жазыңыз — "
            "менеджер тексеріп, растайды. Бір нәрсе шықпай жатса, мәселені сипаттап жазыңыз."
        ),
    },
    "registration_claim_ack": {
        "ru": "Спасибо! Передал менеджеру для проверки регистрации. Как только подтвердит — сообщу.",
        "kk": "Рақмет! Тіркелуді тексеру үшін менеджерге жібердім. Растаған кезде хабарлаймын.",
    },
    "follow_up": {
        "ru": "Здравствуйте! Вакансия курьера ещё актуальна для вас? Если да — ответьте, пожалуйста, {missing}",
        "kk": "Сәлеметсіз бе! Курьер вакансиясы сізге әлі өзекті ме? Егер иә болса, {missing} жауап беріңіз.",
    },
    "unclear_reply": {
        "ru": "Не совсем понял вас. Уточните, пожалуйста, чуть подробнее.",
        "kk": "Сізді толық түсінбедім. Сәл толығырақ жазып жіберіңізші.",
    },
    "volatile_prefix": {
        "ru": "Актуально на {date} (условия могут меняться, окончательно подтвердит менеджер):\n",
        "kk": "{date} жағдайы бойынша (шарттар өзгеруі мүмкін, соңғы нұсқаны менеджер растайды):\n",
    },
    "ask_full_name": {
        "ru": "Напишите, пожалуйста, фамилию и имя полностью.",
        "kk": "Тегіңіз бен атыңызды толық жазып жіберіңізші.",
    },
    "already_answered": {
        "ru": "Эту информацию я уже отправил выше. Если нужны уточнения — напишите, что именно непонятно.",
        "kk": "Бұл ақпаратты жоғарыда жібердім. Нақтылау керек болса — нені түсінбегеніңізді жазыңыз.",
    },
    "closed_polite": {
        "ru": "Хорошо, понял вас. Если передумаете — просто напишите.",
        "kk": "Жақсы, түсіндім. Ойыңыз өзгерсе — жай ғана жазыңыз.",
    },
}

SUPERVISOR_REPORT_TEMPLATE = "Зарегистрирован курьер ✅\n\nФИО: {full_name}\n\nГород: {city}"


class _SafeDict(defaultdict):
    def __missing__(self, key: str) -> str:  # noqa: D401
        return ""


def _db_override(session: Session | None, key: str, language: str) -> str | None:
    if session is None:
        return None
    rows = session.scalars(
        select(KnowledgeEntry).where(
            KnowledgeEntry.category == KBCategory.SCRIPTS.value,
            KnowledgeEntry.key == key,
            KnowledgeEntry.language == language,
        )
    )
    for row in rows:
        if is_usable(row):
            return row.answer
    return None


def script_text(session: Session | None, key: str, language: str | None) -> str:
    lang = language if language in ("ru", "kk") else "ru"
    override = _db_override(session, key, lang)
    if override:
        return override
    variants = SCRIPTS[key]
    return variants.get(lang) or variants["ru"]


def render(session: Session | None, key: str, language: str | None, **values: Any) -> str:
    template = script_text(session, key, language)
    safe = _SafeDict(str, {k: ("" if v is None else str(v)) for k, v in values.items()})
    return template.format_map(safe).strip()


def format_supervisor_report(full_name: str, city: str) -> str:
    """Exact report format required by the supervisor."""
    return SUPERVISOR_REPORT_TEMPLATE.format(full_name=full_name.strip(), city=city.strip())
