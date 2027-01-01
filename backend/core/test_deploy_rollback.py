"""在暫存目錄執行部署腳本的取出與版本切換，不接觸 systemd 或正在服務的版本。"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


def script_step(number: int) -> str:
    """部署腳本裡「# 1. 」這種編號段落，到下一個編號為止。"""
    script = (settings.PROJECT_ROOT / "deploy" / "texere-deploy").read_text()
    return script.split(f"\n# {number}. ", 1)[1].split(f"\n# {number + 1}. ", 1)[0].split("\n", 1)[1]


class DeployGateTests(SimpleTestCase):
    def test_failed_nginx_validation_restores_previous_site_and_enabled_links(self):
        script = (settings.PROJECT_ROOT / "deploy/setup-server.sh").read_text()
        section = script[script.index("SITE=/etc/nginx/"):script.index("systemctl enable nginx")]
        section = section.replace("/etc/nginx/", "$ROOT/")
        with tempfile.TemporaryDirectory(prefix="texere-nginx-test-") as directory:
            root = Path(directory).resolve()
            available, enabled, new = root / "sites-available", root / "sites-enabled", root / "scratch"
            for folder in (available, enabled, new):
                folder.mkdir()
            for site in ("default", "texere"):
                (available / site).write_text("old")
                (enabled / site).symlink_to(available / site)
            (new / "texere").write_text("candidate")
            result = subprocess.run(["bash", "-c", r'''
set -eu
die() { echo "$*" >&2; exit 1; }
readlink() { command readlink "$2"; }
install() { cp "$NGINX_TMP/texere" "$SITE"; }
nginx() { [[ "$1" == "-t" && $(cat "$SITE") == candidate ]] || exit 2; return 1; }
''' + section], env={"PATH": os.environ["PATH"], "ROOT": str(root), "NGINX_TMP": str(new)},
                capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("已還原", result.stderr)
            for site in ("default", "texere"):
                self.assertEqual((enabled / site).readlink(), available / site)
                self.assertEqual((available / site).read_text(), "old")

    def test_optional_hook_checks_each_pushed_commit_once_and_propagates_errors(self):
        with tempfile.TemporaryDirectory(prefix="texere-hook-test-") as directory:
            project = Path(directory)
            (project / ".githooks").mkdir()
            (project / "deploy").mkdir()
            hook = settings.PROJECT_ROOT / ".githooks/pre-push"
            (project / ".githooks/pre-push").write_bytes(hook.read_bytes())
            (project / "deploy/checks").write_text(r'''
set -eu
[[ ! -e "$1/.env" && ! -e "$1/data" && $(cat "$1/fixture") == staged ]]
echo snapshot-checked
exit "$CHECK_STATUS"
''')
            env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            setup = subprocess.run(["bash", "-c", r'''
set -eu
git init -q
mkdir data
touch .env data/ignored
echo staged >fixture
git add -f .env data/ignored fixture
git -c user.name=test -c user.email=test@example.invalid commit -q -m fixture
echo unstaged >fixture
git rev-parse HEAD
'''], cwd=project, env=env, capture_output=True, text=True, timeout=10, check=True)
            sha = setup.stdout.strip()
            zeros = "0" * 40
            refs = f"(delete) {zeros} refs/heads/old {sha}\n"
            refs += "".join(f"HEAD {sha} refs/heads/{ref} {zeros}\n" for ref in ("main", "preview"))
            for status in ("0", "7"):
                result = subprocess.run(
                    ["bash", ".githooks/pre-push"], input=refs, cwd=project, env={**env, "CHECK_STATUS": status},
                    text=True, capture_output=True, timeout=10,
                )
                self.assertEqual(result.returncode, int(status), result.stderr)
                self.assertEqual(result.stdout.count("snapshot-checked"), 1)

    def test_post_receive_only_confirms_successful_main_deployment(self):
        hook = (settings.PROJECT_ROOT / "deploy/post-receive").read_text()
        sha = "a" * 40
        for status, branch, new, success in (
            (0, "main", sha, True), (1, "main", sha, False),
            (0, "feature", sha, False), (0, "main", "0" * 40, False),
        ):
            with self.subTest(status=status, branch=branch, new=new):
                result = subprocess.run(
                    ["bash", "-c", f"sudo() {{ return {status}; }}\n" + hook],
                    input=f"{'b' * 40} {new} refs/heads/{branch}\n",
                    text=True, capture_output=True, timeout=5,
                )
                self.assertEqual(f"TEXERE_DEPLOYED={new}" in result.stdout, success)

    def test_deploy_gate_rejects_unsafe_settings_or_missing_migrations_before_backup(self):
        for command in ("check", "makemigrations"):
            with self.subTest(command=command):
                gate = script_step(2).split('step "部署前檢查', 1)[1].split("\n", 1)[1]
                harness = 'set -e\nmanage() { echo "$*"; [[ "$2" != "$FAIL_ON" ]]; }\n'
                result = subprocess.run(
                    ["bash", "-c", harness + gate], env={**os.environ, "FAIL_ON": command},
                    text=True, capture_output=True, timeout=5,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("check --deploy --fail-level WARNING", result.stdout)
                self.assertEqual("makemigrations --check --dry-run" in result.stdout, command == "makemigrations")


class ReleaseCheckoutTests(SimpleTestCase):
    def test_extracted_files_look_newer_than_the_previous_deployment(self):
        """collectstatic 只複製比上次收集更新的檔案；沿用提交時間的話，較早提交的修改會被當成沒變而略過。"""
        with tempfile.TemporaryDirectory(prefix="texere-deploy-test-") as directory:
            root = Path(directory)
            source, release, data = root / "source", root / "releases" / "new", root / "shared-data"
            for name in ("frontend/static/js/app.js", "backend/requirements-deploy.txt", "data/secret.txt", ".env"):
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                (source / name).write_text("內容")
            data.mkdir()
            # 從 git hook 或 rebase --exec 跑測試時，環境裡的 GIT_DIR、GIT_INDEX_FILE 指向真正的儲存庫；
            # 不拿掉的話，下面的 git add 與 commit 會寫進去。
            inherited = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
            environment = {
                **inherited, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z",
                "SOURCE": str(source), "RELEASE": str(release), "DATA": str(data),
            }
            started = time.time()
            result = subprocess.run(["bash", "-c", r'''
set -Eeuo pipefail
die() { printf '%s\n' "$*" >&2; exit 1; }
cd "$SOURCE"
git init -q
git add -A
git -c user.name=test -c user.email=test@example.invalid commit -q -m "很久以前的提交"
GIT=(git --git-dir="$SOURCE/.git")
SHA=$("${GIT[@]}" rev-parse HEAD)
''' + script_step(1)], env=environment, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertGreaterEqual((release / "frontend/static/js/app.js").stat().st_mtime, int(started))
            self.assertEqual((release / "data").resolve(), data.resolve())   # 伺服器自己的資料不從 git 取出
            self.assertFalse((release / ".env").exists())


class DeploymentRollbackTests(SimpleTestCase):
    PREVIOUS, RELEASE = "20260101T000000Z-abc1234", "20260102T000000Z-def5678"
    # 靜態檔的內容與時間：時間也要換回，下一次部署的檔案才一定比較新。
    OLD, NEW = ("上一版", 1_767_225_600), ("新版", 1_767_312_000)
    # 共用資料夾裡的靜態檔，各自在版本目錄的哪裡；Django 後台的那一份在虛擬環境裡。
    STATIC = {
        "js/app.js": "frontend/static/js/app.js",
        "admin/css/base.css": ".venv/lib/python3.13/site-packages/django/contrib/admin/static/admin/css/base.css",
    }

    def write(self, path, version):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(version[0])
        os.utime(path, (version[1], version[1]))

    def run_switch(self, *, restart_fails=False, healthy=True, previous_static=True, first=False):
        """回傳執行結果、current 指向的版本、重啟紀錄，以及共用靜態檔最後是哪一版的內容與時間。"""
        switch = script_step(4)
        with tempfile.TemporaryDirectory(prefix="texere-deploy-test-") as directory:
            root = Path(directory)
            previous, release = root / self.PREVIOUS, root / self.RELEASE
            release.mkdir()
            if not first:
                previous.mkdir()
                (root / "current").symlink_to(previous)
            shared = [root / "shared/data/staticfiles" / name for name in self.STATIC]
            for collected, source in zip(shared, self.STATIC.values()):
                self.write(collected, self.NEW)
                if previous_static and not first:
                    self.write(previous / source, self.OLD)
            env_file = root / "site.env"
            env_file.write_text("DJANGO_ALLOWED_HOSTS=stories.example\n")
            environment = {
                **os.environ, "ROOT": str(root), "RELEASE": str(release),
                "ENV_FILE": str(env_file), "SERVICE": "texere-test",
                "DATA": str(root / "shared/data"), "APP_USER": "texere-test",
                "APP_ADDR": "127.0.0.1:8000", "TEST_PYTHON": sys.executable,
                "FAIL_RESTART": str(int(restart_fails)),
                "HEALTH_CODE": "200" if healthy else "503",
            }
            # 替換外部服務及平台相依指令；symlink 的切換仍實際發生在暫存目錄。
            harness = r'''
set -Eeuo pipefail
step() { :; }
die() { printf '%s\n' "$*" >&2; exit 1; }
readlink() {
  "$TEST_PYTHON" -c 'import os, sys
path = os.path.realpath(sys.argv[2])
sys.exit(1) if sys.argv[1] == "-e" and not os.path.exists(path) else print(path)' "$1" "$2"
}
mv() { "$TEST_PYTHON" -c 'import os,sys; os.replace(sys.argv[1], sys.argv[2])' "$2" "$3"; }
systemctl() {
  printf '%s\n' "$*" >> "$ROOT/restarts"
  if [[ ! -e $ROOT/restarted ]]; then
    touch "$ROOT/restarted"
    [[ $FAIL_RESTART == 0 ]]
  fi
}
curl() {
  printf '%s\n' "${!#}" >> "$ROOT/requests"
  printf '%s' "$HEALTH_CODE"
}
sleep() { :; }
journalctl() { :; }
runuser() { shift 3; "$@"; }
'''
            result = subprocess.run(
                ["bash", "-c", harness + switch], env=environment,
                capture_output=True, text=True, timeout=10,
            )
            target = (root / "current").resolve().name
            restarts = (root / "restarts").read_text().splitlines()
            if result.returncode == 0:
                self.assertEqual((root / "requests").read_text().splitlines(), [
                    "http://127.0.0.1:8000/healthz", "http://127.0.0.1:8000/",
                ])
            return result, target, restarts, {(path.read_text(), int(path.stat().st_mtime)) for path in shared}

    def test_failed_restart_restores_previous_release_and_restarts_it(self):
        result, target, restarts, static = self.run_switch(restart_fails=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target, self.PREVIOUS, result.stderr)
        self.assertEqual(restarts, ["restart texere-test"] * 2)
        self.assertEqual(static, {self.OLD})   # 頁面切回去了，CSS 與 JavaScript 也要是同一版

    def test_failed_health_check_restores_previous_release(self):
        result, target, restarts, static = self.run_switch(healthy=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target, self.PREVIOUS, result.stderr)
        self.assertEqual(restarts, ["restart texere-test"] * 2)
        self.assertEqual(static, {self.OLD})
        self.assertNotIn("靜態檔沒有換回", result.stderr)

    def test_static_files_that_cannot_be_restored_do_not_stop_the_rollback(self):
        result, target, restarts, static = self.run_switch(healthy=False, previous_static=False)
        self.assertEqual((target, static), (self.PREVIOUS, {self.NEW}))
        self.assertEqual(restarts, ["restart texere-test"] * 2)
        # 不帶提交的 texere-deploy 會再部署一次剛失敗的 main，提示要指明是哪一版。
        self.assertIn("靜態檔沒有換回上一版，請執行 sudo texere-deploy abc1234。", result.stderr)

    def test_a_failed_first_deployment_has_nothing_to_go_back_to(self):
        """這時 current 還不存在；把它當成上一版的話，連結會指向自己，連管理指令都不能用。"""
        result, target, restarts, _ = self.run_switch(healthy=False, first=True)
        self.assertIn("沒有上一版可以切回", result.stderr)
        self.assertEqual((target, restarts), (self.RELEASE, ["restart texere-test"]))

    def test_healthy_release_is_kept(self):
        result, target, restarts, static = self.run_switch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((target, static), (self.RELEASE, {self.NEW}))
        self.assertEqual(restarts, ["restart texere-test"])
