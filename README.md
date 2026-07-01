# ИАС «ДАР» — Информационно-аналитическая система

AI-powered система для автоматизации сбора, обработки и анализа данных по строительной отрасли **Министерства строительства Иркутской области**. Разработана как дипломный проект, развёрнута как рабочий прототип на self-hosted инфраструктуре.

## Зачем

Ежемесячные отчёты по строительной отрасли региона собирались вручную из разрозненных источников. ИАС «ДАР» автоматизирует агрегацию, хранение и визуализацию этих данных, а также даёт возможность получать ответы на вопросы по данным и вносить изменения на естественном языке через AI-ассистента.

**Эффект:** сокращение времени на подготовку отчётности до 85%, экономия операционных издержек (расчёт NPV/PI приведён в дипломной работе).

## Архитектура

```mermaid
flowchart TB
    subgraph Внешний доступ
        U[Пользователь] -->|HTTPS| N[nginx reverse proxy]
    end

    N -->|auth_request| A[Authelia SSO]
    A --> PG[(PostgreSQL: dar_authelia)]

    N --> D[Directus — агрегация данных]
    N --> M[Metabase — BI / дашборды]
    N --> W[Open WebUI — чат]
    N -->|/agent/*, X-Remote-User| S[dar_sql_agent — NL → SQL]

    D --> PGD[(PostgreSQL: dar_directus)]
    M --> PGM[(PostgreSQL: dar_metabase)]
    W --> O[Ollama — локальная LLM]
    S --> O

    S -->|dar_readonly: SELECT| PGD
    S -->|dar_writer: DML на whitelisted-таблицах, после confirm| PGD

    R[(Redis — кэш/сессии)] --- D
    R --- A
```

**Слои системы:**

1. **Data ingestion / Directus** — агрегация данных из источников министерства в единую структуру.
2. **Data lake / PostgreSQL + PostGIS** — хранение с поддержкой геоаналитики.
3. **AI-ассистент «Нерпа»** (`dar_sql_agent`) — NL→SQL агент (FastAPI + локальная LLM через Ollama):
   - **Чтение (SELECT)** выполняется сразу, ролью `dar_readonly`.
   - **Запись (UPDATE/DELETE/INSERT)** — по схеме *preview → confirm*: агент показывает сгенерированный SQL и затрагиваемые строки, пользователь подтверждает одним кликом (`POST /agent/confirm`), только после этого запрос выполняется ролью `dar_writer`. Изменять можно только явно разрешённые таблицы (`TABLE_WHITELIST` в `main.py`); DDL через ассистента запрещён полностью.
   - Каждое подтверждённое действие пишется в неизменяемый аудит-лог (`dar_audit_log`) с привязкой к пользователю через Authelia SSO (`X-Remote-User`).
4. **BI / геоаналитика / Metabase** — дашборды и отчёты для сотрудников министерства.

Все сервисы изолированы в собственной Docker-сети со статическими IP, доступ к каждому поддомену и к самому агенту защищён единым SSO через Authelia (`auth_request`, `default_policy: deny`).

## Стек

| Компонент | Технология |
|---|---|
| Оркестрация | Docker Compose |
| БД | PostgreSQL + PostGIS |
| Кэш/сессии | Redis |
| SSO | Authelia |
| Агрегация данных | Directus |
| BI / дашборды | Metabase |
| LLM inference | Ollama (qwen2.5:7b) |
| Чат-интерфейс | Open WebUI |
| NL→SQL агент | FastAPI + asyncpg |
| Reverse proxy | nginx + TLS |

## Локальный запуск

```bash
git clone https://github.com/darsalakhi/iasdar.git
cd iasdar

cp .env.example .env
# заполнить .env: пароли БД, DIRECTUS_KEY/SECRET, AUTHELIA_*, POSTGRES_RO/RW_PASSWORD

# сгенерировать свои TLS-сертификаты для certs/ (см. certs/*.example)

docker compose up -d
```

После первого старта — задать пароли ролям `dar_readonly` / `dar_writer` (создаются в `init.sql` с плейсхолдером):

```bash
docker exec -it dar_postgres psql -U ${POSTGRES_USER} -d dar_directus -c \
  "ALTER ROLE dar_readonly WITH PASSWORD '<POSTGRES_RO_PASSWORD из .env>';"
docker exec -it dar_postgres psql -U ${POSTGRES_USER} -d dar_directus -c \
  "ALTER ROLE dar_writer WITH PASSWORD '<POSTGRES_RW_PASSWORD из .env>';"
```

Сервисы:
- `https://dar.localhost` — портал
- `https://auth.dar.localhost` — Authelia
- `https://constructor.dar.localhost` — Directus
- `https://analytics.dar.localhost` — Metabase
- `https://ai.dar.localhost` — чат-ассистент (Open WebUI)
- `https://ai.dar.localhost/agent/ask`, `/agent/confirm` — NL→SQL API

## Безопасность

- Все секреты — только через `.env` (не коммитится, см. `.gitignore`).
- У SQL-агента две роли БД: `dar_readonly` (SELECT-only, чтение + превью) и `dar_writer` (DML, но только на явно разрешённых таблицах, без DDL) — ограничение на уровне БД, а не только в коде.
- Запись данных на естественном языке — по схеме **preview → confirm**: ничего не выполняется без явного подтверждения тем же пользователем.
- **Аудит-лог неизменяем**: `dar_writer` может только `INSERT` в `dar_audit_log`.
- Identity пользователя прокидывается из Authelia через `X-Remote-User` на уровне nginx (`location /agent/`).
- Доп. проверки: запрет multi-statement запросов, запрет DDL, обязательный `WHERE` для UPDATE/DELETE, лимит затрагиваемых строк, `statement_timeout`, TTL на токен подтверждения.

## Бэкапы

`scripts/backup.sh` — ежедневный `pg_dump` баз `dar_directus` и `dar_metabase` со сжатием и ротацией (14 дней). Пример cron:

```
0 3 * * * /path/to/iasdar/scripts/backup.sh >> /var/log/dar_backup.log 2>&1
```

## Roadmap

- [ ] Оркестрация ETL через Apache Airflow
- [ ] Слой трансформаций на dbt поверх data lake
- [ ] CI через GitHub Actions (lint, тесты, сборка образов)

## Автор

Дар Салахи — выпускная квалификационная работа, ГМУ, 2026
