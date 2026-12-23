"""Process-local tickets. All operations run synchronously on the service loop."""

import secrets
import time
from collections import deque
from dataclasses import dataclass

from starlette.exceptions import HTTPException


@dataclass(frozen=True)
class Principal:
    client_id: str
    expires: float
    is_desktop: bool = False
    is_manager: bool = False
    project_link: str | None = None


@dataclass(frozen=True)
class Ticket:
    expires: float
    desktop: bool
    project_link: str | None = None


class Pairing:
    """A private pipe can mint desktop tickets. HTTP clients only mint browser tickets."""

    CODE_TTL = 120
    SESSION_TTL = 4 * 3600
    MAX_FAILURES = 5

    def __init__(self, clock=time.monotonic):
        self._now = clock
        self._desktop_id = secrets.token_hex(16)
        self._sessions: dict[str, Principal] = {}
        self._codes: dict[str, Ticket] = {}
        self._failures: deque[float] = deque()

    def issue_manager(self) -> str:
        token = secrets.token_urlsafe(32)
        self._sessions[token] = Principal(self._desktop_id, float("inf"), True, True)
        return token

    def issue_code(self, *, desktop: bool = False, project_link: str | None = None) -> str:
        if desktop and project_link:
            raise ValueError("A project grant cannot authorize a desktop client.")
        now = self._now()
        self._codes = {k: t for k, t in self._codes.items() if t.expires > now}
        if sum(t.desktop == desktop for t in self._codes.values()) >= 16:
            raise HTTPException(429, "待配对的设备过多，请稍后再试。")
        while True:
            code = (
                secrets.token_urlsafe(32)
                if desktop or project_link
                else f"{secrets.randbelow(10**8):08d}"
            )
            if code not in self._codes:
                self._codes[code] = Ticket(now + self.CODE_TTL, desktop, project_link)
                return code

    def exchange(self, code: str) -> str:
        now = self._now()
        while self._failures and self._failures[0] <= now - 60:
            self._failures.popleft()
        # Never throttle trusted, high-entropy tickets on the basis of browser guesses.
        ticket = self._codes.get(code)
        desktop = ticket is not None and ticket.desktop
        if not desktop and len(self._failures) >= self.MAX_FAILURES:
            raise HTTPException(429, "尝试次数过多，请在一分钟后重试。")
        if ticket is None or ticket.expires <= now:
            if not desktop:
                self._failures.append(now)
            raise HTTPException(401, "配对码无效或已过期，请重新获取。")
        del self._codes[code]
        self._sessions = {k: p for k, p in self._sessions.items() if p.expires > now}
        # Browser churn cannot invalidate the manager or a trusted window.
        peers = [
            k
            for k, p in self._sessions.items()
            if not p.is_manager and p.is_desktop == desktop
        ]
        if len(peers) >= 64:
            del self._sessions[peers[0]]
        token = secrets.token_urlsafe(32)
        client_id = self._desktop_id if desktop else secrets.token_hex(16)
        expires = ticket.expires if ticket.project_link else now + self.SESSION_TTL
        self._sessions[token] = Principal(client_id, expires, desktop, project_link=ticket.project_link)
        return token

    def authenticate(self, authorization: str) -> Principal:
        scheme, _, token = authorization.partition(" ")
        principal = self._sessions.get(token)
        if (
            scheme.lower() != "bearer"
            or principal is None
            or principal.expires <= self._now()
        ):
            raise HTTPException(401, "请重新配对。")
        return principal
