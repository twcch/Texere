# 自動檢查、部署與營運監測

推送與 Pull Request 都會執行 [GitHub Actions 檢查](../.github/workflows/ci.yml)。正式部署預設關閉。現有 VM 仍可透過 bare repo 的 `main` 推送部署。

## 選配本機推送前檢查

先確認已啟用安裝了 `backend/requirements-dev.txt` 的 Python 環境，且可從終端機執行 Node。專案有 `.venv/bin/python` 時優先使用，亦可用 `TEXERE_CHECK_PYTHON` 指定 Python 的絕對路徑。

檢查現有 hooks 設定，若已有其他 hook，請先整合，避免切換 hooksPath 後不再執行原有檢查。於專案根目錄執行以下指令即可在這份本機儲存庫啟用。

```bash
git config --show-origin --get core.hooksPath
git config core.hooksPath .githooks
```

推送前會把每個不同的提交目標取出到私人暫存目錄，排除根目錄的 `.env` 與 `data/`，接著執行與 CI 共用的 `deploy/checks`。Ruff、Django、Node 或 shell 語法檢查失敗會中止推送。刪除分支不跑檢查。瀏覽器測試留在 CI 執行。若原先未設定本機 hooksPath，可用 `git config --local --unset core.hooksPath` 停用。

`deploy/checks` 會用臨時 SQLite、隨機金鑰及測試用 HTTPS 網域執行 `check --deploy --fail-level WARNING`，一般 Django 檢查與測試也會略過專案根目錄的 `.env`。這能驗證程式預設值。VM 仍須以實際環境設定通過部署檢查。

### 上線前核對

- 正式站預設不保存新的 AI 提示和回應原文。檢查現有環境檔是否明確設定了 `TEXERE_AI_LOG_CONTENT=1`，並依資料保留政策檢視既有紀錄與備份。若自訂 OpenRouter 代理會轉址，請改填最終 HTTPS API 基底網址。
- 初次部署先關閉綠界收款。正式收款需明確設定 `TEXERE_ECPAY_ENV=production` 與正式特店資料。若指定回呼網址，請使用本站允許的 HTTPS 來源。確認回呼可從外部連入，依綠界流程驗證訂單通知、查單、入帳與對帳，測試環境的模擬付款不能證明正式收款已開通。
- 用正式站 SMTP 寄一封測試通知並確認管理員信箱可收到。使用密碼時僅啟用 STARTTLS 或 SSL 其中一種。若未配置 SMTP，請安排其他服務異常通知方式。
- 升級前確認備份可以還原，並保留建立索引及 SQLite WAL 所需的磁碟空間。`books.0039_published_card_index` 只新增索引，可保留於上一版程式回滾期間。部署失敗時先檢查服務狀態和遷移紀錄，避免用舊備份蓋掉新訂單。

## 背景工作與監測

綁定管理員驗證器後，最高權限管理員可於後台首頁查看站台狀態。一般 staff 仍只看到具備相應權限的摘要。詳見[帳號安全](ACCOUNT_SECURITY.md)與[成本風控](FINOPS.md)。

- `texere-jobs.timer` 每分鐘執行 `run_jobs`。每五分鐘產生一次彙總，保留 8 天。CPU、記憶體及磁碟為主機取樣，資料庫增減比較約一天前的主檔大小，另列 WAL。第 7 天留存以七天前註冊帳號為分母，計算今天有成功前台活動的比例。關閉活動紀錄會影響統計。
- 管理首頁每 15 秒更新短期數字。活躍會員及 P95 取單一網站程序最近五分鐘的前台請求，最多 10,000 筆。快取命中率為預設快取自網站程序啟動起的讀取統計，主動刪除不含自然到期。重啟會清除即時統計和等待票號，不會清除已入帳資料。
- `TEXERE_BACKGROUND_MAIL=1` 時，通知內容以 `DJANGO_SECRET_KEY` 衍生的專用金鑰加密存放，每輪至多寄送 30 封，成功即刪除。失敗後退避重試，最多五次。失敗達上限即清除內容，待寄資料最多保留 24 小時。SMTP 接受郵件後若工作程序突然中斷，逾時重試可能重複寄送。更換金鑰前請先清空佇列。緊急營運通知由監測指令直接寄出，不依賴待寄工作。
- `check_operations` 會在統計逾 15 分鐘未更新、磁碟使用達 90%、記憶體使用達 95%、WAL 達 256 MiB、通知逾 15 分鐘未寄出或重試耗盡時提醒。若尚無首筆統計，請確認 `texere-jobs.timer` 已啟動。備份、演練、背景通知與其他排程執行失敗會透過 `texere-alert@.service` 使用 SMTP 寄送工作名稱。整台 VM 離線需依靠站外監測。
- 如需補齊既有上傳封面的響應式圖片，請在低流量時執行 `sudo texere-manage cover_variants`。已存在的縮圖不會重建。

## 啟用與驗證順序

1. 先確認可取得近期完整備份、舊版程式及環境設定。依 [README 佈建說明](../README.md#部署)在 VM 重新執行 `deploy/setup-server.sh`，沿用原本的 `--public-ip`、`--repo`、`--deploy-user` 與 TLS 選項。這會安裝新版 hook、備份工具與 systemd 單元，並可能重啟執行中的網站。若正式綠界已啟用，新版上線後會開始對帳。
2. 部署已通過檢查的版本。VM 會在備份和遷移前執行 `check --deploy --fail-level WARNING` 與 `makemigrations --check --dry-run --noinput`，遷移後再執行 `migrate --check`。切換後需通過 `/healthz` 及首頁檢查。健康檢查失敗會嘗試切回上一版程式與靜態檔，已執行的資料庫遷移須另行評估還原。
3. 依下表檢查排程。若佈建時網站已在停機維護，請於完成資料轉移及新版本上線後，依佈建腳本輸出的命令手動啟動排程。之後才視需求開啟 GitHub 自動部署。

部署預設將 SQLite 及其 WAL 檔放在 `/srv/texere/shared/data`。若另設 `TEXERE_SQLITE_PATH`，請同時確認網站與排程服務的 `ReadWritePaths` 允許該資料夾，且 `texere` 服務帳號能讀寫。完整備份及演練由 root 執行，正式站的備份目錄維持私人權限。

| systemd 計時器 | VM 的本機時間 | 功能 |
| --- | --- | --- |
| `texere-reconcile.timer` | 每小時 00、15、30、45 分 | 補查正式綠界未結訂單 |
| `texere-operations.timer` | 每小時 05、20、35、50 分 | 先回收逾時 AI 預扣，再統計近 24 小時營運數字並提醒異常 |
| `texere-jobs.timer` | 每分鐘 20 秒 | 處理背景郵件與伺服器指標 |
| `texere-finops.timer` | 每小時 08、23、38、53 分 | 核對供應商成本與點數帳本 |
| `texere-restore-drill.timer` | 每週日 04:50 | 將最新每日完整備份解到私人暫存目錄並回讀 |
| `texere-offsite-drill.timer` | 每週三台北 05:30 | 下載最新 GCS 加密備份，執行獨立還原演練。未設定 bucket 時略過 |

```bash
timedatectl
systemctl list-timers 'texere-*'
sudo journalctl -u texere-reconcile.service -u texere-operations.service -u texere-restore-drill.service -u texere-offsite-drill.service --since today
sudo texere-manage check_operations --json
```

### 反向代理與外部驗證

標準單站 VM 在手動執行 `setup-server.sh` 時會重建 Texere 的 nginx 站台。日常 Git 推送不會改動 nginx。請在 `/etc/texere/texere.env` 中用一行 `DJANGO_ALLOWED_HOSTS` 逐一列出對外網域或 IPv4，以逗號分隔，不含通訊協定、埠號、萬用字元或前置點。`localhost` 與 `127.0.0.1` 僅供本機直接探測 Gunicorn。除了 HTTP 的 ACME 憑證驗證路徑，未列入的主機會收到 421。

修改主機清單或跨版本升級 nginx 後，請重新產生站台。已有自訂站台、網域憑證或共用 VM 時，先備份現有設定，使用以下指令預覽並手動合併需要的規則，保留自己的 TLS 路徑、站台名稱與預設站台設定。請勿直接複製 `nginx-texere.conf` 模板。

```bash
sudo python3 -I deploy/render-nginx.py /etc/texere/texere.env "$(nginx -v 2>&1)"
```

更新後執行 `sudo nginx -t`，成功後才重新載入 nginx。若有變更 Texere 環境變數，請同步重啟網站。執行 `sudo systemctl status texere nginx`，再從外部以實際 HTTPS 站址確認 `/healthz`、首頁、頭像與封面正常，並確認 AI 對話能逐段顯示。部署腳本的健康檢查直接連往 Gunicorn，沒有涵蓋外部 DNS、憑證或代理。

預設只壓縮靜態資源，上傳目錄只公開指定頭像與封面路徑的 WebP。若自訂儲存路徑或保留其他格式的舊圖片，請先核對公開檔案及規則。nginx 存取紀錄保留請求 ID、方法、狀態碼、回應大小和耗時，省略完整網址、查詢參數與來源頁。錯誤紀錄仍可能含敏感資訊，請限制檢視權限。

### 選配 GitHub 自動部署

CI 使用 Python 3.13 和 Node 22，執行 Ruff、Django 系統檢查、遷移一致性檢查、後端測試、原生 JavaScript 語法與 Node 測試、部署腳本語法檢查，以及 Playwright Chromium 煙霧測試。只有 `main` 的 push 工作通過整套檢查後，且已開啟部署開關，才會進入部署工作。Pull Request 不讀取部署憑證。

1. 保護 `main` 分支，要求 CI 通過才能合併。建立名稱為 `production` 的 GitHub Environment，限制可部署的分支為 `main`，並依需要設定核准人員。
2. 在 VM 為部署使用者配置專用 SSH 公鑰，限制這把金鑰的用途和可用範圍。部署使用者可觸發高權限部署，請勿沿用個人金鑰。先透過可信的 VM 主控台核對主機公鑰與指紋，再將經核對的完整 known_hosts 紀錄放入下表的機密設定。主機換鑰時重新核對，保留嚴格驗證。
3. 設定以下三個 **production environment secrets**。勿將私鑰、站台環境設定或綠界金鑰寫入儲存庫或一般變數。
4. 確認 VM bare repo 與 GitHub 的 `main` 具有相同歷史，並確認 VM 已安裝新版 `post-receive`。最後在 repository 的 Actions variables 設定 `TEXERE_DEPLOY_ENABLED=true`。移除變數或改為 `false` 可停止後續自動部署，CI 仍會執行。

| 機密名稱 | 值 |
| --- | --- |
| `TEXERE_DEPLOY_REMOTE` | 預設 SSH 連接埠的 `user@host:/absolute/path/to/texere.git` |
| `TEXERE_DEPLOY_KEY` | 供非互動式 SSH 使用的專用私鑰全文 |
| `TEXERE_SSH_KNOWN_HOSTS` | 符合上述 host 的已核對 OpenSSH known_hosts 紀錄 |

部署工作依序執行，僅允許一般快轉推送。Git 接收提交後即使 hook 部署失敗，推送仍可能顯示成功。CI 因此要求 hook 回報同一完整 SHA 的 `TEXERE_DEPLOYED`。缺少確認時先檢查 VM 現行版本與部署輸出。若 bare repo 已收到該提交，重推相同內容不會再觸發 hook。修正主機問題後，可在 VM 重新執行 `sudo texere-deploy <已檢查的完整提交 SHA>`，或提交修正後重新走 CI。

直接推送 VM 的 `main` 會執行主機端檢查，但不會等待 GitHub CI。要求所有正式版本都通過 CI 的站台，請限制誰能直接寫入 VM bare repo。

## 綠界自動對帳與異常處理

排程執行 `reconcile_payment_orders --scheduled --limit 25`。必須同時符合 `DJANGO_DEBUG=0`、`TEXERE_ECPAY_ENABLED=1`、`TEXERE_ECPAY_ENV=production`，並使用已通過設定檢查的正式特店及金鑰。停用金流、開發及測試環境皆略過。正式站拒絕模擬付款。

每輪範圍限目前特店、最近 72 小時、建立已滿 10 分鐘且最近 10 分鐘未查過的待付款或付款未完成訂單。共用網站節流與付款驗章、入帳流程，遇限流就停止。可先在受保護的 VM 終端機執行以下試跑，輸出含訂單編號，請勿公開。

```bash
sudo texere-manage reconcile_payment_orders --scheduled --limit 25 --dry-run
```

- **已付款待人工處理** 需要到後台付款訂單核對原因、綠界紀錄與禮包入帳紀錄，再依原有程序處理。排程不會再次入帳或自動退款。
- **待補查** 指符合特店與時間條件、建立逾 30 分鐘仍從未查詢的未結訂單。先查排程、限流、特店及網路狀況。
- **對帳異常批次** 指已記錄查詢失敗的排程批次。檢查 `texere-reconcile.service` 日誌。排程批次失敗會以非零狀態結束，綠界限流後的 30 分鐘內不再發查詢。

## 監測與通知

新版 `texere-operations.service` 在監測前執行逾時預扣回收。現有主機需要依佈建流程更新 unit 並執行 `systemctl daemon-reload` 才會採用新設定。可獨立預覽或處理，每次預設最多各 100 筆一般預扣和構想建議，`--limit` 接受 1 到 1000。

```sh
sudo texere-manage recover_credit_reservations --dry-run
sudo texere-manage recover_credit_reservations --limit 100
```

回收只退回逾時且仍待結算的預扣。沒有預扣收據的舊版呼叫無法安全推算退款金額，不會從 AI 日誌回補點數。若回收命令失敗，監測仍會執行，請檢查服務日誌及「逾時待退回」數字。單獨執行 `check_operations` 不會改動點數。

`/admin/` 的營運總覽依照每個模型原本的檢視權限列出統計。AI 呼叫統計限超級管理員。監測指令省略個人資料、提示詞、模型輸出及訂單明細，使用者仍須具主機管理權限。

```bash
sudo texere-manage check_operations
sudo texere-manage check_operations --hours 6 --json
sudo texere-manage check_operations --fail-on-alert
```

`--hours` 可設 1 到 168，預設 24。JSON 具有 `generated_at`、`hours`、`metrics` 與 `alerts`。預設只讀取資料。加入 `--fail-on-alert` 時，有告警會以非零狀態結束，供外部監控檢查。請另監看 systemd 單元的失敗與最後執行時間，以發現整台主機離線、無法開啟資料庫或備份中斷。

排程使用 `--notify --fail-on-alert`。在 `/etc/texere/texere.env` 設定 `DJANGO_ADMINS`（以逗號分隔的管理員信箱）、`TEXERE_EMAIL_HOST` 與現有 SMTP 參數，下一輪會寄送異常摘要。同類通知在成功寄出後抑制 6 小時，待人工處理的訂單件數增加則提早提醒。缺少信箱或郵件主機時只輸出到日誌。SMTP 寄送失敗不會建立已通知紀錄。

| 指標 | 觸發提醒的條件 |
| --- | --- |
| AI 失敗率與平均耗時 | 區間內成功加失敗滿 10 次，且失敗率至少 10% 或平均耗時至少 60 秒。進行中與中途斷線不納入分母 |
| AI 呼叫與點數 | 區間內有等待逾 30 分鐘的 AI 紀錄、實扣高於預扣，目前有會員點數為負，或一般預扣仍有逾時待退回項目 |
| 伺服器與 SQLite | 有 5xx、SQLITE_BUSY 或 SQLITE_LOCKED，或取得寫入權耗時達 100 ms 的交易累計至少 5 次 |
| 正式訂單 | 任何時間的已付款待人工處理、最近 72 小時內的待補查、或報表區間內的對帳異常批次 |

活躍會員和創作者依成功的網站與 API 活動去重。閱讀數為活動紀錄筆數，受讀取紀錄開關與短時間重複合併影響。AI 資料依已保存的呼叫紀錄計算，關閉紀錄或已清除時可能不完整。SQLite 等待值為請求送出回應前 `BEGIN IMMEDIATE` 的執行耗時，作為鎖等待的近似值。未保存的請求、背景排程與回應送出後的串流工作不在這項統計內。

## 備份加密與離線保存

在正式 VM 上更新 `deploy/setup-server.sh` 時會安裝 [age](https://github.com/FiloSottile/age)，首次產生 `/etc/texere/backup.agekey` 並在 root 專用的 `/etc/texere/deploy.conf` 設定 `TEXERE_BACKUP_IDENTITY`。重跑會沿用既有金鑰。若原本就有加密備份，請在佈建前先還原原私鑰。自訂路徑需用單行絕對路徑，不含空白或引號。私鑰須由 root 擁有，權限 0600 或 0400。請勿放在媒體、版控、網站環境檔、備份目錄或與封存檔相同的儲存空間。

**佈建後立即將私鑰在另一處離線保存。** 每次更換金鑰前也要保留舊金鑰，直至對應的所有備份到期。若整台 VM 遺失，沒有這把私鑰就無法解開異地備份。建議在隔離主機使用離線副本執行實際還原演練。排程演練讓網站主機上的 root 能解密，保護範圍僅涵蓋外流的備份檔。請另行保護 VM 管理權與離線金鑰。

遷移前的 SQLite 快照、每日與手動完整封存檔分別以 `.sqlite3.age` 與 `.zip.age` 儲存。完整性與加密回讀檢查都通過才會發布並輪替。指定輸出未帶 `.age` 時會自動補上。現有未加密的 SQLite／ZIP 檔案仍可還原，舊檔不會自動加密，請依保留期限另外管理。

```bash
sudo texere-backup --no-upload
sudo texere-backup --verify /private/path/to/site.zip.age
sudo texere-backup --restore /private/path/to/site.zip.age /private/path/to/new-directory
```

開發機可使用自己的測試金鑰。請勿讓開發專案存取正式 VM 私鑰。開發用 `backup_site` 在未設定 `TEXERE_BACKUP_IDENTITY` 時仍會建立普通 ZIP，正式站請使用 `sudo texere-backup`。

```bash
umask 077
age-keygen -o "$HOME/texere-dev.agekey"
export TEXERE_BACKUP_IDENTITY="$HOME/texere-dev.agekey"
python backend/manage.py backup_site
```

## 定期還原演練

每週演練讀取最新的每日完整 ZIP，要求檔案更新時間在 48 小時內。演練會實際解開資料庫及媒體、從磁碟回讀核對大小與 SHA-256、檢查 SQLite 完整性及外鍵、查詢會員、作品、章節與付款訂單資料表，並確認封面與頭像引用。缺少媒體會使演練失敗，原備份仍保留。請預留足夠的暫存空間容納解壓後的整站資料。

```bash
sudo texere-backup --drill
sudo texere-backup --drill /private/path/to/archive.zip.age
# 本機專案根目錄
python backend/manage.py backup_site --drill /private/path/to/archive.zip
```

指定檔案時可演練舊的完整 ZIP，不套用 48 小時限制。正常結束或檢查失敗都會清除演練用暫存目錄，不覆寫網站，也不啟動應用服務。實際切換網站時請依 [備份與還原](../README.md#備份與還原)執行。

### 下載異地副本演練

使用 Google Compute Engine 服務帳號與專用的私人 Cloud Storage bucket。在 `/etc/texere/deploy.conf` 指定 `TEXERE_BACKUP_BUCKET` 及選用的 `TEXERE_BACKUP_PREFIX`。上傳需要建立物件權限，回讀另需列表與讀取。請僅在此 bucket 授予 [Storage Object Creator 與 Storage Object Viewer](https://cloud.google.com/storage/docs/access-control/iam-roles) 或對應的最小權限，並核對 VM 的存取範圍。請在 bucket 另設保存週期與防刪除政策，本機輪替不會刪除異地副本。

```bash
sudo texere-backup
sudo texere-backup --drill-cloud
sudo systemctl status texere-offsite-drill.timer
sudo journalctl -u texere-offsite-drill.service --since "8 days ago"
```

下載演練不讀取本機清單。它從前綴內按 UTC 檔名挑選 48 小時內最新的 `db-*.zip.age`，鎖定該物件的版本再下載、解密與回讀。失敗時不會改用較舊的物件或本機副本。排程需在 `/var/tmp` 預留密文、解密的 ZIP 及完整解壓資料所需的空間。每日備份、本機及異地演練失敗會觸發 `texere-alert@` 通知，需另啟用站台告警郵件。既有 bucket 更新後請先確認首份加密備份已成功上傳，再執行異地演練。

## 站外 HTTPS 監測

請在**與正式站分開的另一台主機**部署，建議選擇不同故障區域及獨立 SMTP。網站 VM 的 `setup-server.sh` 不會安裝這個排程。只需要 Python 3.10 以上、系統 CA 憑證與 systemd。監控主機不需要站台 SSH、Django、備份或資料庫憑證。先執行一次無通知的外部驗收，也可在 CI 部署後使用同一指令。

```bash
python3 -I deploy/texere-monitor.py --check-only --origin https://stories.example.org
```

外部驗收限定 HTTPS。它會檢查憑證、`/healthz` 中的資料庫和快取狀態、首頁與該頁實際引用的版本化 CSS。會將樣式表內容摘要與網址版本核對，拒絕轉址或替代錯誤頁。連線逾時 8 秒，整次站台檢查上限 30 秒。憑證剩餘天數門檻預設 2 天，適合短效 IP 憑證，一般網域可改 14 天。首次安裝時從專案根目錄執行下列指令。升級時保留既有的 `/etc/texere-monitor.env`。

```bash
sudo install -D -m 644 deploy/texere-monitor.py /usr/local/lib/texere-monitor.py
sudo install -m 644 deploy/texere-monitor.{service,timer} /etc/systemd/system/
sudo test -e /etc/texere-monitor.env || sudo install -m 600 deploy/texere-monitor.env.example /etc/texere-monitor.env
sudoedit /etc/texere-monitor.env
sudo systemctl daemon-reload
sudo systemd-run --wait --collect --pipe -p EnvironmentFile=/etc/texere-monitor.env /usr/bin/python3 -I /usr/local/lib/texere-monitor.py --test-mail
sudo systemctl enable --now texere-monitor.timer
sudo systemctl start texere-monitor.service
sudo journalctl -u texere-monitor.service --since today
```

以實際站址及獨立 SMTP 憑證替換範例值，465 使用 SSL，其他埠使用 STARTTLS。上方 `--test-mail` 會寄出一封測試信，請確認收件。每 5 分鐘檢查一次，首度異常、異常內容變更、持續 6 小時、恢復時通知。通知失敗會於下一輪重試。退出碼 0 表示通過，1 表示站台或憑證告警，2 表示設定、寄信或狀態儲存異常。請同時監看另一台主機的計時器與寄信狀態。
