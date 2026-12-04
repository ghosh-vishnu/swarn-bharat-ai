"""Readiness probes never send documents to providers or expose credentials."""
import os
import shutil
import socket
from pathlib import Path

from django.conf import settings


def tessdata_directory():
    candidates = [settings.TESSDATA_PATH, os.environ.get('TESSDATA_PREFIX', '')]
    executable = shutil.which('tesseract')
    if executable:
        candidates.append(str(Path(executable).parent / 'tessdata'))
    candidates.extend([str(Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Tesseract-OCR' / 'tessdata'), '/usr/share/tesseract-ocr/5/tessdata', '/usr/share/tessdata'])
    return next((candidate for candidate in candidates if candidate and all((Path(candidate) / f'{lang}.traineddata').is_file() for lang in settings.OCR_LANGUAGES.split('+'))), '')


def runtime_status(probe=False):
    from ai_providers.services import configured_routes
    from prompts.models import PromptTemplate
    embedding = bool(settings.EMBEDDING_MODEL and settings.EMBEDDING_API_URL and settings.EMBEDDING_API_KEY)
    qa = bool(PromptTemplate.objects.filter(task='document', is_active=True, active_version__status='published').exists() and any(settings.AI_PROVIDER_KEYS.get(route.model.provider.code) for route in configured_routes('document')))
    result = {'embedding_configured': embedding, 'qa_configured': qa, 'ocr_available': bool(tessdata_directory()),
              'scanner_configured': settings.DOCUMENT_SCAN_BACKEND == 'clamav',
              'development_scan': bool(settings.DEBUG and settings.DOCUMENT_SCAN_BACKEND == 'development'),
              'legacy_ppt_configured': bool(settings.TIKA_URL), 'probed': probe}
    if probe:
        try:
            with socket.create_connection((settings.CLAMAV_HOST, settings.CLAMAV_PORT), timeout=2) as stream:
                stream.settimeout(2); stream.sendall(b'zPING\0')
                result['scanner_reachable'] = b'PONG' in stream.recv(64)
        except OSError:
            result['scanner_reachable'] = False
        try:
            from config.celery import app
            with app.connection() as connection:
                connection.ensure_connection(max_retries=0, timeout=2)
            result['broker_reachable'] = True
        except Exception:
            result['broker_reachable'] = False
        try:
            result['worker_reachable'] = bool(app.control.inspect(timeout=2).ping()) if result['broker_reachable'] else False
        except Exception:
            result['worker_reachable'] = False
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname='vector')")
            result['pgvector_available'] = cursor.fetchone()[0]
    return result
