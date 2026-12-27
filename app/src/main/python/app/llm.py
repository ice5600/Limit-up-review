"""OpenAI 兼容 /chat/completions 调用（纯标准库 urllib）。

- token 来源：显式参数 > 环境变量 DSH_LLM_TOKEN / OPENAI_API_KEY。
  没有 token 时**不发任何网络请求**，直接返回 None。
- 超时、HTTP 错误、网络不可达、返回体不是 JSON：一律优雅退化
  （分析入口返回 None，调用方自动回退 rule 模式），绝不抛异常打断复盘。
- 本模块只做「LLM 增强文字」；星级/结论永远由 app/analyze.py 的规则分决定。

对外：
    analyze_review(day, stocks, broken, news, token=None, base_url=None,
                   model=None, timeout=None) -> dict | None
    chat_completion(messages, ...) -> str | None
    extract_json(text) -> dict | None
    is_configured(token=None) -> bool
    last_error() -> str
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request

from . import prompts

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TIMEOUT = 45
MAX_TOKENS = 2000
TEMPERATURE = 0.3
_UA = "zt-plugin/1.0 (+stdlib urllib)"

_LAST_ERROR = ""


def _set_error(message: str) -> None:
    global _LAST_ERROR
    _LAST_ERROR = (message or "")[:300]


def last_error() -> str:
    return _LAST_ERROR


def _first_env(*names: str) -> str:
    for name in names:
        value = os.environ.get(name)
        if value and value.strip():
            return value.strip()
    return ""


def resolve(token: str | None = None, base_url: str | None = None, model: str | None = None,
            timeout: float | None = None) -> dict:
    """优先级：显式参数 > 环境变量 > 内置默认。"""
    cfg_token = (token or "").strip() or _first_env("DSH_LLM_TOKEN", "OPENAI_API_KEY")
    cfg_base = (base_url or "").strip() or _first_env("DSH_LLM_BASE_URL", "OPENAI_BASE_URL") or DEFAULT_BASE_URL
    cfg_model = (model or "").strip() or _first_env("DSH_LLM_MODEL", "OPENAI_MODEL") or DEFAULT_MODEL
    try:
        cfg_timeout = float(timeout) if timeout else DEFAULT_TIMEOUT
    except Exception:
        cfg_timeout = DEFAULT_TIMEOUT
    if cfg_timeout <= 0:
        cfg_timeout = DEFAULT_TIMEOUT
    return {"token": cfg_token, "base_url": cfg_base.rstrip("/"), "model": cfg_model, "timeout": cfg_timeout}


def is_configured(token: str | None = None) -> bool:
    return bool(resolve(token)["token"])

def list_models(token: str | None = None, base_url: str | None = None,
                timeout: float | None = None) -> list[str]:
    """OpenAI 兼容 GET /models → 模型 id 列表；失败抛 ValueError（短原因）。

    base_url 兼容三种写法：.../v1、.../v1/models、或直接到 /chat/completions。
    """
    cfg = resolve(token, base_url, None, timeout)
    if not cfg["token"]:
        raise ValueError("还没有配置 API Key")
    base = cfg["base_url"]
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    base = base.rstrip("/")
    if base.endswith("/models"):
        cands = [base]
    elif base.endswith("/v1"):
        cands = [base + "/models"]
    else:
        cands = [base + "/v1/models", base + "/models"]
    last = "获取模型失败"
    for url in cands:
        req = urllib.request.Request(url, headers={
            "Accept": "application/json",
            "Authorization": "Bearer " + cfg["token"],
            "User-Agent": _UA,
        })
        try:
            with urllib.request.urlopen(req, timeout=cfg["timeout"]) as resp:
                raw = resp.read()
            data = json.loads(raw.decode("utf-8", "replace"))
            rows = []
            if isinstance(data, dict):
                if isinstance(data.get("data"), list):
                    rows = data["data"]
                elif isinstance(data.get("models"), list):
                    rows = data["models"]
            elif isinstance(data, list):
                rows = data
            names = []
            for it in rows or []:
                if isinstance(it, dict):
                    nm = it.get("id") or it.get("name") or it.get("model") or ""
                else:
                    nm = it
                nm = str(nm or "").strip()
                if nm and nm not in names:
                    names.append(nm)
            if names:
                _set_error("")
                return names
            last = "接口没返回模型列表（检查 Base URL）"
        except urllib.error.HTTPError as exc:
            last = "HTTP %s（检查 API Key / Base URL）" % exc.code
        except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
            last = "网络/超时：%s" % exc
        except Exception as exc:
            last = "请求失败：%s" % type(exc).__name__
    raise ValueError(last)


def _endpoint(base_url: str) -> str:
    base = (base_url or DEFAULT_BASE_URL).rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _chat_urls(base_url: str) -> list:
    """OpenAI 兼容的 chat 端点候选：base 没写 /v1 时先试 /v1，再试裸路径。"""
    base = (base_url or DEFAULT_BASE_URL).rstrip("/")
    if base.endswith("/chat/completions"):
        return [base]
    if base.endswith("/v1"):
        return [base + "/chat/completions"]
    return [base + "/v1/chat/completions", base + "/chat/completions"]


def _extract_text(payload) -> str | None:
    """从 chat/completions 返回体里取出正文。"""
    if not isinstance(payload, dict):
        return None
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            message = first.get("message")
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str):
                    return content
                if isinstance(content, list):  # 少数兼容层返回分段内容
                    parts = [p.get("text", "") for p in content if isinstance(p, dict)]
                    joined = "".join(parts)
                    return joined or None
            text = first.get("text")
            if isinstance(text, str):
                return text
    return None


def _strip_fence(text: str) -> str:
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else ""
        if body.rstrip().endswith("```"):
            body = body.rstrip()[:-3]
    return body.strip()


def _find_object(text: str) -> str:
    """从杂讯里抠出第一个花括号平衡的 JSON 对象。"""
    body = _strip_fence(text)
    start = body.find("{")
    if start < 0:
        return ""
    depth = 0
    in_str = False
    escape = False
    for idx in range(start, len(body)):
        ch = body[idx]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return body[start: idx + 1]
    return ""


def extract_json(text) -> dict | None:
    """把模型输出解析成 dict；解析不出来返回 None（绝不抛异常）。"""
    if isinstance(text, dict):
        return text
    if not isinstance(text, str) or not text.strip():
        return None
    for candidate in (_strip_fence(text), _find_object(text)):
        if not candidate:
            continue
        for kwargs in ({"strict": False}, {}):
            try:
                parsed = json.loads(candidate, **kwargs)
            except Exception:
                continue
            if isinstance(parsed, dict):
                return parsed
    return None


def chat_completion(messages, token: str | None = None, base_url: str | None = None,
                    model: str | None = None, timeout: float | None = None) -> str | None:
    """发一次 POST；任何失败都返回 None 并把原因记到 last_error()。"""
    cfg = resolve(token, base_url, model, timeout)
    if not cfg["token"]:
        _set_error("no token")
        return None
    if not isinstance(messages, (list, tuple)) or not messages:
        _set_error("empty messages")
        return None

    body = {
        "model": cfg["model"],
        "messages": [m for m in messages if isinstance(m, dict)],
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "stream": False,
    }
    try:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    except Exception as exc:  # 理论上不会发生
        _set_error("bad request body: %s" % exc)
        return None

    raw = None
    for url in _chat_urls(cfg["base_url"]):
        request = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": "Bearer " + cfg["token"],
                "User-Agent": _UA,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=cfg["timeout"]) as resp:
                raw = resp.read()
            break
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:200]
            except Exception:
                detail = ""
            _set_error("http %s: %s" % (exc.code, detail or exc.reason))
            if exc.code not in (404, 405):
                return None
            continue
        except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
            _set_error("network/timeout: %s" % exc)
            return None
        except Exception as exc:
            _set_error("request failed: %s: %s" % (type(exc).__name__, exc))
            return None
    if raw is None:
        return None

    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except Exception as exc:
        _set_error("response not json: %s" % exc)
        return None
    text = _extract_text(payload)
    if not text:
        _set_error("empty completion")
        return None
    _set_error("")
    return text


def _clean_str(value, limit: int = 120) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if not isinstance(value, str):
        try:
            value = str(value)
        except Exception:
            return ""
    return value.strip()[:limit]


def _clean_list(value, limit: int = 5) -> list[str]:
    if isinstance(value, str):
        return [_clean_str(value, 60)] if _clean_str(value, 60) else []
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        text = _clean_str(item, 60)
        if text:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _clean_news(raw) -> dict:
    quad = {"domestic_good": [], "domestic_bad": [], "overseas_good": [], "overseas_bad": []}
    if not isinstance(raw, dict):
        return quad
    for key in quad:
        items = raw.get(key)
        if not isinstance(items, (list, tuple)):
            continue
        for item in items:
            if isinstance(item, str):
                item = {"title": item}
            if not isinstance(item, dict):
                continue
            title = _clean_str(item.get("title"), 160)
            if not title:
                continue
            quad[key].append({
                "title": title,
                "source": _clean_str(item.get("source"), 40),
                "time": _clean_str(item.get("time"), 24),
                "sector": _clean_str(item.get("sector"), 30),
                "why": _clean_str(item.get("why"), 160),
                "url": _clean_str(item.get("url"), 300),
            })
            if len(quad[key]) >= 8:
                break
    return quad


def normalize_result(raw: dict, known_codes: set[str] | None = None) -> dict:
    """把模型输出清洗成 llm_result（只留白名单字段，未知 code 丢掉）。"""
    result: dict = {
        "mood_note": _clean_str(raw.get("mood_note"), 150),
        "news": _clean_news(raw.get("news")),
        "stocks": [],
    }
    items = raw.get("stocks")
    if isinstance(items, (list, tuple)):
        for item in items:
            if not isinstance(item, dict):
                continue
            code = _clean_str(item.get("code"), 10)
            if not code:
                continue
            if known_codes is not None and code not in known_codes:
                continue
            row = {
                "code": code,
                "driver": _clean_str(item.get("driver"), 80),
                "extra": _clean_str(item.get("extra") or item.get("note"), 60),
                "minus": _clean_list(item.get("minus")),
                "inquiry": bool(item.get("inquiry")),
                "fundamental_note": _clean_str(item.get("fundamental_note"), 80),
                "risk": _clean_str(item.get("risk"), 8),
            }
            if row["driver"] or row["extra"] or row["minus"] or row["inquiry"] or row["fundamental_note"]:
                result["stocks"].append(row)
    return result


def analyze_review(day, stocks=None, broken=None, news=None, token: str | None = None,
                   base_url: str | None = None, model: str | None = None,
                   timeout: float | None = None) -> dict | None:
    """复盘增强入口（Lead pipeline 按这个签名调用）。

    - 无 token：直接 return None，不发任何请求。
    - 网络/超时/HTTP 错误：return None（调用方回退 rule 模式）。
    - 模型返回无法解析成 JSON：return {"error": "..."}（build_review 同样按无 LLM 处理）。
    - 成功：返回 prompts.py 里注释定义的 llm_result dict。
    """
    cfg = resolve(token, base_url, model, timeout)
    if not cfg["token"]:
        _set_error("no token")
        return None

    rule_review = None
    try:  # 规则初判只作上下文；失败不影响主流程
        from .analyze import build_review

        rule_review = build_review(day, stocks if isinstance(stocks, list) else [],
                                  broken if isinstance(broken, list) else [],
                                  news if isinstance(news, list) else [])
    except Exception as exc:
        _set_error("rule review failed: %s" % exc)
        rule_review = None

    messages = prompts.build_messages(day, stocks, broken, news, rule_review)
    text = chat_completion(messages, token=cfg["token"], base_url=cfg["base_url"],
                           model=cfg["model"], timeout=cfg["timeout"])
    if text is None:
        return None  # 网络/超时/HTTP 失败：静默退化

    parsed = extract_json(text)
    if parsed is None:
        _set_error("model output not json")
        return {"error": "LLM 返回无法解析为 JSON，已回退规则模式"}

    known: set[str] = set()
    for item in stocks if isinstance(stocks, (list, tuple)) else []:
        if isinstance(item, dict):
            code = _clean_str(item.get("code"), 10)
            if code:
                known.add(code)
    result = normalize_result(parsed, known or None)
    if not result["mood_note"] and not any(result["news"].values()) and not result["stocks"]:
        _set_error("model output empty")
        return {"error": "LLM 返回内容为空，已回退规则模式"}
    _set_error("")
    return result


def enhance(day, stocks=None, broken=None, news=None, **kwargs) -> dict:
    """便利封装：把 analyze_review 的 None 收敛成 {}，方便直接塞给 build_review。"""
    result = analyze_review(day, stocks, broken, news, **kwargs)
    return result if isinstance(result, dict) else {}
