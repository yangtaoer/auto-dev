"""Branded, owner-only receipts for scheduled daily reports."""

from __future__ import annotations

import re
from html import escape

from ..config import settings
from .daily_calendar import work_period
from .delivery import Mailer, _format_mail_datetime
from .deployment_links import safe_url
from .intake import public_text

MOBILE_STYLES = """
  .email-header .email-mark {display:table-cell!important;width:72px!important;}
  .email-mark img {width:60px!important;height:auto!important;}
  .email-ticket {display:none!important;}
  .email-meta-cell {padding:7px 12px!important;}
  .email-meta-cell div {display:inline-block!important;margin:0!important;vertical-align:middle;}
  .email-meta-cell div:first-child {width:120px;}
  .email-meta-cell div:last-child {font-size:14px!important;}
"""


def _result(state, kind):
    if state in ("created", "closed"):
        label = kind + ("已创建并关闭" if state == "closed" else "已创建")
        return label, "#257e65", ""
    if state == "close_failed":
        return (
            "任务已创建，关闭待核对",
            "#94611d",
            "请先查看 TFS 原任务。若仍未关闭，在填报记录中选择「仅重试关闭」，无需重新创建。",
        )
    if state == "uncertain":
        return (
            "创建结果待核对",
            "#94611d",
            "请在填报记录中选择「核对结果」，确认原单后再操作，避免重复创建。",
        )
    return "自动填报未完成", "#b43f32", "请打开每日填报，核对当日记录后再补填。"


def _paragraph(part):
    # Preserve the user's numbering and wording, including custom line breaks.
    label, sep, text = part.partition("：")
    if sep and re.match(r"^\d+[、.]", label) and len(label) <= 64:
        content = (
            f'<strong style="color:#16654f">{escape(label)}：</strong>{escape(text)}'
        )
    else:
        content = escape(part)
    return '<p style="margin:0 0 10px">' + content.replace("\n", "<br>") + "</p>"


def build_mail(entry, owner_name):
    opts, review = entry["options"], entry["review"]
    day, kind, hours = entry["day"], opts["kind"], opts["hours"]
    state = entry["state"]
    status, color, guidance = _result(state, kind)
    item_id = entry["item_id"]
    subject = f"【AutoDev · 自动日报】{day} · {status}"
    if item_id:
        subject += f" · TFS #{item_id}"
    # A failed run can leave a pre-existing manual draft. Only include the
    # document that crossed the automatic write boundary, never the raw input.
    doc = (
        entry["document"]
        if state in ("created", "closed", "close_failed", "uncertain")
        else {}
    )
    title = (
        public_text(review.get("title") or doc.get("title"), 255)
        or f"{opts['role']}工作日报"
    )
    _, _, period = work_period(day, hours)
    meta = [
        ("填报人", f"{owner_name} · {opts['role']}"),
        ("计划工时" if guidance and not item_id else "填报工时", f"{hours:g} 小时"),
        ("工作时段（北京时间）", period),
    ]
    cells = "".join(
        f'<td class="email-meta-cell" width="33%" valign="top" style="padding:13px 14px;overflow-wrap:anywhere">'
        f'<div style="color:#486961;font-size:12px">{key}</div>'
        f'<div style="margin-top:5px;color:#124c40;font-size:16px;font-weight:700">{escape(value)}</div></td>'
        for key, value in meta
    )
    content = [
        f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0"
        style="background:#edf5ee;border:1px solid #c9ded1;border-radius:10px;table-layout:fixed"><tr>{cells}</tr></table>"""
    ]
    plain = [subject, title, "", *(f"{k}  {v}" for k, v in meta)]
    message = public_text(entry.get("message"), 400)
    if guidance or message:
        content.append(f"""<div style="margin-top:18px;padding:13px 16px;border-left:4px solid {color};
            background:#fff4e5;color:#704021;font-size:14px;line-height:1.75;overflow-wrap:anywhere">
            <strong>{escape(message)}</strong><div>{escape(guidance)}</div></div>""")
        plain.extend(["", message, guidance])

    body = public_text(doc.get("body"), 16000)
    if body:
        caption = "工作内容" if kind == "任务" else "情景描述"
        paragraphs = "".join(_paragraph(p) for p in re.split(r"\n\s*\n", body) if p)
        content.append(f"""<h2 style="font-size:17px;margin:22px 0 10px">{caption}</h2>
            <div style="font-size:14px;color:#25494b;line-height:1.8;overflow-wrap:anywhere">{paragraphs}</div>""")
        plain.extend(["", caption, body])
    if checks := [public_text(x, 1000) for x in doc.get("checks", [])]:
        items = "".join(f"<li>{escape(x)}</li>" for x in checks)
        content.append(f"""<h2 style="font-size:17px;margin:18px 0 8px">验收条件</h2>
            <ol style="margin:0;padding-left:22px;color:#25494b;font-size:14px;line-height:1.8;overflow-wrap:anywhere">{items}</ol>""")
        plain.extend(["", "验收条件", *(f"{i}. {x}" for i, x in enumerate(checks, 1))])

    parent = review.get("parent", {})
    parent_title = public_text(parent.get("title"), 255)
    fields = [
        (
            "工作项类型",
            kind
            + (
                " · " + opts["activity"]
                if kind == "任务" and opts.get("activity")
                else ""
            ),
        ),
        (
            "父级" + parent.get("type", "用户情景"),
            f"#{opts['parent']}  {parent_title}".strip(),
        ),
        ("所属区域", review.get("area") or parent.get("area")),
        ("迭代", review.get("iteration")),
        ("处理时间", _format_mail_datetime(entry.get("updated_at"))),
    ]
    rows = "".join(
        f'<tr><th width="98" align="left" valign="top" style="padding:5px 8px 5px 0;color:#54726e;font-weight:400">{escape(key)}</th>'
        f'<td style="padding:5px 0;overflow-wrap:anywhere">{escape(value)}</td></tr>'
        for key, value in fields
        if value
    )
    content.append(f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0"
        style="margin:18px 0;border-top:1px solid #d5e1d9;padding-top:10px;font-size:13px;line-height:1.6;table-layout:fixed">{rows}</table>""")
    plain.extend(["", *(f"{k}  {v}" for k, v in fields if v), ""])
    links = [("打开每日填报", f"{settings.public_base_url}/?view=daily")]
    if item_id and (url := safe_url(entry["item_url"])):
        links.insert(0, (f"查看 TFS #{item_id}", url))
    for i, (label, href) in enumerate(links):
        style = "color:#16654f" if i else "background:#d83e1c;color:#ffffff"
        content.append(f"""<a href="{escape(href, quote=True)}" style="display:inline-block;{style};padding:11px 14px;
            border-radius:7px;text-decoration:none;font-size:14px;font-weight:700">{escape(label)} →</a>""")
        plain.append(f"{label}  {href}")
    return {
        "subject": subject,
        "html_body": Mailer._branded_html(
            work_item_id=item_id,
            title=title,
            status_label=status,
            status_color=color,
            signal_label="DAILY REPORT",
            heading=f"{day} · 自动日报",
            mobile_styles=MOBILE_STYLES,
            content="".join(content),
        ),
        "text_body": "\n".join(plain),
    }
