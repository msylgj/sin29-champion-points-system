"""管理员记分纸草稿：完整版本化写入，小型元数据，以及按版本下载原始工作簿。"""
import logging
import sqlite3
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy import case, insert, select, update
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.database import get_db
from app.models.event import Event
from app.models.scorecard_draft import ScorecardDraft
from app.schemas.scorecard_draft import DraftMetadata, DraftUpdate, MAX_DRAFT_BODY, MAX_REVISION, XLSX_MIME
from app.security import verify_admin_token


router = APIRouter(prefix="/api/events", tags=["记分纸"])
logger = logging.getLogger(__name__)
PRIVATE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
DRAFT = "/{event_id}/scorecard-draft"
SLOTS = {
    "station": (ScorecardDraft.station_filename, ScorecardDraft.station_data),
    "team": (ScorecardDraft.team_filename, ScorecardDraft.team_data),
}


def _error(status: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detail, headers=PRIVATE_HEADERS)


def _event_filter(event_id: int):
    if not 1 <= event_id <= 2**31 - 1:
        raise _error(404, "赛事不存在")
    return Event.id == event_id


def _event_draft(event_id: int, *columns):
    return select(*columns).select_from(Event).outerjoin(
        ScorecardDraft, ScorecardDraft.event_id == Event.id,
    ).where(_event_filter(event_id))


@router.get(DRAFT, response_model=DraftMetadata)
def get_draft(
    event_id: int, response: Response, _auth: dict = Depends(verify_admin_token), db: Session = Depends(get_db),
):
    row = db.execute(_event_draft(
        event_id, ScorecardDraft.revision, ScorecardDraft.station_filename, ScorecardDraft.team_filename,
        ScorecardDraft.groups,
    )).one_or_none()
    if row is None:
        raise _error(404, "赛事不存在")
    response.headers.update(PRIVATE_HEADERS)
    return DraftMetadata(**row._mapping) if row.revision is not None else DraftMetadata()


async def _read_draft_body(request: Request) -> bytearray:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError:
            raise _error(422, "请求长度无效") from None
        if length < 0:
            raise _error(422, "请求长度无效")
        if length > MAX_DRAFT_BODY:
            raise _error(413, "草稿请求最多 28 MiB")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_DRAFT_BODY:
            raise _error(413, "草稿请求最多 28 MiB")
        body.extend(chunk)
    return body


@router.put(DRAFT, response_model=DraftMetadata)
async def put_draft(
    event_id: int, request: Request, response: Response,
    _auth: dict = Depends(verify_admin_token), db: Session = Depends(get_db),
):
    # 不使用 FastAPI Body：认证结束才消费有界流，且校验错误绝不回显原始内容。
    payload = await _read_draft_body(request)
    result = await run_in_threadpool(_save_draft, db, event_id, payload)
    response.headers.update(PRIVATE_HEADERS)
    return result


def _save_draft(db: Session, event_id: int, body: bytearray) -> DraftMetadata:
    try:
        draft = DraftUpdate.model_validate_json(body)
    except ValidationError:
        raise _error(422, "草稿 JSON 或字段无效") from None

    workbook_values = {}
    try:
        for kind, workbook in draft.workbooks.items():
            filename_column, data_column = SLOTS[kind]
            workbook_values[filename_column.key] = workbook.filename
            workbook_values[data_column.key] = workbook.decode_xlsx()
    except ValueError as exc:
        raise _error(422, str(exc)) from None

    try:
        with db.begin():
            if db.get_bind().dialect.name == "sqlite":
                # SQLite 没有行锁。先取得写锁，再读取赛事及版本；删除与首次写入也不会交错。
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            event = db.scalar(select(Event.id).where(_event_filter(event_id)).with_for_update())
            if event is None:
                raise _error(404, "赛事不存在")

            current = db.execute(select(
                ScorecardDraft.revision, ScorecardDraft.station_filename, ScorecardDraft.team_filename,
            ).where(ScorecardDraft.event_id == event_id)).one_or_none()
            if draft.revision != (current.revision if current is not None else 0):
                raise _error(409, "草稿版本已更新，请重新读取")
            if draft.revision >= MAX_REVISION:
                raise _error(409, "草稿版本已达上限")

            names = {
                field: workbook_values.get(field, getattr(current, field, None))
                for field in ("station_filename", "team_filename")
            }
            if not any(names.values()):
                raise _error(422, "请先上传工作簿")
            for group in draft.groups:
                kind = "station" if group.format == "individual" else "team"
                if not names[f"{kind}_filename"]:
                    raise _error(422, "草稿组别缺少对应工作簿")

            revision = draft.revision + 1
            values = dict(revision=revision, groups=[g.model_dump(mode="json") for g in draft.groups], **workbook_values)
            if current is None:
                db.execute(insert(ScorecardDraft).values(event_id=event_id, **values))
            else:
                db.execute(update(ScorecardDraft).where(ScorecardDraft.event_id == event_id).values(**values))
        return DraftMetadata(revision=revision, groups=draft.groups, **names)
    except SQLAlchemyError as exc:
        # 错误信息可能包含 SQL 绑定参数（包括文件字节），不要向客户端或日志输出。
        code = getattr(exc.orig, "sqlite_errorcode", None) if isinstance(exc, OperationalError) else None
        if code is not None and (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise _error(503, "草稿存储繁忙，请稍后重试") from None
        logger.error("Failed to store scorecard draft: %s", type(exc).__name__)
        raise _error(500, "保存草稿失败") from None


@router.get(
    DRAFT + "/workbooks/{kind}", response_class=Response,
    responses={200: {"content": {XLSX_MIME: {"schema": {"type": "string", "format": "binary"}}}}},
)
def download_workbook(
    event_id: int, kind: str, revision: Annotated[int, Query(ge=0, le=MAX_REVISION)],
    _auth: dict = Depends(verify_admin_token), db: Session = Depends(get_db),
):
    if kind not in SLOTS:
        raise _error(404, "工作簿不存在")
    filename, data = SLOTS[kind]
    row = db.execute(_event_draft(
        event_id, ScorecardDraft.revision, filename, case((ScorecardDraft.revision == revision, data)),
    )).one_or_none()
    if row is None:
        raise _error(404, "赛事不存在")
    current, filename, content = row
    if (current if current is not None else 0) != revision:
        raise _error(409, "草稿版本已更新，请重新读取")
    if filename is None or content is None:
        raise _error(404, "工作簿不存在")
    return Response(content=content, media_type=XLSX_MIME, headers={
        **PRIVATE_HEADERS,
        "Content-Disposition": f"attachment; filename=\"scorecard-{kind}.xlsx\"; filename*=UTF-8''{quote(filename, safe='')}",
    })
