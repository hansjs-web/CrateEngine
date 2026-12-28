"""Remembers whether iPad / Wi-Fi access is switched on, and the secret code that paired devices must present."""
import hmac
import json
import os
import secrets


class WifiAccess:
    def __init__(self, path: str):
        self.path = path
        try:
            with open(path, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
        except (OSError, ValueError):
            saved = {}
        self.enabled = saved.get("enabled") is True
        self.code = str(saved.get("code") or "")

    def save(self):
        if not self.code:
            self.code = secrets.token_urlsafe(16)
        # Created readable by this computer's user only
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"enabled": self.enabled, "code": self.code}, fh)

    def new_code(self):
        self.code = secrets.token_urlsafe(16)

    def matches(self, offered: str) -> bool:
        return bool(self.code) and hmac.compare_digest(self.code.encode(), (offered or "").encode())
