"""Bounded previews and verified media types for conversation files."""

from __future__ import annotations

import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .artifact_content import decode_artifact_text
from .requirement_attachments import office_text


MAX_FILE_BYTES = 12 * 1024 * 1024
MAX_INPUTS = 6
MAX_PREVIEW = 32_000
MAX_PDF_PAGES = 40
IMAGE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
}
OFFICE_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
TEXT_TYPES = {".txt", ".md", ".csv", ".tsv", ".json", ".log"}
PDF_TYPE = "application/pdf"


@dataclass(frozen=True)
class Material:
    filename: str
    mime: str
    preview: str = ""
    preview_note: str = ""


def _check_size(raw: bytes) -> None:
    if not raw:
        raise ValueError("请选择非空文件。")
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError(f"单个文件最多 {MAX_FILE_BYTES // (1024 * 1024)} MB。")


def _image_mime(raw: bytes) -> str:
    try:
        with Image.open(BytesIO(raw)) as image:
            mime = Image.MIME.get(image.format or "", "")
            if mime not in IMAGE_TYPES.values() or image.width * image.height > 24_000_000:
                raise ValueError("图片须为 PNG、JPEG 或 WebP，且不超过 2400 万像素。")
            image.verify()
            return mime
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("图片无法读取，请检查文件后重试。") from exc


def _pdf_text(raw: bytes) -> tuple[str, str]:
    try:
        reader = PdfReader(BytesIO(raw))
        if reader.is_encrypted:
            raise ValueError("请上传已解除密码保护的 PDF。")
        text_parts, length = [], 0
        for number, page in enumerate(reader.pages, 1):
            if number > MAX_PDF_PAGES or length >= MAX_PREVIEW:
                return "\n\n".join(text_parts), "仅提取了文档前部文字，原文件可下载。"
            text = (page.extract_text() or "").strip()
            if text:
                section = f"第 {number} 页\n{text}"[:MAX_PREVIEW + 1 - length]
                text_parts.append(section)
                length += len(section) + 2
    except (PdfReadError, OSError, KeyError, IndexError, TypeError, RecursionError) as exc:
        raise ValueError("PDF 无法读取，请检查文件后重试。") from exc
    note = "" if text_parts else "此 PDF 没有可提取的文字。可下载原文件，或上传需要解读的页面截图。"
    return "\n\n".join(text_parts), note


def _office_preview(raw: bytes, suffix: str) -> str:
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 1200 or sum(entry.file_size for entry in entries) > 32 * 1024 * 1024:
                raise ValueError("文档解压后过大，请拆分文件后上传。")
            if "[Content_Types].xml" not in archive.namelist():
                raise ValueError("请选择有效的 Office 文档。")
            return office_text(archive, suffix)
    except (BadZipFile, OSError, KeyError, IndexError, RuntimeError, ElementTree.ParseError) as exc:
        raise ValueError("Office 文档无法读取，请检查文件后重试。") from exc


def attachment(raw: bytes, filename: str) -> Material:
    _check_size(raw)
    name = PurePosixPath(filename.replace("\\", "/")).name.strip()
    if len(name) > 180 or not name or re.search(r"[\x00-\x1f\x7f]", name):
        raise ValueError("请使用不超过 180 个字符的有效文件名。")
    suffix = PurePosixPath(name).suffix.casefold()
    note = ""
    if suffix in IMAGE_TYPES:
        mime = _image_mime(raw)
        if mime != IMAGE_TYPES[suffix]:
            raise ValueError("图片的实际格式与文件扩展名不符。")
        return Material(name, mime)
    if suffix == ".pdf":
        if b"%PDF-" not in raw[:1024]:
            raise ValueError("请选择有效的 PDF。")
        mime = PDF_TYPE
        preview, note = _pdf_text(raw)
    elif suffix in OFFICE_TYPES:
        mime = OFFICE_TYPES[suffix]
        preview = _office_preview(raw, suffix)
    elif suffix in TEXT_TYPES:
        mime = "text/plain"
        preview = decode_artifact_text(raw[:MAX_PREVIEW * 4], truncated=len(raw) > MAX_PREVIEW * 4)
    else:
        raise ValueError("支持 PNG/JPEG/WebP、PDF、DOCX/XLSX/PPTX、TXT/MD/CSV/TSV/JSON/LOG。")
    if len(preview) > MAX_PREVIEW:
        note = "文字预览已截取，原文件可下载。"
    if not preview.strip() and not note:
        note = "文件没有可提取的文字，原文件可下载。"
    return Material(name, mime, preview[:MAX_PREVIEW], note)


def generated(raw: bytes) -> Material:
    _check_size(raw)
    mime = _image_mime(raw)
    suffix = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[mime]
    return Material(f"生成图.{suffix}", mime)
