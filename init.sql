CREATE DATABASE dar_directus WITH ENCODING = 'UTF8';

CREATE DATABASE dar_metabase WITH ENCODING = 'UTF8';

CREATE DATABASE dar_authelia WITH ENCODING = 'UTF8';

-- =====================================================================
-- Read-only роль для dar_sql_agent.
-- Пароль передаётся из .env как DB_PASSWORD_RO, здесь — только шаблон.
-- В самом .env НЕ используйте этот же пароль, что и для POSTGRES_PASSWORD.
-- =====================================================================
CREATE ROLE dar_readonly WITH LOGIN PASSWORD 'CHANGE_ME_IN_ENV_NOT_HERE';

GRANT CONNECT ON DATABASE dar_directus TO dar_readonly;

\connect dar_directus

GRANT USAGE ON SCHEMA public TO dar_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO dar_readonly;

-- Важно: Directus создаёт таблицы уже ПОСЛЕ этого скрипта (при первом запуске
-- контейнера), поэтому без ALTER DEFAULT PRIVILEGES readonly-роль не увидит
-- новые таблицы. Эта строка гарантирует SELECT на все таблицы, создаваемые
-- пользователем POSTGRES_USER в будущем.
ALTER DEFAULT PRIVILEGES FOR ROLE current_user IN SCHEMA public
    GRANT SELECT ON TABLES TO dar_readonly;
