import base64
from contextlib import ExitStack
from datetime import datetime, timedelta
import os
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid

from deploy import site_updater as updater
from deploy import site_domains
from deploy.test_domains import reachable


def fixture_port():
    # Probe the publishing daemon itself (it can run on a different host).
    for _ in range(10):
        port = 16000 + secrets.randbelow(16000)
        result = subprocess.run(["docker", "run", "--rm", "-p", f"127.0.0.1:{port}:8000",
                                 "--entrypoint", "/bin/true", "postgres:17-alpine"], capture_output=True)
        if result.returncode == 0:
            return port
    raise RuntimeError("No free Docker-published test port")


class ScheduleTests(unittest.TestCase):
    def test_late_start_and_duplicate_day(self):
        now = datetime(2026, 12, 3, 8, tzinfo=updater.BEIJING)
        state = {"schedule": updater.DEFAULT}
        self.assertTrue(updater.due(state, now))
        self.assertFalse(updater.due(state, now - timedelta(hours=5)))
        for values in ({"last_day": "2026-12-03"}, {"recovery": True}, {"schedule": {"mode": "off", "time": "04:00"}}):
            self.assertFalse(updater.due(dict(state, **values), now))

    def test_schedule_validation(self):
        for mode, hour in (("auto", "24:00"), ("notify", "12:60"), ("exec", "04:00")):
            with self.assertRaises(updater.Stopped):
                updater.validate_schedule({"mode": mode, "time": hour})


@unittest.skipUnless(os.environ.get("RUN_SITE_UPDATE_DOCKER_TESTS") == "1", "isolated Docker integration")
class DeploymentTests(unittest.TestCase):
    def test_upgrade_and_rollback(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="stupgrade") as tmp:
            temp = Path(tmp)
            project = temp / ("st" + uuid.uuid4().hex[:12])
            project.mkdir()
            def git(*args):
                return subprocess.check_output(["git", "-C", project, *args]).decode().strip()
            # Copy source only. Never read a developer's .env or database.
            for name in ("deploy", "training", "solvetrail"):
                shutil.copytree(root / name, project / name, ignore=shutil.ignore_patterns("__pycache__"))
            for name in ("manage.py", "requirements.txt", "compose.yaml", "Dockerfile", ".dockerignore", ".gitignore"):
                shutil.copy2(root / name, project / name)
            # Test fixture suppresses external calendar requests.
            path = project / "training/management/commands/sync_worker.py"
            path.write_text(path.read_text(encoding="utf-8").replace("                schedule_due()",
                            "                pass"), encoding="utf-8")
            git("init", "-b", "main")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "Local test")
            git("config", "core.autocrlf", "false")
            git("add", ".")
            git("commit", "-qm", "fixture baseline")
            (project / ".env").write_text(f"DJANGO_SECRET_KEY=fixture\nPOSTGRES_PASSWORD=fixture\n"
                f"SOLVETRAIL_PORT={fixture_port()}\n"
                f"SOLVETRAIL_CREDENTIAL_KEY={base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()}\n")
            home = temp / "host"
            home.mkdir()
            host = updater.Host(home)
            images = []
            with ExitStack() as stack:
                stack.enter_context(patch.object(updater, "REPOSITORY", str(project)))
                production_overlay = updater.Host.overlay
                def fixture_overlay(instance, revision):
                    overlay = production_overlay(instance, revision)
                    if "domain-proxy" in overlay["services"]:
                        overlay["services"]["domain-proxy"]["ports"] = ["127.0.0.1::443"]
                    return overlay
                stack.enter_context(patch.object(updater.Host, "overlay", fixture_overlay))
                original_config = site_domains.Domains.prepare_proxy
                def fixture_proxy(instance, rows):
                    return original_config(instance, rows).replace("admin localhost:2019", "admin localhost:2019\n local_certs")
                stack.enter_context(patch.object(site_domains.Domains, "prepare_proxy", fixture_proxy))
                try:
                    subprocess.run(["docker", "compose", "up", "-d", "db"], cwd=project, check=True)
                    host.install(project)
                    images.append(host.image(host.state["current"]))
                    host.compose("up", "-d", "--no-build")
                    host.baseline()
                    with patch.dict(host.settings, volume="different-volume"), self.assertRaisesRegex(updater.Stopped, "挂载"):
                        host.baseline()
                    host.verify_app()
                    self.assertEqual(host.check(), host.state["current"])
                    with patch.object(host, "check_ports"):
                        host.enable_domains("caddy")
                    manager = host.domains
                    name = "upgrade.example.test"
                    manager.request("add", {"name": name, "role": "independent", "revision": 0}, 1)
                    manager.advance()
                    def ca():
                        return host.compose("exec", "-T", "domain-proxy", "cat", "/data/caddy/pki/authorities/local/root.crt")
                    updater.wait_for(ca, 40, "fixture CA unavailable")
                    context = ssl.create_default_context(cadata=ca())
                    front = int(host.compose("port", "domain-proxy", "443").split(":")[-1])
                    stack.enter_context(patch.object(site_domains, "public_addresses", side_effect=lambda _: reachable("127.0.0.1", front)))
                    stack.enter_context(patch.object(site_domains.ssl, "create_default_context", return_value=context))
                    def ready():
                        manager.advance()
                        return manager.data["pending"]["stage"] == "confirm"
                    updater.wait_for(ready, 45, "candidate unavailable")
                    manager.request("confirm", {"name": name, "revision": manager.data["revision"]}, 1)
                    manager.advance()
                    self.assertEqual(site_domains.primary(manager.data["active"]), name)
                    def shell(code):
                        return host.compose("exec", "-T", "web", "python", "manage.py", "shell", "-c", code)
                    shell(SEED)
                    def commit(title):
                        (project / "fixture-version").write_text(title)
                        git("add", "fixture-version")
                        git("commit", "-qm", title)
                        sha = git("rev-parse", "HEAD")
                        images.append(host.image(sha))
                        return sha
                    target = commit("second")
                    host.publish(last_day="", schedule={"mode": "auto", "time": "00:00"})
                    host.tick()
                    self.assertEqual(host.state["current"], target)
                    manager.verify_active()
                    host.compose("restart", "web", "worker")
                    host.verify_app()
                    host.baseline()
                    shell(VERIFY)
                    with self.assertRaises(updater.Stopped):
                        host.upgrade(target)
                    commit("third")
                    latest = host.check()
                    with patch.object(host, "build", side_effect=updater.Stopped("fixture build")), self.assertRaisesRegex(updater.Stopped, "fixture build"):
                        host.upgrade(latest)
                    real_migrate = host.migrate
                    for sql, reason in (
                        ("ALTER TABLE training_record DROP COLUMN external_id", "training_record.external_id"),
                        ("UPDATE training_record SET verdict='WA'", "training_record"),
                        ("ALTER TABLE auth_user DROP CONSTRAINT solvetrail_admin_flags; "
                         "ALTER TABLE auth_user DISABLE TRIGGER USER; UPDATE auth_user SET is_staff=false", "auth_user"),
                    ):
                        def change_copy(command, *args):
                            self.assertFalse(args, "fixture changes must only run on the rehearsal database")
                            real_migrate(command)
                            command("exec", "-T", "db", "psql", "-v", "ON_ERROR_STOP=1",
                                    "-U", "solvetrail", "-c", sql)
                        with patch.object(host, "migrate", side_effect=change_copy), self.assertRaisesRegex(updater.Stopped, reason):
                            host.upgrade(latest)
                        self.assertFalse((host.control / "drain").exists())
                        shell(VERIFY)
                    def fail_live(command, *args):
                        if args:
                            raise updater.Stopped("fixture migration failure")
                        real_migrate(command)
                    with patch.object(host, "migrate", side_effect=fail_live), self.assertRaisesRegex(updater.Stopped, "fixture migration"):
                        host.upgrade(latest)
                    shell(VERIFY)
                    real_health = host.verify_app
                    def fail_new():
                        if updater.read(project / "compose.override.yaml") == host.overlay(latest):
                            raise updater.Stopped("fixture health failure")
                        real_health()
                    with patch.object(host, "verify_app", side_effect=fail_new), self.assertRaisesRegex(updater.Stopped, "fixture health"):
                        host.upgrade(latest)
                    host.baseline()
                    host.verify_app()
                    manager.verify_active()
                    shell(VERIFY)
                    host.publish(phase="switching")
                    updater.Host(home).recover_interruption()
                    self.assertTrue(updater.read(host.status)["recovery"])
                    recovered = updater.Host(home)
                    recovered.resume()
                    self.assertFalse(recovered.state["recovery"])
                    self.assertEqual(recovered.state["latest"], "")
                except Exception:
                    # All output here belongs to this generated fixture.
                    if host.log.exists():
                        print(host.log.read_text(encoding="utf-8", errors="replace")[-4500:])
                    raise
                finally:
                    subprocess.run(["docker", "compose", "down", "-v"], cwd=project, check=True)
                    for image in images:
                        subprocess.run(["docker", "image", "rm", image], capture_output=True)


SEED = """
from datetime import timedelta
from django.utils import timezone
from django.contrib.auth import get_user_model
from training.models import PlatformAccount, Problem, Record, SyncJob
from training.credentials import encrypt_session
u = get_user_model().objects.get(username='admin')
a = PlatformAccount.objects.create(owner=u, platform='luogu', handle='1', handle_key='1')
a.encrypted_session = encrypt_session(a, {'_uid':'1','__client_id':'fixture'})
a.save()
p = Problem.objects.create(platform='luogu', key='P1')
Record.objects.create(owner=u, account=a, problem=p, identity='fixture', verdict='AC')
SyncJob.objects.create(account=a, next_attempt_at=timezone.now()+timedelta(days=2))
"""
VERIFY = """
from django.contrib.auth import authenticate
from training.models import PlatformAccount, Record, SyncJob
from training.credentials import load_session
assert authenticate(username='admin', password='admin123')
assert Record.objects.filter(identity='fixture').count() == 1
assert SyncJob.objects.filter(status='queued').count() == 1
assert load_session(PlatformAccount.objects.get()).value('__client_id') == 'fixture'
"""
