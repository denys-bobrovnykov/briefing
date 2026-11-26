"""Per-browser-session state (last report + the inputs needed to re-run / mark PDFs).

local mode : one in-memory slot (single user on their own PC).
cloud mode : one pickle per random session id in ./sessions (several users and several worker processes can share
             the app); files older than SESSION_TTL_H are deleted. Only files written by this app are unpickled and
             the session id is validated as 32 hex characters, so it cannot point anywhere else.
"""
from __future__ import annotations

import os
import pickle
import re
import secrets
import time

SID_RE = re.compile(r"^[0-9a-f]{32}$")


def new_sid() -> str:
    return secrets.token_hex(16)


class Store:
    def __init__(self, cloud: bool, folder: str, ttl_h: float = 4.0):
        self.cloud, self.folder, self.ttl = cloud, folder, ttl_h * 3600
        self._mem: dict = {}
        if cloud:
            os.makedirs(folder, mode=0o700, exist_ok=True)

    def _path(self, sid: str) -> str:
        return os.path.join(self.folder, f"{sid}.pkl")

    def get(self, sid: str) -> dict:
        if not self.cloud:
            return self._mem.setdefault("local", {})
        if not SID_RE.match(sid or ""):
            return {}
        try:
            with open(self._path(sid), "rb") as f:
                return pickle.load(f)
        except (OSError, pickle.PickleError, EOFError):
            return {}

    def put(self, sid: str, **kw) -> None:
        if not self.cloud:
            self._mem.setdefault("local", {}).update(kw)
            return
        if not SID_RE.match(sid or ""):
            return
        cur = self.get(sid)
        cur.update(kw)
        tmp = self._path(sid) + f".{os.getpid()}.tmp"
        with open(tmp, "wb") as f:
            pickle.dump(cur, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, self._path(sid))

    def purge(self) -> int:
        if not self.cloud:
            return 0
        n, now = 0, time.time()
        for fn in os.listdir(self.folder):
            p = os.path.join(self.folder, fn)
            try:
                if now - os.path.getmtime(p) > self.ttl:
                    os.remove(p)
                    n += 1
            except OSError:
                pass
        return n

    def delete(self, sid: str) -> None:
        if self.cloud and SID_RE.match(sid or ""):
            try:
                os.remove(self._path(sid))
            except OSError:
                pass
        elif not self.cloud:
            self._mem.pop("local", None)
