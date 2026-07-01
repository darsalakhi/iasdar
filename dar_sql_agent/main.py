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

app = FastAPI(title="ИАС Нерпа — SQL Agent", version="2.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

OLLAMA_URL   = os.getenv("OLLAMA_BASE_URL", "http://ollama:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
DB_HOST      = os.getenv("DB_HOST", "postgres")
DB_PORT      = int(os.getenv("DB_PORT", "5432"))
DB_NAME      = os.getenv("DB_NAME", "dar_directus")
DB_USER      = os.getenv("DB_USER", "dar_admin")
DB_PASSWORD  = os.getenv("DB_PASSWORD", "")

DB_SCHEMA = """
Таблица: dynamics
Колонки: id, year, count, living, commercial, social, finances, status
Примеры правильных запросов:
- "покажи все данные" → SELECT year, count, living, commercial, social, finances FROM dynamics ORDER BY year
- "данные за 2022 год" → SELECT year, count, living, commercial, social, finances FROM dynamics WHERE year = 2022
- "сколько жилых в 2023" → SELECT living FROM dynamics WHERE year = 2023
"""

class AskRequest(BaseModel):
    message: str

class AskResponse(BaseModel):
    result: list[dict]
    sql: str

@app.get("/health")
async def health():
    return {"status": "ok", "service": "dar_sql_agent"}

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
        sql = resp.json()["message"]["content"].strip()

    sql = re.sub(r"```sql\s*", "", sql)
    sql = re.sub(r"```\s*", "", sql).strip()
    logger.info(f"SQL: {sql}")

    if not sql.upper().startswith("SELECT"):
        raise HTTPException(status_code=400, detail=f"Только SELECT разрешён. Получен: {sql}")

    conn = await asyncpg.connect(
        host=DB_HOST, port=DB_PORT,
        database=DB_NAME, user=DB_USER, password=DB_PASSWORD
    )
    try:
        rows = await conn.fetch(sql)
        result = [dict(r) for r in rows]
    finally:
        await conn.close()

    return AskResponse(result=result, sql=sql)