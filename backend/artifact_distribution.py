"""Bounded streaming transfer of independently approved local repository bytes."""
import hashlib
import json
import os
import re
import stat

import httpx

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,199}")
HASH = re.compile(r"[0-9a-f]{64}")
MAX_TRANSFER_BYTES = 512 * 1024**2


async def send_approved_artifact(root, name, manifest, install_url, tls, headers):
    if (not isinstance(name, str) or not NAME.fullmatch(name)
            or not name.lower().endswith((".deb", ".rpm", ".msi", ".exe"))):
        raise ValueError("Invalid artifact name")
    items = manifest.get("artifacts")
    if not isinstance(items, list) or not 1 <= len(items) <= 256:
        raise ValueError("Invalid artifact manifest")
    matches = [item for item in items if isinstance(item, dict) and item.get("name") == name]
    if len(matches) != 1:
        raise ValueError("Artifact not uniquely authorized")
    item = matches[0]
    if (set(item) != {"name", "size", "sha256"} or type(item["size"]) is not int
            or not 0 < item["size"] <= MAX_TRANSFER_BYTES
            or not isinstance(item["sha256"], str) or not HASH.fullmatch(item["sha256"])):
        raise ValueError("Invalid artifact identity")
    encoded = json.dumps(manifest, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    # A bounded header; larger manifests need a separate staged protocol.
    if len(encoded) > 6000:
        raise ValueError("Manifest exceeds transfer header limit")
    source = os.path.join(root, name)
    if os.path.islink(source) or not stat.S_ISREG(os.lstat(source).st_mode):
        raise ValueError("Artifact is not a regular file")
    fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("Artifact is not a regular file")
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > item["size"]:
                raise ValueError("Artifact size mismatch")
            digest.update(chunk)
        if size != item["size"] or digest.hexdigest() != item["sha256"]:
            raise ValueError("Artifact integrity mismatch")
        handle.seek(0)

        async def content():
            # The receiver verifies the bytes again, including any change
            # between controller verification and transfer.
            remaining = size
            while remaining:
                chunk = handle.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("Artifact changed during transfer")
                remaining -= len(chunk)
                yield chunk

        if not install_url.endswith("/offline/install"):
            raise ValueError("Unexpected configured destination")
        url = install_url.removesuffix("/install") + "/distribute/" + name
        async with httpx.AsyncClient(timeout=120.0, verify=tls,
                                     follow_redirects=False, trust_env=False) as client:
            response = await client.post(url, content=content(), headers={
                **headers, "Content-Length": str(size),
                "Content-Type": "application/octet-stream",
                "X-PatchMaster-Artifact-Grant": encoded,
            })
    if response.status_code != 200:
        raise ValueError("Artifact transfer refused")
    result = response.json()
    if (not isinstance(result, dict) or result.get("verified") is not True
            or result.get("name") != name or result.get("size") != size
            or result.get("sha256") != item["sha256"]):
        raise ValueError("Artifact receipt mismatch")
    return result
