# 綴章 Texere

AI 逐章小說工坊。作者寫下世界觀、角色與每章提示，選一個雲端語言模型逐章生成、修訂，確認後發布到公開書櫃給讀者閱讀。

- **創作**：工作台管理全局設定、角色、物件、參考範文與章節，支援 AI 補完、構想建議、重寫、擴寫、版本還原與稿件匯出
- **閱讀**：公開書櫃、搜尋與標籤篩選、收藏、續讀、書單、追蹤作者與更新通知
- **營運**：Django 後台管理文案、系統提示詞、模型費率、credit 禮包、邀請碼、廣告與稽核紀錄

技術組成：Django 5.2、SQLite、Django 模板與原生 JavaScript（沒有前端建置流程）。模型一律經由 [OpenRouter](https://openrouter.ai) 呼叫，收款使用綠界 ECPay。

## 目錄

- [綴章 Texere](#綴章-texere)
  - [目錄](#目錄)
  - [快速開始](#快速開始)
    - [設定 OpenRouter](#設定-openrouter)
  - [環境變數](#環境變數)
    - [基本與安全](#基本與安全)
    - [功能與維運](#功能與維運)
  - [專案結構](#專案結構)
  - [創作與生成](#創作與生成)
    - [工作台](#工作台)
    - [草稿與發布](#草稿與發布)
    - [生成一章](#生成一章)
    - [AI 輔助](#ai-輔助)
    - [版本、複製與匯出](#版本複製與匯出)
  - [credit 與計費](#credit-與計費)
  - [綠界金流](#綠界金流)
    - [本機測試](#本機測試)
    - [設定](#設定)
    - [對帳與異常訂單](#對帳與異常訂單)
  - [閱讀端](#閱讀端)
  - [會員與權限](#會員與權限)
  - [後台](#後台)
    - [文案與系統提示詞](#文案與系統提示詞)
    - [稽核與隱私](#稽核與隱私)
    - [維護模式](#維護模式)
  - [路由與 API](#路由與-api)
  - [測試與檢查](#測試與檢查)
  - [部署](#部署)
    - [首次佈建](#首次佈建)
    - [日常上線](#日常上線)
    - [檔案位置與指令](#檔案位置與指令)
    - [排程](#排程)
    - [備份與還原](#備份與還原)
    - [注意事項](#注意事項)
  - [從 PostgreSQL 轉移到 SQLite](#從-postgresql-轉移到-sqlite)
  - [升級既有資料庫](#升級既有資料庫)

## 快速開始

需要 Python 3.13 和內建的 SQLite（含 JSON 支援）。只有跑前端測試時才需要 Node.js。

新站執行 `migrate` 時會建立 `data/db.sqlite3`，資料庫與上傳檔都不進版控。已有 PostgreSQL 資料請先按[轉移步驟](#從-postgresql-轉移到-sqlite)操作。

若轉移前開啟的終端機仍帶有 `TEXERE_DATABASE_URL`，可在該終端執行 `unset TEXERE_DATABASE_URL`。開發模式確認 SQLite 已有綴章的遷移紀錄、會員及作品資料表後，會提示並忽略舊網址。正式環境仍須移除舊設定才能啟動。

```bash
# 在專案根目錄，先啟用 Python 3.13 環境（例如 conda activate py313）
pip install -r backend/requirements-dev.txt

cd backend
python manage.py migrate
python manage.py bootstrap --admin-birth-date 1990-01-01   # 換成管理員的實際生日
python manage.py runserver
```

- 前台：<http://127.0.0.1:8000/>
- 後台：<http://127.0.0.1:8000/admin/>，帳號 `admin`，密碼 `texere-admin`。**密碼寫在原始碼裡，請登入後立即修改。**

`bootstrap` 會建立網站文案、系統提示詞、分類、模型、credit 禮包、示範書櫃與管理員，可以重複執行：

- 文案與系統提示詞只補缺少的 key，不覆寫既有內容
- 分類、模型、禮包只在整張表是空的時候建立
- 已有管理員，或沒有提供 `--admin-birth-date` 時，不建立管理員
- `--no-demo` 不建示範書籍，`--no-admin` 不建管理員

### 設定 OpenRouter

生成章節、AI 補完與 AI 對話都需要金鑰，其餘功能不受影響：

1. 到 <https://openrouter.ai/keys> 取得 API Key
2. 後台「網站設定 → 全站設定」填入 **OpenRouter API Key** 後儲存

## 環境變數

可以寫在專案根目錄的 `.env`（一行一個 `KEY=VALUE`，不支援行尾註解）。已存在的環境變數優先，空字串也算。完整清單與說明在 [settings.py](backend/config/settings.py) 開頭。

### 基本與安全

| 變數 | 說明 |
| --- | --- |
| `DJANGO_DEBUG` | `1` 開發、`0` 正式。未設定時，只要有設定下面三個變數的任何一個就視為正式環境 |
| `DJANGO_SECRET_KEY` | 正式環境必填，否則拒絕啟動 |
| `DJANGO_ALLOWED_HOSTS` | 允許的主機名，逗號分隔 |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | 允許的來源，要帶協定，例如 `https://texere.example.com` |
| `DJANGO_TRUST_X_FORWARDED_PROTO` | 設 `1` 採信代理的 `X-Forwarded-Proto`，只在代理會覆寫該標頭時開啟 |
| `TEXERE_TRUST_PROXY_HEADERS` | 設 `1` 採信代理的 `X-Forwarded-For` 與 `X-Request-ID`，稽核與登入節流才看得到真實來源 |
| `TEXERE_OPENROUTER_ALLOWED_HOSTS` | OpenRouter 金鑰可以送往的主機，預設 `openrouter.ai` |
| `TEXERE_BOOTSTRAP_ADMIN_PASSWORD` | 正式環境要用 `bootstrap` 建立管理員時的密碼 |
| `TEXERE_CSP_ENABLED` | 是否送出 Content-Security-Policy，預設 `1` |

`DJANGO_DEBUG=0` 時預設啟用 HTTPS 轉址、Secure cookie 與一年 HSTS。

經由 ngrok 或 Cloudflare Tunnel 對外時，`DJANGO_ALLOWED_HOSTS` 與 `DJANGO_CSRF_TRUSTED_ORIGINS` 都要設定。缺前者所有請求會回 400，缺後者登入等 POST 會回 403。設定後會被視為正式環境，本機測試請一併加上 `DJANGO_DEBUG=1`。

### 功能與維運

| 變數 | 說明 |
| --- | --- |
| `TEXERE_SQLITE_PATH` | SQLite 檔案的絕對路徑，預設 `data/db.sqlite3`。目錄必須可寫，禁止放入公開的 `media/` 或 `staticfiles/` |
| `TEXERE_AI_MAX_CONCURRENT` | 全站同時進行的模型呼叫上限，預設 `12`，`0` 為不限 |
| `TEXERE_AI_MAX_CONCURRENT_PER_USER` | 每位會員的上限，預設 `2`，`0` 為不限 |
| `TEXERE_PUBLIC_BASE_URL` | 正式網站來源，用於 canonical、sitemap 與信件連結，不含路徑 |
| `TEXERE_SEO_INDEXING_ENABLED` | 是否允許搜尋引擎收錄，預設 `1`，測試站請設 `0` |
| `TEXERE_EMAIL_HOST` 等 `TEXERE_EMAIL_*` | SMTP 設定。正式環境未設定主機時不寄任何信，開發環境印在終端機 |
| `DJANGO_ADMINS` | 伺服器錯誤通知的收件人，需同時設定 SMTP |
| `TEXERE_CATALOG_CACHE_SECONDS` | 首頁作品集合的快取秒數，正式預設 `120`，開發預設 `0` |
| `TEXERE_AUDIT_LOG_READS`、`TEXERE_AUDIT_LOG_ANONYMOUS` | 是否記錄讀取類請求與匿名訪客，預設 `1` |
| `TEXERE_LOG_LEVEL` | 應用程式日誌等級，預設 `INFO`，輸出到 stderr |

綠界的變數見[綠界金流](#綠界金流)。

## 專案結構

```text
backend/
  config/        設定與路由（urls.py 頁面、api_urls.py JSON／SSE）
  core/          全站設定、網站文案、系統提示詞、SEO、安全標頭、影像處理、並行名額
  accounts/      會員、credit 帳本、禮包、邀請碼、登入節流、帳號找回與停用
  books/         作品、章節、角色、物件、閱讀與創作功能
    endpoints/     資源 API
    application/   章節生成、AI 補完、構想與角色註記的流程與計費
    llm/           提示組裝、上下文預算、回應解析、OpenRouter 連線
  chat/          右下角的 AI 對話
  payments/      綠界訂單、回呼驗章與對帳
  audit/         活動紀錄與 AI 呼叫記錄鏈
  advertising/   Google AdSense 版位與 ads.txt
  community/ achievements/ shop/   已移除功能，只保留 migration
frontend/
  templates/     Django 模板
  static/        CSS、JavaScript、圖片（直接編輯，不需建置）
  tests/         前端測試（Node 內建 test runner）
deploy/          VM 佈建、部署、備份腳本，systemd 與 nginx 設定
data/            執行期資料：上傳檔、靜態檔產物、快取（不進版控，啟動時自動建立）
```

`community`、`achievements`、`shop` 的 migration 仍在依賴圖裡，不能直接刪除目錄。

## 創作與生成

### 工作台

網址是 `/my/books/<id>/`，會回到上次編輯的章節與分頁。編輯內容自動儲存。

| 分頁 | 用途 |
| --- | --- |
| 內文撰寫 | 章節清單、本章提示、正文、生成與發布 |
| 角色設定 | 一位主角與其他角色，含 AI 註記 |
| 物件設定 | 道具、地點等非人物的設定 |
| 參考範文 | 希望模型模仿的文風範例 |
| 全局設定 | 書名、分類、簡介、公開狀態、模型、全局提示、複製與刪除作品 |
| 瀏覽全文 | 整本連讀 |

另有前情摘要、AI 設定變更紀錄、作品標籤與作品封面等獨立頁面。

全局、角色、物件、章節四處的提示都由「細項」（欄位名與內容）和「補充內容」組成。後台的「提示詞預設欄位」只是起手欄位，作者編輯過就以作者的為準。角色與物件可以勾選出現的章節，沒勾選代表全書都在。

### 草稿與發布

**生成和編輯只會改動草稿，讀者看到的是最近一次發布的版本。** 作者要在「預覽與發布」確認後，讀者端才會更新。

- 排程發布可設定一分鐘後到一年內的時間，由 `publish_scheduled_chapters` 執行
- 排程後草稿有變更、正在生成或沒有內容時，到期不會發布，並在工作台顯示原因
- 新作品預設為私人，需要作者自行公開

### 生成一章

模型依序收到：

1. 參考範文
2. 全局提示、本章的角色與物件設定
3. 前面各章的資訊與前情摘要、前一章結尾
4. 本章提示與篇幅要求

針對常見的模型問題，程式另外處理：

| 狀況 | 處理 | 程式 |
| --- | --- | --- |
| 字數不到目標的 80% | 自動續寫，最多 2 輪 | [writing.py](backend/books/application/generation/writing.py) |
| 目標超過 5,000 字且本章提示有節拍 | 依節拍分成 2 到 4 段生成，取代自動續寫 | [beats.py](backend/books/llm/beats.py) |
| 重複輸出同一段文字 | 自動停止，重複的部分不保留也不計費 | [repetition.py](backend/books/llm/repetition.py) |
| 補完結果的 JSON 格式錯誤 | 修補括號或擷取可用欄位，都失敗才退款 | [parsers.py](backend/books/llm/parsers.py) |

要使用節拍分段，在本章提示新增一個名稱含「節拍」的欄位，至少寫 4 拍，一拍一行，行首加編號（`1.`、`1、` 或 `1)`）。預估單章字數預設為 8,000，已超過 5,000，符合條件就會觸發。

生成成功後，系統會檢查本章角色，有新進展時增補到該角色的 **AI 註記**。作者開啟「生成後自動更新」時，也會更新前情摘要。

### AI 輔助

- **AI 補完提示**：整理或構思設定，四個編輯區都能用。不會改動角色的 AI 註記，結果可在「AI 設定變更紀錄」撤回（不退款），每個對象保留最近 20 筆
- **構想建議**：一次取得 5 個構想，挑選後插入補完要求
- **AI 對話**：右下角的對話按鈕，可帶入一本自己的作品。只附上設定，不附正文；每則對話的記憶各自獨立
- **參考範文**：每本最多 5 篇，啟用中合計 15,000 字，只用在章節生成與擴寫。作品沒有啟用的範文時，改用後台的「分類預設範文」

### 版本、複製與匯出

- 每章保留最近 50 個版本，同一分頁 10 分鐘內的連續修改合併為一筆
- 複製小說本會複製設定、範文與全部章節，副本一律為私人，不扣 credit
- 可匯出 TXT、Markdown 與 Word，內容是已儲存的草稿，不含提示與設定

## credit 與計費

credit 有三個來源：註冊贈額（預設 300）、免費禮包、以現金購買的禮包。已入帳的 credit 沒有使用期限。

計費公式是 `ceil(字數 ÷ 1000 × 模型費率)`，每次呼叫至少 1 credit，字數不含空白與換行。

| 功能 | 預扣依據 |
| --- | --- |
| 章節生成、重寫 | 預估單章字數（後台設定，預設 8,000 字） |
| 延伸加長 | 預估單章字數與原文的 1.25 倍，取較大者 |
| 角色 AI 註記 | 1,000 字，本章有角色時才收 |
| 前情摘要 | 1,200 字 |
| AI 補完提示 | 2,000 字 |
| 構想建議 | 1,800 字 |
| AI 對話 | 後台設定，預設 1,200 字 |

- 先預扣，完成後依實際字數多退少補。**預扣就是該次的上限**，模型寫超過不加收
- 模型失敗且沒有內容時全額退還。中途失敗或關閉頁面時，已產出的部分依字數計費
- 重寫已完成的章節時若中途失敗，會還原舊稿；已經輸出的字數仍會計費
- 角色註記或前情摘要失敗，只退回該項預扣，不影響正文
- 同時呼叫數超過上限時回 `429`，不會扣款

帳本操作集中在 [billing.py](backend/accounts/billing.py)，新增付費功能請沿用「預扣、呼叫、結算」的流程。

## 綠界金流

付費禮包使用綠界「全方位金流」收款。按下購買只會建立訂單，**收到驗章通過的付款結果才入帳，同一張訂單只入帳一次**。

### 本機測試

`DJANGO_DEBUG=1` 時預設連接綠界測試環境，不需設定也不會實際扣款：

1. 在 `/support-packs/` 購買付費禮包
2. 信用卡卡號填 `4311-9522-2222-2222`，安全碼任意三碼，有效期限填未來月份，3D 驗證碼填 `1234`
3. 付款後回到訂單頁，credit 自動入帳

綠界的伺服器通知打不進 `127.0.0.1`，本機改由瀏覽器導回與訂單頁主動查詢完成入帳。要測試伺服器通知，用 ngrok 之類的工具取得對外網址後設定 `TEXERE_ECPAY_CALLBACK_BASE_URL`。

### 設定

金鑰只放環境變數，不進資料庫與後台。

| 變數 | 說明 |
| --- | --- |
| `TEXERE_ECPAY_ENABLED` | 是否啟用，開發預設 `1`，正式預設 `0` |
| `TEXERE_ECPAY_ENV` | `stage` 或 `production`，正式環境啟用時必填 |
| `TEXERE_ECPAY_MERCHANT_ID`、`TEXERE_ECPAY_HASH_KEY`、`TEXERE_ECPAY_HASH_IV` | 特店編號與金鑰，`production` 必填，且拒絕綠界公開的測試金鑰 |
| `TEXERE_ECPAY_CALLBACK_BASE_URL` | 綠界連得到的對外網址，未設定時由請求推導 |
| `TEXERE_ECPAY_CHOOSE_PAYMENT` | 付款方式，預設 `Credit` |
| `TEXERE_ECPAY_ACCEPT_SIMULATED_PAYMENTS` | 測試環境是否接受「模擬付款」，預設 `1`，`production` 一律不接受 |

未啟用時付費禮包不能購買，免費禮包仍可領取。

### 對帳與異常訂單

```bash
python manage.py reconcile_payment_orders --dry-run   # 列出會查詢的訂單
python manage.py reconcile_payment_orders             # 補查最近 72 小時未完成的訂單
```

- 這個指令**沒有包含在 `deploy/` 的排程裡**，正式收款時請自行加上，建議每 10 到 30 分鐘一次
- 金額不符或違反限購等無法入帳的付款，會停在「已付款・待人工處理」，需到綠界廠商後台退款或人工補發
- 查詢太頻繁時綠界會回 403，程式會自動暫停查詢 30 分鐘

## 閱讀端

- **公開書櫃**：依分類、標籤、連載狀態篩選，依更新時間、建立時間或字數排序。只列出已公開且有已發布章節的作品
- **搜尋**：直接在資料表比對書名、簡介、作者與標籤，不分英文大小寫
- **會員功能**：收藏、跨裝置續讀、書單（每份最多 100 部，可公開分享）、追蹤作者與更新通知
- **封面**：24 款內建插畫隨機分配，也可以上傳 JPEG、PNG 或 WebP（3 MB 以內，至少 300×450）
- **SEO**：`/robots.txt`、`/sitemap.xml`、canonical、Open Graph 與 JSON-LD。本機來源不開放收錄
- **廣告**：後台貼上 AdSense 代碼後，可啟用首頁、書櫃與閱讀頁共 7 個版位，預設全部停用。私人與限制級內容不顯示廣告

## 會員與權限

| 操作 | 訪客 | 會員 | 作品擁有者 |
| --- | --- | --- | --- |
| 閱讀公開作品 | ✓ | ✓ | ✓ |
| 閱讀私人作品的已發布章節 | 404 | 404 | ✓ |
| 編輯、生成、匯出作品 | 轉往登入 | 404 | ✓ |
| 購買 credit | 轉往登入 | ✓ | ✓ |

- **生日**：註冊必填，沒有生日的舊會員登入後須先補填
- **註冊模式**：後台可選開放註冊、僅限邀請或禁止註冊
- **登入節流**：15 分鐘內同一帳號從同一網段失敗 10 次就暫停嘗試，前台與後台共用
- **忘記密碼**：使用預先產生的備援碼，或申請人工核身。信箱不能用來重設密碼
- **停用與匯出**：會員可下載自己的資料（JSON）或停用帳號。superuser 可將帳號匿名化

後台權限方面，一般 staff 不能授予管理權限，也不能編輯 superuser 或其他 staff。

## 後台

`/admin/` 使用 Django 原生外觀，首頁多一張營運摘要。

| 區塊 | 內容 |
| --- | --- |
| Google AdSense 廣告 | 網站代碼與 7 個版位 |
| 金流 | 付款訂單（唯讀，可向綠界查詢狀態） |
| 會員與計費 | 會員、用量紀錄、贊助禮包、購買紀錄、邀請碼、人工核身申請 |
| 作品與生成 | 作品、章節、模型與費率、分類、分類預設範文、提示詞預設欄位 |
| AI 對話 | 會員的對話紀錄 |
| 網站設定 | 全站設定（註冊、OpenRouter、維護模式、保留天數）、系統提示詞、網站文案 |
| 活動與稽核 | 使用者活動紀錄、AI 呼叫記錄鏈（僅 superuser） |

### 文案與系統提示詞

前台文字與送給模型的 system 訊息都存在資料庫，可在後台修改。程式裡的預設值只在缺少時補上：

- 文案登錄在 `backend/core/defaults.py` 與同目錄的 `*_defaults.py`，模板用 `{% t "key" %}`，Python 用 `site_text("key")`
- 系統提示詞登錄在 [prompt_defaults.py](backend/core/prompt_defaults.py)，後台留空時使用內建預設
- 「AI 補完提示詞」與「構想建議」裡的 JSON 格式是程式解析的依據，修改時請保留

新增文案後執行 `python manage.py sync_site_texts` 補進資料庫，`--check` 只檢查不寫入。

### 稽核與隱私

- **使用者活動紀錄**只記錄操作脈絡，不存密碼、Email、提示詞與正文，IP 只保留網段。預設保留 180 天
- **AI 呼叫記錄鏈**保存完整提示詞與模型輸出，**包含會員的創作內容**，因此限 superuser 查看。預設保留 90 天，可在全站設定關閉

### 維護模式

在全站設定開啟後，非 staff 的請求會收到 503 維護頁。後台、登入登出、靜態與上傳檔、`/healthz` 與綠界回呼不受影響。

## 路由與 API

頁面路由在各 app 的 `urls.py`，會員自己的頁面都在 `/my/` 底下。

| 路徑 | 內容 |
| --- | --- |
| `/` | 首頁 |
| `/books/` | 公開書櫃 |
| `/books/<id>/overview/` | 作品介紹 |
| `/books/<id>/`、`/books/<id>/chapters/<n>/` | 閱讀 |
| `/authors/<id>/` | 作者頁 |
| `/support-packs/` | 購買 credit |
| `/my/books/` | 我的書櫃 |
| `/my/books/<id>/` | 工作台 |
| `/my/reading/`、`/my/reading-lists/`、`/my/inbox/` | 閱讀書櫃、書單、更新通知 |
| `/my/account/` | 會員中心 |
| `/healthz` | 健康檢查，正常回 200，異常回 503 |

JSON 與 SSE API 都在 `/api/` 底下，完整清單見 [api_urls.py](backend/config/api_urls.py)。API 供站內前端使用，以登入 session 驗證，寫入時須帶 `X-CSRFToken`。

| 方法與路徑 | 作用 |
| --- | --- |
| `PATCH`、`DELETE /api/books/<id>/` | 更新或刪除作品 |
| `POST /api/books/<id>/duplicate/` | 複製作品 |
| `POST /api/books/<id>/chapters/` | 新增章節 |
| `PATCH`、`DELETE /api/books/<id>/chapters/<id>/` | 更新或刪除章節 |
| `POST /api/books/<id>/chapters/<id>/generations/` | 生成章節（SSE），`mode` 為 `rewrite` 或 `expand` |
| `GET`、`POST /api/books/<id>/chapters/<id>/publication/` | 預覽、發布、排程與取消排程 |
| `GET /api/books/<id>/chapters/<id>/revisions/` | 版本紀錄 |
| `POST …/prompt-suggestions/`、`POST …/profile-suggestions/` | AI 補完 |
| `POST /api/books/<id>/prompt-ideas/` | 構想建議 |
| `POST /api/chat/conversations/<id>/messages/` | AI 對話（SSE） |

錯誤格式統一如下：

```json
{ "error": { "code": "insufficient_credits", "message": "餘額不足", "balance": 12 } }
```

常見狀態碼：`402` 餘額不足、`404` 不存在或非本人資源、`409` 生成中或版本衝突、`429` 同時呼叫數已滿、`502` 模型錯誤。

## 測試與檢查

在專案根目錄執行：

```bash
ruff check backend
(cd backend && python manage.py check)
(cd backend && python manage.py makemigrations --check --dry-run)
(cd backend && python manage.py test --noinput)
find frontend/static -name '*.js' -print0 | xargs -0 -n1 node --check
node --test frontend/tests/*.test.cjs
```

- Django 指令要在 `backend/` 內執行，從根目錄會找不到測試
- 每次 `manage.py test` 都會使用獨立暫存目錄裡的 SQLite 檔與付款快取，結束時清除
- 只跑部分測試：`python manage.py test books.test_generation_lifecycle`

開發時的幾個約定：

- 模板的靜態檔用 `{% static_v %}` 引用，網址會帶內容雜湊，部署後瀏覽器才會更新
- 行內 `<script>` 必須加上 `nonce="{{ csp_nonce }}"`，外部資源要加進 [middleware.py](backend/core/middleware.py) 的 CSP 清單
- 登錄的文案 key 必須有程式或模板讀取，否則 `core.test_site_texts` 會失敗

## 部署

`deploy/` 使用單台 Ubuntu VM、SQLite、nginx、gunicorn 與 Let's Encrypt IP 憑證，推送 `main` 就會觸發上線。

### 首次佈建

先在 VM 建立 bare repo，把程式碼推上去，再從 VM 上的一份工作目錄執行：

```bash
sudo deploy/setup-server.sh --public-ip 203.0.113.10 \
  --repo /home/USER/repos/texere.git --deploy-user USER
sudo texere-deploy
texere-manage createsuperuser
```

`setup-server.sh` 會安裝 SQLite 命令列工具並設定共用資料路徑。第一次部署建立資料庫。若舊站仍設定 `TEXERE_DATABASE_URL`，請先[轉移資料](#從-postgresql-轉移到-sqlite)。

`setup-server.sh` 可以重複執行，不會覆寫既有的環境變數檔、資料庫與憑證。部署腳本不會更新系統裡的 systemd、nginx 設定與部署指令，修改 `deploy/` 後要重新執行一次。

### 日常上線

推送 `main` 到 VM 的 bare repo 就會部署。`texere-deploy` 會依序建立新版本目錄、備份資料庫、執行 migration、收集靜態檔、重啟服務並檢查 `/healthz` 與首頁。

檢查失敗時會自動切回上一版的程式與靜態檔，**但資料庫不會跟著還原**，需要時請用部署前的備份[手動還原](#備份與還原)。

### 檔案位置與指令

| 位置 | 內容 |
| --- | --- |
| `/etc/texere/texere.env` | 環境變數，範本見 [texere.env.example](deploy/texere.env.example) |
| `/etc/texere/deploy.conf` | 部署設定 |
| `/srv/texere/current` | 目前上線的版本 |
| `/srv/texere/shared/data/` | 各版本共用的 `db.sqlite3`、上傳檔與靜態檔 |
| `/srv/texere/shared/backups/` | 部署前的資料庫備份，保留最近 10 份 |
| `/srv/texere/shared/backups/daily/` | 每日資料庫備份，保留最近 14 份 |

```bash
texere-manage <指令>              # 以正式環境執行 manage.py
sudo texere-deploy <提交或分支>    # 部署指定版本
sudo texere-backup                # 立即備份資料庫
sudo systemctl restart texere     # 修改環境變數後重啟
journalctl -u texere -f           # 查看日誌
```

### 排程

| 時間（台灣） | 工作 |
| --- | --- |
| 每 2 分鐘 | 發布到期的排程章節 |
| 每天 03:30 | 備份資料庫 |
| 每天 04:30 | 清除超過保留天數的 AI 與活動紀錄，以及過期的登入工作階段 |
| 每天 09:00 | 寄送更新摘要信，需設定 SMTP |

### 備份與還原

部署與每日備份都用 SQLite 線上備份 API 產生獨立的 `.sqlite3` 檔案，通過 `PRAGMA integrity_check` 才保留。設定 `/etc/texere/deploy.conf` 的 `TEXERE_BACKUP_BUCKET` 後，每日備份另上傳 GCS。請分開備份 `shared/data/media/` 的封面與頭像，限制所有備份的存取權。舊版 `.dump` 檔需用 PostgreSQL 的 `pg_restore` 還原。

還原時先暫停所有寫入與排程，另外保留目前資料。以下使用預設路徑，先將 `snapshot` 換成要還原的檔案，逐步確認無誤再啟動。

```bash
snapshot=/srv/texere/shared/backups/daily/檔名.sqlite3
db=/srv/texere/shared/data/db.sqlite3
sudo sqlite3 -readonly "$snapshot" 'PRAGMA integrity_check; PRAGMA foreign_key_check;'
# 應只印出 ok
sudo systemctl stop texere-{purge-ai-logs,backup,digest,publish-scheduled}.timer
sudo systemctl stop texere texere-{purge-ai-logs,backup,digest,publish-scheduled}.service
sudo texere-backup --to "/srv/texere/shared/backups/before-restore-$(date +%s).sqlite3"
sudo sqlite3 "$db" ".restore '$snapshot'"
sudo chown texere:texere "$db"
sudo chmod 600 "$db"
texere-manage migrate --noinput
texere-manage check
sudo systemctl start texere
sudo systemctl start texere-{purge-ai-logs,backup,digest,publish-scheduled}.timer
```

### 注意事項

- gunicorn 固定使用 1 個程序、16 條執行緒。AI 並行名額、登入節流與設定快取都存在程序記憶體，增加程序數前要先改成共用後端
- SQLite 每次只允許一筆寫入交易。程式使用 `BEGIN IMMEDIATE`，最多等候 20 秒取得寫入權。外部 API 請求應在交易外進行。
- 資料庫放在本機磁碟，避免多台機器同時寫入或透過同步軟體合併資料庫。正式站若移到 `shared/data/` 之外，須調整服務帳號權限與 systemd 的 `ReadWritePaths`。

## 從 PostgreSQL 轉移到 SQLite

1. 停止網站和會寫入的背景工作。保留舊環境設定，用 `pg_dump -Fc` 備份並驗證可還原。每個來源庫都要使用獨立的目的檔。
2. 安裝一般套件後，在轉移用的 Python 環境另裝 `python -m pip install 'psycopg[binary]>=3.3.8,<4'`。保留原有的 `TEXERE_DATABASE_URL` 在環境變數或專案 `.env`。從根目錄執行下列指令，目標檔必須尚不存在。

   ```bash
   mkdir -p data
   python backend/postgres_to_sqlite.py data/db.sqlite3
   ```

   [轉移工具](backend/postgres_to_sqlite.py)以唯讀快照讀取原站 `public` 資料表，依原站的 Django 遷移紀錄建表，核對每一筆資料、流水號、外鍵與檔案完整性。工具不會刪除來源庫。
3. 備份核對通過的 SQLite 檔案。移除終端機、IDE 與 `.env` 中的 `TEXERE_DATABASE_URL`，如存放位置不同則指定 `TEXERE_SQLITE_PATH`。接著執行 `python backend/manage.py migrate --noinput` 和 `python backend/manage.py check`。核對會員、作品、章節、點數與訂單，測試登入與工作台後再恢復服務。
4. 正式站須先停止上方還原流程中的服務和計時器。以 `texere` 帳號執行轉移，使用正式環境變數和目的檔 `/srv/texere/shared/data/db.sqlite3`，在 `/etc/texere/texere.env` 切換設定。從新版工作目錄重新執行 `setup-server.sh` 與 `sudo texere-deploy`，確認服務正常後執行 `sudo systemctl start texere-{purge-ai-logs,backup,digest,publish-scheduled}.timer`。如需退回舊版，程式、環境設定與資料庫要一起還原。

## 升級既有資料庫

升級前先用 `sudo texere-backup` 或 SQLite 的 `.backup` 備份，再執行 `python manage.py migrate`。下列 migration 會刪除資料，執行後只能從備份還原：

| Migration | 刪除內容 |
| --- | --- |
| `community.0004`、`achievements.0003` | 討論社群、成就徽章 |
| `books.0031` | 章節留言 |
| `books.0032` | 作品書評 |
| `books.0033` | 付費章節購買紀錄與閱讀統計 |
| `books.0034` | 模型 ID 以 `local/` 開頭的本機模型 |
| `shop.0002` | 金幣兌換商品與訂單 |
| `accounts.0016` | 金幣餘額與流水，餘額不補償 |
| `payments.0004` | 訂單的金幣欄位，舊儲值單保留作為對帳紀錄 |
| `core.0079` 到 `0082`、`core.0084` | 上述功能與已停用頁面的文案 |

對應的網址現在都回 404，升級行為由 `core.test_retired_features` 驗證。
