"""SolveTrail host coordinator. Requires Python 3.10+, git and Docker Compose v2."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import uuid
from urllib.request import Request, urlopen

REPOSITORY = "https://github.com/xingchen7749/SolveTrail.git"
BEIJING = timezone(timedelta(hours=8))
SERVICES = ("migrate", "web", "worker")
DEFAULT = {"mode": "auto", "time": "04:00"}
ANDROID_CERTIFICATE = "aab1c0fe1b1343890f511a1f2ac3ebb42930f94d4caa7a5e8874e8f9b288034e"
ANDROID_LIMIT = 128 * 1024 * 1024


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


def android_release():
    request = Request("https://api.github.com/repos/xingchen7749/SolveTrail/releases?per_page=100",
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "SolveTrail-Updater"})
    with urlopen(request, timeout=25) as response:
        releases = json.load(response)
    candidates = [r for r in releases if not r["draft"] and not r["prerelease"]
                  and re.fullmatch(r"android-[0-9]{4}\.[0-9]{1,2}\.[0-9]{1,2}(?:-(?:[2-9]|[1-9][0-9]+))?", r["tag_name"])]
    if not candidates:
        raise Stopped("未找到 Android 正式版。")
    release = max(candidates, key=lambda r: r["published_at"])
    label = release["tag_name"].removeprefix("android-")
    filename = f"SolveTrail-{label}.apk"
    assets = {a["name"]: a for a in release["assets"] if a["state"] == "uploaded"}
    if filename not in assets or filename + ".sha256" not in assets:
        raise Stopped("正式版缺少 APK 或校验文件。")
    asset = assets[filename]
    digest = asset.get("digest") or ""
    if not re.fullmatch("sha256:[0-9a-f]{64}", digest) or not 0 < asset["size"] <= ANDROID_LIMIT:
        raise Stopped("GitHub 安装包摘要或大小无效。")
    date = datetime.strptime(release["published_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    notes = (release.get("body") or "").split("APK SHA-256")[0].replace("**", "").strip()
    return dict(version=label.split("-")[0], label=label, size=asset["size"], sha256=digest[7:], notes=notes[:1000],
                date=date.astimezone(BEIJING).date().isoformat())


def fetch_android(target, release):
    label = release["label"]
    filename = f"SolveTrail-{label}.apk"
    url = f"https://github.com/xingchen7749/SolveTrail/releases/download/android-{label}/{filename}"
    with urlopen(url + ".sha256", timeout=25) as response:
        if response.read(512).decode("ascii").split() != [release["sha256"], filename]:
            raise Stopped("GitHub 校验文件与安装包摘要不一致。")
    with urlopen(url, timeout=60) as response, target.open("xb") as stream:
        remaining = release["size"]
        while remaining:
            block = response.read(min(remaining, 1024 * 1024))
            if not block:
                raise Stopped("安装包下载不完整。")
            stream.write(block)
            remaining -= len(block)
        if response.read(1):
            raise Stopped("安装包大小不符。")
    if file_digest(target) != release["sha256"]:
        raise Stopped("安装包 SHA-256 校验失败。")


def verify_android(path, version):
    def inspect(tool, *args):
        executable = shutil.which(tool)
        if not executable:
            raise Stopped(f"宿主机缺少 {tool}，请检查升级服务的 PATH。")
        result = subprocess.run([executable, *args, str(path)], capture_output=True, timeout=45)
        if result.returncode:
            raise Stopped(f"{tool} 校验失败。")
        return result.stdout.decode("utf-8", errors="replace")

    signature = inspect("apksigner", "verify", "--print-certs")
    if re.findall(r"Signer #\d+ certificate SHA-256 digest: (\w+)", signature) != [ANDROID_CERTIFICATE]:
        raise Stopped("安装包签名与 SolveTrail 正式版不符。")
    metadata = inspect("aapt", "dump", "badging")
    package = re.search(r"package: name='xyz\.xingchen7749\.solvetrail' versionCode='(\d+)' versionName='([^']+)'", metadata)
    sdk = re.search(r"sdkVersion:'(\d+)'", metadata)
    systems = {24: "7.0", 25: "7.1", 26: "8.0", 27: "8.1", 28: "9", 29: "10", 30: "11",
               31: "12", 32: "12L", 33: "13", 34: "14", 35: "15", 36: "16"}
    if (not package or package[2] != version or "application-debuggable" in metadata
            or not sdk or int(sdk[1]) not in systems):
        raise Stopped("请检查正式版包名、版本和最低系统要求。")
    return int(package[1]), systems[int(sdk[1])]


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
    def __init__(self, home):
        self.home = home.resolve()
        self.control = self.home / "control"
        self.config = self.home / "installation.json"
        self.status = self.control / "status.json"
        self.log = self.home / "updater.log"
        if self.config.exists():
            self.settings = read(self.config)
            if self.settings.get("domain_mode"):
                raise Stopped("当前部署已启用旧版域名管理。请先恢复普通反向代理入口及对应的部署基线，再启动升级程序。")
            self.project = Path(self.settings["project"])
            self.state = read(self.status)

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

    def record_version(self, sha, **values):
        history = self.state.get("history", [])
        previous = self.state.get("current")
        if "history" not in self.state and previous and previous != sha:
            history = [{"revision": previous, "installed_at": None}]
        entry = {"revision": sha, "installed_at": datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S")}
        self.publish(current=sha, history=[entry, *history], **values)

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
        return {"services": services}

    def install(self, project):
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
        self.build(sha)
        self.control.mkdir(exist_ok=True)
        (self.control / "requests").mkdir(exist_ok=True)
        sha_file = self.source(sha) / "compose.yaml"
        if sha_file.read_text(encoding="utf-8") != (project / "compose.yaml").read_text(encoding="utf-8"):
            raise Stopped("部署文件与基线版本不一致。")
        write(override, self.overlay(sha))
        self.state = {"current": sha, "history": [], "latest": "", "schedule": DEFAULT,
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
        for name in SERVICES:
            config["services"][name].pop("image")
            build = config["services"][name]["build"]
            build.pop("context")
            build["labels"].pop("org.opencontainers.image.revision")
        return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()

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
        db = self.inspect("db")
        self.verify_database(db)
        image_id = self.run("docker", "image", "inspect", "--format", "{{.Id}}", self.image(sha))
        for name in ("web", "worker"):
            app = self.inspect(name)
            labels = app["Config"]["Labels"]
            if app["Image"] != image_id or labels.get("org.opencontainers.image.revision") != sha:
                raise Stopped("应用镜像与部署基线不符。")
            mounts = {(m["Type"], m["Destination"], m["RW"]) for m in app["Mounts"]}
            expected = {("bind", "/run/solvetrail-update", False)}
            if name == "web":
                expected.add(("bind", "/run/solvetrail-update/requests", True))
            if mounts != expected:
                raise Stopped("应用挂载与部署基线不符。")
        return db["Image"]

    def api_revision(self):
        request = Request("https://api.github.com/repos/xingchen7749/SolveTrail/commits/main",
                          headers={"Accept": "application/vnd.github+json", "User-Agent": "SolveTrail-Updater"})
        with urlopen(request, timeout=25) as response:
            if response.status != 200:
                raise ValueError("Unexpected GitHub response")
            data = json.load(response)
        return data.get("sha") if isinstance(data, dict) else None

    def publish_android(self, release, current):
        folder = self.control / "android"
        folder.mkdir(exist_ok=True)
        temp = folder / (uuid.uuid4().hex + ".tmp.apk")
        try:
            fetch_android(temp, release)
            code, system = verify_android(temp, release["version"])
            if code <= current.get("version_code", 0) and release["sha256"] != current.get("sha256"):
                raise Stopped("安装包版本号未递增，已保留原版。")
            # A reader that opened the old manifest must still find its immutable APK.
            temp.replace(folder / (release["sha256"] + ".apk"))
            write(folder / "latest.json", dict(release, version_code=code, android=system))
        finally:
            temp.unlink(missing_ok=True)

    def sync_android(self, apply):
        if self.state.get("recovery"):
            return
        folder = self.control / "android"
        manifest = folder / "latest.json"
        status = dict(current=self.state.get("android", {}).get("current", ""), latest="",
                      checked=datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S"))
        self.publish(android=dict(status, message="正在检查 GitHub 正式版。"))
        try:
            current = read(manifest) if manifest.exists() else {}
            status["current"] = current.get("label", current.get("version", ""))
            release = android_release()
            status["latest"] = release["label"]
            apk = folder / (release["sha256"] + ".apk")
            if (current.get("sha256") == release["sha256"] and apk.is_file()
                    and file_digest(apk) == release["sha256"]):
                status["message"] = "安装包已是最新版。"
            elif apply:
                self.publish(android=dict(status, message="正在下载并验证安装包。"))
                self.publish_android(release, current)
                status.update(current=release["label"], message="安装包已发布。")
            else:
                status["message"] = "有待同步的 Android 安装包。"
        except Stopped as error:
            status["message"] = str(error)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.TimeoutExpired, HTTPException) as error:
            status["message"] = f"安装包同步失败（{type(error).__name__}），未切换版本。"
        self.publish(android=status)

    def check(self, request_id=None, *, android_mode=None):
        def report(phase, **result):
            if request_id:
                result["manual_check"] = dict(id=request_id, phase=phase, **result)
            self.publish(**result)

        report("running", latest="", checked="", routes=[], message="正在检查版本和 GitHub 线路。")
        if android_mode:
            self.sync_android(apply=android_mode == "auto")

        def measure(name, probe):
            started = time.monotonic()
            try:
                revision = probe()
                if isinstance(revision, str) and re.fullmatch("[0-9a-f]{40}", revision):
                    return revision, {"name": name, "ok": True, "seconds": round(time.monotonic() - started, 2)}
            except (Stopped, OSError, ValueError, subprocess.TimeoutExpired, HTTPException):
                pass
            return None, {"name": name, "ok": False}

        latest, git_route = measure("GitHub Git 直连", self.fetch)
        _, api_route = measure("GitHub API 直连", self.api_revision)
        result = dict(routes=[git_route, api_route], checked=datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S"))
        if latest is None:
            message = "GitHub Git 拉取失败，无法判断是否可更新。"
        else:
            try:
                self.git("merge-base", "--is-ancestor", self.state["current"], latest)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                message = "宿主机未能完成版本校验，无法判断是否可更新。"
            except Stopped:
                message = "版本已分叉，请人工核对。"
            else:
                report("done", latest=latest, message="已是最新版本。" if latest == self.state["current"]
                       else "发现可升级版本。", **result)
                return latest
        report("done", latest="", message=message, **result)
        raise Stopped(message)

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
        self.compose("up", "-d", "--no-build", "--no-deps", "--force-recreate", "web")
        self.verify_app()
        self.compose("up", "-d", "--no-build", "--no-deps", "--force-recreate", "worker")
        self.worker_ack(token)

    def stop(self):
        self.compose("stop", "web", "worker")
        if self.compose("ps", "--status", "running", "-q", "web", "worker"):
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
            self.record_version(sha, phase="", last_result="升级成功。", message="升级成功。")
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
        token = uuid.uuid4().hex
        (self.control / "drain").write_text(token)
        self.worker_ack(token)
        (self.control / "maintenance").unlink(missing_ok=True)
        (self.control / "drain").unlink()
        self.publish(phase="", recovery=False, latest="", last_day=datetime.now(BEIJING).date().isoformat(),
                     message="人工恢复已确认，请重新检查版本。")

    def tick(self):
        requests = self.control / "requests"
        for path in sorted(requests.glob("*.json"), key=lambda p: (p.lstat().st_mtime_ns, p.name)):
            # Claim before processing. Never replay a partially executed update.
            if not re.fullmatch("[0-9a-f]{32}", path.stem):
                continue
            claimed = self.home / "request.json"
            path.replace(claimed)
            if claimed.is_symlink() or claimed.stat().st_size > 2048:
                raise Stopped("无效请求。")
            req = read(claimed)
            action, payload = req["action"], req["payload"]
            if action == "settings":
                self.publish(schedule=validate_schedule(payload), message="定时设置已保存。")
            elif action == "check":
                self.check(path.stem, android_mode="notify")
            elif action == "android":
                self.sync_android(apply=True)
            elif action == "upgrade":
                self.upgrade(payload.get("revision"))
            else:
                raise Stopped("未知请求。")
            claimed.unlink()
            return
        now = datetime.now(BEIJING)
        if due(self.state, now):
            self.publish(last_day=now.date().isoformat())
            latest = self.check(android_mode=self.state["schedule"]["mode"])
            if latest != self.state["current"] and self.state["schedule"]["mode"] == "auto":
                self.upgrade(latest)

    def confirm_startup(self):
        check = self.state.get("manual_check", {})
        if check.get("phase") == "running":
            message = "宿主机检查中断，请重新检查。"
            self.publish(manual_check=dict(check, phase="done", message=message), message=message)
        self.publish(check_protocol=1, android_protocol=1)
        self.recover_interruption()
        if not self.state.get("recovery"):
            self.baseline()
            if self.state.get("message") == "等待基线启动。":
                self.verify_app()
                self.record_version(self.state["current"], message="部署基线已连接。")

    def serve(self):
        self.confirm_startup()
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
    parser.add_argument("action", choices=["install", "serve", "resume"])
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    args = parser.parse_args()
    os.umask(0o077)
    args.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with exclusive(args.home / "daemon.lock"):
        host = Host(args.home)
        if args.action == "install":
            host.install(args.project.resolve())
        elif args.action == "resume":
            host.resume()
        else:
            host.serve()


if __name__ == "__main__":
    main()
