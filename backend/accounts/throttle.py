"""登入、註冊與邀請碼的暴力嘗試節流。

三種鍵、各有上限，任一達到上限就暫時拒絕：

* **帳號＋來源網段**（pair）——主要的守門：同一個人從同一個網段連續猜同一個帳號。
  上限低（10 次），但鎖的只是「這個帳號從這個網段」，攻擊者鎖不住別處登入的本人。
* **帳號**（id）——擋分散來源的猜同一帳號；上限高（100 次），要動用大量來源才碰得到，
  也讓「故意鎖死別人帳號」的代價高得多。
* **來源網段**（net）——擋同一來源對大量帳號的噴灑；上限高（100 次）。

成功登入就清掉該帳號的 pair 與 id 計數；net 計數保留，別人猜的帳不能靠一次成功洗掉。
來源是私有／回環位址（多半代表站在沒有轉送真實來源的代理後面）時不做網段節流，
否則整站會共用同一個計數而被一個人鎖死；要讓代理後面也能按來源節流，
設定 TEXERE_TRUST_PROXY_HEADERS=1 讓 audit.services.client_ip 採用 X-Forwarded-For。

計數放在預設快取（各行程自己的記憶體）：單機部署足夠，多 worker 時每個 worker 各算各的。
識別字先做單向雜湊再當快取鍵，快取裡不會出現帳號或 Email 原文；網段沿用稽核的遮罩
（IPv4 /24、IPv6 /64），不保存完整 IP。這裡只擋，不記錄——成敗的稽核在 audit middleware。
"""
from __future__ import annotations

import hashlib
import ipaddress

from django.core.cache import cache

from audit.services import client_ip

WINDOW_SECONDS = 15 * 60
# scope -> {"pair": 帳號＋網段, "id": 帳號, "net": 網段}；沒列的鍵型不節流
LIMITS = {
    "login": {"pair": 10, "id": 100, "net": 100},
    "invite": {"net": 15},
    "register": {"net": 30},
    "recovery": {"pair": 5, "id": 20, "net": 30},
    "recovery_setup": {"id": 5},
    "confirm_password": {"id": 5},
    "admin_mfa": {"id": 5, "net": 30},
    "recovery_request": {"id": 5, "net": 20},
    "recovery_request_session": {"id": 3},
}


def request_network(request) -> str:
    """請求的來源網段；沒有 request、看不懂位址或位址是私有／回環時回空字串（不以來源節流）。"""
    raw = client_ip(request)
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return ""
    if not address.is_global:
        return ""
    prefix = 24 if address.version == 4 else 64
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False).network_address)


def _identifier_digest(identifier: str) -> str:
    """帳號的單向雜湊：大小寫與前後空白視為同一個帳號。"""
    return hashlib.sha256((identifier or "").strip().casefold().encode()).hexdigest()[:32]


def _keys(scope: str, identifier: str, network: str) -> list[tuple[str, int]]:
    """這次嘗試要檢查／累計的 (快取鍵, 上限)。"""
    limits = LIMITS[scope]
    identifier = (identifier or "").strip()
    keys = []
    if identifier and network and "pair" in limits:
        keys.append((f"throttle:{scope}:pair:{_identifier_digest(identifier)}:{network}", limits["pair"]))
    if identifier and "id" in limits:
        keys.append((f"throttle:{scope}:id:{_identifier_digest(identifier)}", limits["id"]))
    if network and "net" in limits:
        keys.append((f"throttle:{scope}:net:{network}", limits["net"]))
    return keys


def is_blocked(scope: str, *, identifier: str = "", network: str = "") -> bool:
    """任一個鍵達到上限，就拒絕這次嘗試。"""
    return any(
        (cache.get(key) or 0) >= limit for key, limit in _keys(scope, identifier, network)
    )


def record_failure(scope: str, *, identifier: str = "", network: str = "") -> None:
    """記一次失敗。第一次失敗開一個固定時間窗，之後在窗內累加。"""
    for key, _limit in _keys(scope, identifier, network):
        if cache.add(key, 1, WINDOW_SECONDS):
            continue
        try:
            cache.incr(key)
        except ValueError:
            # 剛好在 add 之後過期：重新開窗
            cache.add(key, 1, WINDOW_SECONDS)


def clear_failures(scope: str, *, identifier: str = "", network: str = "") -> None:
    """成功後清掉這個帳號的計數（pair 與 id）；來源網段的計數保留。"""
    cache.delete_many([
        key for key, _limit in _keys(scope, identifier, network) if ":net:" not in key
    ])
