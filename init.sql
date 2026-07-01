CREATE DATABASE dar_directus WITH ENCODING = 'UTF8';

CREATE DATABASE dar_metabase WITH ENCODING = 'UTF8';

CREATE DATABASE dar_authelia WITH ENCODING = 'UTF8';

-- =====================================================================
-- Роли для dar_sql_agent.
-- Пароли передаются из .env (POSTGRES_RO_PASSWORD / POSTGRES_RW_PASSWORD),
-- здесь — только заглушки, замените их после первого старта контейнера
-- через ALTER ROLE (см. README).
-- =====================================================================
CREATE ROLE dar_readonly WITH LOGIN PASSWORD 'CHANGE_ME_IN_ENV_NOT_HERE';
CREATE ROLE dar_writer   WITH LOGIN PASSWORD 'CHANGE_ME_IN_ENV_NOT_HERE';

GRANT CONNECT ON DATABASE dar_directus TO dar_readonly, dar_writer;

\connect dar_directus

-- --- dar_readonly: используется и для обычных SELECT, и для построения
-- --- превью затрагиваемых строк перед подтверждением записи. ---
GRANT USAGE ON SCHEMA public TO dar_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO dar_readonly;
ALTER DEFAULT PRIVILEGES FOR ROLE current_user IN SCHEMA public
    GRANT SELECT ON TABLES TO dar_readonly;

-- --- dar_writer: доступ только к явно разрешённым таблицам, только DML,
-- --- без DDL. Список таблиц должен совпадать с TABLE_WHITELIST в main.py. ---
GRANT USAGE ON SCHEMA public TO dar_writer;

-- Таблица с данными, которую разрешено менять через ассистента:
GRANT SELECT, INSERT, UPDATE, DELETE ON dynamics TO dar_writer;
-- ВАЖНО: НЕ делать "GRANT ... ON ALL TABLES" для dar_writer — это должно
-- выдаваться по одной таблице явно, при добавлении новых таблиц в
-- TABLE_WHITELIST не забудьте добавить сюда соответствующий GRANT.

-- --- Immutable audit log: агент может только дописывать записи, --------
-- --- ни изменить, ни удалить их через ту же роль он не может.   --------
CREATE TABLE IF NOT EXISTS dar_audit_log (
    id              BIGSERIAL PRIMARY KEY,
    username        TEXT        NOT NULL,
    nl_query        TEXT        NOT NULL,
    executed_sql    TEXT        NOT NULL,
    affected_rows   INTEGER     NOT NULL DEFAULT 0,
    status          TEXT        NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- dar_writer может только вставлять записи в лог.
GRANT INSERT ON dar_audit_log TO dar_writer;
GRANT USAGE, SELECT ON SEQUENCE dar_audit_log_id_seq TO dar_writer;
-- Явно НЕ выдаём UPDATE/DELETE на dar_audit_log ни dar_writer, ни dar_readonly.

-- Просмотр лога — отдельная задача (например, через Metabase с доступом
-- postgres-суперпользователя или отдельную read-only роль для аудиторов).
