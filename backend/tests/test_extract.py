"""Deterministic extraction of intent/fields from Russian and Kazakh chat text (synthetic messages)."""

from __future__ import annotations

import pytest

from recruiter.agents.extract import analyze, find_city, find_name, find_phone, find_vehicle, is_greeting_only


@pytest.mark.parametrize("text,city", [
    ("Я из Астаны", "Астана"), ("живу в Алматы", "Алматы"), ("Шымкентте тұрамын", "Шымкент"),
    ("город Караганда", "Караганда"), ("Нур-Султан", "Астана"), ("мен Өскеменнен", "Усть-Каменогорск"),
    ("в Актобе", "Актобе"),
])
def test_find_city(text, city):
    assert find_city(text) == city


@pytest.mark.parametrize("text", ["привет", "сколько платят?", "Алма хочу купить", "хочу работать"])
def test_find_city_no_false_positive(text):
    assert find_city(text) is None


@pytest.mark.parametrize("text,veh", [
    ("езжу на самокате", "KICK_SCOOTER"), ("есть велосипед", "BIKE"), ("пешком", "FOOT"), ("жаяу жүремін", "FOOT"),
    ("на машине", "CAR"), ("у меня мопед", "MOPED"), ("көлігім бар", "CAR"),
])
def test_find_vehicle(text, veh):
    assert find_vehicle(text) == veh


def test_find_name_with_marker_and_awaiting():
    assert find_name("Меня зовут Данияр Серіков") == "Данияр Серіков"
    assert find_name("Айгерім Касымова", awaiting=True) == "Айгерім Касымова"
    assert find_name("менің атым Нұрлан Әбдіқадыр") == "Нұрлан Әбдіқадыр"
    assert find_name("мен") is None


def test_find_name_rejects_ordinary_words():
    assert find_name("Хочу работать курьером") is None
    assert find_name("Сколько платят") is None


def test_find_phone():
    assert find_phone("мой номер 8 701 111 22 33") == "+77011112233"
    assert find_phone("нет телефона") is None


@pytest.mark.parametrize("text", ["Здравствуйте", "Сәлеметсіз бе", "привет!", "Добрый день"])
def test_greeting_only(text):
    assert is_greeting_only(text)


@pytest.mark.parametrize("text,intent", [
    ("Сколько платят?", "QUESTION"),
    ("Қанша төлейді?", "QUESTION"),
    ("Нужна ли термосумка", "QUESTION"),
    ("Я зарегистрировался", "REGISTRATION_CLAIM"),
    ("Тіркелдім", "REGISTRATION_CLAIM"),
    ("Не актуально, спасибо", "DECLINE"),
    ("Уже нашёл работу", "DECLINE"),
    ("Керек емес", "DECLINE"),
    ("Здравствуйте", "GREETING"),
    ("да", "AFFIRM"),
    ("Астана", "INFO"),
])
def test_intents(text, intent):
    assert analyze(text).intent == intent


def test_analysis_extracts_several_fields_at_once():
    a = analyze("Меня зовут Данияр Серіков, Астана, на самокате")
    assert (a.name, a.city, a.vehicle) == ("Данияр Серіков", "Астана", "KICK_SCOOTER")


def test_decline_beats_question_mark_and_nothing_invents_values():
    a = analyze("Не интересно, зачем вы пишете?")
    assert a.intent == "DECLINE" and not (a.name or a.city or a.vehicle)
