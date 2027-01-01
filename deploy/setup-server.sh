#!/usr/bin/env bash
# 一次性佈建 Ubuntu VM：SQLite、nginx、服務帳號、目錄、環境變數、systemd、推送部署 hook 與 IP 憑證。
# 可以重複執行；既有的 /etc/texere/texere.env、資料庫與憑證都不會被覆寫。
# 用法見 README〈部署〉：
#   sudo deploy/setup-server.sh --public-ip 203.0.113.10 \
#     --repo /home/USER/repos/texere.git --deploy-user USER
set -Eeuo pipefail

usage() {
  echo "用法：sudo $0 --public-ip IPv4 --repo /path/to/texere.git --deploy-user USER [--skip-tls]"
}
step() { printf '\n==> %s\n' "$*"; }
die() { printf '!!! %s\n' "$*" >&2; exit 1; }

PUBLIC_IP="" REPO="" DEPLOY_USER="" SKIP_TLS=0
while (($#)); do
  case $1 in
    --public-ip) PUBLIC_IP=${2:-}; shift 2 ;;
    --repo) REPO=${2:-}; shift 2 ;;
    --deploy-user) DEPLOY_USER=${2:-}; shift 2 ;;
    --skip-tls) SKIP_TLS=1; shift ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
[[ -n $PUBLIC_IP && -n $REPO && -n $DEPLOY_USER ]] || { usage >&2; exit 2; }
[[ $EUID -eq 0 ]] || die "請用 sudo 執行。"
[[ $PUBLIC_IP =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "--public-ip 目前只支援 IPv4。"
id "$DEPLOY_USER" >/dev/null 2>&1 || die "找不到帳號 $DEPLOY_USER。"
[[ -f $REPO/HEAD && -d $REPO/objects ]] || die "$REPO 不是 bare repo。"

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=/srv/texere
APP_USER=texere
ENV_FILE=/etc/texere/texere.env
TLS=/etc/texere/tls
WEBROOT=/var/www/letsencrypt
export DEBIAN_FRONTEND=noninteractive

# 先檢查舊站，避免在資料移轉前換掉正式環境的備份、部署指令或服務設定。
if [[ -e $ENV_FILE ]]; then
  python3 -I "$HERE/texere-sqlite.py" "$ROOT" "$ENV_FILE" >/dev/null
elif [[ -e $ROOT/current || -L $ROOT/current ]]; then
  die "已有上線版本但缺少 $ENV_FILE，請先還原設定。"
fi

step "安裝系統套件"
apt-get update -q
apt-get install -y -q age sqlite3 nginx python3-venv git curl openssl snapd >/dev/null

step "確認 swap（e2-micro 只有約 1GB 記憶體，安裝套件時需要緩衝）"
if ! swapon --show --noheadings | grep -q .; then
  if [[ ! -f /swapfile ]]; then
    fallocate -l 1G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile >/dev/null
  fi
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
fi
swapon --show

step "建立服務帳號與目錄"
id "$APP_USER" >/dev/null 2>&1 ||
  useradd --system --user-group --home-dir "$ROOT" --no-create-home --shell /usr/sbin/nologin "$APP_USER"
install -d -o root -g root -m 755 "$ROOT" "$ROOT/releases" "$ROOT/venvs" "$ROOT/shared"
# 711：nginx（www-data）可以穿過去讀 staticfiles 與 media，但列不出目錄。
install -d -o "$APP_USER" -g "$APP_USER" -m 711 "$ROOT/shared/data"
install -d -o root -g root -m 700 "$ROOT/shared/backups" "$ROOT/shared/backups/daily"
install -d -o root -g "$APP_USER" -m 750 /etc/texere
install -d -o root -g root -m 700 "$TLS"
install -d -o root -g root -m 755 "$WEBROOT"

step "環境變數 $ENV_FILE"
if [[ -f $ENV_FILE ]]; then
  echo "已存在，保留原內容。"
else
  SECRET=$(python3 -c 'import secrets; print(secrets.token_urlsafe(64))')
  umask 027
  cat >"$ENV_FILE" <<EOF
# 由 deploy/setup-server.sh 產生；變數說明見 deploy/texere.env.example。
DJANGO_DEBUG=0
DJANGO_SECRET_KEY=$SECRET
DJANGO_ALLOWED_HOSTS=$PUBLIC_IP
DJANGO_CSRF_TRUSTED_ORIGINS=https://$PUBLIC_IP
DJANGO_TRUST_X_FORWARDED_PROTO=1
TEXERE_SQLITE_PATH=$ROOT/shared/data/db.sqlite3
TEXERE_TRUST_PROXY_HEADERS=1
TEXERE_SEO_INDEXING_ENABLED=0
EOF
  umask 022
  chown root:"$APP_USER" "$ENV_FILE"
  chmod 640 "$ENV_FILE"
  echo "已建立，DJANGO_SECRET_KEY 為新產生的隨機值。"
fi

# 先驗證主機清單再更新服務。只在手動佈建時產生，日常推送部署不碰 nginx。
NGINX_TMP=$(mktemp -d)
trap 'rm -rf "$NGINX_TMP"' EXIT
python3 -I "$HERE/render-nginx.py" "$ENV_FILE" "$(nginx -v 2>&1)" >"$NGINX_TMP/texere"

# 重跑佈建時保留管理者設定的備份位置、保留份數與異地備份。
touch /etc/texere/deploy.conf
sed -i '/^TEXERE_REPO=/d' /etc/texere/deploy.conf
[[ -z $(tail -c 1 /etc/texere/deploy.conf) ]] || echo >>/etc/texere/deploy.conf
printf 'TEXERE_REPO=%q\n' "$REPO" >>/etc/texere/deploy.conf
chmod 600 /etc/texere/deploy.conf

step "確認備份加密金鑰"
if ! grep -Eq '^[[:space:]]*(export[[:space:]]+)?TEXERE_BACKUP_IDENTITY=' /etc/texere/deploy.conf; then
  KEY=/etc/texere/backup.agekey
  if [[ ! -e $KEY && ! -L $KEY ]]; then
    if find "$ROOT/shared/backups" -name '*.age' -print -quit | grep -q .; then
      die "已有加密備份。請先還原原本的備份金鑰並設定 TEXERE_BACKUP_IDENTITY。"
    fi
    (umask 077; age-keygen -o "$KEY" 2>/dev/null) || die "無法建立備份金鑰。"
    chmod 600 "$KEY"
  fi
  printf 'TEXERE_BACKUP_IDENTITY=%s\n' "$KEY" >> /etc/texere/deploy.conf
fi
KEY=$(sed -nE 's/^[[:space:]]*(export[[:space:]]+)?TEXERE_BACKUP_IDENTITY=(.*)$/\2/p' /etc/texere/deploy.conf)
[[ $KEY == /* && -f $KEY && ! -L $KEY && $(stat -c %u "$KEY") == 0 && $(stat -c %a "$KEY") =~ ^[46]00$ ]] ||
  die "請於 /etc/texere/deploy.conf 明列一組 root 專用的 TEXERE_BACKUP_IDENTITY 絕對路徑，不含引號。"
age-keygen -y "$KEY" >/dev/null 2>&1 || die "請確認備份 age 私鑰有效。"
echo "請將 $KEY 私下離線備存，請勿與備份檔放在同一處。遺失金鑰無法還原加密備份。"

step "安裝部署指令"
install -o root -g root -m 644 "$HERE/texere-sqlite.py" /usr/local/sbin/texere-sqlite.py
install -o root -g root -m 755 "$HERE/texere-deploy" /usr/local/sbin/texere-deploy
install -o root -g root -m 755 "$HERE/texere-manage" /usr/local/bin/texere-manage
install -o root -g root -m 755 "$HERE/texere-backup" /usr/local/sbin/texere-backup
SUDOERS=$(mktemp)
echo "$DEPLOY_USER ALL=(root) NOPASSWD: /usr/local/sbin/texere-deploy" >"$SUDOERS"
visudo -cqf "$SUDOERS" || die "sudoers 設定檢查失敗。"
install -o root -g root -m 440 "$SUDOERS" /etc/sudoers.d/texere-deploy
rm -f "$SUDOERS"

step "安裝推送部署 hook，並把 bare repo 的預設分支設為 main"
DEPLOY_GROUP=$(id -gn "$DEPLOY_USER")
install -o "$DEPLOY_USER" -g "$DEPLOY_GROUP" -m 755 "$HERE/post-receive" "$REPO/hooks/post-receive"
if git -c "safe.directory=$REPO" --git-dir="$REPO" show-ref --verify --quiet refs/heads/main; then
  runuser -u "$DEPLOY_USER" -- git --git-dir="$REPO" symbolic-ref HEAD refs/heads/main
fi

step "安裝 systemd 單元"
install -o root -g root -m 644 "$HERE/texere.service" /etc/systemd/system/texere.service
install -o root -g root -m 644 "$HERE/texere-alert@.service" /etc/systemd/system/texere-alert@.service
install -o root -g root -m 644 "$HERE/texere-purge-ai-logs.service" /etc/systemd/system/texere-purge-ai-logs.service
install -o root -g root -m 644 "$HERE/texere-purge-ai-logs.timer" /etc/systemd/system/texere-purge-ai-logs.timer
install -o root -g root -m 644 "$HERE/texere-backup.service" /etc/systemd/system/texere-backup.service
install -o root -g root -m 644 "$HERE/texere-backup.timer" /etc/systemd/system/texere-backup.timer
install -o root -g root -m 644 "$HERE/texere-digest.service" /etc/systemd/system/texere-digest.service
install -o root -g root -m 644 "$HERE/texere-digest.timer" /etc/systemd/system/texere-digest.timer
install -o root -g root -m 644 "$HERE/texere-publish-scheduled.service" /etc/systemd/system/texere-publish-scheduled.service
install -o root -g root -m 644 "$HERE/texere-publish-scheduled.timer" /etc/systemd/system/texere-publish-scheduled.timer
for unit in texere-{operations,reconcile,restore-drill,offsite-drill,jobs,finops}.{service,timer}; do
  install -o root -g root -m 644 "$HERE/$unit" "/etc/systemd/system/$unit"
done
TIMERS=(texere-{purge-ai-logs,backup,digest,publish-scheduled,operations,reconcile,restore-drill,offsite-drill,jobs,finops}.timer)
systemctl daemon-reload
systemctl enable texere.service "${TIMERS[@]}"
# 移轉資料時舊版可能還在 current。若維護中已停機，保留排程的停用狀態。
if systemctl is-active --quiet texere.service; then
  systemctl restart texere.service
fi
if [[ ! -e $ROOT/current ]] || systemctl is-active --quiet texere.service; then
  systemctl start "${TIMERS[@]}"
else
  echo "服務目前已停止。新版本上線後請執行 sudo systemctl start ${TIMERS[*]}"
fi

step "設定 nginx"
if [[ ! -e $TLS/fullchain.pem ]]; then
  # 先用自簽憑證讓 HTTPS 區塊能啟動，取得正式憑證後再換掉。
  openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=texere-placeholder" \
    -keyout "$TLS/placeholder-privkey.pem" -out "$TLS/placeholder-fullchain.pem" 2>/dev/null
  chmod 600 "$TLS/placeholder-privkey.pem"
  ln -sfn "$TLS/placeholder-fullchain.pem" "$TLS/fullchain.pem"
  ln -sfn "$TLS/placeholder-privkey.pem" "$TLS/privkey.pem"
fi
SITE=/etc/nginx/sites-available/texere
ENABLED=/etc/nginx/sites-enabled/texere
DEFAULT_SITE=/etc/nginx/sites-enabled/default
# 標準安裝使用單一 default_server。遇到非預設的站台或連結先停止，避免改到其他網站。
if [[ -e $DEFAULT_SITE || -L $DEFAULT_SITE ]]; then
  [[ -L $DEFAULT_SITE && $(readlink -f "$DEFAULT_SITE") == /etc/nginx/sites-available/default ]] ||
    die "請先確認自訂 nginx 預設站台 $DEFAULT_SITE，再手動整合 Texere。"
  cp -a "$DEFAULT_SITE" "$NGINX_TMP/default"
fi
if [[ -e $ENABLED || -L $ENABLED ]]; then
  [[ -L $ENABLED && $(readlink -f "$ENABLED") == "$SITE" ]] ||
    die "請先確認自訂 nginx 站台 $ENABLED，再手動整合 Texere。"
  cp -a "$ENABLED" "$NGINX_TMP/enabled"
fi
[[ ! -L $SITE ]] || die "請先確認自訂 nginx 設定連結 $SITE，再手動整合 Texere。"
if [[ -f $SITE ]]; then
  cp -a "$SITE" "$NGINX_TMP/previous"
fi
install -o root -g root -m 644 "$NGINX_TMP/texere" "$SITE"
ln -sfn "$SITE" "$ENABLED"
rm -f "$DEFAULT_SITE"
if ! nginx -t; then
  rm -f "$SITE" "$ENABLED"
  if [[ -f $NGINX_TMP/previous ]]; then cp -a "$NGINX_TMP/previous" "$SITE"; fi
  if [[ -L $NGINX_TMP/enabled ]]; then cp -a "$NGINX_TMP/enabled" "$ENABLED"; fi
  if [[ -L $NGINX_TMP/default ]]; then cp -a "$NGINX_TMP/default" "$DEFAULT_SITE"; fi
  die "nginx 設定檢查失敗，已還原原有的站台設定。"
fi
systemctl enable nginx
systemctl reload-or-restart nginx

if ((SKIP_TLS)); then
  step "略過 Let's Encrypt（--skip-tls），目前使用自簽憑證。"
else
  step "Let's Encrypt IP 憑證（6 天效期，Certbot 每天兩次自動續期）"
  # IP 憑證需要 Certbot 5.4 以上的 webroot 支援，Ubuntu apt 版本太舊，改用 snap。
  if [[ ! -x /snap/bin/certbot ]]; then
    snap install --classic certbot
  fi
  CERTBOT=/snap/bin/certbot
  LIVE=/etc/letsencrypt/live/$PUBLIC_IP
  if [[ ! -f $LIVE/fullchain.pem ]]; then
    "$CERTBOT" certonly --non-interactive --agree-tos --register-unsafely-without-email \
      --preferred-profile shortlived --webroot --webroot-path "$WEBROOT" \
      --ip-address "$PUBLIC_IP" --deploy-hook "systemctl reload nginx"
  fi
  ln -sfn "$LIVE/fullchain.pem" "$TLS/fullchain.pem"
  ln -sfn "$LIVE/privkey.pem" "$TLS/privkey.pem"
  nginx -t
  systemctl reload nginx
  systemctl list-timers snap.certbot.renew.timer --no-pager || true
fi

step "佈建完成。下一步：sudo texere-deploy 部署 main，之後推送 main 就會自動部署。"
