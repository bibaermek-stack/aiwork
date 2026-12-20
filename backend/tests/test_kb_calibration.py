"""Why `auto_confidence` is 0.6: on a synthetic KB, irrelevant questions never reach it, clear ones do."""

from __future__ import annotations

import pytest

from recruiter.enums import KBCategory
from recruiter.kb import service as kb

from .helpers import OP, make_app

ENTRIES = [
    ("Нужна ли термосумка?", "Термосумка нужна для работы.", KBCategory.THERMOBAG, "термосумка сумка термобокс"),
    ("Какой график работы?", "Смены утренние и вечерние.", KBCategory.SCHEDULE, "график смены расписание часы"),
    ("Как часто выплачивается оплата?", "Выплаты еженедельно.", KBCategory.PAYMENT, "оплата выплата зарплата деньги"),
    ("Какие документы нужны для регистрации?", "Нужно удостоверение личности.", KBCategory.REGISTRATION, "документы паспорт удостоверение"),
    ("Можно ли работать на велосипеде?", "Да, велосипед подходит.", KBCategory.VEHICLES, "велосипед транспорт самокат машина"),
    ("Где находится офис?", "Офис по адресу ул. Тестовая 1.", KBCategory.OFFICE, "офис адрес где находится"),
    ("Какие обязанности у курьера?", "Доставка заказов клиентам.", KBCategory.DUTIES, "обязанности что делать задачи"),
    ("Нужен ли опыт работы?", "Опыт не требуется.", KBCategory.WORKING_CONDITIONS, "опыт стаж"),
]
RELEVANT = ["Нужна ли термосумка?", "термосумка нужна?", "Какой график работы?", "график какой", "Когда выплаты?",
            "какие документы взять", "где офис", "адрес офиса", "обязанности курьера", "опыт нужен?"]
IRRELEVANT = ["Можно ли с собакой?", "Есть ли страховка?", "Какой размер премии?", "нужна ли машина", "есть ли отпуск",
              "Сколько вам лет?", "Вы робот?", "какая погода"]


@pytest.fixture
def seeded(tmp_path):
    app = make_app(tmp_path)
    with app.db.session() as s:
        for title, answer, cat, kw in ENTRIES:
            e = kb.create_entry(s, OP, category=cat, title=title, answer=answer, keywords=kw)
            kb.verify(s, e.id, OP)
    yield app
    app.db.dispose()


def _top(app, q):
    with app.db.session() as s:
        hits = kb.search(s, q, language="ru", limit=1, min_score=0.0)
        return hits[0].score if hits else 0.0


def test_irrelevant_questions_never_reach_auto_confidence(seeded):
    limit = seeded.settings.auto_confidence
    scores = {q: _top(seeded, q) for q in IRRELEVANT}
    assert all(v < limit for v in scores.values()), scores


def test_clear_questions_reach_auto_confidence(seeded):
    limit = seeded.settings.auto_confidence
    scores = {q: _top(seeded, q) for q in RELEVANT}
    assert all(v >= limit for v in scores.values()), scores
