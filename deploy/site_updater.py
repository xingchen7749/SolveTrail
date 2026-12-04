"""SolveTrail host coordinator. Requires Python 3.10+, git and Docker Compose v2."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import threading
import time
import uuid
from urllib.request import urlopen

if __package__:
    from .site_domains import Domains, domain_name
else:
    from site_domains import Domains, domain_name

REPOSITORY = "https://github.com/xingchen7749/SolveTrail.git"
BEIJING = timezone(timedelta(hours=8))
SERVICES = ("migrate", "web", "worker")
DEFAULT = {"mode": "auto", "time": "04:00"}


class Stopped(Exception):
    """Safe, operator-facing reason for stopping."""


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    temp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


@contextmanager
def exclusive(path):
    with path.open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def due(state, now):
    schedule = state["schedule"]
    return (not state.get("recovery") and schedule["mode"] != "off"
            and now.strftime("%H:%M") >= schedule["time"]
            and state.get("last_day") != now.date().isoformat())


def file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_schedule(payload):
    if (not isinstance(payload, dict) or set(payload) != {"mode", "time"}
            or payload["mode"] not in ("auto", "off", "notify")
            or not isinstance(payload["time"], str)
            or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", payload["time"])):
        raise Stopped("定时设置无效。")
    return payload


def wait_for(probe, seconds, reason):
    deadline = time.monotonic() + seconds
    while True:
        try:
            if probe():
                return
        except (OSError, Stopped):
            pass
        if time.monotonic() >= deadline:
            raise Stopped(reason)
        time.sleep(1)


class Host:
    write_json = staticmethod(write)

    def __init__(self, home):
        self.home = home.resolve()
        self.control = self.home / "control"
        self.config = self.home / "installation.json"
        self.status = self.control / "status.json"
        self.log = self.home / "updater.log"
        self.domains = None
        if self.config.exists():
            self.settings = read(self.config)
            self.project = Path(self.settings["project"])
            self.state = read(self.status)
            self.domains = Domains(self) if self.settings.get("domain_mode") else None

    def run(self, *args, stdin=None, output=None, timeout=1800):
        # Secrets are never placed in command arguments or the web status.
        with self.log.open("ab") as log:
            result = subprocess.run(list(map(str, args)), input=stdin, stdout=output or subprocess.PIPE,
                                    stderr=log, timeout=timeout, check=False)
            if result.returncode:
                raise Stopped("宿主机命令失败，请查看私有升级日志。")
            if not output:
                return result.stdout.decode("utf-8").strip()

    def compose(self, *args, **kwargs):
        return self.run("docker", "compose", "--project-directory", self.project, "--env-file",
                        self.project / ".env", "-p", self.settings["name"], "-f", self.project / "compose.yaml",
                        "-f", self.project / "compose.override.yaml", *args, **kwargs)

    def publish(self, **values):
        state = dict(self.state, **values)
        write(self.status, state)
        self.state = state

    def stage(self, message):
        with self.log.open("a", encoding="utf-8") as log:
            log.write(f"\n{datetime.now(BEIJING).isoformat()} {message}\n")
        self.publish(message=message)

    def image(self, sha):
        return f"{self.settings['name']}-managed:{sha}"

    def source(self, sha):
        return self.home / "releases" / sha

    def git(self, *args):
        return self.run("git", "--git-dir", self.home / "source.git", *args)

    def fetch(self):
        self.git("fetch", "--no-tags", REPOSITORY, "+refs/heads/main:refs/heads/main")
        return self.git("rev-parse", "refs/heads/main^{commit}")

    def build(self, sha):
        path = self.source(sha)
        if path.exists():
            if (self.run("git", "-C", path, "rev-parse", "HEAD") != sha
                    or self.run("git", "-C", path, "clean", "-ndx")
                    or self.run("git", "-C", path, "status", "--porcelain")):
                raise Stopped("发布目录包含本地修改，需人工核对。")
        else:
            self.git("-c", "core.autocrlf=false", "worktree", "add", "--detach", path, sha)
        with self.log.open("ab") as log:
            self.run("docker", "build", "--label", "org.opencontainers.image.revision=" + sha,
                     "-t", self.image(sha), path, output=log)

    def overlay(self, sha):
        public = {"type": "bind", "source": str(self.control), "target": "/run/solvetrail-update", "read_only": True}
        inbox = {"type": "bind", "source": str(self.control / "requests"), "target": "/run/solvetrail-update/requests"}
        services = {}
        for name in SERVICES:
            app = {"image": self.image(sha), "build": {"context": str(self.source(sha)),
                   "labels": {"org.opencontainers.image.revision": sha}}}
            if name != "migrate":
                app.update(environment={"SOLVETRAIL_UPDATE_DIR": public["target"]},
                           volumes=[public, inbox] if name == "web" else [public])
            services[name] = app
        overlay = {"services": services}
        mode = self.settings.get("domain_mode")
        if mode:
            ingress = {"extends": {"file": "compose.yaml", "service": "worker"},
                       "image": self.image(sha), "build": services["web"]["build"],
                       "command": "gunicorn solvetrail.wsgi:application --bind 0.0.0.0:8000 --worker-class gthread --threads 4",
                       "environment": {"SOLVETRAIL_UPDATE_DIR": public["target"], "SOLVETRAIL_DOMAIN_INGRESS": "1"},
                       "volumes": [public, inbox]}
            services["https-web"] = ingress
            if mode == "external":
                ingress["ports"] = ["127.0.0.1:8443:8000"]
            else:
                services["domain-proxy"] = {
                    "image": "caddy:2-alpine", "restart": "unless-stopped",
                    "command": ["caddy", "run", "--adapter", "caddyfile", "--config", "/etc/solvetrail/Caddyfile"],
                    "ports": ["80:80", "443:443"], "volumes": ["domain_certs:/data",
                    {"type": "bind", "source": str(self.home / "proxy"), "target": "/etc/solvetrail", "read_only": True}]}
                overlay["volumes"] = {"domain_certs": {}}
        return overlay

    def install(self, project, domain_mode=None):
        self.project = project.resolve()
        override = self.project / "compose.override.yaml"
        if (self.config.exists() or not (self.project / ".env").is_file()
                or any(self.project.glob("compose.override.y*ml"))
                or self.home.is_relative_to(self.project)):
            raise Stopped("请使用独立私有目录、原始 Compose 配置和已有 .env。")
        if self.run("git", "-C", project, "status", "--porcelain"):
            raise Stopped("请先使用已提交的干净部署目录。")
        sha = self.run("git", "-C", project, "rev-parse", "HEAD")
        self.run("git", "init", "--bare", self.home / "source.git")
        self.fetch()
        self.git("merge-base", "--is-ancestor", sha, "refs/heads/main")
        base_cmd = ["docker", "compose", "--project-directory", project, "--env-file", project / ".env",
                    "-f", project / "compose.yaml"]
        base = json.loads(self.run(*base_cmd, "config", "--format", "json"))
        if set(base["services"]) != {"db", *SERVICES} or base["services"]["db"]["image"] != "postgres:17-alpine":
            raise Stopped("部署结构需要人工核对。")
        self.settings = {"name": base["name"], "project": str(self.project),
                         "env_file": str(self.project / ".env"), "volume": base["volumes"]["training_data"]["name"]}
        containers = self.run(*base_cmd, "ps", "-a", "-q").splitlines()
        if not containers:
            raise Stopped("未找到原部署。请核对 Compose 项目名并先启动数据库。")
        existing = json.loads(self.run("docker", "inspect", *containers))
        previous_images = {}
        for service in existing:
            name = service["Config"]["Labels"]["com.docker.compose.service"]
            if name not in base["services"]:
                raise Stopped("存在额外服务，请人工核对部署。")
            previous_images[name] = service["Image"]
            if name == "db":
                self.verify_database(service)
            elif service["Mounts"]:
                raise Stopped("既有应用使用额外挂载，请人工核对部署。")
        if "db" not in previous_images:
            raise Stopped("未找到原 PostgreSQL 容器，请核对 Compose 项目。")
        self.settings["previous_images"] = previous_images
        self.domains = None
        if domain_mode:
            self.check_ports(domain_mode)
            self.settings["domain_mode"] = domain_mode
            legacy = base["services"]["web"]["environment"].get("SOLVETRAIL_HTTPS_HOST")
            self.settings["legacy_domain"] = domain_name(legacy) if legacy else ""
        self.build(sha)
        self.control.mkdir(exist_ok=True)
        (self.control / "requests").mkdir(exist_ok=True)
        if domain_mode:
            self.domains = Domains(self)
            self.setup_domains()
        sha_file = self.source(sha) / "compose.yaml"
        if sha_file.read_text(encoding="utf-8") != (project / "compose.yaml").read_text(encoding="utf-8"):
            raise Stopped("部署文件与基线版本不一致。")
        write(override, self.overlay(sha))
        self.state = {"current": sha, "latest": "", "schedule": DEFAULT,
                      "last_day": datetime.now(BEIJING).date().isoformat(), "message": "等待基线启动。"}
        try:
            self.settings["config_hash"] = self.config_hash()
            self.publish()
            write(self.config, self.settings)
        except Exception:
            override.unlink()
            raise

    def config_hash(self):
        config = json.loads(self.compose("config", "--format", "json"))
        for name in (*SERVICES, *self.ingress_services()):
            config["services"][name].pop("image")
            build = config["services"][name]["build"]
            build.pop("context")
            build["labels"].pop("org.opencontainers.image.revision")
        return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()

    def ingress_services(self):
        return ("https-web",) if self.settings.get("domain_mode") else ()

    def check_ports(self, mode):
        ports = (80, 443) if mode == "caddy" else (8443,)
        address = "0.0.0.0" if mode == "caddy" else "127.0.0.1"
        for port in ports:
            try:
                with socket.socket() as probe:
                    probe.bind((address, port))
            except OSError:
                raise Stopped(f"端口 {address}:{port} 无法绑定，请检查占用或选择已有代理模式。") from None

    def setup_domains(self):
        self.domains.publish_routes()
        if self.domains.mode == "caddy":
            config = self.domains.prepare_proxy(self.domains.data["active"])
            (self.domains.proxy / "Caddyfile").write_text(config, encoding="utf-8")
        self.domains.save()

    def enable_domains(self, mode):
        if mode not in ("caddy", "external") or self.domains or self.state.get("recovery"):
            raise Stopped("请先确认受管部署健康、尚未启用域名管理，并指定代理模式。")
        self.baseline()
        self.check_ports(mode)
        original = dict(self.settings)
        base = json.loads(self.compose("config", "--format", "json"))
        legacy = base["services"]["web"]["environment"].get("SOLVETRAIL_HTTPS_HOST")
        self.settings.update(domain_mode=mode, legacy_domain=domain_name(legacy) if legacy else "")
        self.domains = Domains(self)
        overlay = self.project / "compose.override.yaml"
        names = ["https-web"] + (["domain-proxy"] if mode == "caddy" else [])
        try:
            self.setup_domains()
            write(overlay, self.overlay(self.state["current"]))
            self.compose("up", "-d", "--no-deps", "--no-build", *names)
            self.settings["config_hash"] = self.config_hash()
            self.baseline()
            write(self.config, self.settings)
        except Exception:
            try:
                self.compose("rm", "-s", "-f", *names)
            finally:
                self.domains = None
                self.settings = original
                write(overlay, self.overlay(self.state["current"]))
            raise

    def inspect(self, service):
        cid = self.compose("ps", "-q", service)
        if not cid or "\n" in cid:
            raise Stopped("运行中的服务数量与部署基线不符。")
        return json.loads(self.run("docker", "inspect", cid))[0]

    def verify_database(self, db):
        volumes = [(m.get("Name"), m["Destination"]) for m in db["Mounts"]]
        if (volumes != [(self.settings["volume"], "/var/lib/postgresql/data")]
                or db["Config"]["Image"] != "postgres:17-alpine"):
            raise Stopped("数据库版本或挂载与基线不符。")

    def baseline(self):
        sha = self.state["current"]
        if (read(self.project / "compose.override.yaml") != self.overlay(sha)
                or self.config_hash() != self.settings["config_hash"]):
            raise Stopped("部署配置已变更，需要人工核对。")
        if self.domains and self.domains.mode == "caddy" and not self.domains.blocks_upgrade():
            expected = self.domains.prepare_proxy(self.domains.data["active"])
            if (self.domains.proxy / "Caddyfile").read_text(encoding="utf-8") != expected:
                raise Stopped("Caddy 配置偏离已验证的域名记录，请核对宿主机配置。")
        db = self.inspect("db")
        self.verify_database(db)
        image_id = self.run("docker", "image", "inspect", "--format", "{{.Id}}", self.image(sha))
        for name in ("web", "worker", *self.ingress_services()):
            app = self.inspect(name)
            labels = app["Config"]["Labels"]
            if app["Image"] != image_id or labels.get("org.opencontainers.image.revision") != sha:
                raise Stopped("应用镜像与部署基线不符。")
            mounts = {(m["Type"], m["Destination"], m["RW"]) for m in app["Mounts"]}
            expected = {("bind", "/run/solvetrail-update", False)}
            if name in ("web", "https-web"):
                expected.add(("bind", "/run/solvetrail-update/requests", True))
            if mounts != expected:
                raise Stopped("应用挂载与部署基线不符。")
        return db["Image"]

    def check(self):
        self.publish(latest="", checked=datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S"))
        latest = self.fetch()
        try:
            self.git("merge-base", "--is-ancestor", self.state["current"], latest)
        except Stopped:
            raise Stopped("远端版本与当前版本分叉，请人工核对。") from None
        self.publish(latest=latest, message="已是最新版本。" if latest == self.state["current"] else "发现新版本。")
        return latest

    def dump(self, destination):
        with destination.open("xb") as stream:
            self.compose("exec", "-T", "db", "pg_dump", "-Fc", "-U", "solvetrail", "solvetrail", output=stream)

    def verify_app(self):
        address = self.compose("port", "web", "8000")
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", address):
            raise Stopped("Web 监听地址与部署基线不符。")
        def probe():
            with urlopen(f"http://{address}/site-health/", timeout=5) as response:
                return response.status == 200 and response.read(16) == b"ready"
        wait_for(probe, 60, "Web 或数据库健康检查失败。")

    def worker_ack(self, token):
        def probe():
            return self.compose("exec", "-T", "worker", "cat", "/tmp/solvetrail-worker-drained",
                                timeout=15) == token
        wait_for(probe, 180, "Worker 未能及时完成当前任务。")

    def start(self, token):
        self.compose("up", "-d", "--no-build", "--no-deps", "--force-recreate", "web", *self.ingress_services())
        self.verify_app()
        if self.domains:
            def check_ingress():
                try:
                    self.domains.verify_active()
                except ValueError as error:
                    raise Stopped(str(error)) from error
                return True
            wait_for(check_ingress, 60, "HTTPS 入口健康检查失败。")
        self.compose("up", "-d", "--no-build", "--no-deps", "--force-recreate", "worker")
        self.worker_ack(token)

    def stop(self):
        self.compose("stop", "web", "worker", *self.ingress_services())
        if self.compose("ps", "--status", "running", "-q", "web", "worker", *self.ingress_services()):
            raise Stopped("无法确认停止写入。")

    def migrate(self, command, *options):
        try:
            command("run", *options, "--rm", "-T", "--no-deps", "migrate")
        except Stopped:
            raise Stopped("数据库迁移或唯一管理员初始化失败，请检查宿主机日志。") from None

    def audit(self, command, expected=None):
        script = (Path(__file__).with_name("audit.py")).read_text(encoding="utf-8")
        result = json.loads(command("run", "--rm", "-T", "--no-deps", "migrate", "python", "-c", script,
                                    stdin=json.dumps(expected).encode()))
        if "difference" in result:
            raise Stopped("原有数据或结构发生变化，需要人工审查：" + result["difference"])
        if ((expected is None and not {"auth_user", "training_record", "training_platformaccount"} <= result.keys())
                or (expected is not None and result != {"verified": True})):
            raise Stopped("无法确认数据库核对结果。")
        return result

    @contextmanager
    def rehearsal(self, folder, db_image, sha):
        # Isolated network and disposable storage, no host ports or production mounts.
        test_name = "stcheck" + uuid.uuid4().hex
        app = json.loads(self.compose("config", "--format", "json"))["services"]["migrate"]
        password = uuid.uuid4().hex
        env = dict(app["environment"], POSTGRES_PASSWORD=password, POSTGRES_HOST="db")
        config = {"services": {
            "db": {"image": db_image, "environment": {"POSTGRES_DB": "solvetrail", "POSTGRES_USER": "solvetrail",
                                                      "POSTGRES_PASSWORD": password}},
            "migrate": {"image": self.image(sha), "environment": env, "command": app["command"]}},
            "networks": {"default": {"internal": True}}}
        # Compose interpolates dollar signs even in JSON string values.
        path = folder / "rehearsal.json"
        write(path, json.loads(json.dumps(config).replace("$", "$$")))
        def isolated(*args, **kwargs):
            return self.run("docker", "compose", "-p", test_name, "-f", path, *args, **kwargs)
        try:
            isolated("up", "-d", "db")
            wait_for(lambda: isolated("exec", "-T", "db", "pg_isready", "-h", "127.0.0.1", "-U", "solvetrail") is not None,
                     60, "演练数据库未就绪。")
            yield isolated
        finally:
            isolated("down", "-v")
            path.unlink(missing_ok=True)

    def restore(self, command, dump, *, replace=False):
        if replace:
            command("exec", "-T", "db", "dropdb", "--force", "-U", "solvetrail", "solvetrail")
            command("exec", "-T", "db", "createdb", "-U", "solvetrail", "solvetrail")
        # docker cp avoids buffering large dumps and Windows console transcoding.
        remote = "/tmp/st-" + uuid.uuid4().hex + ".dump"
        command("cp", str(dump), "db:" + remote)
        try:
            command("exec", "-T", "db", "pg_restore", "--exit-on-error", "--single-transaction",
                    "-U", "solvetrail", "-d", "solvetrail", remote)
        finally:
            command("exec", "-T", "db", "rm", "-f", remote)

    def upgrade(self, sha):
        if (self.state.get("recovery") or sha != self.state.get("latest") or sha == self.state["current"]
                or not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{40}", sha)):
            raise Stopped("请求的版本已过期或需要人工恢复。")
        if self.check() != sha:
            raise Stopped("远端版本已变化，请重新核对。")
        self.publish(last_result="正在升级。")
        try:
            self.deploy(sha)
        except Exception as error:
            if self.state.get("last_result") == "正在升级。":
                self.publish(last_result=str(error) if isinstance(error, Stopped) else "升级未完成，请查看宿主机日志。")
            raise

    def deploy(self, sha):
        db_image = self.baseline()
        old = self.state["current"]
        if self.git("diff", "--name-only", old, sha, "--", "compose.yaml"):
            raise Stopped("新版调整了 Compose 部署结构，需要人工升级。")
        self.stage("正在构建并演练新版。")
        self.build(sha)
        token = uuid.uuid4().hex
        folder = self.home / "backups" / token
        folder.mkdir(parents=True)
        trial = folder / "trial.dump"
        try:
            self.dump(trial)
            with self.rehearsal(folder, db_image, sha) as test:
                self.restore(test, trial)
                before = self.audit(test)
                self.migrate(test)
                self.audit(test, before)
        finally:
            trial.unlink(missing_ok=True)
        self.baseline()
        self.publish(phase="draining", backup=token)
        drain = self.control / "drain"
        maintenance = self.control / "maintenance"
        drain.write_text(token)
        changed_db = False
        stopped = False
        try:
            self.stage("正在等待 Worker 完成当前任务。")
            self.worker_ack(token)
            self.publish(phase="switching")
            maintenance.touch()
            stopped = True
            self.stop()
            for name in (".env", "compose.yaml", "compose.override.yaml"):
                shutil.copy2(self.project / name, folder / name)
            if self.domains:
                shutil.copy2(self.domains.path, folder / "domains.json")
                shutil.copy2(self.domains.routes, folder / "domain-routes.json")
                if self.domains.mode == "caddy":
                    shutil.copy2(self.domains.proxy / "Caddyfile", folder / "Caddyfile")
                    with (folder / "domain-certs.tar").open("xb") as archive:
                        self.compose("exec", "-T", "domain-proxy", "tar", "-cf", "-", "-C", "/data", ".", output=archive)
            write(folder / "compose.effective.json", json.loads(self.compose("config", "--format", "json")))
            before = self.audit(self.compose)
            write(folder / "audit.json", before)
            final = folder / "database.dump"
            self.dump(final)
            with self.rehearsal(folder, db_image, old) as test:
                self.restore(test, final)
                self.audit(test, before)
            verified_digest = file_digest(final)
            write(folder / "backup.json", {"sha256": verified_digest, "previous": old, "target": sha})
            self.stage("已验证最终备份，正在执行正式迁移。")
            write(self.project / "compose.override.yaml", self.overlay(sha))
            changed_db = True
            self.migrate(self.compose, "--name", "st-migrate-" + token)
            self.audit(self.compose, before)
            self.start(token)
            self.publish(current=sha, phase="", last_result="升级成功。", message="升级成功。")
        except Exception:
            if stopped:
                try:
                    self.stage("切换失败，正在恢复旧版。")
                    self.stop()
                    if changed_db:
                        # A disconnected Compose client can leave its one-off container running.
                        active = self.run("docker", "ps", "-aq", "--filter", "name=^/st-migrate-" + token + "$")
                        if active:
                            self.run("docker", "rm", "-f", active)
                        if file_digest(final) != verified_digest:
                            raise Stopped("最终备份校验失败。")
                        for name in (".env", "compose.yaml", "compose.override.yaml"):
                            shutil.copy2(folder / name, self.project / name)
                        if self.domains:
                            write(self.domains.path, read(folder / "domains.json"))
                            self.domains = Domains(self)
                            self.domains.render(self.domains.data["active"])
                            self.domains.save()
                        self.restore(self.compose, final, replace=True)
                        self.audit(self.compose, before)
                    self.start(token)
                    self.publish(phase="", last_result="切换失败，旧版已恢复。")
                except Exception:
                    self.publish(recovery=True, phase="recovery", last_result="回退未完成，需要人工恢复。")
                    self.stop()
                    raise Stopped("回退未完成，请按恢复文档核对备份。") from None
            else:
                self.publish(phase="")
            raise
        finally:
            if not self.state.get("phase") and not self.state.get("recovery"):
                drain.unlink(missing_ok=True)
                maintenance.unlink(missing_ok=True)

    def recover_interruption(self):
        if self.state.get("phase") or (self.control / "maintenance").exists() or (self.control / "drain").exists():
            self.publish(recovery=True, message="升级曾中断，请按文档人工核对后恢复。")
        elif self.state.get("last_result") == "正在升级。":
            self.publish(last_result="切换前的构建或演练中断，仍使用原版本。")

    def resume(self):
        self.recover_interruption()
        if not self.state.get("recovery"):
            raise Stopped("当前没有待确认的恢复。")
        self.baseline()
        self.verify_app()
        if self.domains:
            self.domains.verify_active()
        token = uuid.uuid4().hex
        (self.control / "drain").write_text(token)
        self.worker_ack(token)
        (self.control / "maintenance").unlink(missing_ok=True)
        (self.control / "drain").unlink()
        self.publish(phase="", recovery=False, latest="", last_day=datetime.now(BEIJING).date().isoformat(),
                     message="人工恢复已确认，请重新检查版本。")

    def tick(self):
        domains = self.domains
        if domains and not self.state.get("recovery"):
            domains.advance()
        requests = self.control / "requests"
        for path in sorted(requests.glob("*.json"), key=lambda p: (p.lstat().st_mtime_ns, p.name)):
            # Claim before processing. Never replay a partially executed update.
            if not re.fullmatch("[0-9a-f]{32}", path.stem):
                continue
            claimed = self.home / "request.json"
            path.replace(claimed)
            info = claimed.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 2048:
                raise Stopped("无效请求。")
            req = read(claimed)
            action, payload = req["action"], req["payload"]
            if domains and ((action == "upgrade" and domains.blocks_upgrade())
                            or (action == "domain" and self.state.get("recovery"))):
                claimed.replace(path)
                continue
            if action == "domain" and domains and not self.state.get("recovery"):
                try:
                    domains.request(payload.get("operation"), payload, req.get("administrator"))
                except ValueError as error:
                    domains.save(str(error), req.get("administrator"), str(payload.get("name", ""))[:253], "rejected")
            elif action == "settings":
                self.publish(schedule=validate_schedule(payload), message="定时设置已保存。")
            elif action == "check":
                self.check()
            elif action == "upgrade":
                self.upgrade(payload.get("revision"))
            else:
                raise Stopped("未知请求。")
            claimed.unlink()
            return
        now = datetime.now(BEIJING)
        if due(self.state, now) and not (domains and domains.blocks_upgrade()):
            self.publish(last_day=now.date().isoformat())
            latest = self.check()
            if latest != self.state["current"] and self.state["schedule"]["mode"] == "auto":
                self.upgrade(latest)

    def serve(self):
        self.recover_interruption()
        self.publish(domain_protocol=1 if self.domains else 0)
        if self.domains:
            # Domain requests carry a monotonic revision, so a claimed request
            # can be replayed after power loss without repeating a transition.
            claimed = self.home / "request.json"
            if claimed.is_file() and not claimed.is_symlink() and claimed.stat().st_size <= 2048:
                try:
                    req = read(claimed)
                except ValueError:
                    req = {}
                if isinstance(req, dict) and req.get("action") == "domain":
                    claimed.replace(self.control / "requests" / (uuid.uuid4().hex + ".json"))
            if not self.domains.data["pending"]:
                self.domains.publish_routes()
            self.domains.save()
        if not self.state.get("recovery"):
            self.baseline()
            if self.state.get("message") == "等待基线启动。":
                self.publish(message="部署基线已连接。")
        stopped = threading.Event()
        def heartbeat():
            while not stopped.is_set():
                (self.control / "heartbeat").touch()
                stopped.wait(5)
        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            while True:
                try:
                    self.tick()
                except Exception as error:
                    self.stage(str(error) if isinstance(error, Stopped) else "操作未完成，请查看宿主机日志。")
                    with self.log.open("a", encoding="utf-8") as log:
                        log.write(type(error).__name__ + "\n")
                time.sleep(3)
        finally:
            stopped.set()
            thread.join()
            (self.control / "heartbeat").unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install", "serve", "resume", "enable-domains"])
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--domains", choices=("off", "external", "caddy"))
    args = parser.parse_args()
    os.umask(0o077)
    args.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with exclusive(args.home / "daemon.lock"):
        host = Host(args.home)
        if args.action == "install":
            host.install(args.project.resolve(), args.domains if args.domains != "off" else None)
        elif args.action == "enable-domains":
            host.enable_domains(args.domains)
        elif args.action == "resume":
            host.resume()
        else:
            host.serve()


if __name__ == "__main__":
    main()
