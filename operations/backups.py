import base64
import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from threading import Timer

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import DatabaseBackup

MAGIC = b"SBA-BACKUP-1\n"


def backup_key():
    try:
        key = base64.urlsafe_b64decode(settings.BACKUP_ENCRYPTION_KEY)
    except Exception:  # noqa: BLE001 - Record sanitized integration failures; never expose provider credentials.
        raise ValidationError(
            "Configure a base64-encoded 32-byte backup encryption key."
        ) from None
    if len(key) != 32:
        raise ValidationError(
            "Configure a base64-encoded 32-byte backup encryption key."
        )
    return key


def backup_target(name):
    root = Path(settings.BACKUP_ROOT).resolve()
    path = (root / name).resolve()
    if path.parent != root or not name.endswith(".enc"):
        raise ValidationError("Invalid backup storage name.")
    return path


def backup_configured():
    if not settings.BACKUPS_ENABLED:
        raise ValidationError("Encrypted database backups are disabled.")
    backup_key()
    if not shutil.which(settings.PG_DUMP_BINARY):
        raise ValidationError("Configure the PostgreSQL pg_dump executable.")


def create_backup(row_id):
    from django.db import transaction

    with transaction.atomic():
        row = DatabaseBackup.objects.select_for_update().get(pk=row_id)
        if row.status != "queued":
            return
        row.status = "running"
        row.save(update_fields=["status", "updated_at"])
    path = backup_target(row.pk.hex + ".enc")
    process = timer = None
    try:
        backup_configured()
        path.parent.mkdir(parents=True, exist_ok=True)
        database = settings.DATABASES["default"]
        environment = os.environ.copy()
        environment.update(
            {"PGPASSWORD": str(database.get("PASSWORD", "")), "PGCONNECT_TIMEOUT": "10"}
        )
        if database.get("OPTIONS", {}).get("sslmode"):
            environment["PGSSLMODE"] = database["OPTIONS"]["sslmode"]
        command = [
            settings.PG_DUMP_BINARY,
            "--format=custom",
            "--no-owner",
            "--no-acl",
            "--host",
            str(database.get("HOST") or "127.0.0.1"),
            "--port",
            str(database.get("PORT") or "5432"),
            "--username",
            str(database.get("USER", "")),
            "--dbname",
            str(database["NAME"]),
        ]
        # Never put database credentials into command arguments, logs or plain backup files.
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environment
        )
        timer = Timer(600, process.kill)
        timer.daemon = True
        timer.start()
        nonce = os.urandom(12)
        encryptor = Cipher(algorithms.AES(backup_key()), modes.GCM(nonce)).encryptor()
        encryptor.authenticate_additional_data(MAGIC)
        total = 0
        with path.open("xb") as destination:
            os.chmod(path, 0o600)
            destination.write(MAGIC + nonce)
            while chunk := process.stdout.read(1024 * 1024):
                total += len(chunk)
                destination.write(encryptor.update(chunk))
            destination.write(encryptor.finalize())
            destination.write(encryptor.tag)
        if process.wait(timeout=15) != 0 or total == 0:
            raise RuntimeError("pg_dump_failed")
        digest = hashlib.sha256()
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
        DatabaseBackup.objects.filter(pk=row.pk).update(
            status="completed",
            storage_name=path.name,
            sha256=digest.hexdigest(),
            size=path.stat().st_size,
            completed_at=timezone.now(),
            error_code="",
        )
    except Exception:  # noqa: BLE001 - Record sanitized integration failures; never expose provider credentials.
        # Path is validated inside the configured private backup root.
        path.unlink(missing_ok=True)
        DatabaseBackup.objects.filter(pk=row.pk).update(
            status="failed", error_code="backup_failed"
        )
    finally:
        if timer:
            timer.cancel()
        if process:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=15)
            if process.stdout:
                process.stdout.close()


def verify_backup(row):
    """Authenticate/decrypt the dump into pg_restore --list, without restoring any DB."""
    if row.status != "completed" or not shutil.which(settings.PG_RESTORE_BINARY):
        raise ValidationError(
            "A completed backup and pg_restore executable are required."
        )
    path = backup_target(row.storage_name)
    process = subprocess.Popen(
        [settings.PG_RESTORE_BINARY, "--list"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    timer = Timer(300, process.kill)
    timer.daemon = True
    timer.start()
    try:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
            if digest.hexdigest() != row.sha256:
                raise ValidationError("Backup integrity check failed.")
            source.seek(0)
            if source.read(len(MAGIC)) != MAGIC:
                raise ValidationError("Unknown backup format.")
            nonce = source.read(12)
            source.seek(-16, 2)
            tag = source.read(16)
            remaining = source.tell() - 16 - len(MAGIC) - 12
            source.seek(len(MAGIC) + 12)
            decryptor = Cipher(
                algorithms.AES(backup_key()), modes.GCM(nonce, tag)
            ).decryptor()
            decryptor.authenticate_additional_data(MAGIC)
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValidationError("Truncated backup.")
                remaining -= len(chunk)
                process.stdin.write(decryptor.update(chunk))
            process.stdin.write(decryptor.finalize())
            process.stdin.close()
        if process.wait(timeout=15) != 0:
            raise ValidationError("PostgreSQL archive validation failed.")
        DatabaseBackup.objects.filter(pk=row.pk).update(verified_at=timezone.now())
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=15)
        if process.stdin and not process.stdin.closed:
            process.stdin.close()
