"""API integration: validate real 27-person draws without writing event data."""
from io import BytesIO
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, event as sql_event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import get_db
from app.models.dictionary import BowTypeDict, DistanceDict
from app.models.event import Event
from app.routers import elimination_scorecards as routes
from app.security import create_admin_access_token
from app.services import ranking_scorecard_pdf as shared


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for model in (Event, BowTypeDict, DistanceDict):
        model.__table__.create(engine)
    with Session(engine) as db:
        db.add_all([
            Event(id=42, year=2026, season="秋季赛"),
            BowTypeDict(code="recurve", name="反曲弓"),
            BowTypeDict(code="compound", name="复合弓"),
            DistanceDict(code="10m", name="10米"),
        ])
        db.commit()
    statements = []
    sql_event.listen(engine, "before_cursor_execute", lambda conn, cur, statement, params, ctx, many: statements.append(statement))

    def isolated_db():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db] = isolated_db
    app.state.statements = statements
    with TestClient(app) as value:
        yield value
    engine.dispose()


@pytest.fixture
def admin():
    return {"Authorization": f"Bearer {create_admin_access_token()}"}


@pytest.fixture
def payload():
    return {"bow_type": "recurve", "distance": "10m", "gender_group": "mixed", "participant_count": 27,
            "ranges": {"1/16": [1, 11], "1/8": [1, 8], "1/4": [1, 4], "1/2": [1, 2], "bronze": [3, 3], "gold": [1, 1]}}


@pytest.mark.parametrize("bow_type, bow_name, score_header", [
    ("recurve", "反曲弓", "局分"),
    ("compound", "复合弓", "累计"),
])
def test_plan_and_pdf_for_27_share_one_bracket(client, admin, payload, monkeypatch, bow_type, bow_name, score_header):
    captured = []
    headers = []
    renderer = routes.build_elimination_scorecards
    fit_text = shared._fit_text

    def render(year, season, group, cards, **kwargs):
        captured.append((year, season, group, cards))
        return renderer(year, season, group, cards, **kwargs)

    def record_header(pdf, text, *args, **kwargs):
        if text in ("局分", "累计"):
            headers.append(text)
        return fit_text(pdf, text, *args, **kwargs)

    monkeypatch.setattr(routes, "build_elimination_scorecards", render)
    monkeypatch.setattr(shared, "_fit_text", record_header)
    payload["bow_type"] = bow_type
    plan = client.get("/api/events/42/elimination-rounds?participant_count=27", headers=admin)
    assert plan.status_code == 200
    assert [(item["key"], item["target_counts"]) for item in plan.json()["rounds"]] == [
        ("1/16", [11, 22]), ("1/8", [8, 16]), ("1/4", [4, 8]), ("1/2", [2, 4]), ("bronze", [1, 2]), ("gold", [1, 2])]
    response = client.post("/api/events/42/elimination-scorecards", headers=admin, json=payload)
    assert response.status_code == 200, response.text[:180]
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    assert len(re.findall(rb"/Type\s*/Page\b", response.content)) == 27
    year, season, group, cards = captured[0]
    assert (year, season, group) == (2026, "秋季赛", f"10米{bow_name}")
    assert headers == [score_header] * (27 * 6)
    assert [card["1/16"] for card in cards[:5]] == ["轮空"] * 5
    assert (cards[16]["1/16"], cards[15]["1/16"]) == ("1左", "1右")
    assert cards[0]["1/8"] == "1左"
    assert cards[16]["1/8"] == cards[15]["1/8"] == "1右"
    assert all(statement.lstrip().startswith("SELECT") for statement in client.app.state.statements)


@pytest.mark.parametrize("change", ["wrong_count", "backwards", "missing_round", "other_round", "range_limit", "numeric_string", "no_bow", "bad_group", "too_many"])
def test_invalid_plan_cannot_produce_pdf(client, admin, payload, change, monkeypatch):
    monkeypatch.setattr(routes, "build_elimination_scorecards", lambda *args, **kwargs: pytest.fail("invalid plan reached PDF builder"))
    if change == "wrong_count": payload["ranges"]["1/16"] = [1, 12]
    if change == "backwards": payload["ranges"]["1/16"] = [11, 1]
    if change == "missing_round": payload["ranges"].pop("bronze")
    if change == "other_round": payload["ranges"]["1/32"] = [1, 16]
    if change == "range_limit": payload["ranges"]["1/16"] = [89, 100]
    if change == "numeric_string": payload["ranges"]["1/16"] = ["1", 11]
    if change == "no_bow": payload["bow_type"] = "unknown"
    if change == "bad_group": payload["gender_group"] = "other"
    if change == "too_many": payload["participant_count"] = 129
    response = client.post("/api/events/42/elimination-scorecards", headers=admin, json=payload)
    assert response.status_code == 422
    if change == "wrong_count":
        detail = response.json()["detail"]
        assert all(part in detail for part in ("1/16", "11", "22"))


def test_auth_event_and_count_limits(client, admin, payload):
    assert client.get("/api/events/42/elimination-rounds?participant_count=27").status_code == 401
    assert client.post("/api/events/42/elimination-scorecards", json=payload).status_code == 401
    assert client.get("/api/events/404/elimination-rounds?participant_count=27", headers=admin).status_code == 404
    assert client.post("/api/events/404/elimination-scorecards", headers=admin, json=payload).status_code == 404
    assert client.get("/api/events/42/elimination-rounds?participant_count=1", headers=admin).status_code == 422
    maximum = client.get("/api/events/42/elimination-rounds?participant_count=128", headers=admin).json()
    assert maximum["rounds"][0] == {"key": "1/64", "label": "1/64", "target_counts": [64, 128]}


@pytest.mark.parametrize("bow_type, bow_name", [("recurve", "反曲弓"), ("compound", "复合弓")])
@pytest.mark.parametrize("gender_group, suffix", [("mixed", ""), ("men", " 男子组"), ("women", " 女子组")])
def test_pdf_group_label_omits_only_mixed_without_a_separator(client, admin, payload, monkeypatch, bow_type, bow_name, gender_group, suffix):
    captured = []
    fit_text = shared._fit_text

    def record(pdf, text, *args, **kwargs):
        captured.append(str(text))
        return fit_text(pdf, text, *args, **kwargs)

    monkeypatch.setattr(shared, "_fit_text", record)
    payload.update(bow_type=bow_type, gender_group=gender_group, participant_count=2, ranges={"gold": [17, 17]})
    response = client.post("/api/events/42/elimination-scorecards", headers=admin, json=payload)
    assert response.status_code == 200
    expected = f"10米{bow_name}{suffix}"
    assert captured.count(expected) == 2
    if gender_group == "mixed":
        assert not any("混合组" in text for text in captured)
        assert f"{expected} " not in captured
    assert routes.GROUP_LABELS["mixed"] == "混合组"  # UI选项/分组契约不改，仅打印时省略。
    assert payload["gender_group"] == gender_group
    assert all(statement.lstrip().startswith("SELECT") for statement in client.app.state.statements)

@pytest.mark.parametrize("format_name, bow_type", [("team", "recurve"), ("mixed_team", "compound")])
def test_team_final_requires_distinct_targets_and_renders_one_pdf_page(client, admin, format_name, bow_type):
    url = "/api/events/42"
    plan = client.get(url + "/elimination-rounds", headers=admin, params={"participant_count": 2, "competition_format": format_name})
    assert plan.json() == {"participant_count": 2, "rounds": [{"key": "gold", "label": "金牌赛", "target_counts": [2]}]}
    data = {"bow_type": bow_type, "distance": "10m", "gender_group": "mixed", "participant_count": 2,
            "competition_format": format_name, "ranges": {"gold": [39, 39]}}
    assert client.post(url + "/elimination-scorecards", headers=admin, json=data).status_code == 422
    data["ranges"]["gold"] = [39, 40]
    response = client.post(url + "/elimination-scorecards", headers=admin, json=data)
    assert response.status_code == 200, response.text[:180]
    assert response.headers["content-type"] == "application/pdf"
    assert len(re.findall(rb"/Type\s*/Page\b", response.content)) == 1
    assert all(statement.lstrip().startswith("SELECT") for statement in client.app.state.statements)


def test_team_plan_excludes_byes_and_never_offers_a_shared_target(client, admin):
    response = client.get("/api/events/42/elimination-rounds", headers=admin,
                          params={"participant_count": 17, "competition_format": "team"})
    assert response.status_code == 200
    assert [(item["key"], item["target_counts"]) for item in response.json()["rounds"]] == [
        ("1/16", [2]), ("1/8", [16]), ("1/4", [8]), ("1/2", [4]), ("bronze", [2]), ("gold", [2]),
    ]


CHECKLIST_URL = "/api/events/42/elimination-scorecard-checklist"


def test_checklist_matches_27_person_attachment_rows_without_calling_pdf(client, admin, payload, monkeypatch):
    def no_pdf(*args, **kwargs):
        pytest.fail("XLSX export must not call the PDF renderer")

    monkeypatch.setattr(routes, "build_elimination_scorecards", no_pdf)
    monkeypatch.setattr(routes, "build_team_elimination_scorecards", no_pdf)
    # Reproduce the 27-person recurve group in the reference workbook. Supply
    # the ranges in reverse order to ensure the columns, not JSON, fix the layout.
    payload["ranges"] = {
        "gold": [1, 2], "bronze": [3, 4], "1/2": [1, 4], "1/4": [1, 4],
        "1/8": [1, 8], "1/16": [1, 11],
    }
    response = client.post(CHECKLIST_URL, headers=admin, json=payload)
    assert response.status_code == 200, response.text[:180]
    assert response.headers["content-type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert response.headers["content-disposition"] == 'attachment; filename="elimination-scorecard-checklist-42.xlsx"'
    assert response.headers["cache-control"] == "no-store"

    with BytesIO(response.content) as stream:
        workbook = load_workbook(stream)
        assert len(workbook.sheetnames) == 1
        sheet = workbook.active
        assert sheet.calculate_dimension() == "A1:K27"
        rows = list(sheet.values)
        assert [row[:5] for row in rows] == [(rank, None, None, 0, 0) for rank in range(1, 28)]
        assert rows[0][5:] == ("轮空", "1左", "1左", 1, 3, 1)
        assert rows[1][5:] == ("轮空", "8右", "4右", 4, 4, 2)
        assert rows[15][5:] == ("1右", "1右", "1左", 1, 3, 1)
        assert rows[16][5:] == ("1左", "1右", "1左", 1, 3, 1)
        assert rows[-1][5:] == ("8左", "6右", "3右", 3, 4, 2)
        for row in sheet.iter_rows():
            assert [cell.data_type for cell in row[3:]] == ["n", "n", "s", "s", "s", "n", "n", "n"]
        workbook.close()
    assert all(statement.lstrip().startswith("SELECT") for statement in client.app.state.statements)


@pytest.mark.parametrize("count, ranges, last_row", [
    (2, {"gold": [98, 99]}, (2, None, None, 0, 0, 0, 0, 0, 0, 0, 99)),
    (3, {"1/2": [7, 7], "gold": [9, 9]}, (3, None, None, 0, 0, 0, 0, 0, "7左", 0, "9右")),
    (128, {"1/64": [1, 64], "1/32": [10, 73], "1/16": [20, 35], "1/8": [30, 37],
           "1/4": [40, 43], "1/2": [50, 51], "bronze": [60, 61], "gold": [70, 71]},
     (128, None, None, "1右", 10, "20左", "30左", "40左", "50左", 60, 70)),
])
def test_checklist_preserves_all_round_columns_at_bracket_boundaries(client, admin, payload, count, ranges, last_row):
    payload.update(competition_format="individual", participant_count=count, ranges=ranges)
    response = client.post(CHECKLIST_URL, headers=admin, json=payload)
    assert response.status_code == 200, response.text[:180]
    workbook = load_workbook(BytesIO(response.content))
    assert workbook.active.calculate_dimension() == f"A1:K{count}"
    assert list(workbook.active.values)[-1] == last_row
    workbook.close()


def test_checklist_requires_admin_and_existing_event(client, admin, payload):
    assert client.post(CHECKLIST_URL, json=payload).status_code == 401
    assert client.post(CHECKLIST_URL, headers={"Authorization": "Bearer invalid"}, json=payload).status_code == 401
    assert client.post("/api/events/404/elimination-scorecard-checklist", headers=admin, json=payload).status_code == 404


@pytest.mark.parametrize("format_name", ["team", "mixed_team"])
def test_checklist_rejects_team_formats_even_with_valid_team_ranges(client, admin, payload, format_name):
    payload.update(competition_format=format_name, participant_count=2, ranges={"gold": [39, 40]})
    response = client.post(CHECKLIST_URL, headers=admin, json=payload)
    assert response.status_code == 422
    assert "仅支持个人淘汰赛" in response.json()["detail"]


@pytest.mark.parametrize("changes", [
    {"bow_type": "unknown"},
    {"distance": "unknown"},
    {"gender_group": "other"},
    {"participant_count": True},
    {"participant_count": 129},
    {"participant_count": 2, "ranges": {"gold": ["1", 2]}},
    {"participant_count": 2, "ranges": {"gold": [98, 100]}},
])
def test_checklist_rejects_invalid_group_or_body(client, admin, payload, changes):
    payload.update(changes)
    assert client.post(CHECKLIST_URL, headers=admin, json=payload).status_code == 422


@pytest.mark.parametrize("ranges, detail", [
    ({"gold": [1, 2]}, "缺少轮次"),
    ({"1/4": [1, 1], "1/2": [1, 1], "gold": [1, 2]}, "本场未开赛轮次"),
    ({"1/2": [1, 3], "gold": [1, 2]}, "1/2 当前区间共3靶"),
    ({"1/2": [2, 1], "gold": [1, 2]}, "1/2 靶号必须为1–99的升序闭区间"),
])
def test_checklist_applies_bracket_range_validation(client, admin, payload, ranges, detail, monkeypatch):
    def no_workbook(*args, **kwargs):
        pytest.fail("Invalid bracket reached the XLSX builder")

    monkeypatch.setattr(routes, "build_elimination_scorecard_checklist", no_workbook)
    payload.update(participant_count=3, ranges=ranges)
    response = client.post(CHECKLIST_URL, headers=admin, json=payload)
    assert response.status_code == 422
    assert detail in response.json()["detail"]
