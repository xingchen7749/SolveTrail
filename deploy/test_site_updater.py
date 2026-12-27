import base64
from datetime import datetime, timedelta
from io import BytesIO
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid

from deploy import site_updater as updater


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

    def test_legacy_domain_installation_requires_manual_transition(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            config = home / "installation.json"
            for mode in ("caddy", "external"):
                with self.subTest(mode=mode):
                    updater.write(config, {"domain_mode": mode})
                    before = config.read_bytes()
                    with self.assertRaisesRegex(updater.Stopped, "普通反向代理"):
                        updater.Host(home)
                    self.assertEqual(config.read_bytes(), before)
                    self.assertEqual(list(home.iterdir()), [config])

    def test_history_uses_beijing_completion_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = updater.Host(Path(tmp))
            host.control.mkdir()
            host.state = {"current": "old"}
            instant = datetime.fromisoformat("2026-12-04T16:01:02+00:00")
            with patch.object(updater, "datetime") as clock:
                clock.now.side_effect = lambda zone: instant.astimezone(zone)
                host.record_version("new")
            self.assertEqual(updater.read(host.status)["history"], [
                {"revision": "new", "installed_at": "2026-12-05 00:01:02"},
                {"revision": "old", "installed_at": None},
            ])

    def test_check_records_independent_routes_before_upgrade_validation(self):
        revision = "a" * 40
        for git_ok, api, ancestor in (
            (True, revision, True), (True, "invalid", True), (True, None, True),
            (False, revision, True), (False, None, True), (True, revision, False),
        ):
            with self.subTest(git=git_ok, api=api, ancestor=ancestor), tempfile.TemporaryDirectory() as tmp:
                host = updater.Host(Path(tmp))
                host.control.mkdir()
                host.state = {"current": "b" * 40, "latest": "c" * 40}
                response = BytesIO(updater.json.dumps({"sha": api}).encode())
                response.status = 200
                with patch.object(host, "fetch", return_value=revision,
                                  side_effect=None if git_ok else updater.Stopped()), patch.object(
                        updater, "urlopen", return_value=response, side_effect=None if api else TimeoutError()
                ) as request, patch.object(host, "git", side_effect=None if ancestor else updater.Stopped()):
                    if git_ok and ancestor:
                        self.assertEqual(host.check(), revision)
                    else:
                        with self.assertRaises(updater.Stopped):
                            host.check()
                self.assertEqual(request.call_args.kwargs["timeout"], 25)
                state = updater.read(host.status)
                self.assertEqual(state["latest"], revision if git_ok and ancestor else "")
                self.assertTrue(state["checked"])
                self.assertIn("无法判断是否可更新" if not git_ok else
                              ("发现可升级版本" if ancestor else "版本已分叉"), state["message"])
                for route, ok in zip(state["routes"], (git_ok, api == revision), strict=True):
                    self.assertEqual(route["ok"], ok)
                    self.assertEqual("seconds" in route, ok)
                    if ok:
                        self.assertGreaterEqual(route["seconds"], 0)

    def test_schedule_validation(self):
        for mode, hour in (("auto", "24:00"), ("notify", "12:60"), ("exec", "04:00")):
            with self.assertRaises(updater.Stopped):
                updater.validate_schedule({"mode": mode, "time": hour})

    def test_android_on_same_schedule_even_with_unchanged_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = updater.Host(Path(tmp))
            host.control.mkdir()
            sha = "a" * 40
            host.state = {"current": sha}
            for mode in ("auto", "notify", "off"):
                host.publish(last_day="", schedule={"mode": mode, "time": "00:00"})
                with patch.object(host, "sync_android") as sync, patch.object(host, "fetch", return_value=sha), \
                        patch.object(host, "git"), patch.object(host, "api_revision", return_value=sha), \
                        patch.object(host, "upgrade") as upgrade:
                    host.tick()
                    host.tick()
                    if mode == "off":
                        sync.assert_not_called()
                    else:
                        sync.assert_called_once_with(apply=mode == "auto")
                    upgrade.assert_not_called()

    def test_same_day_release_keeps_manifest_version_and_uses_suffixed_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = updater.Host(Path(tmp))
            folder = host.control / "android"
            folder.mkdir(parents=True)
            host.state = {}
            updater.write(folder / "latest.json", {"version": "2026.12.27", "version_code": 3})
            blob = b"next build"
            digest = updater.hashlib.sha256(blob).hexdigest()
            name = "SolveTrail-2026.12.27-2.apk"
            release = dict(tag_name="android-2026.12.27-2", draft=False, prerelease=False,
                           published_at="2026-12-27T06:09:00Z",
                           assets=[dict(name=name, size=len(blob), digest="sha256:" + digest, state="uploaded"),
                                   dict(name=name + ".sha256", state="uploaded")])
            replies = [BytesIO(updater.json.dumps([release]).encode()),
                       BytesIO(f"{digest}  {name}".encode()), BytesIO(blob)]
            with patch.object(updater, "urlopen", side_effect=replies) as get, \
                    patch.object(updater, "verify_android", return_value=(4, "7.0")) as verify:
                host.sync_android(True)
                self.assertTrue(get.call_args.args[0].endswith("/android-2026.12.27-2/" + name))
                self.assertEqual(verify.call_args.args[1], "2026.12.27")
            manifest = updater.read(folder / "latest.json")
            self.assertEqual(manifest["version_code"], 4)
            self.assertEqual(manifest["version"], "2026.12.27")
            self.assertEqual(host.state["android"]["current"], "2026.12.27-2")

    def test_android_stable_only_verified_and_published_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = updater.Host(Path(tmp))
            host.control.mkdir()
            host.state = {}
            blob = b"sample APK"
            sha = updater.hashlib.sha256(blob).hexdigest()
            name = "SolveTrail-2026.12.27.apk"
            release = dict(tag_name="android-2026.12.27", draft=False, prerelease=False,
                           published_at="2026-12-26T16:09:00Z",
                           assets=[dict(name=name, size=len(blob), digest="sha256:" + sha, state="uploaded"),
                                   dict(name=name + ".sha256", state="uploaded")])
            newer = dict(release, published_at="2026-12-27T16:09:00Z", tag_name="android-2026.12.28")
            releases = [dict(newer, draft=True), dict(newer, prerelease=True),
                        dict(newer, tag_name="website"), release]
            def response():
                return BytesIO(updater.json.dumps(releases).encode())
            checksum = f"{sha}  {name}".encode()
            replies = [response(), response(), BytesIO(checksum), BytesIO(blob), response()]
            with patch.object(updater, "urlopen", side_effect=replies), \
                    patch.object(updater, "verify_android", return_value=(3, "7.0")) as verify:
                host.sync_android(False)
                path = host.control / "android" / "latest.json"
                self.assertFalse(path.exists())
                host.sync_android(True)
                manifest = updater.read(path)
                self.assertEqual(manifest["date"], "2026-12-27")
                self.assertEqual(manifest["version_code"], 3)
                self.assertEqual((path.parent / (sha + ".apk")).read_bytes(), blob)
                host.sync_android(True)
                verify.assert_called_once()
                self.assertEqual(host.state["android"]["current"], "2026.12.27")
            for failure in ("digest", "signature", "downgrade", "offline"):
                newer["assets"] = [dict(a, name=a["name"].replace(".27", ".28")) for a in release["assets"]]
                new_hash = updater.hashlib.sha256(b"sample NEW").hexdigest()
                newer["assets"][0]["digest"] = "sha256:" + new_hash
                replies = [BytesIO(updater.json.dumps([newer]).encode()),
                           BytesIO(f"{new_hash}  SolveTrail-2026.12.28.apk".encode()),
                           BytesIO(blob if failure == "digest" else b"sample NEW")]
                with self.subTest(failure=failure), patch.object(updater, "urlopen",
                        side_effect=TimeoutError() if failure == "offline" else replies), patch.object(
                        updater, "verify_android", return_value=(3, "7.0"),
                        side_effect=updater.Stopped("签名错误") if failure == "signature" else None) as verify:
                    host.sync_android(True)
                    if failure == "digest":
                        verify.assert_not_called()
                    self.assertEqual(updater.read(path), manifest)
                    self.assertEqual(list(path.parent.glob("*.tmp.apk")), [])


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
            with patch.object(updater, "REPOSITORY", str(project)), patch.object(host, "api_revision", return_value=git("rev-parse", "HEAD")):
                try:
                    subprocess.run(["docker", "compose", "up", "-d", "db"], cwd=project, check=True)
                    host.install(project)
                    images.append(host.image(host.state["current"]))
                    host.compose("up", "-d", "--no-build")
                    host.confirm_startup()
                    initial = host.state["current"]
                    self.assertEqual([row["revision"] for row in host.state["history"]], [initial])
                    services = set(host.compose("config", "--services").splitlines())
                    self.assertEqual(services, {"db", "migrate", "web", "worker"})
                    self.assertNotIn('published: "8443"', host.compose("config"))
                    with patch.dict(host.settings, volume="different-volume"), self.assertRaisesRegex(updater.Stopped, "挂载"):
                        host.baseline()
                    host.verify_app()
                    self.assertEqual(host.check(), host.state["current"])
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
                    with patch.object(host, "sync_android"):
                        host.tick()
                    self.assertEqual(host.state["current"], target)
                    host.compose("restart", "web", "worker")
                    host.verify_app()
                    host.baseline()
                    shell(VERIFY)
                    with self.assertRaises(updater.Stopped):
                        host.upgrade(target)
                    self.assertEqual([row["revision"] for row in host.state["history"]], [target, initial])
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
                    shell(VERIFY)
                    self.assertEqual([row["revision"] for row in host.state["history"]], [target, initial])
                    host.upgrade(latest)
                    restarted = updater.Host(home)
                    restarted.confirm_startup()
                    self.assertEqual([row["revision"] for row in restarted.state["history"]], [latest, target, initial])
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
