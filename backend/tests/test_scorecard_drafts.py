"""记分纸草稿 API 与保真、并发语义，使用独立 SQLite 数据库。"""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import struct
from threading import Barrier
from urllib.parse import unquote
from zipfile import ZipFile

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import create_engine, event as sql_event, inspect
from sqlalchemy.orm import Session

from app.bootstrap import initialize_database
from app.database import Base, get_db
from app.models.event import Event
from app.models.scorecard_draft import ScorecardDraft
from app.routers import events, scorecard_drafts
from app.schemas import scorecard_draft as schema
from app.security import create_admin_access_token


DRAFT = "/api/events/1/scorecard-draft"
EMPTY = {"revision": 0, "station_filename": None, "team_filename": None, "groups": []}


@pytest.fixture
def engine(tmp_path):
    fixture = create_engine(f"sqlite:///{tmp_path / 'drafts.db'}")
    Base.metadata.create_all(fixture)
    with Session(fixture) as db:
        db.add_all([Event(id=1, year=2026, season="春季赛"), Event(id=2, year=2026, season="夏季赛")])
        db.commit()
    try:
        yield fixture
    finally:
        fixture.dispose()


@pytest.fixture
def client(engine):
    app = FastAPI()
    app.include_router(events.router)
    app.include_router(scorecard_drafts.router)

    def test_db():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = test_db
    with TestClient(app) as http:
        yield http


@pytest.fixture
def admin():
    return {"Authorization": f"Bearer {create_admin_access_token()}"}


@pytest.fixture(scope="module")
def workbooks():
    values = []
    for label in ("靶位", "团体", "新靶位"):
        wb = Workbook()
        wb.active.append([label, 1, 2, 3])
        output = BytesIO()
        wb.save(output)
        wb.close()
        values.append(output.getvalue())
    return values


def upload(workbook, name="工作簿.xlsx"):
    return {"filename": name, "data": base64.b64encode(workbook).decode("ascii")}


def group(**overrides):
    return {"bowType": "recurve", "distance": "30m", "genderGroup": "men", "participantCount": 256,
            "fingerprint": "sha256:" + "0a" * 32, "ranges": {"1/4": [1.5, ""], "1/2": ["", 100], "bronze": [0, -1]}, **overrides}


def save(client, admin, revision, groups=(), **uploads):
    body = {"revision": revision, "groups": list(groups)}
    if uploads:
        body["workbooks"] = uploads
    return client.put(DRAFT, headers=admin, json=body)


def workbook_url(kind, revision):
    return f"{DRAFT}/workbooks/{kind}?revision={revision}"


def test_bootstrap_adds_table_to_existing_db_and_cascade_is_declared(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    Event.__table__.create(engine)
    assert "scorecard_drafts" not in inspect(engine).get_table_names()
    initialize_database(engine)
    (foreign_key,) = inspect(engine).get_foreign_keys("scorecard_drafts")
    assert foreign_key["referred_table"] == "events"
    assert foreign_key["options"]["ondelete"] == "CASCADE"
    engine.dispose()


def test_authentication_precedes_body_and_database_access(client, monkeypatch):
    def forbidden_db():
        pytest.fail("opened database without admin authorization")

    async def forbidden_body(_request):
        pytest.fail("consumed request without admin authorization")

    client.app.dependency_overrides[get_db] = forbidden_db
    monkeypatch.setattr(scorecard_drafts, "_read_draft_body", forbidden_body)
    for headers in ({}, {"Authorization": "Bearer invalid"}):
        assert client.get(DRAFT, headers=headers).status_code == 401
        assert client.get(workbook_url("station", 0), headers=headers).status_code == 401
        assert client.put(DRAFT, headers=headers, content=b"{malformed").status_code == 401


def test_empty_and_missing_event(client, admin, workbooks):
    response = client.get(DRAFT, headers=admin)
    assert response.status_code == 200
    assert response.json() == EMPTY
    assert response.headers["cache-control"] == "no-store"
    assert client.get(workbook_url("station", 0), headers=admin).status_code == 404
    assert client.get(workbook_url("station", 1), headers=admin).status_code == 409
    assert save(client, admin, 0).status_code == 422
    assert save(client, admin, 0, [group()]).status_code == 422
    assert client.get(DRAFT, headers=admin).json() == EMPTY
    missing = DRAFT.replace("/1/", "/999/")
    assert client.get(missing, headers=admin).status_code == 404
    assert client.put(missing, headers=admin, json={"revision": 0, "groups": [], "workbooks": {
        "station": upload(workbooks[0]),
    }}).status_code == 404
    assert client.get(missing + "/workbooks/station?revision=0", headers=admin).status_code == 404


def test_exact_bytes_separate_slots_patch_and_draft_isolation(client, admin, workbooks, engine):
    station_name = "个人 靶位.xlsx"
    team_name = "团体.xlsx"
    groups = [group(), group(format="team", participantCount=0), group(format="mixed_team", ranges={})]
    response = save(client, admin, 0, groups, station=upload(workbooks[0], station_name), team=upload(workbooks[1], team_name))
    assert response.status_code == 200
    expected_groups = [{"format": "individual", **g} for g in groups]
    assert response.json() == {"revision": 1, "station_filename": station_name, "team_filename": team_name, "groups": expected_groups}
    assert client.get(DRAFT.replace("/1/", "/2/"), headers=admin).json() == EMPTY

    for kind, workbook, name in zip(("station", "team"), workbooks, (station_name, team_name)):
        response = client.get(workbook_url(kind, 1), headers=admin)
        assert response.status_code == 200
        assert response.content == workbook
        assert response.headers["content-type"] == schema.XLSX_MIME
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-disposition"].startswith("attachment;")
        assert unquote(response.headers["content-disposition"].split("''", 1)[1]) == name

    assert client.get(workbook_url("unknown", 1), headers=admin).status_code == 404
    new_name = "替换后的靶位.xlsx"
    response = save(client, admin, 1, groups, station=upload(workbooks[2], new_name))
    assert response.status_code == 200
    expected = {"revision": 2, "station_filename": new_name, "team_filename": team_name, "groups": expected_groups}
    assert response.json() == expected
    assert client.get(workbook_url("station", 2), headers=admin).content == workbooks[2]
    assert client.get(workbook_url("team", 2), headers=admin).content == workbooks[1]
    assert client.get(workbook_url("team", 1), headers=admin).status_code == 409
    assert save(client, admin, 1, [], team=upload(workbooks[0])).status_code == 409
    assert client.get(DRAFT, headers=admin).json() == expected
    with Session(engine) as db:
        record = db.get(ScorecardDraft, 1)
        assert record.station_data == workbooks[2]
        assert record.team_data == workbooks[1]
    assert save(client, admin, 2).json() == {**expected, "revision": 3, "groups": []}


def test_metadata_never_selects_blobs_and_download_is_single_versioned_select(client, engine, admin, workbooks):
    assert save(client, admin, 0, [], station=upload(workbooks[0])).status_code == 200
    queries = []

    def capture(_conn, _cur, stmt, params, _ctx, _many):
        queries.append((stmt.lower(), params))

    sql_event.listen(engine, "before_cursor_execute", capture)
    assert client.get(DRAFT, headers=admin).status_code == 200
    (metadata, _), = queries
    assert "station_data" not in metadata and "team_data" not in metadata
    queries.clear()
    assert client.get(workbook_url("station", 0), headers=admin).status_code == 409
    (download, params), = queries
    assert "case when (scorecard_drafts.revision = ?) then scorecard_drafts.station_data end" in download
    assert "team_data" not in download
    assert params == (0, 1)


def test_group_requires_its_slot_and_failed_upload_is_atomic(client, admin, workbooks):
    assert save(client, admin, 0, [group(format="team")], station=upload(workbooks[0])).status_code == 422
    assert save(client, admin, 0, [group()], team=upload(workbooks[0])).status_code == 422
    initial = save(client, admin, 0, [group()], station=upload(workbooks[0])).json()
    assert save(client, admin, 1, [group(format="mixed_team")]).status_code == 422
    assert client.get(workbook_url("team", 1), headers=admin).status_code == 404
    response = save(client, admin, 1, [], station=upload(workbooks[2]), team={
        "filename": "团体.xlsx", "data": "SENSITIVE_FILE!",
    })
    assert response.status_code == 422
    assert "SENSITIVE_FILE" not in response.text
    assert client.get(DRAFT, headers=admin).json() == initial
    assert client.get(workbook_url("station", 1), headers=admin).content == workbooks[0]


@pytest.mark.parametrize("overrides", [
    {"ranges": {"final": [1, 2]}}, {"ranges": {"gold": [1]}}, {"ranges": {"gold": [True, 2]}},
    {"ranges": {"gold": ["1", 2]}}, {"ranges": {"gold": [1000001, 2]}},
    {"participantCount": -1}, {"participantCount": True}, {"participantCount": 1.5},
    {"fingerprint": "sha256:" + "F" * 64}, {"fingerprint": "f" * 64}, {"fingerprint": "sha256:" + "f" * 63},
    {"bowType": "a" * 51}, {"distance": "d" * 11},
    {"format": "ranking"}, {"genderGroup": "any"}, {"pages": [{"names": "SENSITIVE_ROSTER"}]},
])
def test_invalid_group_values_do_not_echo_payload(client, admin, workbooks, overrides):
    response = save(client, admin, 0, [group(**overrides)], station=upload(workbooks[0]))
    assert response.status_code == 422
    assert response.json() == {"detail": "草稿 JSON 或字段无效"}


def test_group_limit_identity_and_non_finite_values(client, admin, workbooks):
    groups = [group(bowType=f"b{i}", ranges={}) for i in range(301)]
    assert save(client, admin, 0, groups, station=upload(workbooks[0])).status_code == 422
    assert save(client, admin, 0, [group(), group(format="individual", fingerprint="sha256:" + "f" * 64)],
                station=upload(workbooks[0])).status_code == 422
    assert save(client, admin, 0, groups[:300], station=upload(workbooks[0])).status_code == 200
    for value in ("NaN", "1e999", "-Infinity"):
        body = json.dumps({"revision": 1, "groups": [group(ranges={"gold": ["NON_FINITE", ""]})]})
        response = client.put(DRAFT, headers=admin, content=body.replace('"NON_FINITE"', value))
        assert response.status_code == 422
    assert client.get(DRAFT, headers=admin).json()["revision"] == 1


@pytest.mark.parametrize("filename", ["../test.xlsx", "tmp\\test.xlsx", "bad\r\nheader.xlsx", "bad.xls", "字" * 84 + ".xlsx"])
def test_unsafe_workbook_names_are_rejected(client, admin, workbooks, filename):
    assert save(client, admin, 0, [], station=upload(workbooks[0], filename)).status_code == 422


def test_file_size_and_zip_directory_checks(client, admin, workbooks):
    def archives_without_valid_xlsx():
        yield b"not a zip"
        yield workbooks[0][:-10]
        output = BytesIO()
        with ZipFile(output, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
        yield output.getvalue()  # 缺少 xl/workbook.xml

        directory = workbooks[0].index(b"PK\x01\x02")
        oversized = bytearray(workbooks[0])
        struct.pack_into("<I", oversized, directory + 24, schema.MAX_UNCOMPRESSED_BYTES + 1)
        yield oversized
        inconsistent = bytearray(workbooks[0])
        struct.pack_into("<I", inconsistent, 22, schema.MAX_UNCOMPRESSED_BYTES + 1)
        yield inconsistent
        for offset in (6, directory + 8):
            encrypted = bytearray(workbooks[0])
            encrypted[offset] |= 1
            yield encrypted

        output = BytesIO()
        with ZipFile(output, "w") as archive:
            for i in range(schema.MAX_ZIP_ENTRIES + 1):
                archive.writestr(str(i), b"")
        yield output.getvalue()
        yield b"x" * (schema.MAX_WORKBOOK_BYTES + 1)

    for workbook in archives_without_valid_xlsx():
        response = save(client, admin, 0, [], station=upload(workbook))
        assert response.status_code == 422, response.text
        assert len(response.content) < 180
    assert client.get(DRAFT, headers=admin).json() == EMPTY


def test_bounded_body_declared_and_streamed(client, admin):
    oversized = str(schema.MAX_DRAFT_BODY + 1)
    assert client.put(DRAFT, headers={**admin, "Content-Length": oversized}, content=b"{}").status_code == 413
    reads = 0
    chunk = b" " * (1024 * 1024)

    async def receive():
        nonlocal reads
        reads += 1
        return {"type": "http.request", "body": chunk, "more_body": True}

    with pytest.raises(HTTPException) as exc:
        asyncio.run(scorecard_drafts._read_draft_body(Request({"type": "http", "headers": []}, receive)))
    assert exc.value.status_code == 413
    assert reads == 29  # No further reads after crossing the cap without Content-Length.
    malformed = client.put(DRAFT, headers=admin, content=b'{"PRIVATE_INPUT":"not closed')
    assert malformed.status_code == 422 and "PRIVATE_INPUT" not in malformed.text


@pytest.mark.parametrize("initial_revision", [0, 1])
def test_simultaneous_writers_cannot_replace_same_revision(client, admin, engine, workbooks, initial_revision):
    if initial_revision:
        assert save(client, admin, 0, [], station=upload(workbooks[0])).status_code == 200
    barrier = Barrier(2, timeout=10)

    def synchronize(_conn, _cursor, statement, _params, _context, _many):
        if statement == "BEGIN IMMEDIATE":
            barrier.wait()

    def request_write(candidate):
        return save(client, admin, initial_revision, [group(participantCount=candidate)],
                    station=upload(workbooks[candidate]))

    sql_event.listen(engine, "before_cursor_execute", synchronize)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(request_write, (1, 2)))
    finally:
        sql_event.remove(engine, "before_cursor_execute", synchronize)
    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = next(response.json() for response in responses if response.status_code == 200)
    assert winner["revision"] == initial_revision + 1
    assert client.get(DRAFT, headers=admin).json() == winner
    assert client.get(workbook_url("station", winner["revision"]), headers=admin).content == workbooks[
        winner["groups"][0]["participantCount"]
    ]


def test_deleting_event_removes_uploaded_draft_with_foreign_keys_off(client, admin, engine, workbooks):
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 0
    assert save(client, admin, 0, [], station=upload(workbooks[0])).status_code == 200
    response = client.request("DELETE", "/api/events/1", headers=admin, json={"confirmation_name": "2026年春季赛"})
    assert response.status_code == 204
    assert client.get(DRAFT, headers=admin).status_code == 404
    assert client.get(workbook_url("station", 1), headers=admin).status_code == 404
    with Session(engine) as db:
        assert db.get(ScorecardDraft, 1) is None
