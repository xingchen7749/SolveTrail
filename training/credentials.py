import json
import re
from dataclasses import dataclass, field

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from .models import Platform, PlatformAccount
from .platforms import InputError

SESSION_FIELDS = {
    Platform.LUOGU: ("_uid", "__client_id"),
    Platform.LEETCODE_CN: ("LEETCODE_SESSION", "csrftoken"),
    Platform.LEETCODE: ("LEETCODE_SESSION", "csrftoken"),
    Platform.QOJ: ("__Host-UOJSESSID",),
    Platform.DAIMAYUAN: ("sid",),
    Platform.JISUANKE: ("s", "JSKUSS"),
    Platform.PTA: ("PTASession",),
}
CODEFORCES_FIELDS = ("api_key", "api_secret")


def credential_fields(platform):
    return CODEFORCES_FIELDS if platform == Platform.CODEFORCES else SESSION_FIELDS.get(platform, ())


@sensitive_variables()
def encrypt_account_fields(account, data, *, allow_blank=False):
    values = {name: data.get(name, "").strip() for name in credential_fields(account.platform)}
    if allow_blank and not any(values.values()):
        return {}
    if account.platform == Platform.CODEFORCES:
        return {"encrypted_api_credentials": encrypt_codeforces_credentials(values)}
    return {"encrypted_session": encrypt_session(account, values)}


def session_cipher():
    try:
        return Fernet(settings.SOLVETRAIL_CREDENTIAL_KEY) if settings.SOLVETRAIL_CREDENTIAL_KEY else None
    except ValueError:
        return None


def numeric_uid(handle):
    if not handle.isascii() or not handle.isdecimal() or len(handle) > 18 or int(handle) < 1:
        raise InputError("请输入平台的数字 UID。")
    return str(int(handle))


@sensitive_variables()
def encrypt_session(account, cookies):
    cipher = session_cipher()
    if cipher is None:
        raise InputError("站点尚未配置有效的会话加密密钥。")
    fields = SESSION_FIELDS[account.platform]
    if any(
        not value or len(value) > 4096 or any(not 33 <= ord(char) <= 126 or char in '",;\\' for char in value)
        for value in (cookies.get(name, "") for name in fields)
    ):
        raise InputError("Cookie 值无效，请分别填写所需的 Cookie 值。")
    if account.platform == Platform.LUOGU and numeric_uid(cookies["_uid"]) != numeric_uid(account.handle):
        raise InputError("洛谷 Cookie 的 UID 与绑定账号不一致。")
    header = "; ".join(f"{name}={cookies[name]}" for name in fields)
    return cipher.encrypt(header.encode("ascii")).decode("ascii")


@dataclass(frozen=True)
class PlatformSession:
    account_id: int
    token: str = field(repr=False)
    cookie: str = field(repr=False)

    def check_current(self, *, lock=False):
        accounts = PlatformAccount.objects.select_for_update() if lock else PlatformAccount.objects
        if not accounts.filter(pk=self.account_id, encrypted_session=self.token).exists():
            raise InputError("同步期间会话已变更，请重新同步。")

    def value(self, name):
        return dict(pair.split("=", 1) for pair in self.cookie.split("; "))[name]


@sensitive_variables()
def load_session(account):
    cipher = session_cipher()
    if cipher is None:
        raise InputError("站点尚未配置有效的会话加密密钥。")
    if not account.encrypted_session:
        raise InputError("请先在平台账号中保存登录会话。")
    try:
        cookie = cipher.decrypt(account.encrypted_session.encode("ascii")).decode("ascii")
    except (InvalidToken, UnicodeError):
        raise InputError("无法读取已保存的会话，请重新保存。") from None
    return PlatformSession(account.pk, account.encrypted_session, cookie)


@sensitive_variables()
def encrypt_codeforces_credentials(values):
    cipher = session_cipher()
    if cipher is None:
        raise InputError("站点尚未配置有效的凭据加密密钥。")
    if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", values.get(name, "")) for name in CODEFORCES_FIELDS):
        raise InputError("请成对填写有效的 Codeforces API Key 和 Secret。")
    return cipher.encrypt(json.dumps(values).encode("ascii")).decode("ascii")


@sensitive_variables()
def load_codeforces_credentials(account):
    cipher = session_cipher()
    if cipher is None:
        raise InputError("站点尚未配置有效的凭据加密密钥。")
    try:
        data = json.loads(cipher.decrypt(account.encrypted_api_credentials.encode("ascii")))
        if not isinstance(data, dict) or any(
            not isinstance(data.get(name), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", data[name])
            for name in CODEFORCES_FIELDS
        ):
            raise ValueError
        return data
    except (InvalidToken, ValueError, UnicodeError):
        raise InputError("无法读取 Codeforces API 凭据，请重新保存。") from None
