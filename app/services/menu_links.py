"""Menu paths belong to the delivered application, never to the AutoDev host."""
from __future__ import annotations

import re
from urllib.parse import unquote

from .artifact_contract import safe_asset_path


_VIEW = re.compile(r"(?:^|/)tbp_config/runtime/module/[^/]+/views?/([^/]+)\.view\.xml$", re.I)
_WEB = re.compile(
    r"(?:^|/)(?:src/main/resources/(?:META-INF/resources|static|public)|src/main/webapp|WebContent|wwwroot|public)/(.+\.html?)$",
    re.I,
)


def menu_path(value: str) -> str:
    """Accept copyable in-application paths, including Vue hash and parameter routes."""
    raw = str(value or "").strip()
    if not raw or len(raw) > 300 or not raw.startswith(("/", "#/")):
        return ""
    decoded = unquote(raw)
    if (re.search(r"[\x00-\x20\\<>\"']|//|(?:^|/)\.{1,2}(?:/|$)", decoded)
            or re.search(r"\.(?:vue|xml|tsx?|jsx?)(?:$|[?#])", decoded, re.I)
            or re.search(r"(?:[?&])(?:token|access_token|password|pat|key)=", decoded, re.I)):
        return ""
    framework = re.fullmatch(r"(?:/netorder)?/eomp/view/([^/?#]+)(?:[?#].*)?", raw, re.I)
    return "/eomp/view/" + framework[1] if framework else raw


def menu_link_from_view_path(path: str) -> str | None:
    match = _VIEW.search(path.replace("\\", "/"))
    return (menu_path("/eomp/view/" + match[1]) or None) if match else None


def html_menu_path(path: str) -> str:
    """Use only web-visible files, not the host's templates or build outputs."""
    match = _WEB.search(path)
    if not match:
        return ""
    resource = match[1]
    if (resource.lower() == "index.html" or resource.lower().endswith(".form.html")
            or re.search(r"(^|/)(tbp_config|web-inf|templates?|fragments?|partials?|components?)/", resource, re.I)):
        return ""
    return menu_path("/" + resource)


def resolve_menu_links(repository: str, added: list[str], changed: list[str], declarations: list[dict]) -> list[str]:
    """Use the task's own additions and explicit route declarations, never a checkout-wide search."""
    new = {p.replace("\\", "/") for p in added if safe_asset_path(p)}
    touched = new | {p.replace("\\", "/") for p in changed if safe_asset_path(p)}
    links = []
    for path in sorted(new):
        link = menu_link_from_view_path(path) or html_menu_path(path)
        if link:
            links.append(link)
    for entry in declarations:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("view_file") or "").strip().replace("\\", "/").removeprefix("./")
        if repository:
            path = path.removeprefix(repository + "/")
        if path not in touched:
            continue
        if menu_link_from_view_path(path) or html_menu_path(path):
            continue
        # Existing router files can add routes. Vue filesystem names do not determine URLs.
        route = menu_path(entry.get("menu_link"))
        if route:
            links.append(route)
    return list(dict.fromkeys(links))


def visible_menu_links(items: list[dict]) -> list[dict]:
    """Normalize legacy context-prefixed entries without rewriting historical receipts."""
    seen = set()
    result = []
    for item in items:
        if item.get("kind") == "menu_link":
            path = menu_path(item.get("external_url") or item.get("name"))
            project = item.get("project_name")
            if not path or (project, path) in seen:
                continue
            seen.add((project, path))
            item = {**item, "name": f"【{project}】{path}" if project else path, "external_url": path}
        result.append(item)
    return result
