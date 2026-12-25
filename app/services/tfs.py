from __future__ import annotations

import base64
import hashlib
import html
import mimetypes
import re
import subprocess
import logging
import time
import uuid
from datetime import UTC, datetime
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

import httpx

from ..config import settings
from .process_env import sanitized_process_env


STORY_TAG_PREFIX = "AutoDev-Story-"
DELIVERY_ARTIFACTS_FIELD = "Custom.0bb5cb34-6fb8-4a13-9508-166612ddb2b8"
ACTUAL_DELIVERY_VERSION_FIELD = "Custom.adf4ae15-611e-4565-9f47-a9f24561efa9"
LICENSE_PROVINCE_FIELD = "Custom.e10bed6e-1009-4289-9f71-462a10698ab5"
LICENSE_PRODUCT_FIELD = "Custom.e6ec2a4e-66c5-4d4d-85fc-72a4cfb8abaf"
LICENSE_PRODUCT_LINE_FIELD = "Custom.ba3bada3-5db5-489c-8566-6ef7e5790912"
LICENSE_REGION_FIELD = "Custom.4662e0f8-1a77-4dea-babc-04ddef70fb46"
LICENSE_PURPOSE_FIELD = "Custom.979182e5-279b-40ad-92bf-8876c59b5c78"
TIANFU_REVIEW_PROJECT = "tianfu-section"
CHONGQING_REVIEW_PROJECT = "chongqing-dispatch-network-command"
CHONGQING_REVIEW_REPOSITORIES = frozenset({
    "dcsd-certify-ui-chongqing", "dcsd-common-srv-chongqing", "dcsd-direct-ui-chongqing",
    "dcsd-homepage-ui-chongqing", "dcsd-machineset-ui-chongqing", "dcsd-notice-srv-chongqing",
    "dcsd-notice-ui-chongqing", "dcsd-permit-ui-chongqing", "dcsd-report-ui-chongqing",
})
TIANFU_REVIEW_REPOSITORIES = frozenset({
    "th-oms-po-limit-module-parent", "th-oms-po-limit-vue", "th-oms-starter-vue",
    "th-oms-tile-starter", "th-oms-po-limit",
})
LICENSE_REQUESTED_AT_FIELD = "Custom.19699ae0-2390-4bf6-9052-47a7649c9481"


@dataclass(slots=True)
class RepositoryInfo:
    project: str
    name: str
    id: str
    project_id: str


class TfsError(RuntimeError):
    pass


class TfsConnectionError(TfsError):
    """A read failed after bounded retries; no remote mutation was attempted."""


class TfsPullRequestNotEditableError(TfsError):
    """TFS rejected an edit because of the pull request's state."""


class TfsPermissionError(TfsError):
    """TFS explicitly denied authentication or access."""


class TfsReviewPermissionError(TfsError):
    """The configured reviewer cannot satisfy this pull request's review policy."""


def recoverable_preflight_failure(detail: dict) -> bool:
    """Only resume a failed read before any new submission, never uncertain writes."""
    message = str(detail.get("error_message") or "").lower()
    return (
        detail.get("status") == "failed" and detail.get("current_step") == "validate"
        and not detail.get("pr_id")
        and not any(state.get("pr_id") for state in detail.get("repository_states") or [])
        and any(marker in message for marker in ("winerror 10053", "winerror 10054", "tfs 读取连接中断", "tfs 读取暂时不可用"))
        and bool(detail.get("codex_thread_id") and detail.get("repository_states"))
    )


class TfsClient:
    REQUIREMENT_IMAGE_BYTES = 20 * 1024 * 1024

    def __init__(self, base_url: str, pat: str | None = None, *, review_project: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.pat = pat if pat is not None else settings.tfs_pat
        self.review_project = review_project

    def _review_credentials(self) -> tuple[str, str]:
        if self.review_project == CHONGQING_REVIEW_PROJECT:
            return settings.tfs_chongqing_reviewer_id, settings.tfs_chongqing_reviewer_pat
        if self.review_project == TIANFU_REVIEW_PROJECT:
            return settings.tfs_tianfu_reviewer_id, settings.tfs_tianfu_reviewer_pat
        return settings.tfs_reviewer_id, settings.tfs_reviewer_pat

    def _client(self, pat: str | None = None) -> httpx.Client:
        token = self.pat if pat is None else pat
        if not token:
            raise TfsError("未配置 TFS_PAT")
        return httpx.Client(auth=httpx.BasicAuth("", token), timeout=30, trust_env=False)

    def _request(self, method: str, url: str, *, pat: str | None = None, **kwargs):
        # A fresh client also discards aborted Windows/antivirus keep-alive sockets.
        # Never replay writes: a lost response does not mean TFS rejected a build/PR.
        attempts = 5 if method.upper() in {"GET", "HEAD"} else 1
        for attempt in range(attempts):
            try:
                with self._client(pat) as client:
                    response = client.request(method, url, **kwargs)
                if response.status_code not in {408, 429, 502, 503, 504}:
                    break
                if attempt == attempts - 1:
                    if attempts > 1:
                        raise TfsConnectionError(f"TFS 读取暂时不可用（HTTP {response.status_code}），已重试 {attempts} 次；工作现场已保留")
                    break
            except httpx.TransportError as exc:
                if attempt == attempts - 1:
                    if attempts > 1:
                        raise TfsConnectionError(f"TFS 读取连接中断，已重试 {attempts} 次；工作现场已保留（{type(exc).__name__}）") from exc
                    raise TfsError("TFS 写入连接中断，结果未知；请核对远端结果，系统未重复提交") from exc
            delay = min(2 ** attempt, 8)
            logging.getLogger(__name__).warning("TFS 只读连接暂时异常，%s 秒后重试 (%s/%s)", delay, attempt + 2, attempts)
            time.sleep(delay)
        if response.is_error:
            detail = response.text[:1000]
            message = f"TFS {method} {url} 返回 {response.status_code}: {detail}"
            if response.status_code in {401, 403} or (response.status_code == 400 and "TF401027:" in detail):
                raise TfsPermissionError(message)
            if response.status_code == 400 and "TF401181:" in detail:
                raise TfsPullRequestNotEditableError(message)
            raise TfsError(message)
        return response.json()

    def get_work_item(self, work_item_id: int) -> dict:
        url = f"{self.base_url}/_apis/wit/workitems/{work_item_id}?$expand=relations&api-version=2.0"
        item = self._request("GET", url)
        fields = item.get("fields", {})
        return {
            "id": item.get("id"),
            "revision": item.get("rev"),
            "title": fields.get("System.Title", ""),
            "state": fields.get("System.State", ""),
            "work_item_type": fields.get("System.WorkItemType", ""),
            "area_path": fields.get("System.AreaPath", ""),
            "iteration_path": fields.get("System.IterationPath", ""),
            "description": fields.get("System.Description", ""),
            "acceptance_criteria": fields.get("Microsoft.VSTS.Common.AcceptanceCriteria", ""),
            "is_autodev_story": any(
                tag.strip().startswith(STORY_TAG_PREFIX) or (
                    fields.get("System.WorkItemType") == "用户情景" and tag.strip().startswith("AutoDev-Daily-"))
                for tag in (fields.get("System.Tags") or "").split(";")
            ),
            "actual_delivery_version": fields.get(ACTUAL_DELIVERY_VERSION_FIELD, ""),
            "delivery_artifacts": fields.get(DELIVERY_ARTIFACTS_FIELD, ""),
            "relations": item.get("relations", []),
        }

    @staticmethod
    def _requirement_image_sources(work_item: dict) -> list[tuple[str, str]]:
        """Collect image references from rich-text fields and AttachedFile relations."""
        sources: list[tuple[str, str]] = []
        seen: set[str] = set()

        def add(source: str, name: str = "") -> None:
            normalized = html.unescape(str(source or "")).strip()
            if not normalized or normalized in seen:
                return
            seen.add(normalized)
            resolved_name = str(name or "").strip()
            if not resolved_name:
                resolved_name = unquote(parse_qs(urlsplit(normalized).query).get("fileName", [""])[0])
            sources.append((normalized, resolved_name))

        for field_name in ("description", "acceptance_criteria"):
            value = str(work_item.get(field_name) or "")
            for match in re.finditer(
                r"<img\b[^>]*?\bsrc\s*=\s*(['\"])(.*?)\1",
                value,
                flags=re.IGNORECASE | re.DOTALL,
            ):
                add(match.group(2))

        image_extensions = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
        for relation in work_item.get("relations") or []:
            if not isinstance(relation, dict) or str(relation.get("rel") or "").casefold() != "attachedfile":
                continue
            attributes = relation.get("attributes") or {}
            name = str(attributes.get("name") or attributes.get("comment") or "").strip()
            url = str(relation.get("url") or "").strip()
            query_name = parse_qs(urlsplit(url).query).get("fileName", [""])[0]
            candidate = name or unquote(query_name)
            if Path(candidate).suffix.casefold() in image_extensions:
                add(url, candidate)
        return sources

    @classmethod
    def _requirement_attachment_sources(cls, work_item: dict) -> list[tuple[str, str]]:
        sources = dict(cls._requirement_image_sources(work_item))
        for relation in work_item.get('relations') or []:
            if not isinstance(relation, dict) or str(relation.get('rel') or '').casefold() != 'attachedfile':
                continue
            source = html.unescape(str(relation.get('url') or '')).strip()
            attributes = relation.get('attributes') or {}
            name = str(attributes.get('name') or '').strip()
            if not name:
                name = parse_qs(urlsplit(source).query).get('fileName', [''])[0]
            if source:
                sources[source] = name or sources.get(source, '')
        return list(sources.items())

    def _download_requirement_attachment(self, source: str) -> tuple[bytes, str]:
        if source.casefold().startswith('data:image/'):
            return self._download_requirement_image(source)
        url = urljoin(self.base_url + '/', source)
        base = urlsplit(self.base_url)
        with self._client() as client:
            for _ in range(6):
                parsed = urlsplit(url)
                if (parsed.scheme, parsed.hostname, parsed.port) != (base.scheme, base.hostname, base.port) or parsed.username or parsed.password:
                    raise TfsError('需求附件地址不属于当前 TFS 服务')
                with client.stream('GET', url, follow_redirects=False) as response:
                    if response.is_redirect:
                        location = response.headers.get('location')
                        if not location:
                            raise TfsError('需求附件重定向缺少目标地址')
                        url = urljoin(url, location)
                        continue
                    if response.is_error:
                        raise TfsError(f'TFS 需求附件下载返回 {response.status_code}')
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                    return bytes(content), response.headers.get('content-type', '')
        raise TfsError('需求附件重定向次数过多')

    def download_requirement_attachments(self, work_item: dict, destination: Path) -> dict:
        files, errors = [], []
        for index, (source, suggested_name) in enumerate(self._requirement_attachment_sources(work_item), 1):
            try:
                content, content_type = self._download_requirement_attachment(source)
                if not content:
                    continue
                destination.mkdir(parents=True, exist_ok=True)
                name = suggested_name.replace('\\', '/').rsplit('/', 1)[-1]
                extension = self._image_extension(content, content_type, name)
                suffix = extension or Path(name).suffix or mimetypes.guess_extension(content_type.split(';', 1)[0]) or '.bin'
                if content.startswith(b'%PDF-'):
                    suffix = '.pdf'
                stem = re.sub(r'[^\w.()-]+', '-', Path(name).stem).strip('-.')[:100] or 'attachment'
                path = destination / f'{index:03d}-{stem}{suffix}'
                temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.pending')
                try:
                    temporary.write_bytes(content)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
                files.append({'name': name or path.name, 'path': str(path.resolve()), 'image': bool(extension),
                              'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()})
            except (OSError, ValueError, TfsError, httpx.HTTPError) as exc:
                errors.append(f'{suggested_name or "第 " + str(index) + " 个附件"}：{exc}')
        return {'files': files, 'errors': errors}

    @staticmethod
    def _image_extension(content: bytes, content_type: str, suggested_name: str) -> str:
        allowed = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
        if content.startswith(b"\x89PNG\r\n\x1a\n"):
            return ".png"
        if content.startswith(b"\xff\xd8\xff"):
            return ".jpg"
        if content.startswith((b"GIF87a", b"GIF89a")):
            return ".gif"
        if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
            return ".webp"
        if content.startswith(b"BM"):
            return ".bmp"
        if content.startswith((b"II*\x00", b"MM\x00*")):
            return ".tiff"
        normalized = content_type.split(";", 1)[0].strip().casefold()
        mapped = mimetypes.guess_extension(normalized) if normalized.startswith("image/") else None
        if mapped == ".jpe":
            return ".jpg"
        if mapped in allowed:
            return ".jpg" if mapped == ".jpeg" else mapped
        suffix = Path(suggested_name).suffix.casefold()
        if normalized.startswith("image/") and suffix in allowed:
            return ".jpg" if suffix == ".jpeg" else suffix
        return ""

    def _download_requirement_image(self, source: str) -> tuple[bytes, str]:
        if source.casefold().startswith("data:image/"):
            header, separator, payload = source.partition(",")
            if not separator or ";base64" not in header.casefold():
                raise TfsError("内嵌需求图片不是受支持的 base64 格式")
            try:
                content = base64.b64decode(payload, validate=True)
            except ValueError as exc:
                raise TfsError("内嵌需求图片 base64 无效") from exc
            if len(content) > self.REQUIREMENT_IMAGE_BYTES:
                raise TfsError("内嵌需求图片超过 20 MB 限制")
            return content, header[5:].split(";", 1)[0]

        url = urljoin(self.base_url + "/", source)
        base_host = urlsplit(self.base_url).hostname
        if urlsplit(url).scheme not in {"http", "https"} or urlsplit(url).hostname != base_host:
            raise TfsError("需求图片地址不属于当前 TFS 服务")
        try:
            with self._client() as client:
                response = client.get(url, follow_redirects=True)
        except httpx.HTTPError as exc:
            raise TfsError(f"TFS 需求图片下载失败：{exc}") from exc
        if response.is_error:
            raise TfsError(f"TFS 需求图片下载返回 {response.status_code}")
        if urlsplit(str(response.url)).hostname != base_host:
            raise TfsError("TFS 需求图片重定向到了非受信地址")
        if len(response.content) > self.REQUIREMENT_IMAGE_BYTES:
            raise TfsError("TFS 需求图片超过 20 MB 限制")
        return response.content, response.headers.get("content-type", "")

    def download_requirement_images(self, work_item: dict, destination: Path) -> dict[str, list[str]]:
        """Download TFS-protected requirement images for local Codex inspection."""
        paths: list[str] = []
        errors: list[str] = []
        destination.mkdir(parents=True, exist_ok=True)
        for index, (source, suggested_name) in enumerate(self._requirement_image_sources(work_item), 1):
            try:
                content, content_type = self._download_requirement_image(source)
                if not content:
                    raise TfsError("图片内容为空")
                extension = self._image_extension(content, content_type, suggested_name)
                if not extension:
                    raise TfsError("附件内容不是受支持的图片格式")
                stem = re.sub(r"[^0-9A-Za-z._-]+", "-", Path(suggested_name).stem).strip("-.")
                target = destination / f"{index:02d}-{stem or 'requirement-image'}{extension}"
                target.write_bytes(content)
                paths.append(str(target.resolve()))
            except (OSError, TfsError) as exc:
                errors.append(f"第 {index} 张需求图片：{exc}")
        return {"paths": paths, "errors": errors}

    def update_delivery_artifacts(self, work_item_id: int, html_value: str) -> None:
        patch = [{"op": "add", "path": f"/fields/{DELIVERY_ARTIFACTS_FIELD}", "value": html_value}]
        self._request(
            "PATCH",
            f"{self.base_url}/_apis/wit/workitems/{work_item_id}?api-version=2.0",
            json=patch,
            headers={"Content-Type": "application/json-patch+json"},
        )

    def complete_analysis(
        self,
        work_item_id: int,
        html_value: str,
        *,
        actual_version: str = "V1.0",
        resolved_state: str = "已解决",
    ) -> dict:
        """Use the same completion convention for reports; V1.0 is not proof of a code release."""
        return self.complete_delivery(
            work_item_id, html_value, actual_version=actual_version, resolved_state=resolved_state,
        )

    def complete_delivery(
        self,
        work_item_id: int,
        html_value: str,
        *,
        actual_version: str = "V1.0",
        resolved_state: str = "已解决",
    ) -> dict:
        """Close the delivery loop on TFS with one atomic work-item update."""
        work_item = self.get_work_item(work_item_id)
        previous_state = str(work_item.get("state") or "")
        # A lost PATCH response may already have applied all three fields. Only
        # reconcile as success if the state, version AND delivery record match.
        if (previous_state == resolved_state
                and work_item.get("actual_delivery_version") == actual_version
                and work_item.get("delivery_artifacts") == html_value):
            return {"previous_state": previous_state, "state": previous_state, "actual_version": actual_version}
        patch = [
            {"op": "add", "path": f"/fields/{DELIVERY_ARTIFACTS_FIELD}", "value": html_value},
            {"op": "add", "path": f"/fields/{ACTUAL_DELIVERY_VERSION_FIELD}", "value": actual_version},
        ]
        if previous_state != resolved_state:
            patch.append(
                {"op": "replace", "path": "/fields/System.State", "value": resolved_state}
            )
        if work_item.get("revision") is not None:
            patch.insert(0, {"op": "test", "path": "/rev", "value": work_item["revision"]})
        updated = self._request(
            "PATCH",
            f"{self.base_url}/_apis/wit/workitems/{work_item_id}?api-version=2.0",
            json=patch,
            headers={"Content-Type": "application/json-patch+json"},
        )
        fields = updated.get("fields", {})
        if fields.get("System.State") != resolved_state or fields.get(ACTUAL_DELIVERY_VERSION_FIELD) != actual_version:
            raise TfsError("TFS 完成回写未确认目标状态或实际交付版本，不能标记交付成功；请核对远端结果后重试")
        return {
            "previous_state": previous_state,
            "state": fields.get("System.State", resolved_state),
            "actual_version": fields.get(ACTUAL_DELIVERY_VERSION_FIELD, actual_version),
        }

    def create_license_application(
        self,
        *,
        request_id: str,
        source_work_item_id: int,
        delivery_project_name: str,
        screenshot_sources: list[tuple[str, str]],
    ) -> dict:
        """Create one idempotent License request with merge screenshots embedded as TFS attachments."""
        if not screenshot_sources:
            raise TfsError("截图交付没有可用于 License 申请的合并截图")

        license_project = settings.tfs_license_project
        project_path = quote(license_project, safe="")
        request_tag = f"AutoDev-{request_id}"
        wiql = {
            "query": (
                "SELECT [System.Id] FROM WorkItems "
                "WHERE [System.TeamProject] = @Project "
                "AND [System.WorkItemType] = 'License授权申请' "
                f"AND [System.Tags] CONTAINS '{request_tag}' "
                "ORDER BY [System.Id] DESC"
            )
        }
        existing = self._request(
            "POST",
            f"{self.base_url}/{project_path}/_apis/wit/wiql?api-version=2.0",
            json=wiql,
        ).get("workItems", [])
        if existing:
            item = self._request(
                "GET",
                f"{self.base_url}/_apis/wit/workitems/{existing[0]['id']}?api-version=2.0",
            )
            return {
                "id": int(item["id"]),
                "url": self._work_item_web_url(item, license_project),
                "title": str((item.get("fields") or {}).get("System.Title") or "License 授权申请"),
                "created": False,
            }

        image_tags: list[str] = []
        attachment_relations: list[dict] = []
        for index, (display_name, source) in enumerate(screenshot_sources, 1):
            content = self._read_delivery_image(source)
            safe_stem = re.sub(r"[^a-zA-Z0-9_.-]+", "-", Path(display_name).stem).strip("-")
            file_name = f"autodev-{source_work_item_id}-{index}-{safe_stem or 'merge'}.png"
            attachment = self._request(
                "POST",
                f"{self.base_url}/_apis/wit/attachments?fileName={quote(file_name, safe='')}&api-version=2.0",
                content=content,
                headers={"Content-Type": "application/octet-stream"},
            )
            attachment_url = str(attachment.get("url") or "")
            if not attachment_url:
                raise TfsError(f"TFS 未返回第 {index} 张合并截图的附件地址")
            image_tags.append(
                f'<div style="margin:0 0 14px 0"><img src="{html.escape(attachment_url, quote=True)}" '
                f'alt="{html.escape(display_name, quote=True)}" style="max-width:100%;height:auto" width="1100"></div>'
            )
            attachment_relations.append(
                {
                    "op": "add",
                    "path": "/relations/-",
                    "value": {
                        "rel": "AttachedFile",
                        "url": attachment_url,
                        "attributes": {"comment": f"AutoDev PR 合并截图：{display_name}"},
                    },
                }
            )

        province = "重庆" if "重庆" in delivery_project_name else "四川"
        title = f"【{delivery_project_name}】现场自测包申请"
        description = (
            "<div>"
            f'<p><strong>AutoDev 自动研发交付合并凭证 · TFS #{source_work_item_id}</strong></p>'
            + "".join(image_tags)
            + "</div>"
        )
        requested_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        patch = [
            {"op": "add", "path": "/fields/System.Title", "value": title},
            {"op": "add", "path": "/fields/System.AssignedTo", "value": settings.tfs_license_assignee},
            {"op": "add", "path": "/fields/System.Description", "value": description},
            {"op": "add", "path": "/fields/System.Tags", "value": f"AutoDev; {request_tag}; TFS-{source_work_item_id}"},
            {"op": "add", "path": f"/fields/{LICENSE_PROVINCE_FIELD}", "value": province},
            {"op": "add", "path": f"/fields/{LICENSE_PRODUCT_FIELD}", "value": settings.tfs_license_product},
            {"op": "add", "path": f"/fields/{LICENSE_PRODUCT_LINE_FIELD}", "value": settings.tfs_license_product_line},
            {"op": "add", "path": f"/fields/{LICENSE_REGION_FIELD}", "value": settings.tfs_license_region},
            {"op": "add", "path": f"/fields/{LICENSE_PURPOSE_FIELD}", "value": settings.tfs_license_purpose},
            {"op": "add", "path": f"/fields/{LICENSE_REQUESTED_AT_FIELD}", "value": requested_at},
            *attachment_relations,
        ]
        item = self._request(
            "POST",
            f"{self.base_url}/{project_path}/_apis/wit/workitems/${quote('License授权申请', safe='')}?api-version=2.0",
            json=patch,
            headers={"Content-Type": "application/json-patch+json"},
        )
        return {
            "id": int(item["id"]),
            "url": self._work_item_web_url(item, license_project),
            "title": title,
            "created": True,
        }

    @staticmethod
    def _read_delivery_image(source: str) -> bytes:
        local_path = Path(source)
        if local_path.is_file():
            content = local_path.read_bytes()
        elif source.startswith(("http://", "https://")):
            with httpx.Client(timeout=60, follow_redirects=True, trust_env=False) as client:
                response = client.get(source)
            if response.is_error:
                raise TfsError(f"下载合并截图失败：HTTP {response.status_code}")
            content = response.content
        else:
            raise TfsError(f"合并截图不存在：{source}")
        if not content:
            raise TfsError("合并截图内容为空")
        return content

    def _work_item_web_url(self, item: dict, project: str) -> str:
        linked = str((((item.get("_links") or {}).get("html") or {}).get("href") or ""))
        if linked:
            return linked
        return f"{self.base_url}/{quote(project, safe='')}/_workitems/edit/{item['id']}"

    @staticmethod
    def parse_origin(repo_path: str) -> tuple[str, str]:
        result = subprocess.run(
            ["git", "-C", repo_path, "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=sanitized_process_env(),
            check=False,
        )
        if result.returncode:
            raise TfsError(f"无法读取仓库 origin: {result.stderr.strip()}")
        origin = result.stdout.strip().rstrip("/").removesuffix(".git")
        match = re.search(r"/DefaultCollection/([^/]+)/_git/([^/]+)$", origin, re.IGNORECASE)
        if not match:
            raise TfsError(f"仓库不是可识别的 TFS Git 地址: {origin}")
        return unquote(match.group(1)), unquote(match.group(2))

    def repository_info(self, repo_path: str) -> RepositoryInfo:
        project, repo_name = self.parse_origin(repo_path)
        url = f"{self.base_url}/{quote(project, safe='')}/_apis/git/repositories?api-version=2.0"
        data = self._request("GET", url)
        for repo in data.get("value", []):
            if repo.get("name", "").casefold() == repo_name.casefold():
                return RepositoryInfo(
                    project=project,
                    name=repo_name,
                    id=repo["id"],
                    project_id=repo["project"]["id"],
                )
        raise TfsError(f"TFS 项目 {project} 中未找到仓库 {repo_name}")

    def create_pull_request(
        self,
        repo_path: str,
        source_branch: str,
        target_branch: str,
        title: str,
        work_item_id: int,
        description: str,
        *,
        auto_complete: bool = True,
    ) -> dict:
        repo = self.repository_info(repo_path)
        project_path = quote(repo.project, safe="")
        source_ref = f"refs/heads/{source_branch}"
        target_ref = f"refs/heads/{target_branch}"
        collection = f"{self.base_url}/{project_path}/_apis/git/repositories/{repo.id}/pullRequests"
        active = self._request(
            "GET",
            collection,
            params={
                "searchCriteria.status": "active",
                "searchCriteria.sourceRefName": source_ref,
                "searchCriteria.targetRefName": target_ref,
                "api-version": "2.0",
            },
        ).get("value", [])
        active=[p for p in active if p.get('sourceRefName')==source_ref and p.get('targetRefName')==target_ref]
        if len(active)>1:
            raise TfsError('相同源分支和目标分支存在多个活跃 PR，拒绝不明确的复用')
        if active:
            pr = self._request(
                "PATCH",
                f"{collection}/{active[0]['pullRequestId']}?api-version=2.0",
                json={"title": title, "description": description},
            )
        else:
            pr = self._request(
                "POST",
                f"{collection}?api-version=2.0",
                json={
                    "sourceRefName": source_ref,
                    "targetRefName": target_ref,
                    "title": title,
                    "description": description,
                },
            )

        if auto_complete:
            pr = self._enable_auto_complete(f"{collection}/{pr['pullRequestId']}?api-version=2.0", pr)

        linked = self._ensure_work_item_link(repo, int(pr["pullRequestId"]), work_item_id)
        web_url = (
            f"{self.base_url}/{quote(repo.project, safe='')}/_git/"
            f"{quote(repo.name, safe='')}/pullrequest/{pr['pullRequestId']}"
        )
        return {
            "PullRequestId": pr["pullRequestId"],
            "Status": pr.get("status"),
            "Title": pr.get("title"),
            "SourceBranch": source_branch,
            "TargetBranch": target_branch,
            "Project": repo.project,
            "Repository": repo.name,
            "WorkItemId": work_item_id,
            "WorkItemLinked": linked,
            "AutoCompleteEnabled": bool(pr.get("autoCompleteSetBy")),
            "DeleteSourceBranch": bool((pr.get("completionOptions") or {}).get("deleteSourceBranch")),
            "WebUrl": web_url,
            "ApiUrl": pr.get("url"),
        }

    def _ensure_work_item_link(self, repo: RepositoryInfo, pr_id: int, work_item_id: int) -> bool:
        project_path = quote(repo.project, safe="")
        pr_work_items_url = (
            f"{self.base_url}/{project_path}/_apis/git/repositories/{repo.id}"
            f"/pullRequests/{pr_id}/workitems?api-version=2.0"
        )
        existing = self._request("GET", pr_work_items_url).get("value", [])
        if any(str(item.get("id")) == str(work_item_id) for item in existing):
            return True

        artifact_url = f"vstfs:///Git/PullRequestId/{repo.project_id}%2F{repo.id}%2F{pr_id}"
        work_item_url = f"{self.base_url}/_apis/wit/workitems/{work_item_id}?$expand=relations&api-version=2.0"
        work_item = self._request("GET", work_item_url)
        if any(relation.get("url") == artifact_url for relation in work_item.get("relations", [])):
            return True
        patch = [
            {
                "op": "add",
                "path": "/relations/-",
                "value": {
                    "rel": "ArtifactLink",
                    "url": artifact_url,
                    "attributes": {"name": "Pull Request"},
                },
            }
        ]
        self._request(
            "PATCH",
            f"{self.base_url}/_apis/wit/workitems/{work_item_id}?api-version=2.0",
            json=patch,
            headers={"Content-Type": "application/json-patch+json"},
        )
        return True

    def _completed_pull_request_after_edit_error(self, url: str, error: TfsPullRequestNotEditableError) -> dict:
        current = self._request("GET", url)
        if current.get("status") != "completed":
            raise error
        return current

    def _enable_auto_complete(self, url: str, pr: dict) -> dict:
        if pr.get("status") == "completed":
            return pr
        creator_id = (pr.get("createdBy") or {}).get("id")
        if not creator_id:
            raise TfsError("PR 响应缺少 createdBy.id，无法启用自动完成")
        try:
            updated = self._request(
                "PATCH",
                url,
                json={
                    "autoCompleteSetBy": {"id": creator_id},
                    "completionOptions": {"deleteSourceBranch": True},
                },
            )
        except TfsPullRequestNotEditableError as exc:
            return self._completed_pull_request_after_edit_error(url, exc)
        if updated.get("status") != "completed" and not updated.get("autoCompleteSetBy"):
            raise TfsError("TFS 未确认启用 PR 自动完成")
        return updated

    @staticmethod
    def _require_pull_request_commits(
        pr: dict, pr_id: int, expected_source: str | None, expected_merge: str | None,
    ) -> None:
        if expected_source and (pr.get("lastMergeSourceCommit") or {}).get("commitId") != expected_source:
            raise TfsError(f"PR #{pr_id} 的源提交已变化，无法继续自动审核")
        if expected_merge and (pr.get("lastMergeCommit") or {}).get("commitId") != expected_merge:
            raise TfsError(f"PR #{pr_id} 的合并预览已变化，正在等待重新扫描")

    @staticmethod
    def _pending_required_reviewers(pr: dict) -> list[dict]:
        return [item for item in (pr.get("reviewers") or [])
                if item.get("isRequired") is True and item.get("id") and (item.get("vote") or 0) < 5]

    def _require_review_groups(self, pr: dict, reviewer_id: str, reviewer_pat: str, pr_id: int) -> set[str]:
        required = {item["id"].casefold(): item for item in self._pending_required_reviewers(pr)
                    if item["id"].casefold() != reviewer_id.casefold()}
        if not required:
            return set()
        account_id = reviewer_id.casefold()
        directory = self._request(
            "GET", f"{self.base_url}/_apis/identities", pat=reviewer_pat,
            params={"identityIds": ",".join([account_id, *required]), "queryMembership": "Expanded", "api-version": "4.1"},
        )
        identities = {str(item.get("id") or "").casefold(): item for item in directory.get("value", [])}
        actor = identities.get(account_id)
        if not actor or not actor.get("descriptor") or any(not identities.get(key, {}).get("descriptor") for key in required):
            raise TfsError(f"PR #{pr_id} 暂无法核对 TFS 必审组资格")
        missing = []
        for key, reviewer in required.items():
            group = identities[key]
            if (actor["descriptor"] not in (group.get("members") or [])
                    and group.get("descriptor") not in (actor.get("memberOf") or [])):
                missing.append(reviewer.get("displayName") or group.get("providerDisplayName") or key)
        if missing:
            raise TfsReviewPermissionError(f"PR #{pr_id} 需要「{'、'.join(missing)}」审核，自动审核账号缺少对应资格")
        return set(required)

    def approve_pull_request(
        self, repo_path: str, pr_id: int, *, expected_source: str | None = None, expected_merge: str | None = None,
    ) -> bool:
        """Ensure approval before auto-complete. Return False for a PR already merged."""
        repo = self.repository_info(repo_path)
        url = f"{self.base_url}/{quote(repo.project, safe='')}/_apis/git/repositories/{repo.id}/pullRequests/{pr_id}"
        pr_url = f"{url}?api-version=2.0"
        pr = self._request("GET", pr_url)
        status = pr.get("status")
        if status == "completed":
            return False
        if status != "active":
            raise TfsError(f"PR #{pr_id} 状态为 {status or '未知'}，无法自动审核")
        chongqing = self.review_project == CHONGQING_REVIEW_PROJECT
        scoped = chongqing or self.review_project == TIANFU_REVIEW_PROJECT
        region = "重庆市调" if chongqing else "天府断面"
        if scoped:
            collection = self.base_url.casefold()
            name = repo.name.casefold()
            if chongqing:
                allowed = repo.project.casefold() == "dcs" and (
                    (name in CHONGQING_REVIEW_REPOSITORIES and pr.get("targetRefName") == "refs/heads/dev")
                    or (name == "dcsd-springboot-starter" and pr.get("targetRefName") == "refs/heads/chongqing")
                )
            else:
                allowed = repo.project.casefold() == "dcoms" and name in TIANFU_REVIEW_REPOSITORIES
            if collection not in {"http://dev.tellhowsoft.com/defaultcollection", "https://dev.tellhowsoft.com/defaultcollection"} or not allowed:
                raise TfsError("重庆市调审核凭据仅适用于登记的 DCS 仓库及目标分支" if chongqing else "天府断面审核凭据仅适用于登记的 DCOMS 仓库")
            if not re.fullmatch(r"[a-fA-F0-9]{40}", expected_source or ""):
                raise TfsError(f"PR #{pr_id} 缺少已通过校验的源提交")
        self._require_pull_request_commits(pr, pr_id, expected_source, expected_merge)
        reviewer_id, reviewer_pat = self._review_credentials()
        if scoped and not (reviewer_id and reviewer_pat):
            raise TfsError(f"{region}自动审核需要配置独立审核账号与 PAT")
        if not (reviewer_id and reviewer_pat):
            raise TfsError("四川自动审核需要配置 TFS_REVIEWER_PAT 和 TFS_REVIEWER_ID")
        if chongqing:
            if str((pr.get("createdBy") or {}).get("id") or "").casefold() == reviewer_id.casefold():
                raise TfsReviewPermissionError(f"PR #{pr_id} 作者不能使用重庆市调审核账号自审")
            if any((item.get("vote") or 0) < 0 for item in pr.get("reviewers") or []):
                raise TfsReviewPermissionError(f"PR #{pr_id} 已有反对票，需人工复核")
        if not self._reviewer_approved(pr, reviewer_id):
            if scoped:
                try:
                    identity = self._request("GET", f"{self.base_url}/_apis/connectionData?connectOptions=1",
                                             pat=reviewer_pat).get("authenticatedUser") or {}
                except TfsPermissionError as exc:
                    raise TfsReviewPermissionError(f"PR #{pr_id} 的{region}审核 PAT 未获 TFS 授权") from exc
                if str(identity.get("id") or "").casefold() != reviewer_id.casefold():
                    raise TfsError(f"{region}审核 PAT 的实际身份与配置不一致")
                if chongqing:
                    pr = self._request("GET", pr_url, pat=reviewer_pat)
                else:
                    pr = self._request("GET", pr_url)
                if pr.get("status") == "completed":
                    return False
                if pr.get("status") != "active":
                    raise TfsError(f"PR #{pr_id} 已停止审核")
                self._require_pull_request_commits(pr, pr_id, expected_source, expected_merge)
                checked_groups = self._require_review_groups(pr, reviewer_id, reviewer_pat, pr_id)
                if checked_groups:
                    pr = self._request("GET", pr_url)
                    if pr.get("status") == "completed":
                        return False
                    if pr.get("status") != "active":
                        raise TfsError(f"PR #{pr_id} 已停止审核")
                    self._require_pull_request_commits(pr, pr_id, expected_source, expected_merge)
                    pending = {item["id"].casefold() for item in self._pending_required_reviewers(pr)
                               if item["id"].casefold() != reviewer_id.casefold()}
                    if not pending.issubset(checked_groups):
                        raise TfsError(f"PR #{pr_id} 的必审要求发生变化，正在等待重新核对")
            try:
                reviewer = self._request(
                    "PUT",
                    f"{url}/reviewers/{reviewer_id}?api-version=2.0",
                    pat=reviewer_pat,
                    json={"vote": 10},
                )
            except TfsPullRequestNotEditableError as exc:
                self._completed_pull_request_after_edit_error(pr_url, exc)
                return False
            except TfsPermissionError as exc:
                if scoped:
                    raise TfsReviewPermissionError(f"PR #{pr_id} 的自动审核投票被 TFS 权限策略拒绝") from exc
                raise
            if reviewer.get("vote") != 10 or (chongqing and str(reviewer.get("id") or "").casefold() != reviewer_id.casefold()):
                raise TfsError(f"TFS 未确认 PR #{pr_id} 的批准票")
        elif scoped:
            self._require_review_groups(pr, reviewer_id, reviewer_pat, pr_id)
        if not pr.get("autoCompleteSetBy"):
            if expected_merge or scoped:
                pr = self._request("GET", pr_url)
                if pr.get("status") == "completed":
                    return False
                if pr.get("status") != "active":
                    raise TfsError(f"PR #{pr_id} 已停止审核，无法启用自动完成")
                self._require_pull_request_commits(pr, pr_id, expected_source, expected_merge)
            self._enable_auto_complete(pr_url, pr)
        return True

    def enable_checked_pull_request(self, repo_path: str, pr_id: int, *, expected_source: str, expected_merge: str) -> None:
        repo = self.repository_info(repo_path)
        url = f"{self.base_url}/{quote(repo.project, safe='')}/_apis/git/repositories/{repo.id}/pullRequests/{pr_id}?api-version=2.0"
        pr = self._request("GET", url)
        if pr.get("status") != "active":
            return
        self._require_pull_request_commits(pr, pr_id, expected_source, expected_merge)
        if not pr.get("autoCompleteSetBy"):
            self._enable_auto_complete(url, pr)

    @staticmethod
    def _reviewer_approved(pr: dict, reviewer_id: str) -> bool:
        reviewer_id = reviewer_id.casefold()
        return bool(reviewer_id) and any(
            str(reviewer.get("id") or "").casefold() == reviewer_id and reviewer.get("vote") == 10
            for reviewer in pr.get("reviewers") or []
        )

    def get_pull_request(self, repo_path: str, pr_id: int) -> dict:
        repo = self.repository_info(repo_path)
        url = f"{self.base_url}/{quote(repo.project, safe='')}/_apis/git/repositories/{repo.id}/pullRequests/{pr_id}?api-version=2.0"
        data = self._request("GET", url)
        auto_complete_set_by = data.get("autoCompleteSetBy") or {}
        return {
            "id": data.get("pullRequestId"),
            "status": data.get("status"),
            "title": data.get("title", ""),
            "repository": data.get("repository", {}).get("name", repo.name),
            "created_by": data.get("createdBy", {}).get("displayName", ""),
            "creation_date": data.get("creationDate"),
            "closed_date": data.get("closedDate"),
            "merge_commit": (data.get("lastMergeCommit") or {}).get("commitId"),
            "source_commit": (data.get("lastMergeSourceCommit") or {}).get("commitId"),
            "target_commit": (data.get("lastMergeTargetCommit") or {}).get("commitId"),
            "merge_status": data.get("mergeStatus") or "",
            "project": repo.project,
            "project_id": (data.get("repository", {}).get("project") or {}).get("id") or getattr(repo, "project_id", ""),
            "reviewer_approved": self._reviewer_approved(data, self._review_credentials()[0]),
            "has_pending_required_review": bool(self._pending_required_reviewers(data)),
            "auto_complete_enabled": bool(
                auto_complete_set_by.get("id")
                or auto_complete_set_by.get("uniqueName")
                or auto_complete_set_by.get("displayName")
            ),
            "source_branch": data.get("sourceRefName", "").removeprefix("refs/heads/"),
            "target_branch": data.get("targetRefName", "").removeprefix("refs/heads/"),
        }

    def pull_request_policies(self, pr: dict) -> list[dict]:
        project = quote(pr["project"], safe="")
        artifact_id = f"vstfs:///CodeReview/CodeReviewId/{pr['project_id']}/{int(pr['id'])}"
        response = self._request(
            "GET",
            f"{self.base_url}/{project}/_apis/policy/evaluations",
            params={"api-version": "2.0-preview.1", "artifactId": artifact_id},
        )
        return response.get("value", [])

    def requeue_pull_request_policy(self, pr: dict, evaluation_id: str) -> None:
        project = quote(pr["project"], safe="")
        evaluation = uuid.UUID(evaluation_id)
        self._request(
            "PATCH",
            f"{self.base_url}/{project}/_apis/policy/evaluations/{evaluation}?api-version=2.0-preview.1",
            json={"status": "queued"},
        )

    def _pull_request_build_url(self, pr: dict, build_id: int) -> str:
        project = quote(pr["project"], safe="")
        return f"{self.base_url}/{project}/_apis/build/builds/{int(build_id)}"

    def _build_matches_pull_request(self, pr: dict, build_id: int, definition_id: int, result: str) -> bool:
        url = self._pull_request_build_url(pr, build_id)
        build = self._request("GET", f"{url}?api-version=2.0")
        return (build.get("status") == "completed" and build.get("result") == result
                and build.get("sourceBranch") == f"refs/pull/{int(pr['id'])}/merge"
                and build.get("sourceVersion") == pr.get("merge_commit")
                and (build.get("definition") or {}).get("id") == definition_id)

    def successful_pull_request_build(self, pr: dict, build_id: int, definition_id: int) -> bool:
        return self._build_matches_pull_request(pr, build_id, definition_id, "succeeded")

    def failed_pull_request_build_log(self, pr: dict, build_id: int, definition_id: int) -> list[str] | None:
        if not self._build_matches_pull_request(pr, build_id, definition_id, "failed"):
            return None
        url = self._pull_request_build_url(pr, build_id)
        timeline = self._request("GET", f"{url}/timeline?api-version=2.0")
        logs = {}
        for record in timeline.get("records") or []:
            log_id = (record.get("log") or {}).get("id")
            if record.get("type") == "Task" and record.get("result") == "failed" and log_id:
                logs[int(log_id)] = record.get("name") or "构建步骤"
        lines = []
        for log_id, name in list(logs.items())[-4:]:
            result = self._request("GET", f"{url}/logs/{log_id}?api-version=2.0")
            lines.append(f"构建步骤 {name}")
            lines.extend(str(line) for line in result.get("value", []))
        return lines

    def active_pull_requests_for_branch(self, repo_path: str, branch: str, target: str) -> list[int]:
        repo = self.repository_info(repo_path)
        url = f"{self.base_url}/{quote(repo.project, safe='')}/_apis/git/repositories/{repo.id}/pullRequests"
        response = self._request('GET', url, params={'api-version': '2.0', 'searchCriteria.status': 'active',
                'searchCriteria.sourceRefName': 'refs/heads/' + branch,
                'searchCriteria.targetRefName': 'refs/heads/' + target})
        return [int(pr['pullRequestId']) for pr in response.get('value', [])
                if pr.get('sourceRefName') == 'refs/heads/' + branch and pr.get('targetRefName') == 'refs/heads/' + target]

    def pull_requests_for_branch(self, repo_path: str, branch: str, target: str) -> list[dict]:
        repo=self.repository_info(repo_path)
        url=f"{self.base_url}/{quote(repo.project,safe='')}/_apis/git/repositories/{repo.id}/pullRequests"
        result=self._request('GET',url,params={'api-version':'2.0','searchCriteria.status':'all',
            'searchCriteria.sourceRefName':'refs/heads/'+branch,'searchCriteria.targetRefName':'refs/heads/'+target})
        return [p for p in result.get('value',[]) if p.get('sourceRefName')=='refs/heads/'+branch
                and p.get('targetRefName')=='refs/heads/'+target]

    def branch_head(self, repo_path: str, branch: str) -> str | None:
        repo=self.repository_info(repo_path)
        url=f"{self.base_url}/{quote(repo.project,safe='')}/_apis/git/repositories/{repo.id}/refs"
        result=self._request('GET',url,params={'api-version':'2.0','filter':'heads/'+branch})
        return next((r.get('objectId') for r in result.get('value',[]) if r.get('name')=='refs/heads/'+branch),None)

    def abandon_pull_request(self, repo_path: str, pr_id: int) -> str:
        repo = self.repository_info(repo_path)
        url = f"{self.base_url}/{quote(repo.project, safe='')}/_apis/git/repositories/{repo.id}/pullRequests/{pr_id}?api-version=2.0"
        current = self._request('GET', url)
        if current.get('status') == 'active':
            current = self._request('PATCH', url, json={'status': 'abandoned', 'autoCompleteSetBy': None})
        if current.get('status') not in {'abandoned', 'completed'}:
            raise RuntimeError(f'PR #{pr_id} 未确认关闭或合并，不能继续重新开始')
        return str(current.get('status') or '')
