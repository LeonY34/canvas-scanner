"""Only send requests to the fixed SJTU origin, never to a scanned URL."""

import re
from dataclasses import dataclass, field
from enum import Enum
from urllib.parse import parse_qs, urlsplit

import httpx


@dataclass(frozen=True)
class Code:
    course: str
    history: str
    token: str = field(repr=False)


def parse(text: str, course: str) -> Code | None:
    if len(text) > 4096 or not text.isprintable() or text != text.strip():
        return None
    try:
        url = urlsplit(text)
        if (
            url.scheme != "https"
            or url.netloc != "mlearning.sjtu.edu.cn"
            or url.path not in {"/lms/mobile2/forscan/", "/lms/mobile2/forscan"}
            or url.fragment
        ):
            return None
        q = parse_qs(
            url.query, keep_blank_values=True, max_num_fields=20, errors="strict"
        )
        (claimed,), (history,), (token,) = (
            q[k] for k in ("courseCode", "signHistoryId", "rollCallToken")
        )
    except (ValueError, KeyError):
        return None
    if claimed != course or not re.fullmatch(r"[0-9]+", claimed):
        return None
    if not re.fullmatch(r"[\w-]{1,128}", history, re.ASCII) or not re.fullmatch(
        r"[\w-]{1,512}", token, re.ASCII
    ):
        return None
    return Code(claimed, history, token)


class Result(Enum):
    OK = "签到成功"
    RETRY = "连接失败"
    EXPIRED = "签到码过期"
    MANUAL = "需要登录或人工确认"
    UNKNOWN = "结果不确定，请核对记录"


def interpret(response: httpx.Response) -> Result:
    if response.status_code in (401, 403) or response.is_redirect:
        return Result.MANUAL
    if response.status_code != 200:
        return Result.UNKNOWN
    try:
        data = response.json()
    except ValueError:
        return Result.UNKNOWN
    if not isinstance(data, dict):
        return Result.UNKNOWN
    status = data.get("body")
    state = status.get("status") if isinstance(status, dict) else None
    result = str(data.get("resultCode"))
    message = str(data.get("resultMessage", "")).lower()
    if result in {"10001", "10005"} or any(
        s in message for s in ("位置", "定位", "gps", "location", "验证", "登录")
    ):
        return Result.MANUAL
    if state == "EXPIRED" or "过期" in message or "expired" in message:
        return Result.EXPIRED
    if result == "200" and state == "NORMAL":
        return Result.OK
    return Result.UNKNOWN


def submit(client: httpx.Client, code: Code, auth: str, version: str) -> Result:
    service = {"1": "lms-lti-rollcall-sjtu", "2": "lms-lti-rollcall-sjtu2"}[version]
    endpoint = (
        f"https://mlearning.sjtu.edu.cn/{service}/sign/scan/{code.token}/{code.history}"
    )
    try:
        response = client.get(
            endpoint,
            headers={"Authorization": auth, "Cache-Control": "no-store"},
            follow_redirects=False,
            timeout=3,
        )
    except (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout):
        return Result.RETRY
    except httpx.HTTPError:
        # A read timeout may mean the school received and processed the request.
        return Result.UNKNOWN
    return interpret(response)
