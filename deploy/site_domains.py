"""HTTPS routing and certificate verification for the host coordinator (stdlib only)."""
from copy import deepcopy
from datetime import datetime, timezone
from http.client import HTTPResponse
import ipaddress
import json
import re
import secrets
import socket
import ssl
import time

PROOF_PATH = "/.well-known/solvetrail-site"
REDIRECT_PATH = "/records/?domain-check=1"
ROLES = ("independent", "redirect")
ACTIONS = {"add": "添加", "change": "修改用途", "promote": "设为主域名", "disable": "停用",
           "confirm": "确认", "cancel": "取消", "retry": "重试", "check": "检测"}
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def domain_name(value):
    if not isinstance(value, str):
        raise ValueError("请输入完整域名。")
    try:
        host = value.strip().lower().removesuffix(".").encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError("域名编码无效。") from None
    labels = host.split(".")
    if (len(host) > 253 or len(labels) < 2 or not all(LABEL.fullmatch(label) for label in labels)
            or labels[-1].isdigit() or labels[-1] in {"localhost", "local", "internal"}):
        raise ValueError("请输入具体域名，不含协议、端口、通配符或路径。")
    return host


def primary(rows):
    return next((name for name, row in rows.items() if row["role"] == "primary"), "")


def public_addresses(name):
    addresses = socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(addr[4][0]) for addr in addresses]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        raise ValueError("DNS 未指向可验证的公网地址。")
    return addresses


def tls_request(name, path):
    # Pin each connection to the address we checked. Never follow redirects.
    addresses = public_addresses(name)
    context = ssl.create_default_context()
    result = []
    for family, kind, protocol, _, address in dict.fromkeys(addresses):
        with socket.socket(family, kind, protocol) as raw:
            raw.settimeout(4)
            raw.connect(address)
            with context.wrap_socket(raw, server_hostname=name) as conn:
                expiry = ssl.cert_time_to_seconds(conn.getpeercert()["notAfter"])
                conn.sendall(f"GET {path} HTTP/1.1\r\nHost: {name}\r\nConnection: close\r\n\r\n".encode())
                with HTTPResponse(conn) as response:
                    response.begin()
                    result.append((response.status, response.read(128), response.getheader("Location"), expiry))
    return result


def verify(name, row, main):
    expiry = []
    for status, body, _, until in tls_request(name, PROOF_PATH):
        if status != 200 or not secrets.compare_digest(body, row["proof"].encode()):
            raise ValueError("验证响应未匹配本站，请核对代理目标。")
        expiry.append(until)
    if row["role"] == "redirect":
        for status, _, location, _ in tls_request(name, REDIRECT_PATH):
            if status not in (301, 302, 307, 308) or location != "https://" + main + REDIRECT_PATH:
                raise ValueError("跳转地址、路径或查询参数与主域名不一致。")
    return datetime.fromtimestamp(min(expiry), timezone.utc).date().isoformat()


class Domains:
    def __init__(self, host):
        self.host = host
        self.path = host.home / "domains.json"
        self.routes = host.control / "domain-routes.json"
        self.status = host.control / "domains.json"
        self.proxy = host.home / "proxy"
        self.mode = host.settings.get("domain_mode", "")
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {
            "version": 0, "revision": 0, "active": {}, "pending": None, "history": [], "message": "",
        }

    def save(self, message=None, actor=None, name="", action=""):
        if message is not None:
            self.data["message"] = message
        if actor is not None:
            entry = dict(time=datetime.now(timezone.utc).isoformat(timespec="seconds"), actor=actor,
                         domain=name, action=action, label=ACTIONS.get(action, ""), result=message)
            self.data["history"] = (self.data["history"] + [entry])[-100:]
            with (self.host.home / "domains.log").open("a", encoding="utf-8") as log:
                log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self.host.write_json(self.path, self.data)
        pending = self.data["pending"]
        checks = self.data.get("checks", {})
        rows = [{k: v for k, v in row.items() if k != "proof"} | {"name": name, "check": checks.get(name)}
                for name, row in sorted(self.data["active"].items())]
        snapshot = {k: self.data[k] for k in ("version", "revision", "message", "history")}
        snapshot.update(mode=self.mode, rows=rows, primary=primary(self.data["active"]),
                        pending={k: pending[k] for k in ("name", "role", "stage", "deadline", "error")}
                        if pending else None)
        if pending and pending["stage"] == "confirm":
            snapshot["pending"]["confirm_until"] = datetime.fromtimestamp(
                pending["deadline"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        self.host.write_json(self.status, snapshot)

    def blocks_upgrade(self):
        pending = self.data["pending"]
        return bool(pending and pending["stage"] != "failed")

    def prepare_proxy(self, rows):
        self.proxy.mkdir(exist_ok=True)
        sites = ", ".join(sorted(rows))
        config = "{\n admin localhost:2019\n}\n:80 {\n respond 404\n}\n"
        if sites:
            config += f"{sites} {{\n reverse_proxy https-web:8000\n}}\n"
        return config

    def render(self, rows):
        self.publish_routes(rows)
        if self.mode == "caddy":
            content = self.prepare_proxy(rows)
            candidate = self.proxy / "next"
            candidate.write_text(content, encoding="utf-8")
            base = ("exec", "-T", "domain-proxy", "caddy")
            self.host.compose(*base, "validate", "--adapter", "caddyfile", "--config", "/etc/solvetrail/next")
            candidate.replace(self.proxy / "Caddyfile")
            self.host.compose(*base, "reload", "--adapter", "caddyfile", "--config", "/etc/solvetrail/Caddyfile")

    def proposed(self):
        p = self.data["pending"]
        rows = deepcopy(self.data["active"])
        name = p["name"]
        if p["role"] == "disabled":
            rows.pop(name, None)
        else:
            row = rows.setdefault(name, {})
            row.update(proof=p["proof"], role=p["role"])
            if p.get("expiry"):
                row["expiry"] = p["expiry"]
            if p["role"] == "primary":
                old = primary(self.data["active"])
                if old and old != name:
                    if p["old"] == "disabled":
                        rows.pop(old)
                    else:
                        rows[old]["role"] = p["old"]
        return rows

    def preview(self):
        p = self.data["pending"]
        if p["role"] != "primary":
            return self.proposed()
        rows = deepcopy(self.data["active"])
        rows[p["name"]] = {"role": "independent", "proof": p["proof"]}
        return rows

    def request(self, action, payload, actor):
        if action not in ACTIONS or not isinstance(actor, int) or actor < 1:
            raise ValueError("无效域名操作。")
        name = domain_name(payload.get("name"))
        if type(payload.get("revision")) is not int or payload["revision"] != self.data["revision"]:
            return  # Already consumed, or the page is stale.
        p = self.data["pending"]
        rows = self.data["active"]
        role = payload.get("role", "")
        if action in ("confirm", "retry", "cancel"):
            if not p or p["name"] != name:
                raise ValueError("候选域名已变更。")
            if action == "confirm":
                if p["stage"] != "confirm" or time.time() >= p["deadline"]:
                    raise ValueError("确认已失效，请重新验证。")
                old = payload.get("old", "independent")
                if old not in (*ROLES, "disabled"):
                    raise ValueError("旧域名用途无效。")
                p.update(stage="commit", old=old)
            elif action == "cancel":
                p.update(stage="cancel", next=0)
            elif p["stage"] == "failed":
                p.update(stage="prepare", deadline=time.time() + 300, next=0, error="")
            else:
                raise ValueError("当前阶段不能重试。")
        else:
            if p:
                raise ValueError("请先处理当前候选配置。")
            if action == "add":
                if name in rows or role not in ROLES:
                    raise ValueError("域名已存在或用途无效。")
                legacy = self.host.settings.get("legacy_domain")
                if not rows and legacy and name != legacy:
                    raise ValueError("请先添加并验证已有 HTTPS 域名。")
                role = role if rows else "primary"
            else:
                if name not in rows:
                    raise ValueError("域名不存在。")
                if action == "check":
                    role = rows[name]["role"]
                elif rows[name]["role"] == "primary":
                    raise ValueError("请先切换主域名。")
                elif action == "change" and role not in ROLES:
                    raise ValueError("域名用途无效。")
                elif action == "disable":
                    role = "disabled"
                elif action == "promote":
                    role = "primary"
            self.data["pending"] = {"name": name, "role": role, "old": "independent", "actor": actor,
                                    "action": action, "stage": "prepare", "deadline": time.time() + 300,
                                    "proof": secrets.token_hex(32), "error": ""}
        self.data["revision"] += 1
        self.save("请求已接受。", actor, name, action)

    def advance(self):
        p = self.data["pending"]
        if not p:
            return
        phase = p["stage"]
        if phase == "failed":
            return
        if phase == "confirm" and time.time() < p["deadline"]:
            return
        if phase in ("verify", "rollback", "cancel") and time.time() < p.get("next", 0):
            return
        try:
            if phase in ("rollback", "confirm", "cancel"):
                self.render(self.data["active"])
                if phase == "rollback":
                    p["stage"] = "failed"
                    message = p["error"]
                else:
                    self.data["pending"] = None
                    message = "已取消候选配置。" if phase == "cancel" else "确认超时，已恢复原配置。"
            elif phase == "prepare":
                if p["role"] == "disabled":
                    p["stage"] = "commit"
                else:
                    self.render(self.proposed() if p["action"] == "check" else self.preview())
                    p["stage"] = "verify"
                message = "正在验证 DNS、TLS 证书及站点响应。"
            elif phase == "verify":
                rows = self.proposed() if p["action"] == "check" else self.preview()
                p["expiry"] = verify(p["name"], rows[p["name"]], primary(rows))
                p["error"] = ""
                if p["role"] == "primary" and p["action"] != "check":
                    p.update(stage="confirm", deadline=time.time() + 1800)
                    message = "请从候选域名登录并确认。"
                else:
                    p["stage"] = "commit"
                    message = "域名验证通过。"
            elif phase == "commit":
                rows = self.proposed()
                self.render(rows)
                # A promotion can change every redirect destination.
                if p["role"] == "primary" and p["action"] != "check":
                    for name, row in rows.items():
                        row["expiry"] = verify(name, row, primary(rows))
                self.data["active"] = rows
                checks = self.data.setdefault("checks", {})
                if p["name"] in rows:
                    checks[p["name"]] = "验证通过"
                else:
                    checks.pop(p["name"], None)
                self.data["version"] += 1
                self.data["pending"] = None
                message = "域名配置已验证并保存。"
            else:
                raise ValueError("候选状态无效，需要恢复原配置。")
            self.data["revision"] += 1
            self.save(message, p["actor"], p["name"], phase)
            if not self.data["pending"]:
                self.publish_routes()
        except Exception as exc:
            if isinstance(exc, ssl.SSLError):
                reason = "TLS 证书验证失败。"
            elif isinstance(exc, socket.gaierror):
                reason = "DNS 解析失败。"
            elif isinstance(exc, OSError):
                reason = "无法连接 HTTPS 入口。"
            elif isinstance(exc, ValueError):
                reason = str(exc)
            else:
                reason = "宿主机应用配置失败，请查看私有日志。"
            if phase in ("cancel", "rollback") or (phase == "verify" and time.time() < p["deadline"]):
                p["next"] = time.time() + 10
            else:
                p["stage"] = "rollback"
            changed = p["error"] != reason
            p["error"] = reason
            if p["action"] == "check":
                self.data.setdefault("checks", {})[p["name"]] = reason
            self.save(reason, p["actor"] if changed else None, p["name"], phase)

    def publish_routes(self, rows=None):
        if rows is None:
            rows = self.data["active"]
        self.host.write_json(self.routes, {"rows": rows, "primary": primary(rows),
                                           "adopted": bool(self.data["version"])})

    def verify_active(self):
        rows = self.data["active"]
        for name, row in rows.items():
            verify(name, row, primary(rows))
