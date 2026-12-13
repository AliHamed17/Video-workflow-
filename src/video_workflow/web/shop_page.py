"""The dashboard's Shop page: products waiting for you (Publish / Reject), what's live and where, the
WhatsApp leads, and buttons for new ideas and products. Works on the local and the cloud dashboard (there the
buttons become commands for the worker)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from .layout import e, page, pill

log = logging.getLogger(__name__)

# pill classes the dashboard styles: ok, warn, fail, gated (blue)
STATUS_PILL = {"ready": "warn", "live": "ok", "designing": "gated", "failed": "fail", "rejected": "fail"}
LISTING_PILL = {"live": "ok", "draft": "gated", "skipped": "warn", "failed": "fail", "removed": "fail"}


def products_of(pipeline) -> list:
    store = pipeline.store
    try:
        items = store.products() if hasattr(store, "products") else store.list_products()
    except Exception:
        log.exception("reading products failed")
        return []
    return sorted(items, key=lambda p: p.updated_at, reverse=True)


def run_shop(pipeline, op: str, product_id: str | None = None, args: dict | None = None) -> tuple[bool, str]:
    """ideas | make | approve | reject | retry — the local dashboard runs these in the background."""
    store = pipeline.store
    store.kv_set("shop_running", op)
    try:
        return pipeline.shop_command(op, product_id, args or {})
    except Exception as exc:
        log.exception("shop %s failed", op)
        return False, f"{type(exc).__name__}: {exc}"[:300]
    finally:
        store.kv_set("shop_running", None)


def _media_url(pipeline, product, path: str | None) -> str | None:
    if not path:
        return None
    name = Path(path).name
    if getattr(pipeline, "is_cloud", False):
        return f"/media/{product.id}/{quote(name)}" if pipeline.store.has_media(product.id, name) else None
    return f"/media/{product.id}/{quote(name)}" if Path(path).is_file() else None


def _button(action: str, label: str, product_id: str = "", cls: str = "", extra: str = "", confirm: str = "") -> str:
    onsubmit = f" onsubmit=\"return confirm('{e(confirm, quote=True)}')\"" if confirm else ""
    hidden = f"<input type=hidden name=id value='{e(product_id)}'>" if product_id else ""
    return (f"<form method=post action='/shop/{action}' style='display:inline'{onsubmit}>{hidden}{extra}"
            f"<button class='{cls}'>{label}</button></form>")


def _listings(product) -> str:
    if not product.listings:
        return ""
    rows = []
    for entry in product.listings:
        link = f" <a href='{e(entry.url, quote=True)}' target=_blank rel=noopener>open</a>" if entry.url else ""
        rows.append(f"<div class=meta>{pill(f'{entry.channel}: {entry.status}', LISTING_PILL.get(entry.status, 'gated'))}"
                    f" {e(entry.detail[:220])}{link}</div>")
    return "".join(rows)


def _card(pipeline, product, base: str) -> str:
    from ..shop.storefront import buy_url
    hero = _media_url(pipeline, product, product.files.get("hero"))
    img = (f"<img src='{e(hero, quote=True)}' alt='' loading=lazy style='width:100%;aspect-ratio:1;object-fit:cover;"
           "border-radius:10px'>" if hero else "")
    kind = "👕 T-shirt" if product.kind == "tee" else "🖨 3D print"
    idea = product.idea
    checks = len(product.checks) - len(product.failed_checks)
    head = (f"<h3 style='margin:8px 0 2px'>{e(product.title)}</h3><div class=meta>{kind} · "
            f"<b>{product.price:.2f} {e(product.currency)}</b> · {pill(product.status, STATUS_PILL.get(product.status, 'gated'))}"
            f" · checks {checks}/{len(product.checks)} · ref <code>{e(product.id)}</code></div>")
    why = f"<p class=meta>{e(idea.why_it_will_sell)}</p>" if idea else ""
    words = ""
    if product.tee:
        words = f"<p>“{e(product.tee.slogan)}”" + (f" — {e(product.tee.subline)}" if product.tee.subline else "") + "</p>"
    elif product.model3d and product.model3d.text:
        words = f"<p>Lettering “{e(product.model3d.text)}”" + (" · personalised" if product.model3d.personalized
                                                               else "") + "</p>"
    specs = "".join(f"<div class=meta><b>{e(k)}</b>: {e(v)}</div>" for k, v in product.specs.items())
    check_rows = "".join(f"<div class=meta>{'✅' if c.ok else '⚠️'} {e(c.name)} — {e(c.detail[:160])}</div>"
                         for c in product.checks)
    ip = ""
    if product.ip:
        ip = (f"<div class=meta>IP review: {pill(product.ip.verdict, 'ok' if product.ip.verdict == 'ok' else 'fail')} "
              f"{e('; '.join(product.ip.risks)[:200])}</div>")
    attention = f"<p class=warn>⚠️ {e(product.attention)}</p>" if product.attention else ""
    error = f"<p class=bad>{e(product.error)}</p>" if product.error else ""
    files = []
    for role, label in (("promo", "🎬 promo video"), ("pack", "📦 print pack (STL + settings)"),
                        ("print_dark", "🖼 print file (dark shirts)"), ("print_light", "🖼 print file (light shirts)")):
        url = _media_url(pipeline, product, product.files.get(role))
        if url:
            files.append(f"<a href='{e(url, quote=True)}' target=_blank rel=noopener>{label}</a>")
    links = []
    if product.status == "live":
        if base:
            links.append(f"<a href='{e(base)}/p/{e(product.id)}' target=_blank rel=noopener>🛍 product page</a>")
        if buy := buy_url(product):
            links.append(f"<a href='{e(buy, quote=True)}' target=_blank rel=noopener>🛒 buy page</a>")
    buttons = []
    if product.status == "ready":
        buttons.append(_button("approve", "✅ Publish", product.id, "primary"))
        buttons.append(_button("reject", "🗑 Reject", product.id))
    elif product.status == "live":
        buttons.append(_button("reject", "Take down", product.id, confirm="Take this product down everywhere?"))
    elif product.status in ("failed", "rejected"):
        buttons.append(_button("retry", "🔁 Design again", product.id))
    details = (f"<details><summary class=meta>Specs, checks and listings</summary>{words}{specs}{ip}{check_rows}"
               f"{_listings(product)}</details>")
    return (f"<section>{img}{head}{why}{attention}{error}"
            + (f"<div class=meta>{' · '.join(files + links)}</div>" if files or links else "")
            + details + (f"<div class=actions style='margin-top:8px'>{''.join(buttons)}</div>" if buttons else "")
            + "</section>")


def _connections(pipeline) -> str:
    """Which selling accounts are connected (names only)."""
    rows = []
    if getattr(pipeline, "is_cloud", False):
        from .. import connections
        from .server import vault_secret
        try:
            status = connections.status(pipeline.store.kv_get(connections.KV_KEY), vault_secret(pipeline))
        except Exception:
            status = {}

        def have(name):
            return bool((status.get(name) or {}).get("source"))
    else:
        secrets = getattr(pipeline, "secrets", None)

        def have(name):
            return bool(getattr(secrets, name, None)) if secrets is not None else False
    for label, fields in (("Printify", ("printify_api_token",)), ("Meta catalog", ("meta_catalog_id",)),
                          ("WhatsApp", ("whatsapp_token", "whatsapp_phone_number_id"))):
        ok = all(have(f) for f in fields)
        rows.append(pill(f"{label}: {'connected' if ok else 'not connected'}", "ok" if ok else "warn"))
    return " ".join(rows) + " <a href='/connect'>Connect accounts →</a>"


def render_shop(pipeline, st: dict, flash: str = "", base: str = "") -> str:
    sc = pipeline.config.shop
    store = pipeline.store
    products = products_of(pipeline)
    busy = store.kv_get("shop_running")
    leads = store.kv_get("shop_leads", []) or []
    week = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    by_status: dict[str, list] = {}
    for p in products:
        by_status.setdefault(p.status, []).append(p)
    cloud = bool(getattr(pipeline, "is_cloud", False))
    state = pill("on" if sc.enabled else "off — set shop.enabled: true", "ok" if sc.enabled else "warn")
    store_link = f" · <a href='{e(base)}/store' target=_blank rel=noopener>public store →</a>" if base and cloud else ""
    head = (f"<p>{state} {sc.per_day} product(s) a day · {len(by_status.get('live', []))} live · "
            f"{len(by_status.get('ready', []))} waiting for you · "
            f"{sum(1 for x in leads if x.get('at', '') >= week)} WhatsApp lead(s) this week{store_link}</p>"
            f"<p>{_connections(pipeline)}</p>")
    actions = ("<div class=actions>" + _button("ideas", "💡 New product ideas")
               + _button("make", "👕 Make a t-shirt", extra="<input type=hidden name=kind value=tee>")
               + _button("make", "🖨 Make a 3D print", extra="<input type=hidden name=kind value=print>")
               + "</div>")
    if busy:
        actions += f"<p class=warn>Working on it: {e(str(busy))}… (a 3D print takes about 4 minutes)</p>"
    body = (f"<h2>Shop</h2>{f'<p class=flash>{e(flash)}</p>' if flash else ''}{head}{actions}")
    for status, title in (("ready", "Waiting for you"), ("designing", "Being designed"), ("live", "Live"),
                          ("failed", "Failed"), ("rejected", "Rejected")):
        group = by_status.get(status, [])
        if group:
            cards = "".join(_card(pipeline, p, base) for p in group[:24])
            body += f"<h2>{title} ({len(group)})</h2><div class=charts>{cards}</div>"
    if not products:
        body += ("<section><p>No products yet. Press <b>New product ideas</b> (trends + the holiday calendar → "
                 "safe, original ideas), then <b>Make</b> one: t-shirts get print-ready files, mockups and a "
                 "Printify draft; 3D prints get a Blender model, printability checks, renders and a print pack. "
                 "Each comes with a promo video and waits here for your approval.</p></section>")
    ideas = [d for d in (store.kv_get("shop_ideas", []) or []) if not d.get("used")][:8]
    if ideas:
        rows = "".join(f"<tr><td>{'👕' if d['kind'] == 'tee' else '🖨'}</td><td>{e(d['idea']['title'])}</td>"
                       f"<td>{d['score']:.1f}</td><td>{pill(d['ip']['verdict'], 'ok' if d['ip']['verdict'] == 'ok' else 'fail')}"
                       f"</td><td class=meta>{e(d['idea'].get('occasion', ''))}</td></tr>" for d in ideas)
        body += ("<h2>Ideas waiting</h2><section><table><tr><th></th><th>Idea</th><th>Score</th><th>IP</th>"
                 f"<th>Moment</th></tr>{rows}</table></section>")
    if leads:
        rows = "".join(
            f"<tr><td class=meta>{e(x.get('at', '')[:16].replace('T', ' '))}</td><td>{e(x.get('name') or '')} "
            f"<a href='https://wa.me/{e(x.get('from', ''))}' target=_blank rel=noopener>+{e(x.get('from', ''))}</a></td>"
            f"<td>{e(x.get('title') or '')}</td><td>{e((x.get('text') or '')[:160])}"
            + (f" 🛒 {len(x.get('items') or [])} item(s)" if x.get("items") else "") + "</td></tr>"
            for x in reversed(leads[-30:]))
        body += ("<h2>WhatsApp leads</h2><section><table><tr><th>When</th><th>Who</th><th>Product</th><th>Message</th>"
                 f"</tr>{rows}</table></section>")
    return page("Shop", body, st, "/shop", every_ms=4000 if busy else 30000)
