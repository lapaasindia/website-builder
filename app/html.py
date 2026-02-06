import html
import os
from string import Template
from typing import Any, Dict, Optional


def h(value: Any) -> str:
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def money_inr(paise: int) -> str:
    rupees = paise / 100
    if rupees.is_integer():
        return f"₹{int(rupees):,}"
    return f"₹{rupees:,.2f}"


def slugify(value: str) -> str:
    keep = []
    value = (value or "").strip().lower()
    for ch in value:
        if ch.isalnum():
            keep.append(ch)
        elif ch in [" ", "-", "_"]:
            keep.append("-")
    slug = "".join(keep)
    while "--" in slug:
        slug = slug.replace("--", "-")
    slug = slug.strip("-")
    return slug or "item"


def read_template(name: str) -> Template:
    here = os.path.abspath(os.path.dirname(__file__))
    path = os.path.join(here, "templates", name)
    with open(path, "r", encoding="utf-8") as f:
        return Template(f.read())


_TEMPLATE_CACHE: Dict[str, Template] = {}


def render(name: str, ctx: Dict[str, Any]) -> str:
    tpl = _TEMPLATE_CACHE.get(name)
    if tpl is None:
        tpl = read_template(name)
        _TEMPLATE_CACHE[name] = tpl
    safe_ctx = {k: ("" if v is None else str(v)) for k, v in ctx.items()}
    return tpl.safe_substitute(safe_ctx)


def page(title: str, content_html: str, *, user_nav_html: str = "", extra_head: str = "") -> str:
    return render(
        "base.html",
        {
            "title": h(title),
            "content": content_html,
            "user_nav": user_nav_html,
            "extra_head": extra_head,
        },
    )


def flash_banner(kind: str, message: str) -> str:
    kind = kind if kind in ["success", "info", "warning", "danger"] else "info"
    return f'<div class="alert alert-{kind}">{h(message)}</div>'

