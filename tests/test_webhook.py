from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend.webhook import ProtocolWebhook


def test_signed_payload_and_snapshot_stay_outside_context() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        image = root / "matrix.jpg"
        image.write_bytes(b"image-bytes")
        notifier = ProtocolWebhook(
            url="https://example.test/webhooks/protocol-progress",
            secret="secret",
            allowed_roots=(root,),
        )
        payload = notifier.build_payload(
            protocol="BOXMini IVT",
            run_id="run-1",
            status="running",
            step=2,
            total_steps=8,
            detail="Cartridge layout verified.",
            snapshot_path=str(image),
        )
        assert payload["snapshot_base64"] == base64.b64encode(b"image-bytes").decode("ascii")
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        expected = hmac.new(b"secret", raw, hashlib.sha256).hexdigest()
        with patch("backend.webhook.urllib.request.urlopen") as urlopen:
            response = urlopen.return_value.__enter__.return_value
            response.status = 202
            result = notifier._post_sync(payload)
            request = urlopen.call_args.args[0]
        assert result == {"ok": True, "status_code": 202}
        headers = {key.lower(): value for key, value in request.header_items()}
        assert headers["x-webhook-signature"] == expected
        assert headers["x-request-id"]
        assert request.data == raw


def test_snapshot_path_must_be_inside_an_allowed_root() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        outside = root.parent / "outside.jpg"
        outside.write_bytes(b"no")
        notifier = ProtocolWebhook(
            url="https://example.test/webhooks/protocol-progress",
            secret="secret",
            allowed_roots=(root,),
        )
        try:
            notifier.build_payload(
                protocol="p", run_id="r", status="running", step=1,
                total_steps=1, detail="d", snapshot_path=str(outside),
            )
        except ValueError as exc:
            assert "capture roots" in str(exc)
        else:
            raise AssertionError("outside snapshot path was accepted")
