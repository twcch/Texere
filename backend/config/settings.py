"""綴章（Texere）的 Django 設定。

後端程式碼放在 backend/，HTML 模板與 CSS、JS 原始檔統一放在 frontend/。
預設的 SQLite 資料庫、會員上傳的圖片與 collectstatic 產物放在 data/，
部署時需一併提供 backend/ 與 frontend/，並保留 data/，避免圖片跟著程式碼一起被換掉。

其餘可用環境變數覆寫的項目，未設定時採用適合本機開發的預設值。這些變數也可以寫在專案根目錄的 .env
（不進 git，一行一個 KEY=VALUE）；已經存在的環境變數優先，空字串也算：

    DJANGO_DEBUG                  1／0。未設定時：只要設定了 DJANGO_SECRET_KEY、DJANGO_ALLOWED_HOSTS
                                  或 DJANGO_CSRF_TRUSTED_ORIGINS 任一個就視為正式環境（0），否則本機開發（1）
    DJANGO_SECRET_KEY             正式環境（DEBUG=0）必填，否則直接拒絕啟動
    DJANGO_ALLOWED_HOSTS          逗號分隔的主機名
    DJANGO_CSRF_TRUSTED_ORIGINS   逗號分隔、帶協定的來源
    DJANGO_SECURE_SSL_REDIRECT    正式環境預設開
    DJANGO_SESSION_COOKIE_SECURE  正式環境預設開
    DJANGO_CSRF_COOKIE_SECURE     正式環境預設開
    DJANGO_SECURE_HSTS_SECONDS    正式環境預設一年
    DJANGO_TRUST_X_FORWARDED_PROTO  站在會覆寫該標頭的反向代理後面時才開
    TEXERE_TRUST_PROXY_HEADERS    採信代理附加的 X-Forwarded-For（最後一個）與 X-Request-ID，預設 0
    TEXERE_CSP_ENABLED            是否送出 Content-Security-Policy，預設 1
    TEXERE_OPENROUTER_ALLOWED_HOSTS  OpenRouter API 位址允許的主機，逗號分隔，預設 openrouter.ai
    TEXERE_BOOTSTRAP_ADMIN_PASSWORD  bootstrap 建立預設管理員時的密碼；正式環境未設定就不建立
    TEXERE_AUDIT_LOG_READS        是否記錄讀取類請求，預設 1
    TEXERE_AUDIT_LOG_ANONYMOUS    是否記錄匿名訪客，預設 1
    TEXERE_AUDIT_BROWSE_SECONDS   同一訪客重複瀏覽相同頁面的記錄間隔，預設 60 秒，0 為逐筆記錄
    TEXERE_AI_LOG_CONTENT         AI 呼叫紀錄是否保留提示與回應原文，正式環境預設 0，開發預設 1
    TEXERE_ECPAY_ENABLED          是否以綠界收款，DEBUG 預設 1、正式環境預設 0
    TEXERE_ECPAY_ENV              stage／production；正式環境啟用時必須明確指定
    TEXERE_ECPAY_MERCHANT_ID      特店編號（stage 預設官方公開測試特店 3002607）
    TEXERE_ECPAY_HASH_KEY         HashKey（production 必填）
    TEXERE_ECPAY_HASH_IV          HashIV（production 必填）
    TEXERE_ECPAY_CALLBACK_BASE_URL  綠界伺服器打得到的對外網址，例如 https://xxx.ngrok-free.dev
    TEXERE_ECPAY_CHOOSE_PAYMENT   付款方式，預設 Credit
    TEXERE_ECPAY_ACCEPT_SIMULATED_PAYMENTS  stage 是否把後台「模擬付款」視為已付款，預設 1
    DJANGO_ADMINS                 收伺服器錯誤通知的收件人，逗號分隔，例如 "Ops <ops@example.com>, me@example.com"
    TEXERE_LOG_LEVEL              應用程式日誌等級，預設 INFO；日誌寫到 stderr，由 gunicorn／journald 收集
    TEXERE_AI_MAX_CONCURRENT      全站同時進行的模型呼叫上限，預設 12（16 條執行緒留 4 條給一般頁面）；0 不限
    TEXERE_AI_MAX_CONCURRENT_PER_USER  每位會員同時進行的模型呼叫上限，預設 2；0 不限
    TEXERE_EMAIL_HOST             SMTP 主機；設定後才會寄信（驗證信、安全通知、每日摘要、錯誤通知）
    TEXERE_EMAIL_PORT／TEXERE_EMAIL_USER／TEXERE_EMAIL_PASSWORD  SMTP 連線資料，預設 587
    TEXERE_EMAIL_USE_TLS／TEXERE_EMAIL_USE_SSL  STARTTLS 預設 1、SSL 預設 0
    TEXERE_EMAIL_FROM             寄件人地址，預設 SMTP 帳號；DEBUG 且未設定主機時信件印到終端機
    TEXERE_CATALOG_CACHE_SECONDS  首頁集合的快取秒數，正式環境預設 120、開發預設 60，0 停用
    TEXERE_PUBLIC_BASE_URL        正式網站來源，不含路徑；canonical、sitemap 與信件連結用
    TEXERE_SEO_INDEXING_ENABLED   是否允許搜尋引擎收錄，預設 1；測試站設 0
    TEXERE_SQLITE_PATH            SQLite 檔案的絕對路徑，預設為專案內的 data/db.sqlite3
    TEXERE_SQLITE_WAL             本機磁碟使用 WAL，預設 1。改成 0 會切回 DELETE
"""
import logging
import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from core.env import (
    env_flag,
    env_int,
    env_list,
    has_texere_data,
    load_env_file,
    parse_admins,
    sqlite_path,
)
from core.seo_urls_helpers import validate_public_base_url

# 綠界官方公開的全方位金流測試特店（https://developers.ecpay.com.tw/2856/）。
# 只在 stage 當預設值；這組金鑰人人都查得到，絕不能拿去簽正式環境的訂單。
ECPAY_STAGE_TEST_MERCHANT = {
    "merchant_id": "3002607",
    "hash_key": "pwFHCqoQZGmho4w6",
    "hash_iv": "EkRm7iFT261dpevs",
}
# 綠界各種公開的測試特店與金鑰（金流、平台、閘道、發票、物流、電子票證…；取自
# developers.ecpay.com.tw 與綠界官方 GitHub，文件與教學裡到處都是）。
# 正式環境只要特店編號、HashKey、HashIV 任何一個落在這裡就拒絕啟動：
# 用公開金鑰收款，等於讓任何人都能自己簽一張「付款成功」的通知。
ECPAY_PUBLIC_TEST_CREDENTIALS = {
    "3002607", "pwFHCqoQZGmho4w6", "EkRm7iFT261dpevs",
    "3002599", "spPjZn66i0OhqJsQ", "hT5OJckN45isQTTs",
    "3365120", "oyQPlLVKop9xuwxw", "rljcW843laE9esfI",
    "2000132", "5294y06JbISpM5x9", "v77hoKGq4kWxNNIS",
    "2000214", "ejCk326UnaZWKisg", "q9jcZX8Ib9LM8wYk",
    "2000933", "XBERn1YOvpM9nfZc", "h1ONHk4P4yqbl5LK",
    "3085340", "HwiqPsywG1hLQNuN", "YqITWD4TyKacYXpn",
    "3085672", "b15bd8514fed472c", "9c8458263def47cd",
    "3085676", "7b53896b742849d3", "37a0ad3c6ffa428b",
    "3085779", "y6869NBszTuvhSRx", "BMm7FmX91dE8rpdw",
    "3361934", "1069c84afab54f16", "795c968d90c14971",
    "3362787", "c539115ea7674f20", "86f625e60cb1473a",
}

BASE_DIR = Path(__file__).resolve().parent.parent   # backend/：程式碼的根
PROJECT_ROOT = BASE_DIR.parent                       # 儲存庫的根
FRONTEND_DIR = PROJECT_ROOT / "frontend"             # 正式模板與前端靜態資源
DATA_DIR = PROJECT_ROOT / "data"                     # 資料庫與靜態檔，不隨程式碼汰換
DATA_DIR.mkdir(parents=True, exist_ok=True)

# 本機覆寫：專案根目錄的 .env 會在這裡補進環境變數，之後的設定才讀得到；已經存在的變數優先。
# 這樣不管從哪個終端機或 IDE 啟動都連同一個資料庫。正式站的版本目錄由 git 取出，不會有這個檔，
# 仍然只認 systemd 的 EnvironmentFile。
load_env_file(PROJECT_ROOT / ".env")

# 沒有明說 DJANGO_DEBUG 時：只要出現任何一個只有正式環境才會設定的變數，就當正式環境。
# 「設好金鑰與網域卻忘了關 DEBUG」是最常見的部署失誤，關掉 DEBUG 才會啟用 HTTPS、安全 cookie，
# 也才不會用綠界的公開測試金鑰收款。完全沒設定任何變數才是本機開發。
DEBUG = env_flag("DJANGO_DEBUG", default=not any(
    os.environ.get(name)
    for name in ("DJANGO_SECRET_KEY", "DJANGO_ALLOWED_HOSTS", "DJANGO_CSRF_TRUSTED_ORIGINS")
))

# manage.py test：測試時改用快速的密碼雜湊，並讓日誌安靜下來。
RUNNING_TESTS = sys.argv[1:2] == ["test"]
ADMIN_MFA_REQUIRED = not DEBUG and not RUNNING_TESTS
BACKGROUND_MAIL = env_flag("TEXERE_BACKGROUND_MAIL", default=not DEBUG and not RUNNING_TESTS)
OPENROUTER_BALANCE_KEY = os.environ.get("TEXERE_OPENROUTER_BALANCE_KEY", "").strip()

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY and not DEBUG:
    raise ImproperlyConfigured("正式環境必須設定 DJANGO_SECRET_KEY。")
# 這個開發用預設值同時是稽核指紋的 HMAC 金鑰（見 audit.services），改字串會讓既有
# 指紋全部對不起來，所以改站名時刻意不動它；正式環境本來就必須改用 DJANGO_SECRET_KEY。
SECRET_KEY = SECRET_KEY or "django-insecure-inkloom-dev-key-change-me-in-production"

# 只放本機；對外網域（含 ngrok 之類的通道）一律用環境變數，不把任何第三方網域寫死在程式裡。
ALLOWED_HOSTS = ["localhost", "127.0.0.1"] + env_list("DJANGO_ALLOWED_HOSTS")
if DEBUG:
    ALLOWED_HOSTS.append("testserver")

# 固定主要網站來源可避免別名網域、代理及測試環境形成重複 canonical。
# 未設定時使用 Django 已驗證的 request Host；本機來源永遠不開放索引。
TEXERE_PUBLIC_BASE_URL = validate_public_base_url(os.environ.get("TEXERE_PUBLIC_BASE_URL", ""))
TEXERE_SEO_INDEXING_ENABLED = env_flag("TEXERE_SEO_INDEXING_ENABLED", default=True)

# 走 ngrok 這類代理時，瀏覽器送來的 Origin 是 https，代理卻是用 http 把請求轉進來，
# Django 只看得到 http，兩者比不過就把每一個 POST（含登入表單）擋成 403。
# 把「外面看得到的來源」明列出來，CSRF 才認得它——ALLOWED_HOSTS 放行的是主機名，
# 這裡放行的是帶協定的來源，兩件事要分別交代。
# 需要 request.is_secure() 也講真話（例如正式環境要發 Secure cookie）時，
# 另外開 DJANGO_TRUST_X_FORWARDED_PROTO=1。
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "config.apps.TexereAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "audit",
    "core",
    "accounts",
    "books",
    "chat",
    "payments",
    "ops",
    "finops.apps.FinOpsConfig",
    # 已移除功能只保留 migration 空殼，讓既有與新建資料庫皆能完成刪表升級。
    "shop.apps.ShopConfig",
    "community.apps.CommunityConfig",
    "achievements.apps.AchievementsConfig",
    "advertising.apps.AdvertisingConfig",
]

MIDDLEWARE = [
    "ops.runtime.RequestTiming",
    "django.middleware.security.SecurityMiddleware",
    "core.seo_middleware.SearchIndexingMiddleware",
    "core.middleware.SecurityHeadersMiddleware",  # CSP（前台）與 Permissions-Policy
    "accounts.middleware.PrivateResponseMiddleware",  # 含 SessionMiddleware 設定的 Cookie
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.security.AccountSecurityMiddleware",
    "core.middleware.MaintenanceModeMiddleware",  # 關站維護：非 staff 一律導向維護頁
    "accounts.middleware.BirthDateRequiredMiddleware",  # 舊會員先補生日，API 與頁面均由後端把關
    "accounts.middleware.CreditRecoveryMiddleware",
    "audit.middleware.ActivityLogMiddleware",  # 安全記錄所有頁面／API 操作（不保存 request body）
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [FRONTEND_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.site",
                "core.context_processors.chat",
                "core.context_processors.security",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

_sqlite_path = sqlite_path(os.environ.get("TEXERE_SQLITE_PATH", ""), DATA_DIR)
if os.environ.get("TEXERE_DATABASE_URL", "").strip():
    if not DEBUG or not has_texere_data(_sqlite_path):
        raise ImproperlyConfigured("請先確認 SQLite 資料已轉移，再移除舊設定 TEXERE_DATABASE_URL。")
    logging.getLogger(__name__).warning(
        "本機已使用 SQLite，已忽略舊設定 TEXERE_DATABASE_URL。可執行 unset TEXERE_DATABASE_URL 清除。"
    )
    # 避免自動重載的子行程繼承舊網址及密碼。
    os.environ.pop("TEXERE_DATABASE_URL")

_journal_mode = "WAL" if env_flag("TEXERE_SQLITE_WAL", default=True) else "DELETE"
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": _sqlite_path,
        # SQLite 沒有列鎖。先取得寫入權再讀取，讓其他寫入者等待，避免讀完才升級鎖時立即失敗。
        "OPTIONS": {
            "transaction_mode": "IMMEDIATE",
            "timeout": 20,
            # 讓讀者持有快照時寫入也能提交。帳本與稿件每次提交仍同步至磁碟。
            "init_command": f"PRAGMA journal_mode={_journal_mode}; PRAGMA synchronous=FULL",
        },
    }
}

if RUNNING_TESTS:
    # 共用記憶體資料庫的鎖定與重連行為和檔案不同。每次測試獨立建檔，也隔離付款快取。
    import atexit
    from tempfile import TemporaryDirectory

    _test_dir = TemporaryDirectory(prefix="texere-test-")
    atexit.register(_test_dir.cleanup)
    DATABASES["default"]["TEST"] = {"NAME": str(Path(_test_dir.name) / "test.sqlite3")}

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
if RUNNING_TESTS:
    # 正式的雜湊刻意算得很慢；測試要反覆建立帳號與登入，換成快的才不會把時間都花在這裡。
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# CSRF 失效多半是表單頁放太久或在別的分頁重新登入，換成站內樣式的說明頁而非 Django 預設 403
CSRF_FAILURE_VIEW = "core.views.csrf_failure"

# 錯誤頁（DEBUG）與錯誤報告會列出設定值；Django 預設只遮名稱含 KEY／SECRET／TOKEN… 的設定，
# ECPAY_HASH_IV 不在其中，所以另外補上 HASH。
DEFAULT_EXCEPTION_REPORTER_FILTER = "core.error_reporting.TexereExceptionReporterFilter"

# cookie 不分連接埠：127.0.0.1:8000 與任何其他本機專案共用同一個 cookie 罐，
# 預設的 csrftoken／sessionid 會被別的 Django 專案覆寫，導致本站的權杖突然失效。
# 加上專案前綴後就各管各的。
CSRF_COOKIE_NAME = "texere_csrftoken"
SESSION_COOKIE_NAME = "texere_sessionid"
# 前端一律從表單的隱藏欄位取 CSRF token，不讀 cookie；HttpOnly 讓被注入的腳本也拿不到它。
CSRF_COOKIE_HTTPONLY = True
# 前台回應帶 Content-Security-Policy（見 core.middleware.SecurityHeadersMiddleware）。
CSP_ENABLED = env_flag("TEXERE_CSP_ENABLED", default=True)

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "books:my_books"
LOGOUT_REDIRECT_URL = "books:home"

LANGUAGE_CODE = "zh-hant"
TIME_ZONE = "Asia/Taipei"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [FRONTEND_DIR / "static"]
STATIC_ROOT = DATA_DIR / "staticfiles"

# 會員上傳的封面與頭像：只存經 core.media 重新編碼的 WebP，檔名是亂數；正式環境由 nginx 直接提供 /media/。
MEDIA_URL = "/media/"
MEDIA_ROOT = DATA_DIR / "media"
# gunicorn 以 UMask=0027 執行；上傳目錄若沿用 umask 會變成 750，nginx（www-data）就讀不到。
FILE_UPLOAD_PERMISSIONS = 0o644
FILE_UPLOAD_DIRECTORY_PERMISSIONS = 0o755

# 預設快取維持各行程自己的記憶體（全站設定與文案讀得很頻繁）；綠界查詢的節流與限流封鎖
# 則必須讓網站與排程指令（另一個行程）看到同一份，所以單獨放一個跨行程的檔案快取。
CACHES = {
    "default": {
        "BACKEND": "ops.runtime.MeasuredCache",
        # 登入節流的計數也放在這裡；預設上限 300 筆，用一批亂數帳號試登入就能把被鎖住的帳號擠出去。
        "OPTIONS": {"MAX_ENTRIES": 10_000},
    },
    # 瀏覽去重獨立限量，避免大量不同頁面的瀏覽擠掉登入節流與首頁快照。
    "browse": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "texere-browse",
        "OPTIONS": {"MAX_ENTRIES": 4096},
    },
    "payments": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": (Path(_test_dir.name) if RUNNING_TESTS else DATA_DIR) / "cache" / "payments",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# 操作紀錄預設涵蓋讀取與匿名訪客；大型正式站可用環境變數關閉高流量的兩類紀錄，
# 會員的寫入、登入與註冊仍會保留。
ACTIVITY_LOG_READS = env_flag("TEXERE_AUDIT_LOG_READS", default=True)
ACTIVITY_LOG_ANONYMOUS = env_flag("TEXERE_AUDIT_LOG_ANONYMOUS", default=True)
AUDIT_BROWSE_SECONDS = env_int("TEXERE_AUDIT_BROWSE_SECONDS", default=60)
AI_LOG_CONTENT = env_flag("TEXERE_AI_LOG_CONTENT", default=DEBUG)

# 綠界 ECPay 全方位金流。金鑰只放環境變數：不進資料庫、不進後台，也就不會跟著資料庫備份
# 流出去，staff 也沒辦法在後台把正式站切到測試環境（那等於讓人用測試卡免費買點數）。
# 本機 DEBUG 預設直接接官方測試環境；正式環境預設關閉，要開就必須把環境講清楚。
ECPAY_ENABLED = env_flag("TEXERE_ECPAY_ENABLED", default=DEBUG)
ECPAY_ENVIRONMENT = os.environ.get(
    "TEXERE_ECPAY_ENV", "stage" if DEBUG else ""
).strip().lower()
if ECPAY_ENABLED and ECPAY_ENVIRONMENT not in ("stage", "production"):
    raise ImproperlyConfigured(
        "啟用綠界金流時必須把 TEXERE_ECPAY_ENV 設為 stage 或 production。"
    )
_ecpay_defaults = ECPAY_STAGE_TEST_MERCHANT if ECPAY_ENVIRONMENT == "stage" else {}
ECPAY_MERCHANT_ID = os.environ.get(
    "TEXERE_ECPAY_MERCHANT_ID", _ecpay_defaults.get("merchant_id", "")
).strip()
ECPAY_HASH_KEY = os.environ.get(
    "TEXERE_ECPAY_HASH_KEY", _ecpay_defaults.get("hash_key", "")
).strip()
ECPAY_HASH_IV = os.environ.get(
    "TEXERE_ECPAY_HASH_IV", _ecpay_defaults.get("hash_iv", "")
).strip()
if ECPAY_ENABLED and not (ECPAY_MERCHANT_ID and ECPAY_HASH_KEY and ECPAY_HASH_IV):
    raise ImproperlyConfigured(
        "啟用綠界金流時必須設定 TEXERE_ECPAY_MERCHANT_ID、TEXERE_ECPAY_HASH_KEY 與 "
        "TEXERE_ECPAY_HASH_IV（production 沒有預設值）。"
    )
if (
    ECPAY_ENABLED
    and ECPAY_ENVIRONMENT == "production"
    and {ECPAY_MERCHANT_ID, ECPAY_HASH_KEY, ECPAY_HASH_IV} & ECPAY_PUBLIC_TEST_CREDENTIALS
):
    raise ImproperlyConfigured("正式環境不能使用綠界公開的測試特店或測試金鑰。")
# 綠界伺服器要打得到的對外網址（ReturnURL 的前綴）。沒設定時從請求推導——本機的
# 127.0.0.1 綠界打不進來，付款結果改由瀏覽器導回與主動查詢補上，見 README。
ECPAY_CALLBACK_BASE_URL = os.environ.get("TEXERE_ECPAY_CALLBACK_BASE_URL", "").strip().rstrip("/")
# 數位點數以信用卡最合適：即時確認、沒有好幾天的待繳期。要讓消費者自選可改 ALL。
ECPAY_CHOOSE_PAYMENT = os.environ.get("TEXERE_ECPAY_CHOOSE_PAYMENT", "Credit").strip() or "Credit"
# 綠界後台的「模擬付款」不是真的付款（SimulatePaid=1），正式環境一律不入帳；
# stage 預設接受，ATM／超商代碼這類付款方式才測得到入帳。
ECPAY_ACCEPT_SIMULATED_PAYMENTS = ECPAY_ENVIRONMENT == "stage" and env_flag(
    "TEXERE_ECPAY_ACCEPT_SIMULATED_PAYMENTS", default=True,
)

# 正式環境（DJANGO_DEBUG=0）預設只允許 HTTPS，並把 session／CSRF cookie 限於安全連線。
# 這些預設不影響 README 的本機 HTTP 開發流程；特殊部署仍可用對應環境變數明確覆寫。
SECURE_SSL_REDIRECT = env_flag("DJANGO_SECURE_SSL_REDIRECT", default=not DEBUG)
SESSION_COOKIE_SECURE = env_flag("DJANGO_SESSION_COOKIE_SECURE", default=not DEBUG)
CSRF_COOKIE_SECURE = env_flag("DJANGO_CSRF_COOKIE_SECURE", default=not DEBUG)
SECURE_HSTS_SECONDS = env_int("DJANGO_SECURE_HSTS_SECONDS", default=0 if DEBUG else 31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = not DEBUG
if env_flag("DJANGO_TRUST_X_FORWARDED_PROTO", default=False):
    # 只在反向代理會覆寫而非直接轉送用戶 X-Forwarded-Proto 時開啟。
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# 同樣只在代理會覆寫（附加）這兩個標頭時才採信：來源 IP 供稽核與登入節流用，
# X-Request-ID 供活動紀錄與 AI 記錄鏈的串接。瀏覽器自己送的一律不信。
TRUST_PROXY_HEADERS = env_flag("TEXERE_TRUST_PROXY_HEADERS", default=False)

# 伺服器錯誤（500）會寄給這些人；沒有設定郵件主機時 Django 的 mail_admins 只會安靜略過。
ADMINS = parse_admins(os.environ.get("DJANGO_ADMINS", ""))
MANAGERS = ADMINS

# 日誌一律寫到 stderr：gunicorn 以 --error-logfile - 轉給 journald，本機開發直接看終端機。
# Django 預設只在 DEBUG 時把 django.* 的訊息印到終端機，正式環境的應用程式 logger（payments、books…）
# 原本沒有任何 handler，只有 WARNING 以上靠 Python 的 lastResort 勉強印出來。
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "require_debug_false": {"()": "django.utils.log.RequireDebugFalse"},
    },
    "formatters": {
        "texere": {
            "()": "core.error_reporting.ProductionFormatter",
            "fmt": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
    },
    "handlers": {
        # 測試會刻意製造 500 與帳本失敗，印出整份 traceback 只會淹沒測試結果；正式與開發環境照常輸出。
        "console": {
            "class": "logging.StreamHandler", "formatter": "texere",
            "level": "CRITICAL" if RUNNING_TESTS else "DEBUG",
        },
        "mail_admins": {
            "class": "core.error_reporting.BriefAdminEmailHandler",
            "level": "ERROR",
            "filters": ["require_debug_false"],
        },
    },
    "root": {"handlers": ["console"], "level": os.environ.get("TEXERE_LOG_LEVEL", "INFO").upper()},
    "loggers": {
        # 覆寫 Django 預設的 django logger：仍寄錯誤給 ADMINS，但不再往 root 重複印一次。
        "django": {"handlers": ["console", "mail_admins"], "level": "INFO", "propagate": False},
        # 4xx 已在 nginx 存取日誌裡；公開站每天被掃描器打出的 404 不必再進 journald，只留 500。
        "django.request": {"handlers": ["console", "mail_admins"], "level": "ERROR", "propagate": False},
        # 開發伺服器的每一行請求日誌太吵，維持 Django 預設只在 runserver 自己印。
        "django.server": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}

# 郵件：只在設定 SMTP 主機時真的寄出；本機開發把信印到終端機，正式環境沒設定就一律不寄、畫面也不提供驗證。
EMAIL_HOST = os.environ.get("TEXERE_EMAIL_HOST", "").strip()
EMAIL_PORT = env_int("TEXERE_EMAIL_PORT", default=587)
EMAIL_HOST_USER = os.environ.get("TEXERE_EMAIL_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("TEXERE_EMAIL_PASSWORD", "")
EMAIL_USE_TLS = env_flag("TEXERE_EMAIL_USE_TLS", default=True)
EMAIL_USE_SSL = env_flag("TEXERE_EMAIL_USE_SSL", default=False)
EMAIL_TIMEOUT = 15
DEFAULT_FROM_EMAIL = os.environ.get("TEXERE_EMAIL_FROM", "").strip() or EMAIL_HOST_USER or "webmaster@localhost"
SERVER_EMAIL = DEFAULT_FROM_EMAIL
if EMAIL_HOST:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
elif DEBUG:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
EMAIL_ENABLED = bool(EMAIL_HOST) or DEBUG

# 首頁集合的快取（books.catalog_cache）：只存作品 ID 快照，讀取時重套公開與年齡權限。
# 同一行程更新作品、章節發布、分類或會員狀態會即時失效，其他行程的發布在 TTL 到期後重查。
CATALOG_CACHE_SECONDS = env_int("TEXERE_CATALOG_CACHE_SECONDS", default=60 if DEBUG else 120)

# AI 串流會佔住執行緒直到結束；名額數要低於 gunicorn 的執行緒數，一般頁面才有執行緒可用（core.concurrency）。
AI_MAX_CONCURRENT_GENERATIONS = env_int("TEXERE_AI_MAX_CONCURRENT", default=12)
AI_MAX_CONCURRENT_GENERATIONS_PER_USER = env_int("TEXERE_AI_MAX_CONCURRENT_PER_USER", default=2)

# OpenRouter 金鑰只會被送到這幾個主機：後台就算被改成別的位址也送不出去。
OPENROUTER_ALLOWED_HOSTS = tuple(
    host.lower() for host in env_list("TEXERE_OPENROUTER_ALLOWED_HOSTS", default="openrouter.ai")
)
