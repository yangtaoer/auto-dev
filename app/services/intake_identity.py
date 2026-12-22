"""Only the assigned runner can open a user's browser-encrypted TFS credential."""

from __future__ import annotations

import base64
from functools import lru_cache
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ..config import settings
from .intake_brain import IntakeError
from .process_env import sanitized_process_env
from .tfs import TfsClient

LABEL = b"AutoDev story PAT v1"


@lru_cache(maxsize=4)
def keypair(root: Path):
    folder = root / "secrets"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "story-identity.pem"
    if not path.exists():
        private = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        handle, stage = tempfile.mkstemp(dir=folder)
        try:
            with os.fdopen(handle, "wb") as stream:
                if os.name == "nt":
                    opts = dict(
                        capture_output=True,
                        check=True,
                        timeout=12,
                        env=sanitized_process_env(),
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    user = subprocess.run(
                        ["whoami.exe", "/user", "/fo", "csv", "/nh"], **opts
                    )
                    sid = re.search(rb"S-1-\d+(?:-\d+)+", user.stdout)[0].decode()
                    subprocess.run(
                        [
                            "icacls.exe",
                            stage,
                            "/inheritance:r",
                            "/grant:r",
                            "*" + sid + ":F",
                            "*S-1-5-18:F",
                        ],
                        **opts,
                    )
                stream.write(
                    private.private_bytes(
                        serialization.Encoding.PEM,
                        serialization.PrivateFormat.PKCS8,
                        serialization.NoEncryption(),
                    )
                )
            try:
                os.link(stage, path)
            except FileExistsError:
                pass
        finally:
            Path(stage).unlink(missing_ok=True)
    private = serialization.load_pem_private_key(path.read_bytes(), password=None)
    pub = private.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private, dict(
        spki=base64.b64encode(pub).decode(), key_id=hashlib.sha256(pub).hexdigest()
    )


def public_key():
    return keypair(settings.data_dir)[1]


def personal_client(job, project):
    credential = job.get("credential")
    if not credential:
        if job["payload"].get("credential_revision", "service") != "service":
            raise IntakeError("个人凭据不可用，未切换服务账号")
        return None
    try:
        key, info = keypair(settings.data_dir)
        if credential["key_id"] != info["key_id"]:
            raise ValueError()
        raw = key.decrypt(
            base64.b64decode(credential["envelope"], validate=True),
            padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=LABEL,
            ),
        )
        packet = json.loads(raw)
        if (
            packet["user"] != job["actor"]["id"]
            or packet["runner"] != settings.runner_id
            or packet["runner"] != project["runner_id"]
            or not re.fullmatch(r"[A-Za-z0-9._~-]{16,160}", packet["pat"])
        ):
            raise ValueError()
        base = project["tfs_collection_url"].rstrip("/")
        uri = urlsplit(base)
        if (
            uri.username
            or uri.password
            or not uri.hostname
            or uri.query
            or uri.fragment
        ):
            raise ValueError()
        if uri.scheme != "https":
            if uri.scheme != "http" or not packet.get("intranet"):
                raise IntakeError("当前 TFS 使用内网 HTTP，请在账号管理中核对连接方式")
            addresses = socket.getaddrinfo(
                uri.hostname, uri.port or 80, type=socket.SOCK_STREAM
            )
            if not addresses or any(
                not ipaddress.ip_address(a[4][0]).is_private for a in addresses
            ):
                raise IntakeError("个人 PAT 仅允许 HTTPS 或已确认的内网 TFS")
        if base not in packet["collections"]:
            raise IntakeError("TFS 地址已变更，请重新设置本人的 PAT")
        return TfsClient(base, pat=packet["pat"])
    except IntakeError:
        raise
    except Exception:
        raise IntakeError(
            "个人 PAT 无法解密或身份不匹配，请在账号管理中重新设置"
        ) from None
