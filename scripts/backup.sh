set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${SCRIPT_DIR}/../.env"

if [ ! -f "$ENV_FILE" ]; then
    echo "[ERROR] Файл .env не найден: $ENV_FILE" >&2
    exit 1
fi

source "$ENV_FILE"

# Настройки
BACKUP_DIR="${SCRIPT_DIR}/../backups"
CONTAINER_NAME="dar_postgres_backend"
TIMESTAMP=$(date +"%Y-%m-%d_%H-%M")
RETENTION_DAYS=14

mkdir -p "$BACKUP_DIR"

echo "[$(date)] Начало резервного копирования ИАС «ДАР»..."

backup_db() {
    local DB_NAME="$1"
    local FILE="${BACKUP_DIR}/${DB_NAME}_${TIMESTAMP}.sql.gz"

    echo "[$(date)] Дамп базы: ${DB_NAME} → ${FILE}"

    docker exec "$CONTAINER_NAME" \
        pg_dump \
            --username="${POSTGRES_USER}" \
            --no-password \
            --format=custom \
            --compress=9 \
            "${DB_NAME}" \
    | gzip > "$FILE"

    if [ $? -eq 0 ]; then
        SIZE=$(du -sh "$FILE" | cut -f1)
        echo "[$(date)] ✓ ${DB_NAME}: ${SIZE}"
    else
        echo "[ERROR] Ошибка при дампе ${DB_NAME}" >&2
        rm -f "$FILE"
        return 1
    fi
}

backup_db "${POSTGRES_DB_DIRECTUS:-dar_directus}"
backup_db "${POSTGRES_DB_METABASE:-dar_metabase}"

echo "[$(date)] Удаление резервных копий старше ${RETENTION_DAYS} дней..."
find "$BACKUP_DIR" -name "*.sql.gz" -mtime "+${RETENTION_DAYS}" -delete
DELETED=$(find "$BACKUP_DIR" -name "*.sql.gz" -mtime "+${RETENTION_DAYS}" | wc -l)

echo "[$(date)] Актуальные резервные копии:"
ls -lh "$BACKUP_DIR"/*.sql.gz 2>/dev/null || echo "  (нет файлов)"

echo "[$(date)] Резервное копирование завершено."