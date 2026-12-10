from pathlib import Path
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TencentDeploymentTests(unittest.TestCase):
    def test_cos_backup_targets_the_running_container_without_compose_labels(self):
        bash = shutil.which('bash') or r'C:\Program Files\Git\bin\bash.exe'
        if not Path(bash).is_file():
            self.skipTest('Bash is unavailable')
        temporary_root = ROOT / '.test-tmp'
        temporary_root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=temporary_root) as folder:
            workspace = Path(folder).resolve()
            self.assertTrue(workspace.is_relative_to(temporary_root.resolve()))
            (workspace / 'deploy' / 'tencent').mkdir(parents=True)
            script = r'''
docker() {
  if [[ "$1" == exec ]]; then
    shift
    if [[ "$1" == -i ]]; then shift; fi
    [[ "$1" == review-app ]] || return 33
    if [[ "$2" == python ]]; then cat >/dev/null; printf 'database-snapshot'; fi
  elif [[ "$1" == cp ]]; then
    [[ "$2" == review-app:/app/data/* ]] || return 34
    mkdir -p "$3"
  else return 35; fi
}
coscli() {
  [[ "$1" == sync && -s "${2}/platform.db" && -e "${2}/uploads" && -e "${2}/account-encryption.key" && -e "${2}/knowledge" ]] || return 36
  printf 'BACKUP_OK\n'
}
mktemp() { command mktemp -d "${AUDIT_TEMP}/backup.XXXXXX"; }
export -f docker coscli mktemp
bash ''' + shlex.quote((ROOT / 'deploy/tencent/backup-to-cos.sh').as_posix())
            environment = dict(os.environ, MAPLE_APP_DIR=workspace.as_posix(), AUDIT_TEMP=workspace.as_posix(),
                               MAPLE_CONTAINER_NAME='review-app', MAPLE_COS_DESTINATION='cos://audit-fixture/')
            result = subprocess.run([bash, '-c', script], env=environment, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertIn(b'BACKUP_OK', result.stdout)

    def read(self, relative_path: str) -> str:
        return (ROOT / relative_path).read_text(encoding="utf-8")

    def test_caddy_serves_http_without_certificate_issuance(self):
        config = self.read("deploy/tencent/Caddyfile")
        self.assertIn(":80 {", config)
        self.assertNotIn("issuer acme", config)

    def test_compose_exposes_only_the_public_reverse_proxy(self):
        compose = self.read("deploy/tencent/compose.yml")
        self.assertIn("caddy:2.11.7-alpine", compose)
        self.assertIn('"8000:80"', compose)
        self.assertNotIn('"443:443"', compose)
        self.assertNotIn('"8000:8000"', compose)

    def test_deploy_normalizes_old_ip_configuration(self):
        script = self.read("deploy/tencent/deploy.sh")
        self.assertIn('value="${value#http://}"', script)
        self.assertIn('value="${value#https://}"', script)
        self.assertIn('upsert_env "MPT_COOKIE_SECURE" "0"', script)
        self.assertIn('http://127.0.0.1:8000/api/health', script)
        self.assertIn("openssl rand -base64 32", script)
        self.assertIn('DESMOS_API_KEY=%s', script)
        self.assertIn('for required_key in ARK_API_KEY DESMOS_API_KEY', script)

    def test_first_deploy_and_update_share_the_same_entrypoint(self):
        first = self.read("deploy/tencent/first-deploy-ip.sh")
        update = self.read("deploy/tencent/update.sh")
        self.assertIn('MAPLE_SITE_ADDRESS="${PUBLIC_IP}"', first)
        self.assertIn("deploy/tencent/deploy.sh", first)
        self.assertIn("</dev/tty", first)
        self.assertIn('export MAPLE_SKIP_GIT_SYNC=1', first)
        self.assertIn('git ls-remote "https://github.com/${REPO_SLUG}.git"', update)
        self.assertIn("codeload.github.com/${REPO_SLUG}/tar.gz/${COMMIT_SHA}", update)
        self.assertIn("依赖文件未变化，复用现有 Python 环境。", update)
        self.assertIn('docker rename "${CONTAINER_NAME}" "${OLD_CONTAINER}"', update)
        self.assertIn('docker exec "${CONTAINER_NAME}" cat /app/.github-commit', update)

    def test_documentation_describes_http(self):
        guide = self.read("docs/腾讯云部署.md")
        self.assertIn("http://公网IP:8000/", guide)
        self.assertIn("first-deploy-ip.sh", guide)
        self.assertNotIn("edge://net-internals", guide)


if __name__ == "__main__":
    unittest.main()
