# -*- coding: utf-8 -*-
"""
代理池配置

每次注册随机抽取一个代理，保证不同 sid 之间彼此独立，避免风控关联。

协议说明：
    - http:// / https://   HTTP(S) 代理
    - socks5://            SOCKS5（DNS 本地解析，可能泄漏）
    - socks5h://           SOCKS5（DNS 在代理端解析，推荐，避免 DNS-IP 错配）
"""
import json
import logging
import random
import urllib.error
import urllib.request
from urllib.parse import quote, urlparse

from config.env_loader import apply_env_overrides

logger = logging.getLogger(__name__)


# 本地代理入口；实际出口地区以代理/分流规则为准。
# 推荐使用 socks5h://（DNS 在代理端解析），避免本地 DNS 与出口 IP 地区错配。
PROXY_POOL = [
    "socks5://127.0.0.1:7897",
]

# 动态代理提取接口。配置后 pick_proxy() 每次优先 GET 该接口获取一条新代理；
# 留空则只使用静态 PROXY_POOL。接口 URL 可能包含密钥，WebUI 会把它保存到 .env。
PROXY_API_URL = ""
# 请求动态代理接口的超时时间（秒）。
PROXY_API_TIMEOUT = 20.0
# 单次获取失败后的重试次数（不含首次请求）。
PROXY_API_RETRIES = 2
# 动态接口失败后是否回退到静态 PROXY_POOL。
PROXY_API_FALLBACK_TO_POOL = True
# 动态接口失败且静态池不可用时是否允许直连；False=直接失败，避免泄漏服务器 IP。
PROXY_API_ALLOW_DIRECT = False

# 代理池使用的本地上游代理。填写后形成：本地上游 -> 代理池目标代理 -> ChatGPT；
# 留空则直接使用代理池中的目标代理，不启动链式中继。
PROXY_POOL_UPSTREAM_PROXY = ""

# 套餐/Plus 试用资格查询与 Codex Agent Token 生成共用这组独立网络策略，
# 避免批量请求被注册代理池中的临时本地代理拖垮，也避免无条件直连造成出口策略失控。
#   auto   = 优先使用 PLAN_CHECK_PROXY 或代理池；没有代理时才按 direct 运行
#   proxy  = 强制使用 PLAN_CHECK_PROXY 或代理池，失败直接报错
#   direct = 始终直连
PLAN_CHECK_PROXY_MODE = "auto"

# 套餐查询 / Codex Agent Token 生成专用代理。留空时 auto/proxy 模式从 PROXY_POOL 选择。
# 代理可能包含账号密码，因此 WebUI 会把它保存到 .env。
PLAN_CHECK_PROXY = []

# 套餐查询 / Codex Agent Token 生成的上游代理。填写后形成：本地代理 -> 动态代理 -> ChatGPT。
# 例如 http://127.0.0.1:7897；留空则直接连接 PLAN_CHECK_PROXY。
PLAN_CHECK_UPSTREAM_PROXY = ""

# 查套餐 / 生成 Codex Agent Token 使用独立的短超时和有限重试，避免后台任务长时间卡住。
PLAN_CHECK_TIMEOUT = 15.0
PLAN_CHECK_MAX_ATTEMPTS = 3
PLAN_CHECK_RETRY_DELAY = 2.0

# 新注册账号的权益可能存在短暂同步延迟。首次查询失败，或返回 free 且暂未发现
# Plus 试用资格时，等待该秒数后再复查一次；设为 0 可关闭复查。
PLAN_CHECK_REGISTRATION_RECHECK_DELAY = 2.0

# 自动、手动和批量套餐查询共用同一个后台队列；Codex Agent Token 使用独立队列，
# 但复用这里的网络模式、请求启动间隔与随机抖动，避免批量后台请求过于集中。
PLAN_CHECK_WORKERS = 3
PLAN_CHECK_QUEUE_LIMIT = 500
PLAN_CHECK_MIN_INTERVAL = 1.0
PLAN_CHECK_JITTER = 0.8


def _valid_port(value: str) -> bool:
    return value.isdigit() and 1 <= int(value) <= 65535


def normalize_proxy_url(value: str, default_scheme: str = "http") -> str:
    """Normalize common proxy shorthand while preserving explicit URLs."""
    text = str(value or "").strip()
    if not text or "://" in text:
        return text
    parts = text.split(":", 3)
    if len(parts) == 4 and parts[0] and _valid_port(parts[1]) and parts[2] and parts[3]:
        host, port, username, password = parts
        return f"{default_scheme}://{quote(username, safe='')}:{quote(password, safe='')}@{host}:{port}"
    if len(parts) == 4 and parts[0] and parts[1] and parts[2] and _valid_port(parts[3]):
        username, password, host, port = parts
        return f"{default_scheme}://{quote(username, safe='')}:{quote(password, safe='')}@{host}:{port}"
    parsed = urlparse(f"//{text}")
    try:
        port = parsed.port
    except ValueError:
        port = None
    if parsed.hostname and port:
        return f"{default_scheme}://{text}"
    return text


def normalize_proxy_list(values, default_scheme: str = "http") -> list[str]:
    """Normalize a multiline proxy list and omit empty entries."""
    if values is None:
        return []
    if isinstance(values, str):
        values = values.splitlines()
    return [
        normalized
        for value in values
        if (normalized := normalize_proxy_url(value, default_scheme=default_scheme))
    ]


class ProxyProviderError(RuntimeError):
    """动态代理提取接口获取失败。"""


def proxy_api_configured() -> bool:
    return bool(str(PROXY_API_URL or "").strip())


def _valid_proxy_url(value: str) -> bool:
    text = str(value or "").strip()
    if not text or any(ch.isspace() for ch in text):
        return False
    try:
        parsed = urlparse(text if "://" in text else f"//{text}")
        port = parsed.port
    except ValueError:
        return False
    return bool(parsed.hostname and port and 1 <= port <= 65535)


def _proxy_from_text(value: str, default_scheme: str = "http") -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    normalized = normalize_proxy_url(text, default_scheme=default_scheme)
    return normalized if _valid_proxy_url(normalized) else ""


def _proxy_from_mapping(item: dict) -> str:
    for key in ("proxy", "proxy_url", "url", "address", "addr"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            proxy = _proxy_from_text(value)
            if proxy:
                return proxy
    host = item.get("ip") or item.get("host") or item.get("hostname")
    port = item.get("port")
    if not isinstance(host, str) or not host.strip() or port is None:
        return ""
    port_text = str(port).strip()
    if not _valid_port(port_text):
        return ""
    scheme = str(item.get("scheme") or item.get("protocol") or "http").strip().lower()
    if scheme not in {"http", "https", "socks5", "socks5h"}:
        scheme = "http"
    host_text = host.strip()
    if "://" in host_text:
        return _proxy_from_text(host_text, default_scheme=scheme)
    if ":" in host_text and not host_text.startswith("["):
        host_text = f"[{host_text}]"
    return _proxy_from_text(f"{scheme}://{host_text}:{port_text}", default_scheme=scheme)


def _proxy_payload_detail(payload: dict) -> str:
    for key in ("error", "msg", "message"):
        value = payload.get(key)
        if isinstance(value, str):
            text = value.strip()
            if text and text.lower() not in {"success", "ok", "200", "0"}:
                return text[:160]
    return ""


def _proxy_payload_error(payload: dict) -> str:
    parts: list[str] = []
    success = payload.get("success")
    if success is False or (
        isinstance(success, str)
        and success.strip().lower() in {"false", "0", "fail", "failed", "error"}
    ):
        parts.append(f"success={str(success)[:80]}")
    code = payload.get("code")
    if code is not None and not isinstance(code, bool):
        code_text = str(code).strip()
        if code_text and code_text.lower() not in {"0", "200", "ok", "success"}:
            detail = _proxy_payload_detail(payload)
            parts.append(f"code={code_text[:60]}" + (f" {detail}" if detail else ""))
    error = payload.get("error")
    if isinstance(error, str) and error.strip():
        parts.append(f"error={error.strip()[:160]}")
    return "; ".join(parts)


def _proxy_response_error_detail(raw) -> str:
    try:
        text = bytes(raw).decode("utf-8", errors="replace").strip()
        if not text or text[0] not in "[{":
            return ""
        payload = json.loads(text)
    except Exception:
        return ""
    if isinstance(payload, dict):
        return _proxy_payload_error(payload) or _proxy_payload_detail(payload)
    return ""


def parse_proxy_api_payload(payload) -> str:
    """解析动态代理接口返回，兼容 data[0].ip/port、HTTP URL 或纯文本。"""
    if isinstance(payload, (bytes, bytearray)):
        payload = bytes(payload).decode("utf-8", errors="replace")
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return ""
        if text[0] in "[{":
            try:
                payload = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ProxyProviderError("代理接口返回不是合法 JSON") from exc
            return parse_proxy_api_payload(payload)
        return _proxy_from_text(text)
    if isinstance(payload, list):
        for item in payload:
            proxy = parse_proxy_api_payload(item)
            if proxy:
                return proxy
        return ""
    if isinstance(payload, dict):
        error = _proxy_payload_error(payload)
        if error:
            raise ProxyProviderError(f"代理接口返回错误: {error}")
        for key in ("data", "result", "proxies", "list", "items"):
            if key in payload:
                proxy = parse_proxy_api_payload(payload.get(key))
                if proxy:
                    return proxy
        return _proxy_from_mapping(payload)
    return ""


def _fetch_dynamic_proxy_once(url: str, timeout: float) -> str:
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "turb-gpt-free-register/1.0"},
        method="GET",
    )
    # 提取接口本身直连，避免系统 HTTP_PROXY 环境变量造成循环或失败。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", None)
            if status is None:
                getcode = getattr(response, "getcode", None)
                status = getcode() if callable(getcode) else None
            if status is not None and not (200 <= int(status) < 300):
                raise ProxyProviderError(f"HTTP {status}")
            body = response.read(1024 * 1024 + 1)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = _proxy_response_error_detail(exc.read(4096))
        except Exception:
            detail = ""
        message = f"HTTP {exc.code}: {exc.reason}"
        if detail:
            message = f"{message}（{detail}）"
        raise ProxyProviderError(message) from exc
    except urllib.error.URLError as exc:
        raise ProxyProviderError(f"网络错误: {exc.reason}") from exc
    except TimeoutError as exc:
        raise ProxyProviderError("请求超时") from exc
    if len(body) > 1024 * 1024:
        raise ProxyProviderError("代理接口响应过大")
    proxy = parse_proxy_api_payload(body)
    if not proxy:
        raise ProxyProviderError("代理接口未返回可用代理")
    return proxy


def fetch_dynamic_proxy() -> str:
    """按配置重试请求动态代理提取接口，返回规范化后的代理 URL。"""
    url = str(PROXY_API_URL or "").strip()
    if not url:
        raise ProxyProviderError("未配置 PROXY_API_URL")
    try:
        timeout = max(1.0, float(PROXY_API_TIMEOUT))
    except (TypeError, ValueError):
        timeout = 20.0
    try:
        retries = max(0, int(PROXY_API_RETRIES))
    except (TypeError, ValueError):
        retries = 2
    total = retries + 1
    last_error = ""
    for attempt in range(1, total + 1):
        try:
            return _fetch_dynamic_proxy_once(url, timeout)
        except Exception as exc:
            last_error = str(exc).strip().replace("\n", " ")[:240] or type(exc).__name__
            logger.warning("[ProxyAPI] 获取动态代理失败（%s/%s）: %s", attempt, total, last_error)
    raise ProxyProviderError(f"动态代理接口连续 {total} 次失败: {last_error}")


def _proxy_label(value: str) -> str:
    try:
        parsed = urlparse(value if "://" in value else f"//{value}")
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        scheme = f"{parsed.scheme}://" if parsed.scheme else ""
        auth = "***:***@" if parsed.username or parsed.password else ""
        return f"{scheme}{auth}{host}{port}" or "***"
    except Exception:
        return "***"


def pick_proxy() -> str:
    """获取一条代理 URL。

    配置 PROXY_API_URL 时优先调用动态接口；接口失败按配置回退静态代理池，
    或显式允许直连。两者都未允许时抛出 ProxyProviderError，避免静默直连。
    未配置动态接口时保持原行为：从静态代理池随机抽取，池为空返回空串。
    """
    if proxy_api_configured():
        try:
            return fetch_dynamic_proxy()
        except ProxyProviderError as exc:
            if bool(PROXY_API_FALLBACK_TO_POOL) and PROXY_POOL:
                selected = random.choice(PROXY_POOL)
                logger.warning("[ProxyAPI] %s，回退静态代理池: %s", exc, _proxy_label(selected))
                return selected
            if bool(PROXY_API_ALLOW_DIRECT):
                logger.warning("[ProxyAPI] %s，按 PROXY_API_ALLOW_DIRECT=True 直连", exc)
                return ""
            raise
    return random.choice(PROXY_POOL) if PROXY_POOL else ""


# 兼容入口：保留常量名，但不在模块导入时请求动态代理接口。
# 实际选路请调用 pick_proxy()，每次调用可获取新的动态代理。
PROXY = ""

# ---- .env overrides for WebUI editable fields ----
apply_env_overrides(globals(), {
    'PROXY_POOL': 'list_str_multiline',
    'PROXY_API_URL': 'str',
    'PROXY_API_TIMEOUT': 'float',
    'PROXY_API_RETRIES': 'int',
    'PROXY_API_FALLBACK_TO_POOL': 'bool',
    'PROXY_API_ALLOW_DIRECT': 'bool',
    'PROXY_POOL_UPSTREAM_PROXY': 'str',
    'PLAN_CHECK_PROXY_MODE': 'str',
    'PLAN_CHECK_PROXY': 'list_str_multiline',
    'PLAN_CHECK_UPSTREAM_PROXY': 'str',
    'PLAN_CHECK_TIMEOUT': 'float',
    'PLAN_CHECK_MAX_ATTEMPTS': 'int',
    'PLAN_CHECK_RETRY_DELAY': 'float',
    'PLAN_CHECK_REGISTRATION_RECHECK_DELAY': 'float',
    'PLAN_CHECK_WORKERS': 'int',
    'PLAN_CHECK_QUEUE_LIMIT': 'int',
    'PLAN_CHECK_MIN_INTERVAL': 'float',
    'PLAN_CHECK_JITTER': 'float',
})
PROXY_POOL = normalize_proxy_list(PROXY_POOL)
PLAN_CHECK_PROXY = normalize_proxy_list(PLAN_CHECK_PROXY)
