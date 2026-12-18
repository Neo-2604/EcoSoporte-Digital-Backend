"""Ejecuta las migraciones y el alta inicial con python -m database.init_db."""

from hashlib import sha256
import os
from pathlib import Path
import re
import sys

import psycopg2
from werkzeug.security import generate_password_hash

import catalog
import extras
import payroll


ROOT = Path(__file__).resolve().parent


class DatabaseSetupError(RuntimeError):
    """Error de configuración apto para el registro del servicio."""


def migration_files():
    return [ROOT / "schema.sql", *sorted((ROOT / "migrations").glob("[0-9][0-9][0-9][0-9]_*.sql"))]


def apply_migrations(cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            filename TEXT NOT NULL,
            checksum TEXT NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("SELECT version, filename, checksum FROM schema_migrations")
    applied = {row["version"]: row for row in cursor.fetchall()}
    files = migration_files()
    versions = [1, *(int(path.name[:4]) for path in files[1:])]
    if versions != list(range(1, len(files) + 1)):
        raise DatabaseSetupError("Las versiones de migración deben ser consecutivas.")
    if sorted(applied) != list(range(1, len(applied) + 1)) or len(applied) > len(files):
        raise DatabaseSetupError("El historial de migraciones no coincide con esta versión del backend.")
    for version, path in zip(versions, files):
        sql = path.read_bytes()
        checksum = sha256(sql).hexdigest()
        if version in applied:
            row = applied[version]
            if row["checksum"] != checksum or row["filename"] != path.name:
                raise DatabaseSetupError(f"Se modificó la migración ya aplicada {version:04d}.")
            continue
        try:
            cursor.execute(sql.decode("utf-8"))
        except psycopg2.Error as error:
            code = error.pgcode or type(error).__name__
            raise DatabaseSetupError(f"Falló la migración {path.name} ({code}).") from None
        cursor.execute("INSERT INTO schema_migrations(version, filename, checksum) VALUES (%s, %s, %s)",
                       (version, path.name, checksum))
    return versions[-1]


def bootstrap_admin(c, require_admin):
    with c.execute("SELECT 1 FROM users WHERE role = 'Administrador' LIMIT 1") as cursor:
        if cursor.fetchone():
            return

    email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not (email or password) and not require_admin:
        return
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(password.strip()) < 12:
        raise DatabaseSetupError("Para el primer administrador, define ADMIN_EMAIL válido y ADMIN_PASSWORD de al menos 12 caracteres.")
    with c.execute("SELECT 1 FROM users WHERE lower(email) = %s LIMIT 1", (email,)) as cursor:
        if cursor.fetchone():
            raise DatabaseSetupError("ADMIN_EMAIL ya pertenece a otra cuenta. Usa un correo distinto.")
    with c.execute("""
        INSERT INTO users(name, email, password_hash, role, area)
        VALUES (%s, %s, %s, 'Administrador', 'Administración')
        ON CONFLICT (email) DO NOTHING RETURNING id
    """, ("Administrador EcoSoporte", email, generate_password_hash(password))) as cursor:
        if not cursor.fetchone():
            raise DatabaseSetupError("ADMIN_EMAIL ya pertenece a otra cuenta. Usa un correo distinto.")


def initialize(c, *, require_admin=False):
    """Aplica todas las versiones pendientes con un bloqueo transaccional."""
    try:
        with c.execute("SELECT pg_advisory_xact_lock(727274)") as cursor:
            version = apply_migrations(cursor)
        payroll.seed_defaults(c)
        catalog.seed_defaults(c)
        bootstrap_admin(c, require_admin)
        extras.assign_codes(c, commit=False)
        c.commit()
        return version
    except Exception:
        try:
            c.rollback()
        except psycopg2.Error:
            pass  # El teardown descarta la conexión averiada.
        raise


def main():
    from app import app, init_db

    try:
        with app.app_context():
            version = init_db()
    except DatabaseSetupError as error:
        print(f"Inicialización fallida. {error}", file=sys.stderr)
        return 1
    except psycopg2.Error as error:
        code = error.pgcode or type(error).__name__
        print(f"Inicialización fallida. PostgreSQL devolvió {code}. Revisa DATABASE_URL y los permisos.", file=sys.stderr)
        return 1
    print(f"PostgreSQL listo. Versión del esquema {version:04d}.")
    return 0


if __name__ == "__main__":
    from database.init_db import main as run

    raise SystemExit(run())
