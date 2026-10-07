from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any


class ProtocolWebhook:
    """Small signed notifier for protocol progress, kept outside model context."""

    def __init__(
        self,
        *,
        url: str = "",
        secret: str = "",
        secret_env: str = "PROTOCOL_WEBHOOK_SECRET",
        timeout_seconds: float = 15.0,
        max_image_bytes: int = 8_000_000,
        allowed_roots: tuple[Path, ...] = (),
    ) -> None:
        self.url = str(url or "").strip()
        self.secret = str(secret or "")
        self.secret_env = str(secret_env or "PROTOCOL_WEBHOOK_SECRET").strip()
        self.timeout_seconds = max(1.0, min(float(timeout_seconds or 15.0), 60.0))
        self.max_image_bytes = max(1_024, min(int(max_image_bytes or 8_000_000), 20_000_000))
        self.allowed_roots = tuple(path.resolve() for path in allowed_roots if path)
        self._last_event_keys: set[str] = set()

    @property
    def enabled(self) -> bool:
        parsed = urllib.parse.urlparse(self.url)
        return parsed.scheme == "https" and bool(parsed.netloc) and bool(self.secret_value())

    def secret_value(self) -> str:
        return self.secret or os.environ.get(self.secret_env, "")

    def _safe_snapshot(self, snapshot_path: str | None) -> tuple[str, str] | None:
        raw = str(snapshot_path or "").strip()
        if not raw:
            return None
        path = Path(raw).expanduser().resolve()
        if self.allowed_roots and not any(path == root or root in path.parents for root in self.allowed_roots):
            raise ValueError("snapshot_path is outside the configured Dashboard capture roots")
        if not path.is_file():
            raise FileNotFoundError(f"Snapshot does not exist: {path}")
        if path.stat().st_size > self.max_image_bytes:
            raise ValueError(f"Snapshot exceeds the {self.max_image_bytes}-byte webhook limit")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return encoded, path.name

    def build_payload(
        self,
        *,
        protocol: str,
        run_id: str,
        status: str,
        step: int | str,
        total_steps: int | str,
        detail: str,
        snapshot_path: str | None = None,
    ) -> dict[str, Any]:
        image = self._safe_snapshot(snapshot_path)
        payload: dict[str, Any] = {
            "message": (
                f"{str(protocol).strip() or 'DropLogic protocol'}\n"
                f"Run: {str(run_id).strip()}\n"
                f"Status: {str(status).strip().lower()}\n"
                f"Step: {step}/{total_steps}\n"
                f"{str(detail).strip()}"
            ),
        }
        if image is not None:
            payload["snapshot_base64"], payload["snapshot_filename"] = image
        return payload

    def _post_sync(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "enabled": False, "error": "Protocol webhook is not configured."}
        raw_body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(self.secret_value().encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        request = urllib.request.Request(
            self.url,
            data=raw_body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Webhook-Signature": signature,
                "X-Request-ID": str(uuid.uuid4()),
                "User-Agent": "droplogic-dashboard/1.0",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                return {"ok": 200 <= int(response.status) < 300, "status_code": int(response.status)}
        except urllib.error.HTTPError as exc:
            return {"ok": False, "status_code": int(exc.code), "error": str(exc)}
        except Exception as exc:  # network failures must not stop the run
            return {"ok": False, "error": str(exc)}

    async def send(
        self,
        *,
        protocol: str,
        run_id: str,
        status: str,
        step: int | str,
        total_steps: int | str,
        detail: str,
        snapshot_path: str | None = None,
    ) -> dict[str, Any]:
        payload = self.build_payload(
            protocol=protocol,
            run_id=run_id,
            status=status,
            step=step,
            total_steps=total_steps,
            detail=detail,
            snapshot_path=snapshot_path,
        )
        return await asyncio.to_thread(self._post_sync, payload)

    async def send_once(self, key: str, **kwargs: Any) -> dict[str, Any]:
        event_key = str(key or "").strip()
        if event_key and event_key in self._last_event_keys:
            return {"ok": True, "deduplicated": True}
        if event_key:
            self._last_event_keys.add(event_key)
        return await self.send(**kwargs)
