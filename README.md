# 綴章 Texere

AI 逐章小說工坊。作者寫下世界觀、角色與每章提示，選一個雲端語言模型逐章生成、修訂，確認後發布到公開書櫃給讀者閱讀。

- **創作**：工作台管理全局設定、角色、物件、參考範文與章節，支援 AI 補完、構想建議、重寫、擴寫、版本還原與稿件匯出
- **閱讀**：公開書櫃、搜尋與標籤篩選、收藏、續讀、書單、追蹤作者與更新通知
- **營運**：Django 後台管理文案、系統提示詞、模型費率、credit 禮包、邀請碼、廣告與稽核紀錄

技術組成：Django 5.2 LTS（最低 [5.2.20](https://docs.djangoproject.com/en/5.2/releases/5.2.20/)）、SQLite、Django 模板與原生 JavaScript（沒有前端建置流程）。模型一律經由 [OpenRouter](https://openrouter.ai) 呼叫，收款使用綠界 ECPay。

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

新站執行 `migrate` 時預設建立 `data/db.sqlite3`，資料庫與上傳檔都不進版控。已有 PostgreSQL 資料請先按[轉移步驟](#從-postgresql-轉移到-sqlite)操作。

若專案在 Google Drive 或其他同步資料夾，請用 `TEXERE_SQLITE_PATH` 指向本機磁碟上的檔案。已有資料時，先做[備份與還原](#備份與還原)，核對還原結果後才切換路徑。請同步備份檔，勿讓同步程式合併正在使用的 SQLite、`-wal` 或 `-shm`。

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
| `DJANGO_ALLOWED_HOSTS` | 逐一列出網域或 IPv4，逗號分隔。正式部署拒絕萬用字元、前置點及僅列本機的設定 |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | 正式部署僅接受明列的 HTTPS 來源，例如 `https://texere.example.com` |
| `DJANGO_TRUST_X_FORWARDED_PROTO` | 設 `1` 採信代理的 `X-Forwarded-Proto`，只在代理會覆寫該標頭時開啟 |
| `TEXERE_TRUST_PROXY_HEADERS` | 設 `1` 採信代理的 `X-Forwarded-For` 與 `X-Request-ID`，稽核與登入節流才看得到真實來源 |
| `TEXERE_OPENROUTER_ALLOWED_HOSTS` | OpenRouter 金鑰可以送往的主機，預設 `openrouter.ai`。後台請填最終 HTTPS API 基底網址，不含帳密、查詢參數或片段。伺服器不跟隨轉址 |
| `TEXERE_BOOTSTRAP_ADMIN_PASSWORD` | 正式環境要用 `bootstrap` 建立管理員時的密碼 |
| `TEXERE_CSP_ENABLED` | 是否送出 Content-Security-Policy，預設 `1` |

`DJANGO_DEBUG=0` 時預設啟用 HTTPS 轉址、Secure cookie 與一年 HSTS。正式部署前請確認所有子網域都支援 HTTPS，設定包含 `includeSubDomains`。

經由 ngrok 或 Cloudflare Tunnel 對外時，`DJANGO_ALLOWED_HOSTS` 與 `DJANGO_CSRF_TRUSTED_ORIGINS` 都要設定。缺前者所有請求會回 400，缺後者登入等 POST 會回 403。設定後會被視為正式環境，本機測試請一併加上 `DJANGO_DEBUG=1`。

### 功能與維運

| 變數 | 說明 |
| --- | --- |
| `TEXERE_SQLITE_PATH` | SQLite 檔案的絕對路徑，預設 `data/db.sqlite3`。目錄必須可寫，禁止放入公開的 `media/` 或 `staticfiles/` |
| `TEXERE_SQLITE_WAL` | 預設 `1`。使用 WAL 讓讀取快照和寫入並行，`0` 切回 DELETE。切換前請停止所有會開啟資料庫的服務與排程 |
| `TEXERE_AI_MAX_CONCURRENT` | 全站同時進行的模型呼叫上限，預設 `12`，`0` 為不限 |
| `TEXERE_AI_MAX_CONCURRENT_PER_USER` | 每位會員的上限，預設 `2`，`0` 為不限 |
| `TEXERE_PUBLIC_BASE_URL` | 正式網站來源，用於 canonical、sitemap 與信件連結。請使用 HTTPS，主機須列於 `DJANGO_ALLOWED_HOSTS`，不含路徑 |
| `TEXERE_SEO_INDEXING_ENABLED` | 是否允許搜尋引擎收錄，預設 `1`，測試站請設 `0` |
| `TEXERE_BACKGROUND_MAIL` | 正式環境預設 `1`，會員郵件排入背景工作。開發環境預設同步寄出 |
| `TEXERE_OPENROUTER_BALANCE_KEY` | 選配的供應商帳戶餘額查詢金鑰，與生成金鑰分開管理 |
| `TEXERE_EMAIL_HOST` 等 `TEXERE_EMAIL_*` | 正式站啟用 SMTP 且設定密碼時，須使用 STARTTLS 或 SSL，二者擇一。未設定主機時，正式環境不寄信，開發環境印在終端機 |
| `DJANGO_ADMINS` | 伺服器錯誤通知的收件人，需同時設定 SMTP |
| `TEXERE_CATALOG_CACHE_SECONDS` | 首頁作品集合的快取秒數，正式預設 `120`，開發預設 `60`，`0` 停用 |
| `TEXERE_AUDIT_LOG_READS`、`TEXERE_AUDIT_LOG_ANONYMOUS` | 是否記錄讀取類請求與匿名訪客，預設 `1` |
| `TEXERE_AUDIT_BROWSE_SECONDS` | 一般瀏覽重複紀錄的間隔，預設 `60` 秒，`0` 逐筆記錄 |
| `TEXERE_AI_LOG_CONTENT` | 正式環境預設 `0`，開發環境預設 `1`。`1` 會保存會員的輸入和模型輸出。全站設定可完全停用 AI 紀錄 |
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
data/            SQLite 預設位置、備份、上傳檔、靜態檔產物與快取（不進版控）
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
| 長篇工具 | 故事檢查、伏筆簿、角色關係與寫作日曆 |

另有前情摘要、AI 設定變更紀錄、作品標籤與作品封面等獨立頁面。

全局、角色、物件、章節四處的提示都由「細項」（欄位名與內容）和「補充內容」組成。後台的「提示詞預設欄位」只是起手欄位，作者編輯過就以作者的為準。角色與物件可以勾選出現的章節，沒勾選代表全書都在。

在「內文撰寫」按 `Ctrl / ⌘ + S` 儲存、`Ctrl / ⌘ + K` 搜尋章節。若瀏覽器攔截搜尋快捷鍵，可改用 `Alt + Shift + K`。按 `Alt + Shift + F` 進入專注寫作，`Esc` 退出，`Alt + Shift + ← / →` 切換章節。「管理章節」可按章名、章次或卷名篩選，選取多章後一次歸卷、移出分卷或調整順序。章節列表支援折疊分卷。

專注寫作會在同一分頁重新載入本章時保持開啟。按「立即儲存」可手動存稿。使用手機鍵盤時，工作台依可用高度調整正文編輯區，中文組字完成後才送出修改。

#### 跨裝置同步、跨分頁存檔與復原

- 「同步草稿」會先嘗試存妥本機修改，再檢查其他裝置已存到伺服器的章名與正文。前景工作台約每分鐘檢查一次，恢復連線或離開分頁至少五秒再回來時也會檢查。遇到未存修改、組字、衝突或生成中的章節會暫停套用。
- 開啟「章節版本紀錄」，選一份版本，再選擇目前稿或另一份歷史版本比對。按「上一處」和「下一處」跳到修改位置。要還原時先回到版本原文確認。
- 工作台逐欄比對正文、章名、提示、作品設定、角色與物件。不同欄位可分別儲存。同一欄若已在另一分頁變更，會暫停寫入。按「查看差異」可選用伺服器稿或採用本機稿並儲存。預覽期間若再次有人改稿，儲存時會再檢查。
- 章節、角色、物件排序及批次分卷也會檢查原本狀態。遇到衝突時請先存妥其他編輯，再重新載入並調整。參考範文遇到衝突會保留欄位輸入供複製，範文不寫入本機暫存。
- 手動編輯的正文、章名、提示細項和設定文字預設在此瀏覽器暫存 24 小時，按帳號、作品、對象、欄位和分頁分開。斷線後回到工作台或原章節可逐筆比對並選擇是否採用。儲存成功清除對應暫存，過期資料在下次檢查時清除。公開狀態和預設模型等單選設定不會自動復原。
- 暫存使用瀏覽器的 localStorage，不跨裝置同步。共用電腦建議從工作台的快捷鍵面板關閉，關閉會清除此帳號在這個瀏覽器的所有作品暫存。瀏覽器禁止寫入或空間不足時會顯示警告，離開前請確認已存到伺服器。

### 長篇工具

- **生成預覽**共用實際生成計畫，不呼叫模型也不扣款。可查看選用的角色、物件、範文標題與長度、前情摘要、伏筆、關係、基礎提示字元數和分項預扣上限。輸入字元數不等於供應商的 token 數，續寫與分段的提示會另加。
- **智慧選取脈絡**預設關閉，按作品設定。開啟時保留主角、指定出場和本章點名的人物，沒有線索時回退到前四位可用角色。只使用正文仍相符的舊摘要，保留最新狀態，依本章標題、提示及正文開頭的連續兩字重合度選取過往事件。另附最多 8 條截至本章或未指定章節的待回收伏筆及 16 條人物關係。
- **故事檢查**以選定章節、鄰章節錄、前情及相關設定查核人物、時地、物件與情節。超過 16,000 字的焦點章只取首尾。每部作品保留最近一次報告，待確認的線索可逐筆加入伏筆簿，再標記回收、重開或移除。這是模型建議，仍需作者核對。
- **局部改寫**先在正文編輯區選取 1 至 3,000 字，選擇潤飾、擴寫、縮寫或指定語氣。送出選段以及前後各最多 500 字。取得建議後先看差異，點選套用才會改稿。建議不另外存進報告，請在關閉視窗前完成取捨。
- **角色關係**可建立有方向的關係，點選全書關係圖中的人物查看出場設定、角色進程註記與有效摘要中的狀態。人物較多時可在圖內捲動。
- **寫作日曆**可切換近 28 天與指定月份，查看今日還差幾字、當月新增、達標天數及最長連續達標紀錄。日曆記錄啟用後手動存稿增加的字數，刪字不倒扣，版本還原與整章生成不計入。每日目標預設 1,000 字，變更後從當天起生效。

### AI 任務與耗時預估

- 從會員選單或工作台費用欄開啟「AI 任務中心」。顯示最近 30 筆預扣任務與構想，待結算優先，可篩選退回紀錄，展開查看正文、註記和摘要分別預扣與實收多少點。按「更新狀態」可重新查詢。生成仍須保持原分頁開啟。故事檢查與局部改寫採回覆後結算，可在點數流水查看。
- 工作台依目標字數與模型估算時間，納入啟用的角色註記和摘要。故事檢查與局部改寫會在報價時一併顯示。取本人最近 60 次有效正文生成及擴寫紀錄，使用相同模型每字耗時的中位數。樣本不足三筆時先用每秒 25 字概估。區間僅供參考，未計入排隊、續寫或重試，計費仍以預扣上限和實際輸出為準。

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
- 名額已滿時，網頁顯示排隊位置並允許取消。排隊期間不預扣、不保存待送提示詞。請保留分頁，輪到後會重新驗證權限與內容版本。每人最多一張票，佇列最多 100 人，40 秒未查詢即釋放。服務重啟或票號過期須重新送出。未申請排隊的 API 呼叫仍收到 `429`。
- [AI 成本與點數風控](deploy/FINOPS.md)提供每日上限、成本保留、模型暫停、異常用量提醒與帳本核對。升級時不套用任意金額，請在開放生成前先設定每模型保留額、每日美元上限與會員額度。已送出的請求若高於保留額，可能超出預算並自動鎖定該模型。估算收入與毛利需另填點數估值及匯率。

章節生成、角色註記、前情摘要、提示補完與對話的預扣會留下[預扣紀錄](backend/accounts/reservations.py)。正文和後續兩個步驟各自結算，儲存結果與實扣在同一筆交易提交。串流有進度會延長期限。若程序突然中斷，10 分鐘未續期且尚未結算的預扣可回收。構想建議沿用原有的 15 分鐘批次收據。逾時回收與實際結算只會成功一次，已提交的正文及費用會保留。

回到工作台、書櫃或查看點數等操作會回收本人的逾時預扣。管理員可在後台「點數預扣」查閱各步驟，或使用 `python backend/manage.py recover_credit_reservations --dry-run` 預覽全站可退筆數及金額。正式站排程與手動回收見[營運手冊](deploy/OPERATIONS.md)。

故事檢查與局部改寫採用限價報價。前者以 2,400 字估價，後者以選段字元數的兩倍估價，最低以 200 字估算。報價免費，10 分鐘有效。確認後才呼叫模型，取得有效建議就按輸出字數計費，最高為報價金額。套用與否不影響費用。模型失敗、稿件衝突或重送已結算的報價不會再次收費。這兩項工具在回覆有效後才於同一筆 SQLite 交易扣款、記帳並更新操作識別。帳本操作集中在 [billing.py](backend/accounts/billing.py)。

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
| `TEXERE_ECPAY_ENV` | `stage` 或 `production`，正式部署啟用收款時須使用 `production` |
| `TEXERE_ECPAY_MERCHANT_ID`、`TEXERE_ECPAY_HASH_KEY`、`TEXERE_ECPAY_HASH_IV` | 特店編號與金鑰，`production` 必填，且拒絕綠界公開的測試金鑰 |
| `TEXERE_ECPAY_CALLBACK_BASE_URL` | 綠界連得到的對外來源，未設定時由請求推導。正式部署須使用 HTTPS 且主機列於 `DJANGO_ALLOWED_HOSTS` |
| `TEXERE_ECPAY_CHOOSE_PAYMENT` | 付款方式，預設 `Credit` |
| `TEXERE_ECPAY_ACCEPT_SIMULATED_PAYMENTS` | 測試環境是否接受「模擬付款」，預設 `1`，`production` 一律不接受 |

未啟用時付費禮包不能購買，免費禮包仍可領取。

### 對帳與異常訂單

```bash
python manage.py reconcile_payment_orders --dry-run   # 列出會查詢的訂單
python manage.py reconcile_payment_orders             # 補查最近 72 小時未完成的訂單
```

- 新版佈建已加入 `texere-reconcile.timer`，正式金流每 15 分鐘補查一次。升級前請移除重複的自訂排程。
- 金額不符或違反限購等無法入帳的付款，會停在「已付款・待人工處理」，需到綠界廠商後台退款或人工補發
- 查詢太頻繁時綠界會回 403，程式會自動暫停查詢 30 分鐘

## 閱讀端

- **沉浸閱讀**支援瀏覽器全螢幕，無法進入全螢幕時會隱藏導覽列。手機在正文向左滑讀下一章，向右滑回上一章。同步失敗可手動重試，有版本差異時可選擇裝置或帳號進度。
- **首頁**可回到上次編輯或閱讀的章節。在「我的閱讀偏好」可指定分類或關閉個人化，關閉後保留所選分類。推薦綜合偏好、追蹤作者、最近閱讀與收藏的作者、分類及標籤，並顯示推薦理由。近期與完結書列依偏好調整順序，字數排行榜維持原排序。
- **首頁快取**按年齡權限分組，同一行程每組只讓一個請求重建。只快取作品 ID 與分類計數，每次顯示都會重查公開狀態和閱讀權限。排程等其他行程發布的作品，在快取到期後首次讀取時更新
- **進度同步**首次 GET 取得可閱讀的章節清單與目前進度。後續 PUT 只回傳 `progress`，內含目前章節、閱讀比例、時間與續讀網址
- **公開書櫃**：依分類、標籤、連載狀態篩選，依更新時間、建立時間或字數排序。只列出已公開且有已發布章節的作品
- **搜尋**支援中文單字、空格分隔的多詞交集及相關度排序。以 SQLite 原生比對書名、簡介、作者、分類及標籤，最多分成六組。可限定只搜書名、作者或標籤，並以逗號分隔多個要包含或排除的標籤。熱門標籤只統計當頁可見作品。書櫃可切換格狀、清單、緊湊檢視，顯示偏好保存在瀏覽器。
- **閱讀日曆**從啟用後成功同步的非零閱讀進度開始累計，同一天同一章只記一次。短章可在章末按「標記本章讀完」。點選日期可回到當天讀過的章節，僅顯示目前仍可閱讀的發布版。清除作品的閱讀進度也會清除該作品的日曆紀錄。
- **閱讀外觀**可選暖麥紙、鼠尾草綠或深夜藍，以及明體、黑體、圓體和楷體。偏好保存在瀏覽器，缺少字型時會使用備援字型。
- **更新通知**每頁顯示 20 部作品，可從第一則更新開始讀或整頁標為已讀。載入頁面後又有新章的作品會保留未讀。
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
- 修改密碼與停用帳號共用密碼確認次數，每個帳號 15 分鐘內驗證失敗 5 次後暫停。登入、會員頁面與 API 以 `Cache-Control: no-store` 避免保存回應
- **忘記密碼**：使用預先產生的備援碼，或申請人工核身。信箱不能用來重設密碼
- **停用與匯出**：會員可下載自己的資料（JSON）或停用帳號。superuser 可將帳號匿名化

會員中心可查看登入裝置、登出其他工作階段及查閱安全提醒。正式站在登入後台時強制驗證目前密碼與 TOTP，驗證後 4 小時內可讀取，寫入操作限最近 10 分鐘內驗證。詳見[管理員佈建及找回程序](deploy/ACCOUNT_SECURITY.md)。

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
- 同一訪客在短時間重複讀取同一頁時，只保留第一次成功的瀏覽紀錄，每次請求仍有獨立的 `X-Request-ID`。僅針對首頁、書櫃、閱讀頁、同章草稿同步及部分常用查詢。帶參數的查詢、登入、管理、修改、付款及錯誤都不參與合併
- **AI 呼叫記錄鏈**限 superuser 查看。正式站預設保留模型、會員識別資訊、對象 ID、耗時、狀態、字數、用量及計費等資料，不保存提示與回應原文。若明確設定 `TEXERE_AI_LOG_CONTENT=1`，還會保留會員提示與回應原文、請求參數、對象標題及錯誤訊息。全站設定可關閉紀錄或調整保留天數，預設 90 天。設定變更只影響新記錄，既有資料不會被改寫。
- 正式站的 Django 錯誤日誌與通知信只送出狀態、路由名稱、請求 ID、例外類別和程式位置，便於與 nginx 存取紀錄核對。請限制系統及 nginx 錯誤日誌的讀取權限。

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
| `/my/books/<id>/story/` | 限作者的長篇工具 |
| `/my/tasks/` | AI 任務中心 |
| `/my/reading/?tab=calendar` | 閱讀日曆與當月統計 |
| `/my/reading/`、`/my/reading-lists/`、`/my/inbox/` | 閱讀書櫃、書單、更新通知 |
| `/my/account/` | 會員中心 |
| `/healthz` | 健康檢查，正常回 200，異常回 503 |

JSON 與 SSE API 都在 `/api/` 底下，完整清單見 [api_urls.py](backend/config/api_urls.py)。API 供站內前端使用，以登入 session 驗證，寫入時須帶 `X-CSRFToken`。

| 方法與路徑 | 作用 |
| --- | --- |
| `PATCH`、`DELETE /api/books/<id>/` | 更新或刪除作品 |
| `POST /api/books/<id>/duplicate/` | 複製作品 |
| `POST /api/books/<id>/chapters/` | 新增章節 |
| `GET /api/books/<id>/chapters/<chapter_id>/sync/` | 作者同步正文與章名，版本一致時省略內文 |
| `POST /api/books/<id>/chapters/volumes/` | 批次設定分卷 |
| `POST /api/books/<id>/chapters/<id>/preview/` | 預覽當次章節生成的資料與費用 |
| `POST /api/books/<id>/chapters/<id>/assist/` | 故事檢查或局部改寫。先取得報價，再附上同一份輸入和 `quote` 確認 |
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

從專案根目錄執行 `bash deploy/checks` 可跑與 CI 相同的 Ruff、Django、Node 及 shell 語法檢查。檢查會略過專案的 `.env`，用暫存 SQLite 和測試網域另跑一次 `check --deploy --fail-level WARNING`。可設定 `TEXERE_CHECK_PYTHON` 指向已安裝開發相依套件的 Python。推送前檢查的本機啟用方式見 [營運手冊](deploy/OPERATIONS.md)。

瀏覽器驗證使用臨時 SQLite 與測試帳號，在本機連接隨機連接埠，AI 使用模擬回覆。可用以下指令跑過登入、建書、分卷、存檔、改寫、故事檢查、搜尋及手機閱讀流程。

```bash
npm install --no-save playwright@1.56.1
npx playwright install chromium webkit
python frontend/e2e/smoke.py
python frontend/e2e/smoke.py --mobile
```

手機測試以 Playwright 模擬 Pixel 7 和 iPhone 13，包含縮小可視高度模擬螢幕鍵盤、跨頁同步、歷史比對、書櫃搜尋、閱讀外觀及日曆。實體手機的輸入法、瀏覽器工具列與系統字型仍需另行驗收。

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

本機混合負載檢查需另外安裝 `backend/requirements-deploy.txt`。在 macOS 或 Linux 專案根目錄執行 `python deploy/load-check.py`，會啟動只綁定本機的 Gunicorn，以 120 本作品、6,000 章及 10、30、50 人測試並行閱讀和模擬對話。每輪一半會員讀取頁面，一半發送 1 秒模擬串流。腳本每 0.5 秒檢查排隊進度，網頁為 3 秒。結果不含外部網路、TLS 及真實供應商延遲。

## 部署

推送及 Pull Request 會觸發 GitHub Actions。正式部署預設關閉，啟用條件、VM 升級方式、告警門檻和排程驗證見 [自動檢查、部署與營運監測](deploy/OPERATIONS.md)。既有主機需重新安裝部署腳本及 systemd 單元才會套用新排程。

`deploy/` 使用單台 Ubuntu VM、SQLite、nginx、gunicorn 與 Let's Encrypt IP 憑證，推送 `main` 就會觸發上線。

### 首次佈建

先在 VM 建立 bare repo，把程式碼推上去，再從 VM 上的一份工作目錄執行：

```bash
sudo deploy/setup-server.sh --public-ip 203.0.113.10 \
  --repo /home/USER/repos/texere.git --deploy-user USER
sudo texere-deploy
texere-manage createsuperuser
sudo texere-manage enroll_admin_mfa USERNAME   # 換成剛建立的管理員帳號
```

`setup-server.sh` 會安裝 SQLite 命令列工具並設定共用資料路徑。第一次部署建立資料庫。若舊站仍設定 `TEXERE_DATABASE_URL`，請先[轉移資料](#從-postgresql-轉移到-sqlite)。

`setup-server.sh` 可以重複執行，不會覆寫既有的環境變數檔、資料庫與憑證。部署腳本不會更新系統裡的 systemd、nginx 設定與部署指令，修改 `deploy/` 後要重新執行一次。

現有 VM 更新時，先核對 `/etc/texere/texere.env` 的網域、金流模式與 AI 原文留存選項。nginx 依 `DJANGO_ALLOWED_HOSTS` 產生設定，變更網域後須重新產生。自訂站台請先備份並依[反向代理與外部驗證](deploy/OPERATIONS.md#反向代理與外部驗證)合併規則，確認 `nginx -t`、TLS、公開頭像及封面均正常。

### 升級安全及營運功能

1. 保存 `DJANGO_SECRET_KEY` 的獨立副本。執行新版佈建腳本後，將 `/etc/texere/backup.agekey` 離線保管，測試還原後再依保留政策處理既有未加密備份。
2. 套用遷移後立即依[管理員驗證指南](deploy/ACCOUNT_SECURITY.md)為每位管理員綁定驗證器。未綁定前不能進入正式後台。執行 `sudo texere-manage cover_variants` 可補齊既有封面的 240 及 480 像素副本。
3. 依[成本風控指南](deploy/FINOPS.md)設定模型與預算。確認 SMTP、通知信箱及各計時器，執行 `sudo texere-manage run_jobs`、`sudo texere-manage check_finops --ledger --json` 和 `sudo texere-manage check_operations --json` 核對。
4. 依[營運手冊](deploy/OPERATIONS.md)在另一台主機安裝監測器。設定雲端備份時應另驗證下載權限及還原結果。

### 日常上線

推送 `main` 到 VM 的 bare repo 就會部署。正式環境另以 VM 的實際設定執行部署檢查。`texere-deploy` 會依序建立新版本目錄、備份資料庫、執行 migration、收集靜態檔、重啟服務並檢查 `/healthz` 與首頁。

檢查失敗時會自動切回上一版的程式與靜態檔，**但資料庫不會跟著還原**，需要時請用部署前的備份[手動還原](#備份與還原)。

### 檔案位置與指令

| 位置 | 內容 |
| --- | --- |
| `/etc/texere/texere.env` | 環境變數，範本見 [texere.env.example](deploy/texere.env.example) |
| `/etc/texere/deploy.conf` | 部署設定 |
| `/srv/texere/current` | 目前上線的版本 |
| `/srv/texere/shared/data/` | 各版本共用的 `db.sqlite3`、上傳檔與靜態檔 |
| `/srv/texere/shared/backups/` | 部署前的資料庫備份，保留最近 10 份 |
| `/srv/texere/shared/backups/daily/` | 每日 SQLite 與媒體備份，新舊格式合計保留最近 14 份 |

```bash
texere-manage <指令>              # 以正式環境執行 manage.py
sudo texere-deploy <提交或分支>    # 部署指定版本
sudo texere-backup                # 立即備份資料庫與媒體，套用每日保留與上傳設定
sudo systemctl restart texere     # 修改環境變數後重啟
journalctl -u texere -f           # 查看日誌
```

### 排程

| 時間（台灣） | 工作 |
| --- | --- |
| 每分鐘 | 寄送待寄通知，每五分鐘更新一次營運統計 |
| 每小時 08、23、38、53 分 | 更新成本日報及異常告警，每日首輪核對帳本 |
| 每週三 05:30 | 下載異地加密備份並演練還原，未設定 GCS 時跳過 |
| 每 2 分鐘 | 發布到期的排程章節 |
| 每 15 分鐘 | 已啟用正式金流的網站核對綠界訂單 |
| 每小時 05、20、35、50 分 | 檢查 AI 延遲與失敗率、點數、SQLite 鎖定與營運指標。通知需設定 SMTP 與管理員信箱 |
| 每週日 04:50 | 在暫存目錄還原最新完整備份並核對資料表與媒體 |
| 每天 03:30 起，隨機延後最多 20 分鐘 | 備份 SQLite、封面與頭像 |
| 每天 04:30 | 清除超過保留天數的 AI 與活動紀錄，以及過期的登入工作階段 |
| 每天 09:00 | 寄送更新摘要信，需設定 SMTP |

### 備份與還原

完整備份將 SQLite 線上快照、`media/` 及檔案清單存成一份 ZIP。工具重新開啟成品，檢查 SQLite 完整性與外鍵，並核對每個檔案的大小和 SHA-256。媒體與資料庫的取樣時間可能不同。發現資料庫引用的封面或頭像缺失時，工具會警告並保留其餘資料。請先排查缺圖再切換。

**本機使用**。從專案根目錄執行，預設備份放在 `data/backups/site/`。可用 `--output` 指定現有目錄中的新檔名。驗證和解開不會覆寫網站，還原目標必須尚不存在。

```bash
python backend/manage.py backup_site
python backend/manage.py backup_site --verify data/backups/site/檔名.zip
python backend/manage.py backup_site --restore data/backups/site/檔名.zip /tmp/texere-restore
```

停機後，可將 `TEXERE_SQLITE_PATH` 設為新位置的 `db.sqlite3` 絕對路徑，另將還原的 `media/` 放回 `data/media/`。先保留原檔及其交易日誌，避免新資料庫與舊日誌混用。請先核對資料與圖片，再恢復服務。

**正式站**每天備份一次，設定 `/etc/texere/deploy.conf` 的 `TEXERE_BACKUP_BUCKET` 後另上傳 GCS。新版正式佈建會使用 age 加密完整封存檔及部署前的 SQLite 快照。備份私鑰與 Django 金鑰都必須另行安全保存。手動 `--archive` 會略過保留輪替及上傳。更新部署腳本後請依首次佈建說明重跑 `setup-server.sh`，讓服務與備份工具一併更新。

```bash
sudo texere-backup --archive /srv/texere/shared/backups/manual-$(date +%s).zip.age
snapshot=/srv/texere/shared/backups/daily/檔名.zip.age
stage=/srv/texere/shared/backups/restore-$(date +%s)
sudo texere-backup --verify "$snapshot"
sudo texere-backup --restore "$snapshot" "$stage"
```

人工核對後再執行下列切換流程。以下使用預設資料路徑及完整 ZIP。中途有錯請停止操作並保留舊檔，查明原因後再啟動服務。

```bash
data=/srv/texere/shared/data
sudo systemctl stop texere-{purge-ai-logs,backup,digest,publish-scheduled,operations,reconcile,restore-drill,offsite-drill,jobs,finops}.timer
sudo systemctl stop texere texere-{purge-ai-logs,backup,digest,publish-scheduled,operations,reconcile,restore-drill,offsite-drill,jobs,finops}.service
sudo texere-backup --archive "/srv/texere/shared/backups/before-restore-$(date +%s).zip.age"
sudo mkdir -m 700 "$stage/previous"
for file in db.sqlite3 db.sqlite3-wal db.sqlite3-shm db.sqlite3-journal media; do
  if sudo test -e "$data/$file"; then sudo mv "$data/$file" "$stage/previous/"; fi
done
sudo install -m 600 -o texere -g texere "$stage/db.sqlite3" "$data/db.sqlite3"
sudo chown -R texere:texere "$stage/media"
sudo find "$stage/media" -type d -exec chmod 755 {} +
sudo find "$stage/media" -type f -exec chmod 644 {} +
sudo mv "$stage/media" "$data/media"
texere-manage migrate --noinput
texere-manage check
sudo systemctl start texere
sudo systemctl start texere-{purge-ai-logs,backup,digest,publish-scheduled,operations,reconcile,restore-drill,offsite-drill,jobs,finops}.timer
```

舊版 `.sqlite3` 可用同一指令驗證與解開，但只含資料庫，請保留現有媒體。PostgreSQL `.dump` 需用 `pg_restore` 還原。舊版未加密封存檔及解開後的檔案含帳號、作品及站台設定，請限制存取。還原舊備份後，啟動背景工作前請核對待寄通知、金流及已入帳交易，避免重複處理。

### 注意事項

- gunicorn 固定使用 1 個程序、16 條執行緒。AI 並行名額、登入節流與設定快取都存在程序記憶體，增加程序數前要先改成共用後端
- SQLite 使用 WAL 和 `synchronous=FULL`，仍然每次只允許一筆寫入交易。程式使用 `BEGIN IMMEDIATE`，最多等候 20 秒取得寫入權。外部 API 請求應在交易外進行。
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
4. 正式站須先停止上方還原流程中的服務和計時器。以 `texere` 帳號執行轉移，使用正式環境變數和目的檔 `/srv/texere/shared/data/db.sqlite3`，在 `/etc/texere/texere.env` 切換設定。從新版工作目錄重新執行 `setup-server.sh` 與 `sudo texere-deploy`，確認服務正常後執行 `sudo systemctl start texere-{purge-ai-logs,backup,digest,publish-scheduled,operations,reconcile,restore-drill,offsite-drill,jobs,finops}.timer`。如需退回舊版，程式、環境設定與資料庫要一起還原。

## 升級既有資料庫

本次新增 `books.0040_reading_activity`、`books.0041_discovery_preferences` 和 `core.0092_creator_reader_experience`，分別建立閱讀日曆、個人化設定並補入介面文案。只替換仍使用舊版預設值的收件匣提示，保留後台自訂內容。日曆不從舊續讀位置推算歷史。

`books.0039_published_card_index` 為已發布章節新增 SQLite 部分索引，用於首頁、書櫃與閱讀紀錄。建立索引會占用寫入鎖與磁碟空間，大型資料庫請安排在低流量時段部署。該遷移可逆，回滾只移除索引，保留章節與字數。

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
