"""Fill an EMPTY database with SYNTHETIC demo data so the dashboard can be tried safely.

Refuses to run if the database already has candidates, or if a real Kaspi/WhatsApp adapter is configured.
Nothing is sent anywhere: all adapters are the in-memory mocks.

    DATA_DIR=./data/demo DATABASE_URL=sqlite:///./data/demo/demo.db python scripts/seed_demo.py
"""

from __future__ import annotations

import sys
import time
import uuid
from datetime import timedelta

from sqlalchemy import func, select

from recruiter.actors import operator
from recruiter.app import build_app
from recruiter.config import get_settings
from recruiter.enums import InterviewStatus, KBCategory, Mode
from recruiter.integrations.base import InboundEvent
from recruiter.kb import service as kb
from recruiter.kb.seed import seed_checklist
from recruiter.models import Candidate, utcnow
from recruiter.services import delivery, ingest, interviews, pipeline
from recruiter.worker.runner import Worker

OP = operator("demo-seed")

# (kaspi id, name, first message, hours since the application): the ages make the Kaspi 48h reply timer show every level.
DEMO = [
    ("D1", "Нұрлан Сәрсенов", "Сәлеметсіз бе! Курьер болып жұмыс істегім келеді. Менің атым Нұрлан Сәрсенов, Астанада тұрамын, велосипедім бар.", 1),
    ("D2", "Айдос Нуров", "Здравствуйте, интересует работа курьером. Меня зовут Айдос Нуров, город Астана, есть машина.", 3),
    ("D3", "Дана Ермекова", "Добрый день! Какой график работы? Нужна ли термосумка?", 30),
    ("D4", "Ержан Төлеуов", "Салем, жұмыс туралы білгім келеді. Ержан Төлеуов, Алматы, скутер.", 40),
    ("D5", "Марат Ибраев", "Здравствуйте. Сколько платят и нужно ли вносить залог за сумку?", 46),
    ("D6", "Асель Каримова", "Привет! Я Асель Каримова, Шымкент, пешком. Хочу подрабатывать.", 50),
    ("D7", "Бауыржан Омаров", "Сәлем, мен Бауыржан Омаров, Астана, көлігім бар. Тіркелдім деп ойлаймын.", 5),
    ("D8", "Жанар Сейітова", "Здравствуйте! Жанар Сейитова, Астана, велосипед. Когда можно прийти на собеседование?", 20),
]


def main() -> int:
    cfg = get_settings()
    if cfg.kaspi_adapter != "mock" or cfg.whatsapp_provider != "mock":
        print("Refusing: demo data is only for the mock adapters (KASPI_ADAPTER=mock, WHATSAPP_PROVIDER=mock).", file=sys.stderr)
        return 2
    app = build_app(cfg)
    with app.db.session() as s:
        if (s.scalar(select(func.count()).select_from(Candidate)) or 0) > 0:
            print("Refusing: the database already contains candidates.", file=sys.stderr)
            return 2
        app.runtime.set_mode(s, Mode.SEMI_AUTO, OP)
        seed_checklist(s, OP)
        for title, answer, cat, kw in [
            ("Нужна ли термосумка?", "Термосумка нужна. DEMO: текст для примера, не реальные условия.", KBCategory.THERMOBAG, "термосумка сумка"),
            ("Какой график работы?", "График свободный: вы сами выбираете смены. DEMO: текст для примера.", KBCategory.SCHEDULE, "график смены расписание"),
            ("Можно ли работать на велосипеде?", "Да, можно: велосипед, скутер или авто. DEMO: текст для примера.", KBCategory.VEHICLES, "велосипед транспорт"),
        ]:
            e = kb.create_entry(s, OP, category=cat, title=title, answer=answer, language="ru", keywords=kw)
            kb.verify(s, e.id, OP, ttl_days=30)
        app.runtime.set_interview_slots_config(s, {"days": [1, 2, 3, 4, 5], "times": ["11:00", "15:00"], "location": "Офис (демо)",
                                                    "horizon_days": 7, "capacity": 3, "max_offers": 3, "min_lead_hours": 1}, OP)
    now = utcnow()
    for kid, name, text, age_h in DEMO:
        ingest.ingest_events(app, [InboundEvent(external_id=f"demo-{uuid.uuid4().hex[:8]}", text=text, kaspi_candidate_id=kid, name=name,
                                                ts=now - timedelta(hours=age_h))])
    worker = Worker(app)
    for _ in range(4):
        worker.tick()
        time.sleep(0.6)
    with app.db.session() as s:
        by_kid = {c.kaspi_external_id: c for c in s.scalars(select(Candidate))}
        # one candidate goes the whole way: interview attended -> registration confirmed by a human
        d2 = by_kid["D2"]
        d2.city = d2.city or "Астана"
        if d2.status == "NEW":
            pipeline.transition(s, d2, pipeline.S.CONTACTED, OP)
        interviews.schedule_interview(s, d2, utcnow() + timedelta(days=1), OP, location="Офис (демо)")
    with app.db.session() as s:
        d2 = {c.kaspi_external_id: c for c in s.scalars(select(Candidate))}["D2"]
        interviews.record_attendance(s, d2, InterviewStatus.COMPLETED, OP)
        pipeline.confirm_registration(s, d2, OP)
    for _ in range(3):
        worker.tick()
        delivery.deliver_due(app)
        time.sleep(0.4)
    print(f"Demo data ready in {cfg.database_url}. Candidates: {len(DEMO)} (synthetic). Nothing was sent anywhere.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
