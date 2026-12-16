"""在暫存目錄執行正式版本切換流程，不接觸 systemd 或正在服務的版本。"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


class DeploymentRollbackTests(SimpleTestCase):
    def run_switch(self, *, restart_fails=False, healthy=True):
        script = (settings.PROJECT_ROOT / "deploy" / "texere-deploy").read_text()
        switch = script.split("# 4. ", 1)[1].split("# 5. ", 1)[0]
        switch = switch.split("\n", 1)[1]
        with tempfile.TemporaryDirectory(prefix="texere-deploy-test-") as directory:
            root = Path(directory)
            previous, release = root / "previous", root / "release"
            previous.mkdir()
            release.mkdir()
            (root / "current").symlink_to(previous)
            env_file = root / "site.env"
            env_file.write_text("DJANGO_ALLOWED_HOSTS=stories.example\n")
            environment = {
                **os.environ, "ROOT": str(root), "RELEASE": str(release),
                "ENV_FILE": str(env_file), "SERVICE": "texere-test",
                "APP_ADDR": "127.0.0.1:8000", "TEST_PYTHON": sys.executable,
                "FAIL_RESTART": str(int(restart_fails)),
                "HEALTH_CODE": "200" if healthy else "503",
            }
            # 替換外部服務及平台相依指令；symlink 的切換仍實際發生在暫存目錄。
            harness = r'''
set -Eeuo pipefail
step() { :; }
die() { printf '%s\n' "$*" >&2; exit 1; }
readlink() { "$TEST_PYTHON" -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$2"; }
mv() { "$TEST_PYTHON" -c 'import os,sys; os.replace(sys.argv[1], sys.argv[2])' "$2" "$3"; }
systemctl() {
  printf '%s\n' "$*" >> "$ROOT/restarts"
  if [[ ! -e $ROOT/restarted ]]; then
    touch "$ROOT/restarted"
    [[ $FAIL_RESTART == 0 ]]
  fi
}
curl() { printf '%s' "$HEALTH_CODE"; }
sleep() { :; }
journalctl() { :; }
'''
            result = subprocess.run(
                ["bash", "-c", harness + switch], env=environment,
                capture_output=True, text=True, timeout=10,
            )
            target = (root / "current").resolve().name
            restarts = (root / "restarts").read_text().splitlines()
            return result, target, restarts

    def test_failed_restart_restores_previous_release_and_restarts_it(self):
        result, target, restarts = self.run_switch(restart_fails=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target, "previous", result.stderr)
        self.assertEqual(restarts, ["restart texere-test"] * 2)

    def test_failed_health_check_restores_previous_release(self):
        result, target, restarts = self.run_switch(healthy=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target, "previous", result.stderr)
        self.assertEqual(restarts, ["restart texere-test"] * 2)

    def test_healthy_release_is_kept(self):
        result, target, restarts = self.run_switch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(target, "release")
        self.assertEqual(restarts, ["restart texere-test"])
