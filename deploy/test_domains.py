"""Domain transitions and isolated Compose/TLS acceptance tests."""
import http.client
from http.cookies import SimpleCookie
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
import uuid

from deploy import site_domains as domains
from deploy import site_updater as updater


class DomainStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.host = SimpleNamespace(home=home, control=home / "control", settings={"domain_mode": "external"},
                                    write_json=updater.write)
        self.host.control.mkdir()
        self.manager = domains.Domains(self.host)
        self.send("add", "one.example", role="independent")

    def send(self, action, name, **data):
        self.manager.request(action, dict(name=name, revision=self.manager.data["revision"], **data), 1)

    def settle(self):
        for _ in range(5):
            self.manager.advance()

    def test_confirmation_and_replacement_policies(self):
        with patch.object(domains, "verify", return_value="2030-01-01"):
            self.settle()
            self.assertEqual(self.manager.data["pending"]["stage"], "confirm")
            self.assertEqual(self.manager.data["active"], {})
            self.manager = domains.Domains(self.host)
            self.send("confirm", "one.example")
            self.settle()
            for number, old in enumerate(("independent", "redirect", "disabled")):
                before = domains.primary(self.manager.data["active"])
                name = f"extra{number}.example"
                self.send("add", name, role="redirect")
                self.settle()
                self.send("promote", name)
                self.settle()
                self.send("confirm", name, old=old)
                self.settle()
                rows = self.manager.data["active"]
                self.assertEqual(domains.primary(rows), name)
                self.assertEqual(rows.get(before, {}).get("role", "disabled"), old)
            with self.assertRaises(ValueError):
                self.send("disable", name)

    def test_failure_recovery_timeout_and_duplicates(self):
        self.manager.request("add", dict(revision=0, name="one.example", role="independent"), 1)
        self.manager.advance()
        with patch.object(domains, "verify", side_effect=ssl.SSLError()):
            self.manager.data["pending"]["deadline"] = 0
            self.settle()
        self.assertEqual(self.manager.data["pending"]["stage"], "failed")
        self.assertEqual(updater.read(self.manager.routes)["rows"], {})
        self.send("retry", "one.example")
        with patch.object(domains, "verify", return_value="2030-01-01"):
            self.settle()
        self.manager.data["pending"]["deadline"] = 0
        self.manager.save()
        self.manager = domains.Domains(self.host)
        self.settle()
        self.assertIsNone(self.manager.data["pending"])
        self.assertFalse(self.manager.data["active"])

    def test_host_validation_and_port_conflict(self):
        for value in ("*.example.org", "localhost", "127.0.0.1", "x.local", "https://x.com", "a.b:443", "a.com/x"):
            with self.assertRaises(ValueError):
                domains.domain_name(value)
        self.assertEqual(domains.domain_name("ABC.Example."), "abc.example")
        with patch("socket.socket.bind", side_effect=OSError), self.assertRaisesRegex(updater.Stopped, "8443"):
            updater.Host.check_ports(self.host, "external")

    def test_upgrade_waits_for_confirmation_but_cancel_can_run(self):
        host = updater.Host(self.host.home)
        host.domains = self.manager
        host.state = {"schedule": {"mode": "off", "time": "00:00"}}
        inbox = host.control / "requests"
        inbox.mkdir()
        with patch.object(domains, "verify", return_value="2030-01-01"):
            self.settle()
        upgrade = inbox / ("a" * 32 + ".json")
        updater.write(upgrade, {"action": "upgrade", "payload": {"revision": "fixture"}})
        updater.write(inbox / ("b" * 32 + ".json"), {"action": "domain", "administrator": 1,
                      "payload": {"operation": "cancel", "name": "one.example", "revision": self.manager.data["revision"]}})
        with patch.object(host, "upgrade") as apply:
            host.tick()
            self.assertTrue(upgrade.exists())
            apply.assert_not_called()
            host.tick()
            apply.assert_called_once_with("fixture")


def reachable(host, port):
    return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)


@unittest.skipUnless(os.environ.get("RUN_DOMAIN_DOCKER_TESTS") == "1", "isolated domain Compose test")
class ComposeDomains(unittest.TestCase):
    def run_fixture(self, mode):
        # Only generated credentials, unique volumes and loopback ephemeral ports.
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="stdomains") as tmp:
            work = Path(tmp)
            project = work / "project"
            project.mkdir()
            shutil.copyfile(root / "compose.yaml", project / "compose.yaml")
            env = "DJANGO_SECRET_KEY=domain-fixture\nPOSTGRES_PASSWORD=domain-fixture\nSOLVETRAIL_PORT=0\n"
            (project / ".env").write_text(env)
            home = work / "host"
            home.mkdir()
            host = updater.Host(home)
            host.project = project
            host.control.mkdir()
            (host.control / "requests").mkdir()
            project_id = "sttls" + uuid.uuid4().hex[:12]
            host.settings = {"name": project_id, "domain_mode": mode}
            sha = "a" * 40
            host.state = {"current": sha, "domain_protocol": 1, "schedule": {"mode": "off", "time": "00:00"}}
            host.domains = manager = domains.Domains(host)
            host.setup_domains()
            overlay = host.overlay(sha)
            services = overlay["services"]
            for key in ("web", "worker", "migrate", "https-web"):
                services[key]["build"]["context"] = str(root)
            # The external proxy has its own static site config and certificate authority.
            proxy = {"image": "caddy:2-alpine", "ports": ["127.0.0.1::443"], "volumes": [
                {"type": "bind", "source": str(manager.proxy), "target": "/etc/solvetrail", "read_only": True},
                "domain_certs:/data"], "command": ["caddy", "run", "--config", "/etc/solvetrail/Caddyfile", "--adapter", "caddyfile"]}
            services["domain-proxy"] = proxy
            overlay.setdefault("volumes", {})["domain_certs"] = {}
            if mode == "external":
                services["https-web"]["ports"] = ["127.0.0.1::8000"]
            # Both fixtures run on an isolated Compose network, and use Caddy's test CA.
            names = ["one.example.test", "two.example.test"]
            create_config = manager.prepare_proxy
            def fixture_config(rows):
                return create_config(rows).replace("admin localhost:2019", "admin localhost:2019\n local_certs")
            manager.prepare_proxy = fixture_config
            config = fixture_config({name: {} for name in names} if mode == "external" else {})
            (manager.proxy / "Caddyfile").write_text(config)
            updater.write(project / "compose.override.yaml", overlay)
            image = host.image(sha)
            try:
                host.run("docker", "build", "-t", image, root)
                host.compose("up", "-d", "--wait", "db")
                host.compose("run", "--no-deps", "--rm", "-T", "migrate")
                host.compose("up", "-d", "--no-deps", "--no-build", "web", "https-web", "domain-proxy")
                host.publish()
                (host.control / "heartbeat").touch()
                front = int(host.compose("port", "domain-proxy", "443").split(":")[-1])
                address = os.environ.get("DOMAIN_TEST_DOCKER_HOST", "127.0.0.1")
                # Browser and verifier trust only this fixture CA for its named sites.
                def send(action, name, **kw):
                    manager.request(action, dict(name=name, revision=manager.data["revision"], **kw), 1)
                send("add", names[0], role="independent")
                manager.advance()
                def read_ca():
                    return host.compose("exec", "-T", "domain-proxy", "cat", "/data/caddy/pki/authorities/local/root.crt")
                ca = []
                updater.wait_for(lambda: ca.append(read_ca()) or True, 40, "fixture CA missing")
                context = ssl.create_default_context(cadata=ca[0])
                with patch.object(domains, "public_addresses", side_effect=lambda _: reachable(address, front)), \
                     patch.object(domains.ssl, "create_default_context", return_value=context):
                    def settle():
                        end = time.time() + 60
                        while time.time() < end:
                            manager.advance()
                            p = manager.data["pending"]
                            if not p or p["stage"] == "confirm":
                                return
                            self.assertNotEqual(p["stage"], "failed", p)
                            time.sleep(0.3)
                        self.fail(str(manager.data["pending"]))
                    settle()
                    self.assertEqual(manager.data["pending"]["stage"], "confirm")
                    local_port = int(host.compose("port", "web", "8000").split(":")[-1])
                    local = Browser(address, local_port, "localhost", None)
                    local.login()
                    self.assertEqual(local.get("/admin-console/domains/")[0], 200)
                    client = Browser(address, front, names[0], context)
                    self.assertEqual(client.get("/login/")[0], 200)
                    self.assertEqual(client.post("/login/", {"username": "admin", "password": "wrong"})[0], 200)
                    self.assertNotIn("sessionid", client.cookies)
                    client.login()
                    # CSRF-protected confirmation travels through the actual proxy and inbox.
                    self.assertEqual(client.post("/admin-console/domains/confirm/", {
                        "name": names[0], "revision": manager.data["revision"]})[0], 302)
                    host.tick()
                    settle()
                    self.assertEqual(domains.primary(manager.data["active"]), names[0])
                    if mode == "external":
                        upstream = int(host.compose("port", "https-web", "8000").split(":")[-1])
                        direct = http.client.HTTPConnection(address, upstream, timeout=5)
                        try:
                            direct.request("GET", domains.PROOF_PATH, headers={
                                "Host": names[0], "X-Forwarded-Proto": "https"})
                            self.assertEqual(direct.getresponse().read().decode(),
                                             manager.data["active"][names[0]]["proof"])
                        finally:
                            direct.close()
                    send("add", names[1], role="redirect")
                    settle()
                    manager.verify_active()
                    self.assertEqual(client.get("/admin-console/domains/")[0], 200)
                    send("change", names[1], role="independent")
                    settle()
                    second = Browser(address, front, names[1], context)
                    self.assertEqual(second.get("/admin-console/domains/")[0], 302)
                    second.login()
                    host.compose("exec", "-T", "web", "python", "manage.py", "shell", "-c",
                                 "from django.contrib.auth import get_user_model; from training.models import PlatformAccount;"
                                 "PlatformAccount.objects.create(owner=get_user_model().objects.get(username='admin'),"
                                 "platform='codeforces', handle='domain-fixture-shared', handle_key='domain-fixture-shared')")
                    for browser in (client, second):
                        status, content = browser.get("/accounts/")
                        self.assertEqual(status, 200)
                        self.assertIn(b"domain-fixture-shared", content)
                    if address == "127.0.0.1":
                        host.verify_app()
                    self.assertTrue(all(r["expiry"] for r in manager.data["active"].values()))
            except Exception:
                if host.log.exists():
                    print(host.log.read_text(encoding="utf-8", errors="replace")[-3500:])
                raise
            finally:
                host.compose("down", "-v")
                subprocess.run(["docker", "image", "rm", image], capture_output=True)

    def test_managed(self):
        self.run_fixture("caddy")

    def test_external(self):
        self.run_fixture("external")


class Browser:
    def __init__(self, address, port, name, context):
        self.address, self.port, self.name, self.context = address, port, name, context
        self.cookies = SimpleCookie()

    def request(self, method, path, form=None):
        conn = http.client.HTTPConnection(self.name, timeout=5)
        raw = socket.create_connection((self.address, self.port), timeout=5)
        conn.sock = self.context.wrap_socket(raw, server_hostname=self.name) if self.context else raw
        origin = ("https://" if self.context else "http://") + self.name
        headers = {"Host": self.name, "Origin": origin,
                   "Cookie": "; ".join(f"{k}={v.value}" for k, v in self.cookies.items())}
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            conn.request(method, path, urlencode(form) if form is not None else None, headers)
            response = conn.getresponse()
            for key, value in response.getheaders():
                if key.lower() == "set-cookie":
                    self.cookies.load(value)
            return response.status, response.read()
        finally:
            conn.close()

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, form):
        return self.request("POST", path, dict(form, csrfmiddlewaretoken=self.cookies["csrftoken"].value))

    def login(self):
        status, _ = self.get("/login/")
        if status != 200:
            raise AssertionError(f"login page returned {status}")
        status, _ = self.post("/login/", {"username": "admin", "password": "admin123"})
        if status != 302 or "sessionid" not in self.cookies:
            raise AssertionError("fixture login failed")
        if bool(self.cookies["sessionid"]["secure"]) != bool(self.context):
            raise AssertionError("session cookie did not match ingress protocol")
