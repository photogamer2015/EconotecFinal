"""
Django settings for Econotec project.
Sistema de gestión de reparación de tecnología.
"""
from pathlib import Path
import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, True),
    SECRET_KEY=(str, 'django-insecure-econotec-dev-key-cambiar-en-produccion-xxxxxxxx'),
    DB_NAME=(str, ''),
    DB_USER=(str, ''),
    DB_PASSWORD=(str, ''),
    DB_HOST=(str, '127.0.0.1'),
    DB_PORT=(str, '3306'),
)
env_file = BASE_DIR / '.env'
if env_file.exists():
    environ.Env.read_env(env_file)

SECRET_KEY = env('SECRET_KEY')
DEBUG = env('DEBUG')
GEMINI_API_KEY = env('GEMINI_API_KEY', default='')

# ── AWS S3 — Backup automático de la base de datos ──────────
# Configura estas variables en tu archivo .env cuando tengas tus credenciales.
# Mientras estén vacías, el backup simplemente no se ejecuta (no causa error).
AWS_ACCESS_KEY_ID = env('AWS_ACCESS_KEY_ID', default='')
AWS_SECRET_ACCESS_KEY = env('AWS_SECRET_ACCESS_KEY', default='')
AWS_S3_BUCKET_NAME = env('AWS_S3_BUCKET_NAME', default='')
AWS_S3_REGION = env('AWS_S3_REGION', default='us-east-1')

# ── Correo — doble factor de autenticación ──────────
# En desarrollo el código se imprime en la terminal del servidor. Para enviar
# correos reales, configura estas variables en .env con tu proveedor SMTP.
EMAIL_HOST = env('EMAIL_HOST', default='')
EMAIL_PORT = env.int('EMAIL_PORT', default=587)
EMAIL_HOST_USER = env('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = env('EMAIL_HOST_PASSWORD', default='')
EMAIL_USE_TLS = env.bool('EMAIL_USE_TLS', default=True)
EMAIL_TIMEOUT = env.int('EMAIL_TIMEOUT', default=15)
DEFAULT_FROM_EMAIL = env('DEFAULT_FROM_EMAIL', default='Econotec <no-reply@econotec.local>')
ECONOTEC_REPLY_TO = env('ECONOTEC_REPLY_TO', default='')
INGRESO_EMAIL_AUTOMATICO = env.bool('INGRESO_EMAIL_AUTOMATICO', default=True)
INGRESO_EMAIL_ADJUNTAR_PDF = env.bool('INGRESO_EMAIL_ADJUNTAR_PDF', default=True)
SALIDA_EMAIL_AUTOMATICO = env.bool('SALIDA_EMAIL_AUTOMATICO', default=True)
PAGO_EMAIL_AUTOMATICO = env.bool('PAGO_EMAIL_AUTOMATICO', default=True)
# Correo al cliente cuando su equipo pasa de diagnóstico a «En reparación».
REPARACION_EMAIL_AUTOMATICO = env.bool('REPARACION_EMAIL_AUTOMATICO', default=True)
EQUIPO_EMAIL_ADJUNTAR_PDF = env.bool('EQUIPO_EMAIL_ADJUNTAR_PDF', default=True)
# Tareas diarias (cron): dirección del sistema para los enlaces de los correos
# y hora (Guayaquil) a la que se envían el resumen del admin y los recordatorios.
SISTEMA_URL = env('SISTEMA_URL', default='https://econosystem.cc')
TAREAS_DIARIAS_HORA = env.int('TAREAS_DIARIAS_HORA', default=7)
# Cierre del día: a esta hora (Guayaquil) cada usuario recibe su reporte del día
# por notificación y correo, si hizo algo. CIERRE_DIA_AUTOMATICO=False lo apaga.
CIERRE_DIA_HORA = env.int('CIERRE_DIA_HORA', default=18)
CIERRE_DIA_AUTOMATICO = env.bool('CIERRE_DIA_AUTOMATICO', default=True)
# Aviso de bodegaje vencido al cliente cada 7 días (False para apagarlo).
AVISO_BODEGAJE_AUTOMATICO = env.bool('AVISO_BODEGAJE_AUTOMATICO', default=True)
# Notificaciones push al celular (avisos de las campanitas). Las claves VAPID
# se crean solas en la base de datos; definirlas aquí solo si se quieren fijar.
PUSH_ACTIVO = env.bool('PUSH_ACTIVO', default=True)
VAPID_PUBLIC_KEY = env('VAPID_PUBLIC_KEY', default='')
VAPID_PRIVATE_KEY = env('VAPID_PRIVATE_KEY', default='')
# App de Android (movil/android): paquete y huella SHA-256 de su firma, para
# que abra econosystem.cc a pantalla completa (/.well-known/assetlinks.json).
ANDROID_APP_PAQUETE = env('ANDROID_APP_PAQUETE', default='cc.econosystem.app')
ANDROID_APP_SHA256 = env(
    'ANDROID_APP_SHA256',
    default='AE:AC:23:98:F0:34:FB:BB:EE:2A:51:29:92:9E:1A:D0:D0:FA:A0:2D:DC:95:AF:D8:32:A6:C1:00:CC:53:52:FC',
)
EMAIL_BACKEND = env('EMAIL_BACKEND', default='')
if not EMAIL_BACKEND:
    EMAIL_BACKEND = (
        'django.core.mail.backends.smtp.EmailBackend'
        if EMAIL_HOST and EMAIL_HOST_USER and EMAIL_HOST_PASSWORD
        else 'django.core.mail.backends.console.EmailBackend'
    )

# ── CRM comercial (/crm/) ──────────
# WhatsApp sin API: el CRM abre los chats con enlaces wa.me (no necesita nada).
WHATSAPP_NUMERO = env('WHATSAPP_NUMERO', default='')
# Bot por código QR (carpeta whatsapp_qr/, Node.js): WA_QR_ACTIVO=True y una clave larga en WA_QR_TOKEN.
# Encendido por defecto: el CRM muestra los chats y el bot responde en cuanto el puente
# (whatsapp_qr/, npm start) está abierto y el QR escaneado. WA_QR_ACTIVO=False lo apaga.
WA_QR_ACTIVO = env.bool('WA_QR_ACTIVO', default=True)
WA_QR_URL = env('WA_QR_URL', default='http://127.0.0.1:3010')
# Clave compartida con el puente. Si no se define, ambos la derivan de SECRET_KEY
# (el puente lee el mismo .env), así no hay que configurar nada.
WA_QR_TOKEN = env('WA_QR_TOKEN', default='')
if not WA_QR_TOKEN:
    import hashlib as _hashlib
    import hmac as _hmac
    WA_QR_TOKEN = _hmac.new(SECRET_KEY.encode(), b'econotec-whatsapp-qr', _hashlib.sha256).hexdigest()
# WhatsApp Business API oficial (Meta Cloud API). Vacío = sin conectar; el CRM sigue con wa.me / QR.
WA_API_TOKEN = env('WA_API_TOKEN', default='')
WA_API_PHONE_ID = env('WA_API_PHONE_ID', default='')
WA_API_VERIFY_TOKEN = env('WA_API_VERIFY_TOKEN', default='')
WA_API_APP_SECRET = env('WA_API_APP_SECRET', default='')
# Messenger e Instagram (API de Meta). Vacío = sin conectar. Guía: docs/META_MESSENGER_INSTAGRAM.md
META_APP_SECRET = env('META_APP_SECRET', default='')
META_VERIFY_TOKEN = env('META_VERIFY_TOKEN', default='')
META_PAGE_ID = env('META_PAGE_ID', default='')
META_PAGE_TOKEN = env('META_PAGE_TOKEN', default='')
META_IG_ID = env('META_IG_ID', default='')
META_GRAPH_VERSION = env('META_GRAPH_VERSION', default='v27.0')
# Formulario de la página web → crea clientes en el CRM.
WEB_FORM_TOKEN = env('WEB_FORM_TOKEN', default='')
CORS_FORM_ORIGINS = env.list('CORS_FORM_ORIGINS', default=[])
# Lectura de la bandeja de correo comercial (manage.py leer_correos).
IMAP_HOST = env('IMAP_HOST', default='')
IMAP_USER = env('IMAP_USER', default=EMAIL_HOST_USER)
IMAP_PASSWORD = env('IMAP_PASSWORD', default=EMAIL_HOST_PASSWORD)

DEFAULT_ALLOWED_HOSTS = ['127.0.0.1', 'localhost']
ALLOWED_HOSTS = env.list('ALLOWED_HOSTS', default=DEFAULT_ALLOWED_HOSTS)
# El puente de WhatsApp (mismo servidor) llama al CRM por 127.0.0.1.
for _local in ('127.0.0.1', 'localhost'):
    if _local not in ALLOWED_HOSTS and '*' not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_local)

# Solo orígenes concretos configurados por el administrador.
DEFAULT_CSRF_TRUSTED_ORIGINS = []
CSRF_TRUSTED_ORIGINS = env.list(
    'CSRF_TRUSTED_ORIGINS',
    default=DEFAULT_CSRF_TRUSTED_ORIGINS,
)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'econotec',
    'crm',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'econotec.middleware.RespuestasPrivadasMiddleware',
    'econotec.middleware.LimiteAutenticacionMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'econotec.middleware.ActividadUsuarioMiddleware',
]

# Sesiones persistentes para todos los roles, renovadas con cada petición.
# 400 días evita el límite corto anterior y respeta el máximo de los navegadores.
SESSION_COOKIE_AGE = 60 * 60 * 24 * 400
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_SSL_REDIRECT = not DEBUG
# El puente local de WhatsApp entra por http://127.0.0.1 (no sale a internet).
SECURE_REDIRECT_EXEMPT = [r'^crm/api/whatsapp/qr/']
SECURE_HSTS_SECONDS = 31536000 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=False)
SECURE_HSTS_PRELOAD = env.bool('SECURE_HSTS_PRELOAD', default=False)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'
# Activar solo si el proxy controlado elimina la cabecera enviada por el cliente.
if env.bool('TRUST_PROXY_HTTPS', default=False):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
if not DEBUG:
    from django.core.exceptions import ImproperlyConfigured
    if len(SECRET_KEY) < 50 or SECRET_KEY.startswith(('django-insecure-', 'cambia-')):
        raise ImproperlyConfigured('Configura una SECRET_KEY privada de al menos 50 caracteres.')
    if '*' in ALLOWED_HOSTS:
        raise ImproperlyConfigured('Configura ALLOWED_HOSTS con dominios concretos en producción.')

ROOT_URLCONF = 'core.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'econotec.context_processors.roles',
                'crm.context_processors.crm_global',
            ],
        },
    },
]

WSGI_APPLICATION = 'core.wsgi.application'

if env('DB_NAME'):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.mysql',
            'NAME': env('DB_NAME'),
            'USER': env('DB_USER'),
            'PASSWORD': env('DB_PASSWORD'),
            'HOST': env('DB_HOST'),
            'PORT': env('DB_PORT'),
            'OPTIONS': {
                'charset': 'utf8mb4',
                'init_command': "SET sql_mode='STRICT_TRANS_TABLES'",
            },
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'es-ec'
TIME_ZONE = 'America/Guayaquil'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/bienvenida/'
