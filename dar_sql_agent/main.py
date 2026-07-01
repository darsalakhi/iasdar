import os
import re
import time
import uuid
import logging
import threading
from dataclasses import dataclass, field
from typing import Optional

import httpx
import asyncpg
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("sql_agent")

app = FastAPI(title="ИАС Нерпа — SQL Agent", version="3.0.0")

ALLOWED_ORIGINS = [
    o.strip() for o in os.getenv(
        "ALLOWED_ORIGINS",
        "https://dar.localhost,https://ai.dar.localhost"
    ).split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["POST", "GET"],
    allow_headers=["*"],
)

OLLAMA_URL   = os.getenv("OLLAMA_BASE_URL", "http://ollama:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
DB_HOST      = os.getenv("DB_HOST", "postgres")
DB_PORT      = int(os.getenv("DB_PORT", "5432"))
DB_NAME      = os.getenv("DB_NAME", "dar_directus")

DB_USER_RO     = os.getenv("DB_USER_RO", "dar_readonly")
DB_PASSWORD_RO = os.getenv("DB_PASSWORD_RO", "")

DB_USER_RW     = os.getenv("DB_USER_RW", "dar_writer")
DB_PASSWORD_RW = os.getenv("DB_PASSWORD_RW", "")

QUERY_TIMEOUT_MS   = int(os.getenv("QUERY_TIMEOUT_MS", "5000"))
CONFIRM_TTL_SECONDS = int(os.getenv("CONFIRM_TTL_SECONDS", "120"))
MAX_AFFECTED_ROWS   = int(os.getenv("MAX_AFFECTED_ROWS", "200"))
PREVIEW_ROW_LIMIT   = int(os.getenv("PREVIEW_ROW_LIMIT", "50"))

TABLE_WHITELIST = {"dynamics"}

DB_SCHEMA = """
Таблица: dynamics
Колонки: id, year, count, living, commercial, social, finances, status
Примеры:
- "покажи все данные" → SELECT year, count, living, commercial, social, finances FROM dynamics ORDER BY year
- "обнови финансы за 2023 год на 1500000" → UPDATE dynamics SET finances = 1500000 WHERE year = 2023
- "удали запись за 2019 год" → DELETE FROM dynamics WHERE year = 2019
"""

FORBIDDEN_ALWAYS = re.compile(
    r"\b(DROP|ALTER|TRUNCATE|GRANT|REVOKE|CREATE|COPY|EXECUTE|CALL|"
    r"pg_sleep|pg_read_file|pg_ls_dir|lo_import|lo_export)\b",
    re.IGNORECASE,
)

READ_RE   = re.compile(r"^SELECT\b", re.IGNORECASE)
UPDATE_RE = re.compile(r"^UPDATE\s+(\w+)\s+SET\s+(.+?)\s+WHERE\s+(.+)$", re.IGNORECASE | re.DOTALL)
DELETE_RE = re.compile(r"^DELETE\s+FROM\s+(\w+)\s+WHERE\s+(.+)$", re.IGNORECASE | re.DOTALL)
INSERT_RE = re.compile(r"^INSERT\s+INTO\s+(\w+)\b", re.IGNORECASE)

@dataclass
class PendingAction:
    sql: str
    table: str
    user: str
    nl_query: str
    preview_row_count: int
    created_at: float = field(default_factory=time.monotonic)


_pending: dict[str, PendingAction] = {}
_pending_lock = threading.Lock()


def _store_pending(action: PendingAction) -> str:
    token = uuid.uuid4().hex
    with _pending_lock:
        expired = [t for t, a in _pending.items()
                   if time.monotonic() - a.created_at > CONFIRM_TTL_SECONDS]
        for t in expired:
            _pending.pop(t, None)
        _pending[token] = action
    return token


def _pop_pending(token: str, user: str) -> PendingAction:
    with _pending_lock:
        action = _pending.pop(token, None)
    if action is None:
        raise HTTPException(status_code=404, detail="Токен не найден или истёк.")
    if time.monotonic() - action.created_at > CONFIRM_TTL_SECONDS:
        raise HTTPException(status_code=410, detail="Время подтверждения истекло, повторите запрос.")
    if action.user != user:
        raise HTTPException(status_code=403, detail="Нет доступа к этому подтверждению.")
    return action


def _require_user(request: Request) -> str:
    """
    Authelia (через nginx auth_request) прокидывает идентичность пользователя
    в заголовке Remote-User. Без него мы не можем вести аудит "кто изменил
    данные" — поэтому анонимные запросы отклоняются.
    См. nginx-сниппет: proxy_set_header X-Remote-User $user;
    """
    user = request.headers.get("X-Remote-User")
    if not user:
        raise HTTPException(status_code=401, detail="Не удалось определить пользователя (нет X-Remote-User).")
    return user


class AskRequest(BaseModel):
    message: str


class AskResponse(BaseModel):
    status: str  # "executed" | "pending_confirmation"
    sql: str
    result: Optional[list[dict]] = None
    confirm_token: Optional[str] = None
    preview_rows: Optional[list[dict]] = None
    affected_row_count: Optional[int] = None
    expires_in_seconds: Optional[int] = None


class ConfirmRequest(BaseModel):
    confirm_token: str


@app.get("/health")
async def health():
    return {"status": "ok", "service": "dar_sql_agent"}


def _clean_sql(raw_sql: str) -> str:
    sql = re.sub(r"```sql\s*", "", raw_sql)
    sql = re.sub(r"```\s*", "", sql).strip()
    sql = sql[:-1].strip() if sql.endswith(";") else sql
    if ";" in sql:
        raise HTTPException(status_code=400, detail="Разрешён только один SQL-стейтмент.")
    if FORBIDDEN_ALWAYS.search(sql):
        raise HTTPException(status_code=400, detail="Запрос содержит запрещённую конструкцию.")
    return sql


async def _ro_connect() -> asyncpg.Connection:
    conn = await asyncpg.connect(
        host=DB_HOST, port=DB_PORT, database=DB_NAME,
        user=DB_USER_RO, password=DB_PASSWORD_RO,
    )
    await conn.execute(f"SET statement_timeout = {QUERY_TIMEOUT_MS}")
    return conn


async def _rw_connect() -> asyncpg.Connection:
    conn = await asyncpg.connect(
        host=DB_HOST, port=DB_PORT, database=DB_NAME,
        user=DB_USER_RW, password=DB_PASSWORD_RW,
    )
    await conn.execute(f"SET statement_timeout = {QUERY_TIMEOUT_MS}")
    return conn


async def _log_audit(conn: asyncpg.Connection, *, user: str, nl_query: str,
                      sql: str, affected_rows: int, status: str):
    # dar_writer имеет право только INSERT в dar_audit_log (см. init.sql) —
    # т.е. агент физически не может изменить или удалить уже записанные логи.
    await conn.execute(
        """
        INSERT INTO dar_audit_log (username, nl_query, executed_sql, affected_rows, status)
        VALUES ($1, $2, $3, $4, $5)
        """,
        user, nl_query, sql, affected_rows, status,
    )


async def _generate_sql(nl_message: str) -> str:
    system_prompt = f"""Ты — SQL-генератор для PostgreSQL.
Верни ТОЛЬКО один SQL-запрос (SELECT, UPDATE, DELETE или INSERT), без объяснений,
без markdown, без комментариев. Только чистый SQL.

{DB_SCHEMA}"""
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(f"{OLLAMA_URL}/api/chat", json={
            "model": OLLAMA_MODEL,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": nl_message},
            ],
            "stream": False,
            "options": {"temperature": 0.1},
        })
        resp.raise_for_status()
        return resp.json()["message"]["content"].strip()


@app.post("/ask", response_model=AskResponse)
async def ask(req: AskRequest, request: Request):
    user = _require_user(request)

    raw_sql = await _generate_sql(req.message)
    sql = _clean_sql(raw_sql)
    logger.info(f"[{user}] сгенерирован SQL: {sql}")

    # --- Чтение: выполняется сразу read-only ролью ---
    if READ_RE.match(sql):
        conn = await _ro_connect()
        try:
            rows = await conn.fetch(sql)
        finally:
            await conn.close()
        return AskResponse(status="executed", sql=sql, result=[dict(r) for r in rows])

    # --- Запись: определяем таблицу и строим превью, ничего не меняя ---
    m_update = UPDATE_RE.match(sql)
    m_delete = DELETE_RE.match(sql)
    table = None
    where_clause = None
    if m_update:
        table, _set_clause, where_clause = m_update.groups()
    elif m_delete:
        table, where_clause = m_delete.groups()
    else:
        m_insert = INSERT_RE.match(sql)
        if m_insert:
            table = m_insert.group(1)
        else:
            raise HTTPException(status_code=400, detail="Не удалось распознать тип запроса.")

    if table.lower() not in TABLE_WHITELIST:
        raise HTTPException(
            status_code=403,
            detail=f"Изменение таблицы '{table}' через ассистента запрещено."
        )

    preview_rows: list[dict] = []
    affected_count = 0

    if where_clause is not None:
        conn = await _ro_connect()
        try:
            count_row = await conn.fetchrow(f"SELECT count(*) AS c FROM {table} WHERE {where_clause}")
            affected_count = count_row["c"]
            if affected_count == 0:
                raise HTTPException(status_code=400, detail="Ни одна строка не подходит под условие — нечего менять.")
            if affected_count > MAX_AFFECTED_ROWS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Запрос затронет {affected_count} строк (лимит {MAX_AFFECTED_ROWS}). Уточните условие."
                )
            rows = await conn.fetch(f"SELECT * FROM {table} WHERE {where_clause} LIMIT {PREVIEW_ROW_LIMIT}")
            preview_rows = [dict(r) for r in rows]
        finally:
            await conn.close()
    else:
        affected_count = 1

    action = PendingAction(
        sql=sql, table=table, user=user,
        nl_query=req.message, preview_row_count=affected_count,
    )
    token = _store_pending(action)

    return AskResponse(
        status="pending_confirmation",
        sql=sql,
        confirm_token=token,
        preview_rows=preview_rows or None,
        affected_row_count=affected_count,
        expires_in_seconds=CONFIRM_TTL_SECONDS,
    )


@app.post("/confirm")
async def confirm(req: ConfirmRequest, request: Request):
    user = _require_user(request)
    action = _pop_pending(req.confirm_token, user)

    conn = await _rw_connect()
    affected = 0
    try:
        async with conn.transaction():
            result = await conn.execute(action.sql)
            tail = result.split()[-1]
            affected = int(tail) if tail.isdigit() else 0
            await _log_audit(
                conn, user=action.user, nl_query=action.nl_query,
                sql=action.sql, affected_rows=affected, status="confirmed",
            )
    except Exception:
        logger.exception(f"[{user}] ошибка выполнения подтверждённого SQL: {action.sql}")
        raise HTTPException(status_code=500, detail="Ошибка при выполнении запроса, изменения не применены.")
    finally:
        await conn.close()

    logger.info(f"[{user}] выполнено подтверждение: {action.sql} (затронуто строк: {affected})")
    return {"status": "committed", "sql": action.sql, "affected_rows": affected}
