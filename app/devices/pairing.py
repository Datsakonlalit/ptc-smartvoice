"""รหัสจับคู่แบบใช้ครั้งเดียว: บอร์ดใหม่แลกรหัสเป็นค่าตั้งค่าของตัวเอง

รหัสอยู่ในหน่วยความจำเท่านั้น รีสตาร์ตเครื่องแม่แล้วต้องสร้างใหม่
"""

import secrets
import time
from dataclasses import dataclass

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I, easy to type on a phone
CODE_LENGTH = 8
CODE_TTL_SECONDS = 15 * 60
MAX_OPEN_CODES = 50


class PairingError(Exception):
    """The code is unknown, expired, or already used by another board."""


@dataclass
class Pairing:
    code: str
    kind: str
    node_id: str
    name: str
    gpio_pin: str
    expires_at: float
    claimed_by: str = ""


def normalize_code(raw: str) -> str:
    return "".join(ch for ch in str(raw or "").upper() if ch.isalnum())


class PairingStore:
    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._items: dict[str, Pairing] = {}

    def _prune(self) -> None:
        now = self._clock()
        self._items = {c: p for c, p in self._items.items() if p.expires_at > now}

    def reserved_node_ids(self) -> set[str]:
        self._prune()
        return {p.node_id for p in self._items.values()}

    def create(self, kind: str, node_id: str, name: str, gpio_pin: str = "") -> Pairing:
        self._prune()
        if len(self._items) >= MAX_OPEN_CODES:
            raise PairingError("มีรหัสจับคู่ค้างอยู่มากเกินไป กรุณารอ 15 นาที")
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        item = Pairing(code, kind, node_id, name, gpio_pin, self._clock() + CODE_TTL_SECONDS)
        self._items[code] = item
        return item

    def get(self, code: str) -> Pairing | None:
        self._prune()
        return self._items.get(normalize_code(code))

    def seconds_left(self, item: Pairing) -> int:
        return max(0, int(item.expires_at - self._clock()))

    def claim(self, code: str, device_id: str) -> Pairing:
        """Hand the pairing to one board. The same board may retry if the reply was lost."""
        item = self.get(code)
        if item is None:
            raise PairingError("รหัสจับคู่ไม่ถูกต้องหรือหมดอายุ")
        if item.claimed_by and item.claimed_by != device_id:
            raise PairingError("รหัสจับคู่นี้ถูกใช้กับบอร์ดอื่นแล้ว")
        item.claimed_by = device_id
        return item
