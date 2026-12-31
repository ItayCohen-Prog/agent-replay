"""One HTTP exchange in a disposable interpreter. Only the parent sets the deadline."""

import json
import sys

import httpx


def request(endpoint, headers, body, limit):
    raw = bytearray()
    with (
        httpx.Client(timeout=None, trust_env=False, follow_redirects=False) as client,
        client.stream("POST", endpoint, headers=headers, json=body) as response,
    ):
        if not response.is_success:
            return str(response.status_code).encode()  # No error body, reason or URL.
        for chunk in response.iter_bytes():
            if len(raw) + len(chunk) > limit:
                return b"oversized"
            raw.extend(chunk)
    return b"ok\n" + raw


if __name__ == "__main__":
    sys.stdout.buffer.write(request(**json.load(sys.stdin.buffer)))
