"""Project-local DashScope credentials, with no secret in status or repr."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

NAME = "DASHSCOPE_API_KEY"
PUBLIC_TRIAL = "public-trial"
SETTING = re.compile(r"(?:export\s+)?DASHSCOPE_API_KEY\s*=(.*)")
VALUE = re.compile(r"""\s*(?:"([^"]*)"|'([^']*)'|([^\s#]*))\s*(?:#.*)?""")
# Accept the printable Bearer-token alphabet; the provider validates the credential itself.
KEY_FORMAT = re.compile(r"sk-[A-Za-z0-9._~+/-]+=*")


@dataclass(frozen=True)
class KeyConfig:
    status: str
    message: str
    secret: str = field(default="", repr=False)
    source: str | None = None

    def environment(self):
        env = os.environ.copy()
        if self.secret:
            env[NAME] = self.secret
        else:
            env.pop(NAME, None)
        return env

    def redact(self, text):
        for secret in (self.secret, os.environ.get(NAME, "").strip()):
            if secret:
                text = text.replace(secret, "[已隐藏]")
        return text


def trial_settings():
    path = Path(__file__).with_name("trial-client.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    endpoint, token = data["endpoint"], data.get("invite", PUBLIC_TRIAL)
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or parsed.path != "/embed"
            or (token != PUBLIC_TRIAL and not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token))):
        raise ValueError("试用服务配置无效。")
    return endpoint, token


def trial_endpoint():
    settings = trial_settings()
    return settings[0] if settings else None


def load_key(path: Path, *, environment=None):
    environment = os.environ if environment is None else environment
    try:
        trial = trial_settings()
    except (OSError, ValueError, KeyError, TypeError):
        return KeyConfig("invalid", "试用服务配置无效，请联系发布者。")
    if trial:
        return KeyConfig("configured", "已配置画面搜索试用服务。", secret=trial[1], source="trial")
    entries = []
    try:
        with path.open(encoding="utf-8-sig") as file:
            for line in file:
                line = line.strip()
                match = SETTING.fullmatch(line)
                if match:
                    entries.append(match[1])
                elif re.match(r"(?:export\s+)?DASHSCOPE_API_KEY(?:\s|$)", line):
                    return KeyConfig("invalid", "项目 .env 中的 DASHSCOPE_API_KEY 写法有误。", source="dotenv")
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError):
        return KeyConfig("invalid", "无法读取项目 .env，请检查文件权限或 UTF-8 编码。", source="dotenv")
    if len(entries) > 1:
        return KeyConfig("invalid", "项目 .env 只能配置一条 DASHSCOPE_API_KEY。", source="dotenv")
    source = "dotenv" if entries else "environment"
    value = environment.get(NAME, "").strip()
    if entries:
        match = VALUE.fullmatch(entries[0])
        if not match:
            return KeyConfig("invalid", "项目 .env 的 Key 格式不正确，请检查引号或空格。", source=source)
        value = next(part for part in match.groups() if part is not None).strip()
    if not value:
        return KeyConfig("missing", "请在项目 .env 设置北京地域百炼 DASHSCOPE_API_KEY，然后重启 Web 服务。")
    if not KEY_FORMAT.fullmatch(value) or value.startswith("sk-sp-"):
        return KeyConfig("invalid", "百炼 Key 格式不正确，请配置北京地域按量计费 API Key 后重启。", source=source)
    label = "本地 .env" if entries else "环境变量"
    return KeyConfig("configured", f"已从{label}读取百炼 Key，账号与模型权限将在首次查询时验证。",
                     secret=value, source=source)
