import os
import re
import logging
import httpx
import asyncpg
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("sql_agent")

app = FastAPI(title="ИАС Нерпа — SQL Agent", version="2.1.0")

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
DB_USER      = os.getenv("DB_USER_RO", "dar_readonly")
DB_PASSWORD  = os.getenv("DB_PASSWORD_RO", "")

QUERY_TIMEOUT_MS = int(os.getenv("QUERY_TIMEOUT_MS", "5000"))

DB_SCHEMA = """
Таблица: dynamics
Колонки: id, year, count, living, commercial, social, finances, status
Примеры правильных запросов:
- "покажи все данные" → SELECT year, count, living, commercial, social, finances FROM dynamics ORDER BY year
- "данные за 2022 год" → SELECT year, count, living, commercial, social, finances FROM dynamics WHERE year = 2022
- "сколько жилых в 2023" → SELECT living FROM dynamics WHERE year = 2023
"""

FORBIDDEN_PATTERN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|GRANT|REVOKE|CREATE|"
    r"COPY|EXECUTE|CALL|pg_sleep|pg_read_file|pg_ls_dir|lo_import|lo_export)\b",
    re.IGNORECASE,
)


class AskRequest(BaseModel):
    message: str


class AskResponse(BaseModel):
    result: list[dict]
    sql: str


@app.get("/health")
async def health():
    return {"status": "ok", "service": "dar_sql_agent"}


def sanitize_sql(raw_sql: str) -> str:
    """Валидация SQL перед выполнением. Бросает HTTPException при подозрении."""
    sql = re.sub(r"```sql\s*", "", raw_sql)
    sql = re.sub(r"```\s*", "", sql).strip()

    sql_no_trailing = sql[:-1].strip() if sql.endswith(";") else sql
    if ";" in sql_no_trailing:
        raise HTTPException(
            status_code=400,
            detail="Разрешён только один SQL-стейтмент."
        )

    if not sql_no_trailing.upper().startswith("SELECT"):
        raise HTTPException(
            status_code=400,
            detail=f"Только SELECT разрешён. Получен: {sql_no_trailing}"
        )

    if FORBIDDEN_PATTERN.search(sql_no_trailing):
        raise HTTPException(
            status_code=400,
            detail="Запрос содержит запрещённую конструкцию."
        )

    return sql_no_trailing


@app.post("/ask", response_model=AskResponse)
async def ask(req: AskRequest):
    system_prompt = f"""Ты — SQL-генератор для PostgreSQL.
Верни ТОЛЬКО SELECT запрос, без объяснений, без markdown, без комментариев.
Только чистый SQL.

{DB_SCHEMA}"""

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(f"{OLLAMA_URL}/api/chat", json={
            "model": OLLAMA_MODEL,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": req.message}
            ],
            "stream": False,
            "options": {"temperature": 0.1}
        })
        resp.raise_for_status()
        raw_sql = resp.json()["message"]["content"].strip()

    sql = sanitize_sql(raw_sql)
    logger.info(f"SQL: {sql}")

    conn = await asyncpg.connect(
        host=DB_HOST, port=DB_PORT,
        database=DB_NAME, user=DB_USER, password=DB_PASSWORD
    )
    try:
        await conn.execute(f"SET statement_timeout = {QUERY_TIMEOUT_MS}")
        rows = await conn.fetch(sql)
        result = [dict(r) for r in rows]
    finally:
        await conn.close()

    return AskResponse(result=result, sql=sql)
