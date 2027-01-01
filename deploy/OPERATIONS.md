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

## 啟用與驗證順序

1. 先確認可取得近期完整備份、舊版程式及環境設定。依 [README 佈建說明](../README.md#部署)在 VM 重新執行 `deploy/setup-server.sh`，沿用原本的 `--public-ip`、`--repo`、`--deploy-user` 與 TLS 選項。這會安裝新版 hook、備份工具與 systemd 單元，並可能重啟執行中的網站。若正式綠界已啟用，新版上線後會開始對帳。
2. 部署已通過檢查的版本。VM 會在備份和遷移前執行 `check --deploy --fail-level WARNING` 與 `makemigrations --check --dry-run --noinput`，遷移後再執行 `migrate --check`。切換後需通過 `/healthz` 及首頁檢查。健康檢查失敗會嘗試切回上一版程式與靜態檔，已執行的資料庫遷移須另行評估還原。
3. 依下表檢查排程。若佈建時網站已在停機維護，請於完成資料轉移及新版本上線後，依佈建腳本輸出的命令手動啟動排程。之後才視需求開啟 GitHub 自動部署。

部署預設將 SQLite 及其 WAL 檔放在 `/srv/texere/shared/data`。若另設 `TEXERE_SQLITE_PATH`，請同時確認網站與排程服務的 `ReadWritePaths` 允許該資料夾，且 `texere` 服務帳號能讀寫。完整備份及演練由 root 執行，正式站的備份目錄維持私人權限。

| systemd 計時器 | VM 的本機時間 | 功能 |
| --- | --- | --- |
| `texere-reconcile.timer` | 每小時 00、15、30、45 分 | 補查正式綠界未結訂單 |
| `texere-operations.timer` | 每小時 05、20、35、50 分 | 先回收逾時 AI 預扣，再統計近 24 小時營運數字並提醒異常 |
| `texere-restore-drill.timer` | 每週日 04:50 | 將最新每日完整備份解到私人暫存目錄並回讀 |

```bash
timedatectl
systemctl list-timers 'texere-*'
sudo journalctl -u texere-reconcile.service -u texere-operations.service -u texere-restore-drill.service --since today
sudo texere-manage check_operations --json
```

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

## 定期還原演練

每週演練讀取最新的每日完整 ZIP，要求檔案更新時間在 48 小時內。演練會實際解開資料庫及媒體、從磁碟回讀核對大小與 SHA-256、檢查 SQLite 完整性及外鍵、查詢會員、作品、章節與付款訂單資料表，並確認封面與頭像引用。缺少媒體會使演練失敗，原備份仍保留。請預留足夠的暫存空間容納解壓後的整站資料。

```bash
sudo texere-backup --drill
sudo texere-backup --drill /private/path/to/archive.zip
# 本機專案根目錄
python backend/manage.py backup_site --drill /private/path/to/archive.zip
```

指定檔案時可演練舊的完整 ZIP，不套用 48 小時限制。正常結束或檢查失敗都會清除演練用暫存目錄，不覆寫網站，也不啟動應用服務。若有異地備份，請另外定期下載異地副本到私人目錄演練，驗證存取權限與下載流程。實際切換網站時請依 [備份與還原](../README.md#備份與還原)執行。
