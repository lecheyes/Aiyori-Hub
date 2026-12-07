"""Modo Celular (Wi-Fi local, opt-in): IP privado, pareamento por token/PIN e QR Code em SVG puro.

- `lan_ips()` descobre o IP privado sem tráfego (UDP "connect" não envia pacotes).
- `Pairing` guarda token + PIN em data/lan_pairing.json; o cookie de sessão é um HMAC do token,
  então `rotate()` invalida todos os aparelhos pareados de uma vez.
- `qr_svg()` implementa QR Code (modo byte, ECC M, versões 1–40) sem dependências.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import threading
import time
from pathlib import Path

COOKIE = "aiyori_lan"
COOKIE_MAX_AGE = 30 * 24 * 3600
LOCAL_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}   # "testclient" = TestClient (nunca vem de socket)
PIN_MAX_FAILS = 5
PIN_LOCK_SECONDS = 300


# ---------------------------------------------------------------- endereços
def is_local_client(host: str | None) -> bool:
    if not host:
        return False
    if host in LOCAL_CLIENTS:
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


def _private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.version == 4 and a.is_private and not (a.is_loopback or a.is_link_local or a.is_unspecified)


def _lan_priority(ip: str, primary: set[str]) -> tuple[int, str]:
    """Prioriza IPv4 da rede Wi-Fi/Ethernet local antes de sub-redes típicas de VPN/VM."""
    if ip.startswith("192.168.") and not ip.startswith("192.168.56."):
        return (0 if ip in primary else 1, ip)
    if ip.startswith("10."):
        return (2 if ip in primary else 3, ip)
    if ip.startswith("172."):
        return (4 if ip in primary else 5, ip)
    return (6, ip)


def lan_ips() -> list[str]:
    """IPs IPv4 privados da máquina; prioriza rota padrão real e sub-redes LAN locais."""
    primary: set[str] = set()
    found: list[str] = []
    for target in (("8.8.8.8", 80), ("1.1.1.1", 80), ("10.255.255.255", 1)):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(target)           # UDP: só consulta a tabela de rotas, nada é enviado
            ip = s.getsockname()[0]
            if _private(ip):
                if target[0] != "10.255.255.255":
                    primary.add(ip)
                found.append(ip)
        except OSError:
            pass
        finally:
            s.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    uniq: list[str] = []
    for ip in found:
        if _private(ip) and ip not in uniq:
            uniq.append(ip)
    uniq.sort(key=lambda ip: _lan_priority(ip, primary))
    return uniq


# ---------------------------------------------------------------- pareamento
class Pairing:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._fails: dict[str, tuple[int, float]] = {}

    def _new(self) -> dict:
        return {"token": secrets.token_urlsafe(24), "pin": f"{secrets.randbelow(10 ** 6):06d}"}

    def load(self) -> dict:
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("token") and str(data.get("pin", "")).isdigit():
                    return {"token": str(data["token"]), "pin": str(data["pin"])}
            except (OSError, ValueError):
                pass
            return self._write(self._new())

    def _write(self, data: dict) -> dict:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.path)
        return data

    def rotate(self) -> dict:
        with self._lock:
            self._fails.clear()
            return self._write(self._new())

    def session_value(self) -> str:
        return hmac.new(self.load()["token"].encode(), b"aiyori-lan-session-v1", hashlib.sha256).hexdigest()

    def valid_session(self, cookie: str | None) -> bool:
        return bool(cookie) and hmac.compare_digest(str(cookie), self.session_value())

    def check_token(self, token: str | None) -> bool:
        return bool(token) and hmac.compare_digest(str(token), self.load()["token"])

    def locked(self, client: str) -> bool:
        n, until = self._fails.get(client, (0, 0.0))
        return n >= PIN_MAX_FAILS and time.monotonic() < until

    def check_pin(self, client: str, pin: str | None) -> bool:
        """PIN de 6 dígitos com bloqueio de 5 min após 5 erros por IP."""
        if self.locked(client):
            return False
        ok = bool(pin) and hmac.compare_digest(str(pin).strip(), self.load()["pin"])
        if ok:
            self._fails.pop(client, None)
        else:
            n, _ = self._fails.get(client, (0, 0.0))
            n = 0 if n >= PIN_MAX_FAILS else n
            self._fails[client] = (n + 1, time.monotonic() + PIN_LOCK_SECONDS)
        return ok


# ---------------------------------------------------------------- QR Code (ISO/IEC 18004, modo byte, ECC M)
_ECC_M = [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26,
          26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28]
_BLOCKS_M = [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16,
             17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49]
_ECL_M_BITS = 0


def _raw_modules(ver: int) -> int:
    r = (16 * ver + 128) * ver + 64
    if ver >= 2:
        n = ver // 7 + 2
        r -= (25 * n - 10) * n - 55
        if ver >= 7:
            r -= 36
    return r


def _data_codewords(ver: int) -> int:
    return _raw_modules(ver) // 8 - _ECC_M[ver] * _BLOCKS_M[ver]


def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    res = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            res[j] = _gf_mul(res[j], root)
            if j + 1 < degree:
                res[j] ^= res[j + 1]
        root = _gf_mul(root, 0x02)
    return res


def _rs_remainder(data: list[int], div: list[int]) -> list[int]:
    res = [0] * len(div)
    for b in data:
        f = b ^ res.pop(0)
        res.append(0)
        for i, c in enumerate(div):
            res[i] ^= _gf_mul(c, f)
    return res


def _align_positions(ver: int) -> list[int]:
    if ver == 1:
        return []
    n = ver // 7 + 2
    step = (ver * 8 + n * 3 + 5) // (n * 4 - 4) * 2
    size = ver * 4 + 17
    return [6] + sorted(size - 7 - i * step for i in range(n - 1))


def _encode_data(data: bytes) -> tuple[int, list[int]]:
    for ver in range(1, 41):
        cc_bits = 8 if ver <= 9 else 16
        cap = _data_codewords(ver) * 8
        if 4 + cc_bits + len(data) * 8 <= cap:
            break
    else:
        raise ValueError("texto grande demais para um QR Code")
    bits: list[int] = []

    def put(val: int, n: int) -> None:
        bits.extend((val >> i) & 1 for i in reversed(range(n)))

    put(0b0100, 4)
    put(len(data), cc_bits)
    for b in data:
        put(b, 8)
    put(0, min(4, cap - len(bits)))
    put(0, (-len(bits)) % 8)
    pad = 0xEC
    while len(bits) < cap:
        put(pad, 8)
        pad ^= 0xEC ^ 0x11
    return ver, [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]


def _interleave(ver: int, data: list[int]) -> list[int]:
    nblocks, ecclen = _BLOCKS_M[ver], _ECC_M[ver]
    raw = _raw_modules(ver) // 8
    nshort = nblocks - raw % nblocks
    shortlen = raw // nblocks
    div = _rs_divisor(ecclen)
    blocks, k = [], 0
    for i in range(nblocks):
        dat = data[k:k + shortlen - ecclen + (0 if i < nshort else 1)]
        k += len(dat)
        ecc = _rs_remainder(dat, div)
        if i < nshort:
            dat = dat + [0]
        blocks.append(dat + ecc)
    out = []
    for i in range(len(blocks[0])):
        for j, blk in enumerate(blocks):
            if i != shortlen - ecclen or j >= nshort:
                out.append(blk[i])
    return out


_MASKS = [
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
]


class _Matrix:
    def __init__(self, ver: int):
        self.ver = ver
        self.size = ver * 4 + 17
        self.m = [[False] * self.size for _ in range(self.size)]
        self.fn = [[False] * self.size for _ in range(self.size)]
        self._function_patterns()

    def set(self, x: int, y: int, dark: bool) -> None:
        self.m[y][x] = dark
        self.fn[y][x] = True

    def _function_patterns(self) -> None:
        s = self.size
        for i in range(s):
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (s - 4, 3), (3, s - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < s and 0 <= y < s:
                        self.set(x, y, max(abs(dx), abs(dy)) not in (2, 4))
        pos = _align_positions(self.ver)
        last = len(pos) - 1
        for i, ay in enumerate(pos):
            for j, ax in enumerate(pos):
                if (i, j) in ((0, 0), (0, last), (last, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.set(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
        self.format_bits(0)
        if self.ver >= 7:
            rem = self.ver
            for _ in range(12):
                rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
            bits = self.ver << 12 | rem
            for i in range(18):
                bit = (bits >> i) & 1 == 1
                a, b = s - 11 + i % 3, i // 3
                self.set(a, b, bit)
                self.set(b, a, bit)

    def format_bits(self, mask: int) -> None:
        s = self.size
        data = _ECL_M_BITS << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412

        def b(i: int) -> bool:
            return (bits >> i) & 1 == 1

        for i in range(6):
            self.set(8, i, b(i))
        self.set(8, 7, b(6))
        self.set(8, 8, b(7))
        self.set(7, 8, b(8))
        for i in range(9, 15):
            self.set(14 - i, 8, b(i))
        for i in range(8):
            self.set(s - 1 - i, 8, b(i))
        for i in range(8, 15):
            self.set(8, s - 15 + i, b(i))
        self.set(8, s - 8, True)

    def codewords(self, data: list[int]) -> None:
        s, i, right = self.size, 0, self.size - 1
        total = len(data) * 8
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(s):
                for j in range(2):
                    x = right - j
                    up = ((right + 1) & 2) == 0
                    y = s - 1 - vert if up else vert
                    if not self.fn[y][x] and i < total:
                        self.m[y][x] = (data[i >> 3] >> (7 - (i & 7))) & 1 == 1
                        i += 1
            right -= 2

    def apply_mask(self, mask: int) -> None:
        f = _MASKS[mask]
        for y in range(self.size):
            for x in range(self.size):
                if not self.fn[y][x] and f(x, y):
                    self.m[y][x] = not self.m[y][x]

    def penalty(self) -> int:
        s, m, score = self.size, self.m, 0
        lines = ["".join("1" if c else "0" for c in row) for row in m]
        lines += ["".join("1" if m[y][x] else "0" for y in range(s)) for x in range(s)]
        for ln in lines:
            run, prev = 0, ""
            for ch in ln + "x":
                if ch == prev:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    run, prev = 1, ch
            padded = "0000" + ln + "0000"
            score += 40 * (padded.count("10111010000") + padded.count("00001011101"))
        for y in range(s - 1):
            for x in range(s - 1):
                c = m[y][x]
                if c == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                    score += 3
        dark = sum(sum(row) for row in m)
        total = s * s
        k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
        return score + max(k, 0) * 10


def qr_matrix(text: str, mask: int | None = None) -> list[list[bool]]:
    ver, data = _encode_data(text.encode("utf-8"))
    cw = _interleave(ver, data)
    best = None
    for msk in ([mask] if mask is not None else range(8)):
        q = _Matrix(ver)
        q.codewords(cw)
        q.apply_mask(msk)
        q.format_bits(msk)
        p = q.penalty() if mask is None else 0
        if best is None or p < best[0]:
            best = (p, q)
    return best[1].m


def qr_svg(text: str, border: int = 4) -> str:
    m = qr_matrix(text)
    n = len(m) + border * 2
    parts = [f"M{x + border},{y + border}h1v1h-1z" for y, row in enumerate(m) for x, dark in enumerate(row) if dark]
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<rect width="{n}" height="{n}" fill="#ffffff"/><path d="{"".join(parts)}" fill="#0b0b0f"/></svg>')
