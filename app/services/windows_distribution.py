"""Pinned, content-addressed public Windows releases. No storage credentials here."""

import re

ORIGIN = "https://auto-dev-oss.oss-cn-chengdu.aliyuncs.com"
PREFIX = "autodev-static/v1/windows"


def object_key(version: str, digest: str) -> str:
    if not re.fullmatch(r"[0-9]+\.[0-9]+-Beta\.[0-9]+", version) or not re.fullmatch(
        "[0-9a-f]{64}", digest
    ):
        raise ValueError("Invalid Windows object identity")
    return f"{PREFIX}/{digest}/AutoDev-{version}-Windows-x64-Setup.exe"


def public_url(version: str, digest: str) -> str:
    return f"{ORIGIN}/{object_key(version, digest)}"
