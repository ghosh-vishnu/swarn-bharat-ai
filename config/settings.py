from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")
SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "drf_spectacular",
    "corsheaders",
    "accounts",
    "knowledge",
    "ai_providers",
    "prompts",
    "ai_tutor",
    "usage",
    "documents",
    "assessments",
    "subscriptions",
    "workspace",
    "student_tools",
    'coursework',
    'coding',
    'careers',
    'skills',
    'universities',
    'challenges',
    'operations',
    'portfolio',
    'communication',
    "reporting",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "reporting.middleware.AdminAuditMiddleware",
    "operations.security.SecurityEventMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("DB_NAME"),
        "USER": env("DB_USER"),
        "PASSWORD": env("DB_PASSWORD"),
        "HOST": env("DB_HOST", default="127.0.0.1"),
        "PORT": env.int("DB_PORT", default=5432),
        "CONN_MAX_AGE": env.int("DB_CONN_MAX_AGE", default=60),
        "OPTIONS": {"connect_timeout": 5},
    }
}
REDIS_URL = env("REDIS_URL", default="")
if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": REDIS_URL,
            "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"},
        }
    }
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": env.int("PASSWORD_MIN_LENGTH", default=3)},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["common.authentication.ActiveJWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": env.int("API_PAGE_SIZE", default=25),
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": env("ANON_RATE", default="60/hour"),
        "user": env("USER_RATE", default="1000/hour"),
        "auth": env("AUTH_RATE", default="20/hour"),
        "ai": env("AI_RATE", default="30/hour"),
    },
    "DEFAULT_RENDERER_CLASSES": ["common.renderers.EnvelopeRenderer"],
    "EXCEPTION_HANDLER": "common.exceptions.api_exception_handler",
}
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(
        minutes=env.int("JWT_ACCESS_TOKEN_MINUTES", default=10)
    ),
    "REFRESH_TOKEN_LIFETIME": timedelta(
        days=env.int("JWT_REFRESH_TOKEN_DAYS", default=7)
    ),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "CHECK_REVOKE_TOKEN": True,
}
SPECTACULAR_SETTINGS = {
    "TITLE": "Swarn Bharat AI Academy API",
    "VERSION": "1.0.0",
    "DESCRIPTION": "Identity, reviewed knowledge, AI tutoring, prompts, providers and usage APIs.",
    "SERVE_INCLUDE_SCHEMA": False,
    "ENUM_NAME_OVERRIDES": {
        "AccountStatusEnum": [
            ("active", "Active"),
            ("suspended", "Suspended"),
            ("inactive", "Inactive"),
        ],
        "RevisionStateEnum": [
            ("draft", "Draft"),
            ("review", "In review"),
            ("published", "Published"),
            ("rejected", "Rejected"),
        ],
        "LearningLevelEnum": [
            ("beginner", "Beginner"),
            ("intermediate", "Intermediate"),
            ("advanced", "Advanced"),
        ],
        "LanguageEnum": [("en", "English"), ("hi", "Hindi"), ("hinglish", "Hinglish")],
        "LanguageCodeEnum": [("en", "en"), ("hi", "hi"), ("hinglish", "hinglish")],
    },
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "common.schema.envelope_responses",
    ],
}
CORS_ALLOWED_ORIGINS = env.list(
    "CORS_ALLOWED_ORIGINS", default=["http://localhost:3000", "http://localhost:5173", "http://127.0.0.1:5173"]
)
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])
LANGUAGE_CODE = env("DJANGO_LANGUAGE_CODE", default="en-in")
TIME_ZONE = env("DJANGO_TIME_ZONE", default="Asia/Kolkata")
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
EMAIL_BACKEND = env(
    "EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend"
)
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
if EMAIL_USE_TLS and EMAIL_USE_SSL:
    raise ImproperlyConfigured(
        "Choose either EMAIL_USE_TLS or EMAIL_USE_SSL, not both."
    )
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=10)
DEFAULT_FROM_EMAIL = env(
    "DEFAULT_FROM_EMAIL", default=EMAIL_HOST_USER or "noreply@localhost"
)
if (
    EMAIL_BACKEND == "django.core.mail.backends.smtp.EmailBackend"
    and EMAIL_HOST_USER
    and DEFAULT_FROM_EMAIL.endswith("@localhost")
):
    DEFAULT_FROM_EMAIL = EMAIL_HOST_USER
ACCOUNT_TOKEN_TTL_MINUTES = env.int("ACCOUNT_TOKEN_TTL_MINUTES", default=30)
PASSWORD_RESET_OTP_TTL_MINUTES = env.int("PASSWORD_RESET_OTP_TTL_MINUTES", default=10)
SMS_BACKEND = env("SMS_BACKEND", default="")

# Provider secrets never enter database configuration, serializers or logs.
AI_PROVIDER_KEYS = {
    "openai": env("OPENAI_API_KEY", default=""),
    "gemini": env("GEMINI_API_KEY", default=""),
    "anthropic": env("ANTHROPIC_API_KEY", default=""),
}
AI_DAILY_REQUEST_LIMIT = env.int("AI_DAILY_REQUEST_LIMIT", default=100)
AI_REQUEST_TIMEOUT_SECONDS = env.int("AI_REQUEST_TIMEOUT_SECONDS", default=120)
AI_MAX_FALLBACK_MODELS = env.int("AI_MAX_FALLBACK_MODELS", default=3)
AI_RETRY_BACKOFF_SECONDS = env.float("AI_RETRY_BACKOFF_SECONDS", default=0.5)
AI_MAX_RESPONSE_CHARS = env.int("AI_MAX_RESPONSE_CHARS", default=100000)
AI_MAX_KNOWLEDGE_SOURCES = env.int("AI_MAX_KNOWLEDGE_SOURCES", default=4)
AI_SOURCE_MAX_CHARS = env.int("AI_SOURCE_MAX_CHARS", default=6000)
AI_HISTORY_TURNS = env.int("AI_HISTORY_TURNS", default=12)
AI_MAX_CONCURRENT_CHATS = env.int("AI_MAX_CONCURRENT_CHATS", default=2)
if any(
    value <= 0
    for value in (
        AI_DAILY_REQUEST_LIMIT,
        AI_REQUEST_TIMEOUT_SECONDS,
        AI_MAX_FALLBACK_MODELS,
        AI_MAX_RESPONSE_CHARS,
        AI_MAX_KNOWLEDGE_SOURCES,
        AI_SOURCE_MAX_CHARS,
        AI_HISTORY_TURNS,
        AI_MAX_CONCURRENT_CHATS,
    )
):
    raise ImproperlyConfigured("AI safety limits must be positive.")

# Commercial access can be enabled once real plans have been configured.
SUBSCRIPTIONS_ENFORCED = env.bool('SUBSCRIPTIONS_ENFORCED', default=not DEBUG)
DOCUMENT_MAX_BYTES = env.int('DOCUMENT_MAX_BYTES', default=20 * 1024 * 1024)
DOCUMENT_USER_STORAGE_BYTES = env.int('DOCUMENT_USER_STORAGE_BYTES', default=200 * 1024 * 1024)
DOCUMENT_MAX_EXPANDED_BYTES = env.int('DOCUMENT_MAX_EXPANDED_BYTES', default=100 * 1024 * 1024)
DOCUMENT_MAX_PAGES = env.int('DOCUMENT_MAX_PAGES', default=500)
DOCUMENT_MAX_TEXT_CHARS = env.int('DOCUMENT_MAX_TEXT_CHARS', default=2000000)
DOCUMENT_CHUNK_CHARS = env.int('DOCUMENT_CHUNK_CHARS', default=1800)
DOCUMENT_CHUNK_OVERLAP = env.int('DOCUMENT_CHUNK_OVERLAP', default=200)
DOCUMENT_MAX_CHUNKS = env.int('DOCUMENT_MAX_CHUNKS', default=2000)
DOCUMENT_MAX_PROCESS_ATTEMPTS = env.int('DOCUMENT_MAX_PROCESS_ATTEMPTS', default=4)
DOCUMENT_OCR_MIN_CHARS = env.int('DOCUMENT_OCR_MIN_CHARS', default=20)
DOCUMENT_PARSE_TIMEOUT = env.int('DOCUMENT_PARSE_TIMEOUT', default=120)
DOCUMENT_SCAN_BACKEND = env('DOCUMENT_SCAN_BACKEND', default='clamav')
CLAMAV_HOST = env('CLAMAV_HOST', default='127.0.0.1')
CLAMAV_PORT = env.int('CLAMAV_PORT', default=3310)
OCR_LANGUAGES = env('OCR_LANGUAGES', default='eng+hin')
TESSDATA_PATH = env('TESSDATA_PATH', default='')
TIKA_URL = env('TIKA_URL', default='')
EMBEDDING_API_URL = env('EMBEDDING_API_URL', default='')
EMBEDDING_API_KEY = env('EMBEDDING_API_KEY', default='')
EMBEDDING_MODEL = env('EMBEDDING_MODEL', default='')
EMBEDDING_DIMENSIONS = env.int('EMBEDDING_DIMENSIONS', default=1536)
EMBEDDING_BATCH_SIZE = env.int('EMBEDDING_BATCH_SIZE', default=32)
EMBEDDING_TIMEOUT = env.int('EMBEDDING_TIMEOUT', default=60)
RAG_MAX_COSINE_DISTANCE = env.float('RAG_MAX_COSINE_DISTANCE', default=0.5)
RAG_SOURCE_LIMIT = env.int('RAG_SOURCE_LIMIT', default=6)
ANALYTICS_MINIMUM_ANSWERS = env.int('ANALYTICS_MINIMUM_ANSWERS', default=3)
ANALYTICS_WEAK_ACCURACY = env.int('ANALYTICS_WEAK_ACCURACY', default=60)
ANALYTICS_RECOMMENDATION_LIMIT = env.int('ANALYTICS_RECOMMENDATION_LIMIT', default=5)
if not 0 <= DOCUMENT_CHUNK_OVERLAP < DOCUMENT_CHUNK_CHARS or not 0 <= RAG_MAX_COSINE_DISTANCE <= 2:
    raise ImproperlyConfigured('Invalid document chunk overlap or retrieval threshold.')
if any(v <= 0 for v in [DOCUMENT_MAX_BYTES, DOCUMENT_MAX_PAGES, DOCUMENT_MAX_TEXT_CHARS, DOCUMENT_MAX_CHUNKS, EMBEDDING_DIMENSIONS, EMBEDDING_BATCH_SIZE, EMBEDDING_TIMEOUT, RAG_SOURCE_LIMIT]):
    raise ImproperlyConfigured('Document limits must be positive.')
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    'documents': {'BACKEND': 'django.core.files.storage.FileSystemStorage', 'OPTIONS': {'location': BASE_DIR / 'private_documents'}},
}
if env('DOCUMENT_STORAGE_BACKEND', default='local') == 's3':
    STORAGES['documents'] = {
        'BACKEND': 'storages.backends.s3.S3Storage',
        'OPTIONS': {
            'bucket_name': env('DOCUMENT_S3_BUCKET'),
            'endpoint_url': env('DOCUMENT_S3_ENDPOINT', default=None),
            'region_name': env('DOCUMENT_S3_REGION', default=None),
            'access_key': env('DOCUMENT_S3_ACCESS_KEY', default=None),
            'secret_key': env('DOCUMENT_S3_SECRET_KEY', default=None),
            'default_acl': None, 'querystring_auth': True,
            'file_overwrite': False, 'custom_domain': None,
        },
    }
CELERY_BROKER_URL = env('CELERY_BROKER_URL', default=REDIS_URL or 'redis://127.0.0.1:6379/2')
CELERY_TASK_SERIALIZER = 'json'
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_IGNORE_RESULT = True
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TASK_PUBLISH_RETRY = False
CELERY_BEAT_SCHEDULE = {
    'expire-skill-attempts': {'task': 'skills.tasks.expire_skill_attempts', 'schedule': 30.0},
    'recover-communication': {'task': 'communication.tasks.recover_assessments', 'schedule': 60.0},
    'recover-coding-jobs': {'task': 'coding.tasks.recover_executions', 'schedule': 15.0},
    'recover-coursework-feedback': {'task': 'coursework.tasks.recover_feedback', 'schedule': 60.0},
    'recover-note-generations': {'task': 'workspace.tasks.recover_note_generations', 'schedule': 60.0},
    'recover-tutor-media': {'task': 'ai_tutor.tasks.recover_tutor_media', 'schedule': 60.0},
    'index-academic-search': {'task': 'knowledge.tasks.index_academic_search', 'schedule': 3600.0},
    'learning-reminders': {'task': 'reporting.tasks.generate_intelligent_reminders', 'schedule': 3600.0},
    'recover-intelligence': {'task': 'reporting.tasks.recover_intelligence_reports', 'schedule': 60.0},
    'student-reminders': {'task': 'reporting.tasks.generate_student_reminders', 'schedule': 60.0},
    'recover-document-answers': {'task':'documents.tasks.recover_document_answers','schedule':60.0},
    'recover-document-jobs': {'task': 'documents.tasks.recover_document_jobs', 'schedule': 60.0},
    'expire-assessments': {'task': 'assessments.tasks.expire_attempts', 'schedule': 30.0},
    'expire-subscriptions': {'task': 'subscriptions.tasks.expire_subscriptions', 'schedule': 60.0},
    'recover-generations': {'task': 'assessments.tasks.recover_generations', 'schedule': 60.0},
}

SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"].update({
"QuestionKindEnum": [(x,x) for x in ["mcq","short","descriptive","numerical","technical"]],
"AssessmentKindEnum": [(x,x) for x in ["quiz","mock"]],
"WorkspaceKindEnum": [(x,x) for x in ["note","revision","topic","question","answer","conversation","document"]],
"QuestionDifficultyEnum": [(x,x) for x in ["beginner","intermediate","advanced"]],
})

EMBEDDING_INPUT_RATE = Decimal(env('EMBEDDING_INPUT_RATE')) if env('EMBEDDING_INPUT_RATE',default='') else None
EMBEDDING_CURRENCY = env("EMBEDDING_CURRENCY", default="")
SEARCH_MIN_SIMILARITY = env.float('SEARCH_MIN_SIMILARITY', default=0.25)
TUTOR_TRANSCRIPTION_MODEL = env('TUTOR_TRANSCRIPTION_MODEL', default='')
TUTOR_SPEECH_MODEL = env('TUTOR_SPEECH_MODEL', default='')
TUTOR_SPEECH_VOICE = env('TUTOR_SPEECH_VOICE', default='')
TUTOR_IMAGE_MAX_BYTES = env.int('TUTOR_IMAGE_MAX_BYTES', default=5_000_000)
TUTOR_IMAGE_STORAGE_BYTES = env.int('TUTOR_IMAGE_STORAGE_BYTES', default=20_000_000)
TUTOR_AUDIO_MAX_BYTES = env.int('TUTOR_AUDIO_MAX_BYTES', default=10_000_000)

NOTES_MAX_PER_USER = env.int('NOTES_MAX_PER_USER', default=500)
NOTES_MAX_SOURCE_CHARS = env.int('NOTES_MAX_SOURCE_CHARS', default=120000)
NOTES_MAX_OUTPUT_CHARS = env.int('NOTES_MAX_OUTPUT_CHARS', default=50000)
NOTES_BATCH_CHARS = env.int('NOTES_BATCH_CHARS', default=12000)
NOTES_MAX_STEPS = env.int('NOTES_MAX_STEPS', default=12)
NOTES_QUEUE_TIMEOUT_SECONDS = env.int('NOTES_QUEUE_TIMEOUT_SECONDS', default=900)
if min(NOTES_MAX_PER_USER, NOTES_MAX_SOURCE_CHARS, NOTES_MAX_OUTPUT_CHARS, NOTES_MAX_STEPS, NOTES_QUEUE_TIMEOUT_SECONDS) <= 0 or NOTES_BATCH_CHARS < 2000:
    raise ImproperlyConfigured('Notes limits must be positive; batch size must be at least 2000 characters.')

# Remote isolated executor only; no local execution fallback.
CODING_SANDBOX_URL = env('CODING_SANDBOX_URL', default='').rstrip('/')
CODING_SANDBOX_TOKEN = env('CODING_SANDBOX_TOKEN', default='')
CODING_SANDBOX_ISOLATION_CONFIRMED = env.bool('CODING_SANDBOX_ISOLATION_CONFIRMED', default=False)
CODING_LANGUAGE_IDS = env.list('CODING_LANGUAGE_IDS', default=[])
CODING_SOURCE_MAX_BYTES = 64000
CODING_STDIN_MAX_BYTES = 16000
CODING_OUTPUT_MAX_BYTES = 64000
CODING_CPU_SECONDS = 2
CODING_WALL_SECONDS = 5
CODING_MEMORY_KB = 131072
CODING_MAX_CONCURRENT = 2
CODING_DAILY_LIMIT = 100
CODING_JOB_TIMEOUT = 180

SPECTACULAR_SETTINGS['ENUM_NAME_OVERRIDES'].update({
    'CourseworkWorkStatusEnum': [(x,x) for x in ['draft','published','archived']],
    'CourseworkSubmissionStatusEnum': [(x,x) for x in ['draft','submitted','reviewed']],
    'CourseworkInputStatusEnum': [(x,x) for x in ['draft','submitted']],
    'LearningCompletionStateEnum': [('active','Active'), ('completed','Completed')],
    'GenerationStateEnum': [('running','Running'), ('completed','Completed'), ('failed','Failed')],
    'SkillRelationshipKindEnum': [('prerequisite','Prerequisite'), ('related','Related'), ('part_of','Part of')],
    'SkillAttemptStateEnum': [('running','Running'), ('submitted','Submitted')],
    'ReadinessPolicyStatusEnum': [('draft','Draft'), ('approved','Approved'), ('retired','Retired')],
    'SkillAssessmentStatusEnum': [('draft','Draft'), ('published','Published'), ('archived','Archived')],
    'PassportEvidenceKindEnum': [('skill_assessment','Skill assessment'), ('course','Course completion'), ('project','Project submission'), ('certificate','Certificate')],
    'FacultyFeedbackKindEnum': [('academic','Academic'), ('mentoring','Mentoring')],
    'InstitutionMemberRoleEnum': [('institution_admin','Institution administrator'), ('faculty','Faculty'), ('mentor','Mentor'), ('student','Student')],
})

SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"].update({
    "CurriculumStatusEnum": [(s, s) for s in ["draft", "review", "approved", "rejected"]],
    "InterventionStatusEnum": [(s, s) for s in ["open", "in_progress", "resolved", "cancelled"]],
    "ChallengeStatusEnum": [(s, s) for s in ["draft", "published", "closed", "cancelled"]],
    "ChallengeTransitionEnum": [(s, s) for s in ["published", "closed", "cancelled"]],
})

# Integration credentials remain local; no public API accepts secrets.
CREDIT_WALLET_ENFORCED = env.bool("CREDIT_WALLET_ENFORCED", default=SUBSCRIPTIONS_ENFORCED)
RAZORPAY_KEY_ID = env("RAZORPAY_KEY_ID", default="")
RAZORPAY_KEY_SECRET = env("RAZORPAY_KEY_SECRET", default="")
RAZORPAY_WEBHOOK_SECRET = env("RAZORPAY_WEBHOOK_SECRET", default="")
BILLING_MERCHANT_NAME = env("BILLING_MERCHANT_NAME", default="Swarn Bharat AI Academy")
EMAIL_CALLBACK_SECRET = env("EMAIL_CALLBACK_SECRET", default="")
OPS_WEBHOOK_URL = env("OPS_WEBHOOK_URL", default="")
OPS_WEBHOOK_SECRET = env("OPS_WEBHOOK_SECRET", default="")
BACKUPS_ENABLED = env.bool("BACKUPS_ENABLED", default=False)
BACKUP_ROOT = BASE_DIR / "private_backups"
BACKUP_ENCRYPTION_KEY = env("BACKUP_ENCRYPTION_KEY", default="")
PG_DUMP_BINARY = env("PG_DUMP_BINARY", default="pg_dump")
PG_RESTORE_BINARY = env("PG_RESTORE_BINARY", default="pg_restore")

CELERY_BEAT_SCHEDULE.update({
    "cleanup-pending-registrations": {"task": "accounts.tasks.cleanup_pending_registrations", "schedule": 3600.0},
    "dispatch-communications": {"task": "reporting.tasks.dispatch_communications", "schedule": 60.0},
    "dispatch-evaluations": {"task": "ai_providers.tasks.dispatch_evaluations", "schedule": 30.0},
    "monitor-operations": {"task": "operations.tasks.monitor_operations", "schedule": 60.0},
    "encrypted-database-backup": {"task": "operations.tasks.schedule_database_backup", "schedule": 86400.0},
})

SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"].update({
    "BackgroundJobStateEnum": [(s,s) for s in ["queued","running","completed","failed"]],
    "EmailDeliveryStateEnum": [(s,s) for s in ["pending","sending","accepted","delivered","bounced","complained","failed","suppressed"]],
    "AnnouncementStateEnum": [(s,s) for s in ["queued","published","revoked","failed"]],
    "PurchaseStateEnum": [(s,s) for s in ["creating","ready","paid","failed","uncertain","review_required","refunded"]],
    "PlanSegmentEnum": [("student","Student"),("professor","Professor")],
    "AudienceSegmentEnum": [(s,s) for s in ["all","student","professor"]],
    "BackupVerificationStateEnum": [(s,s) for s in ["not_verified","queued","running","verified","failed"]],
})

SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"]["OperationalAlertStateEnum"] = [(s,s) for s in ["pending","sending","sent","failed"]]
