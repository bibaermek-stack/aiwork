"""KB checklist: DRAFT placeholders for every topic the supervisor must fill in and verify.

Nothing here contains facts. The answer is a TODO marker, and `verify()` refuses entries that still contain it,
so a placeholder can never be mistaken for real information.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..actors import Actor
from ..enums import KBCategory
from ..models import KnowledgeEntry
from . import service as kb

# (category, key, question in Russian, volatile)
CHECKLIST: list[tuple[KBCategory, str, str, bool]] = [
    (KBCategory.WORKING_CONDITIONS, "conditions_overview", "Какие условия работы курьером?", True),
    (KBCategory.SCHEDULE, "schedule_overview", "Какой график работы? Можно ли выбирать смены?", True),
    (KBCategory.DUTIES, "duties_overview", "Какие обязанности у курьера?", False),
    (KBCategory.PAYMENT, "payment_overview", "Сколько и как платят? Когда выплаты?", True),
    (KBCategory.PAYMENT, "payment_deposit", "Нужно ли что-то оплачивать или вносить залог?", True),
    (KBCategory.THERMOBAG, "thermobag_info", "Нужна ли термосумка? Где её взять?", True),
    (KBCategory.VEHICLES, "vehicles_allowed", "Какой транспорт подходит? Нужны ли права?", False),
    (KBCategory.REGISTRATION, "registration_steps", "Как проходит регистрация курьера по шагам?", False),
    (KBCategory.REGISTRATION, "registration_documents", "Какие документы нужны для регистрации?", False),
    (KBCategory.FAQ, "faq_age", "Какой минимальный возраст курьера?", False),
    (KBCategory.FAQ, "faq_start_time", "Когда можно начать работать после регистрации?", False),
    (KBCategory.OFFICE, "office_address", "Где находится офис? Как добраться? Часы работы?", True),
    (KBCategory.REPORTING, "reporting_procedure", "Как и кому отправляется отчёт о зарегистрированных курьерах?", False),
]


def seed_checklist(session: Session, actor: Actor) -> int:
    """Create missing placeholders (idempotent by key). Returns the number created."""
    created = 0
    for category, key, question, volatile in CHECKLIST:
        exists = session.scalar(select(KnowledgeEntry.id).where(KnowledgeEntry.key == key).limit(1))
        if exists is not None:
            continue
        kb.create_entry(
            session,
            actor,
            category=category,
            title=question,
            answer=f"{kb.PLACEHOLDER_MARK}: заполните ответ из подтверждённого источника и нажмите «Проверено».",
            language="ru",
            key=key,
            volatile=volatile,
            source="checklist",
        )
        created += 1
    return created
