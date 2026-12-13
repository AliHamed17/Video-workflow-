"""The public storefront: ``/store`` (every live product) and ``/p/<id>`` (one product), served without a login
by the cloud dashboard (and the local one). Catalog items, promo captions and WhatsApp replies link here, and
the "Order on WhatsApp" button opens a chat with the product already named.

Only marketing media is public (renders, mockups, the promo video): never the print files, STL/GLB or the
cost and margin figures.
"""

from __future__ import annotations

import re
from html import escape
from pathlib import Path
from urllib.parse import quote, unquote

from ..models import Product
from .whatsapp import order_link

PUBLIC_ROLES = ("hero", "angle2", "angle3", "promo_cover", "promo")
PUBLIC_STATUS = ("live",)
PREVIEW_STATUS = ("ready", "live")          # media is served for these (Meta fetches images while approving)
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
CURRENCY = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "CA$", "AUD": "A$", "ILS": "₪", "AED": "AED "}


def money(value: float, currency: str) -> str:
    sign = CURRENCY.get(currency.upper())
    return f"{sign}{value:,.2f}" if sign else f"{value:,.2f} {currency}"


def public_files(product: Product) -> dict[str, str]:
    """role -> local path of the files anyone may see."""
    out = {}
    for role, path in product.files.items():
        if (role in PUBLIC_ROLES or role.startswith("mockup_")) and path and Path(path).suffix.lower() in (
                ".jpg", ".jpeg", ".png", ".webp", ".mp4"):
            out[role] = path
    return out


def public_names(product: Product) -> set[str]:
    return {Path(p).name for p in public_files(product).values()}


def media_path(product: Product, name: str) -> str | None:
    """The local file behind /p/<id>/<name>, if it is public."""
    if not NAME_RE.match(name) or product.status not in PREVIEW_STATUS:
        return None
    return next((p for p in public_files(product).values() if Path(p).name == name and Path(p).is_file()), None)


def gallery(product: Product) -> list[str]:
    """Image file names in showing order: hero, other angles, mockups."""
    files = public_files(product)
    order = ["hero", "angle2", "angle3"] + sorted(r for r in files if r.startswith("mockup_"))
    names = [Path(files[r]).name for r in order if r in files and not files[r].endswith(".mp4")]
    return list(dict.fromkeys(names))


def page_url(base: str, product_id: str) -> str:
    return f"{base.rstrip('/')}/p/{product_id}"


def image_url(base: str, product_id: str, name: str = "hero.jpg") -> str:
    return f"{base.rstrip('/')}/p/{product_id}/{quote(name)}"


def order_message(template: str, product: Product) -> str:
    try:
        return template.format(title=product.title, id=product.id, price=money(product.price, product.currency))
    except (KeyError, IndexError, ValueError):
        return f"Hi! I'd like to order: {product.title} (ref {product.id})"


def buy_url(product: Product) -> str | None:
    entry = product.listing("printify")
    return entry.url if entry and entry.status == "live" and entry.url and "/p/" not in entry.url else None


def details(product: Product) -> list[tuple[str, str]]:
    s = product.specs
    rows: list[tuple[str, str]] = []
    if product.kind == "tee":
        for key, label in (("colours", "Colours"), ("sizes", "Sizes"), ("garment", "Shirt")):
            if s.get(key):
                rows.append((label, s[key]))
        rows.append(("Made", "printed to order and shipped by our print partner"))
    else:
        for key, label in (("size", "Size"), ("material", "Material"), ("personalised", "Personalised")):
            if s.get(key):
                rows.append((label, s[key].split(" (")[0] if key == "personalised" else s[key]))
        rows.append(("Made", "3D-printed to order"))
    return rows


CSS = """
:root{--bg:#f7f5f2;--card:#fff;--ink:#16181d;--muted:#666b75;--line:#e7e3dc;--accent:#ff5a36;--wa:#1fa855}
@media (prefers-color-scheme:dark){:root{--bg:#121316;--card:#1b1d22;--ink:#f2f2f2;--muted:#a3a7b0;--line:#2b2e35}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}a{color:inherit}
.wrap{max-width:1080px;margin:0 auto;padding:0 16px}
header{padding:28px 0 8px}header h1{margin:0;font-size:28px;letter-spacing:-.02em}
header p{margin:4px 0 0;color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:14px;padding:18px 0 40px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden;text-decoration:none;
display:flex;flex-direction:column}.card img{width:100%;aspect-ratio:1;object-fit:cover;background:#ddd;display:block}
.card .t{padding:10px 12px 0;font-weight:600;font-size:15px;line-height:1.3;display:-webkit-box;
-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}.card .p{padding:4px 12px 12px;color:var(--muted)}
.badge{display:inline-block;font-size:12px;font-weight:600;padding:2px 8px;border-radius:99px;
background:color-mix(in srgb,var(--accent) 14%,transparent);color:var(--accent)}
.product{display:grid;gap:24px;padding:16px 0 48px}@media(min-width:820px){.product{grid-template-columns:1.1fr 1fr}}
.shots{display:flex;gap:10px;overflow-x:auto;scroll-snap-type:x mandatory;border-radius:16px}
.shots img,.shots video{flex:0 0 100%;width:100%;aspect-ratio:1;object-fit:cover;scroll-snap-align:start;
border-radius:16px;background:#ddd}.shots video{aspect-ratio:9/16;object-fit:contain;background:#000}
h2{font-size:30px;line-height:1.15;margin:0 0 6px;letter-spacing:-.02em}.price{font-size:26px;font-weight:700;margin:6px 0 14px}
.btn{display:flex;align-items:center;justify-content:center;gap:10px;padding:15px 18px;border-radius:14px;
font-weight:700;font-size:17px;text-decoration:none;margin:10px 0}.wa{background:var(--wa);color:#fff}
.alt{border:2px solid var(--ink)}dl{display:grid;grid-template-columns:auto 1fr;gap:6px 16px;margin:18px 0}
dt{color:var(--muted)}dd{margin:0}.note{color:var(--muted);font-size:14px}.back{display:inline-block;margin-top:18px;
color:var(--muted);text-decoration:none}footer{color:var(--muted);font-size:13px;padding:24px 0 40px}
.empty{padding:60px 0;color:var(--muted)}
"""

WA_ICON = ('<svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2a10 '
           '10 0 0 0-8.6 15.1L2 22l5-1.3A10 10 0 1 0 12 2zm0 18.2a8.2 8.2 0 0 1-4.2-1.2l-.3-.2-3 .8.8-2.9-.2-.3A8.2 '
           '8.2 0 1 1 12 20.2zm4.5-6.1c-.2-.1-1.5-.7-1.7-.8-.2-.1-.4-.1-.6.1l-.8 1c-.1.2-.3.2-.5.1a6.7 6.7 0 0 '
           '1-3.3-2.9c-.2-.4.2-.4.7-1.3.1-.2 0-.3 0-.4l-.8-1.8c-.2-.5-.4-.4-.6-.4h-.5a1 1 0 0 0-.7.3 3 3 0 0 0-.9 '
           '2.2 5.2 5.2 0 0 0 1.1 2.8 11.9 11.9 0 0 0 4.6 4c1.7.7 2.3.8 3.2.6.5-.1 1.5-.6 1.7-1.2.2-.6.2-1.1.2-1.2-'
           '.1-.1-.3-.2-.5-.3z"/></svg>')


def _page(title: str, body: str, *, description: str = "", image: str = "", url: str = "") -> str:
    meta = [f'<meta property="og:title" content="{escape(title, quote=True)}">',
            f'<meta name="description" content="{escape(description[:300], quote=True)}">',
            f'<meta property="og:description" content="{escape(description[:300], quote=True)}">']
    if image:
        meta.append(f'<meta property="og:image" content="{escape(image, quote=True)}">')
    if url:
        meta.append(f'<meta property="og:url" content="{escape(url, quote=True)}">')
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            '<meta name=viewport content="width=device-width,initial-scale=1">'
            f"<title>{escape(title)}</title>{''.join(meta)}<style>{CSS}</style></head>"
            f"<body><div class=wrap>{body}</div></body></html>")


def store_page(products: list[Product], *, brand: str, tagline: str = "", preview: bool = False) -> str:
    """Every live product; ``preview`` (vw shop preview) also shows the ones waiting for approval."""
    live = [p for p in products if p.status in (PREVIEW_STATUS if preview else PUBLIC_STATUS)]
    live.sort(key=lambda p: p.updated_at, reverse=True)
    cards = []
    for p in live:
        pics = gallery(p)
        img = f'<img src="/p/{p.id}/{quote(pics[0])}" alt="" loading=lazy>' if pics else "<img alt=''>"
        badge = ' <span class=badge>Personalised</span>' if p.model3d and p.model3d.personalized else ""
        cards.append(f'<a class=card href="/p/{p.id}">{img}<div class=t>{escape(p.title)}</div>'
                     f'<div class=p>{money(p.price, p.currency)}{badge}</div></a>')
    grid = f"<div class=grid>{''.join(cards)}</div>" if cards else \
        "<p class=empty>New products are on the way — check back soon.</p>"
    body = (f"<header><h1>{escape(brand)}</h1><p>{escape(tagline)}</p></header>{grid}"
            f"<footer>{escape(brand)} · order on WhatsApp</footer>")
    return _page(brand, body, description=tagline)


def product_page(product: Product, *, brand: str, whatsapp: str, order_text: str, base: str = "") -> str:
    pics = gallery(product)
    shots = [f'<img src="/p/{product.id}/{quote(n)}" alt="{escape(product.title, quote=True)}"'
             f'{" loading=lazy" if i else ""}>' for i, n in enumerate(pics)]
    promo = public_files(product).get("promo")
    if promo:
        poster = public_files(product).get("promo_cover")
        poster_attr = f' poster="/p/{product.id}/{quote(Path(poster).name)}"' if poster else ""
        shots.insert(1, f'<video src="/p/{product.id}/{quote(Path(promo).name)}"{poster_attr} muted loop playsinline '
                        f'controls preload=none></video>')
    buttons = []
    if whatsapp:
        link = order_link(whatsapp, order_message(order_text, product))
        buttons.append(f'<a class="btn wa" href="{escape(link, quote=True)}">{WA_ICON} Order on WhatsApp</a>')
    if buy := buy_url(product):
        buttons.append(f'<a class="btn alt" href="{escape(buy, quote=True)}">Buy online</a>')
    if not buttons:
        buttons.append("<p class=note>Ordering opens soon.</p>")
    rows = "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in details(product))
    personal = ""
    if product.model3d and product.model3d.personalized:
        personal = "<p class=note>Personalised: tell us the name or text you want when you message us.</p>"
    desc = "".join(f"<p>{escape(par)}</p>" for par in product.description.split("\n") if par.strip())
    body = (f'<a class=back href="/store">← {escape(brand)}</a><div class=product>'
            f'<div class=shots>{"".join(shots)}</div><div><h2>{escape(product.title)}</h2>'
            f'<div class=price>{money(product.price, product.currency)}</div>{"".join(buttons)}{personal}'
            f"{desc}<dl>{rows}</dl><p class=note>Ref {product.id}</p></div></div>"
            f"<footer>{escape(brand)}</footer>")
    image = image_url(base, product.id, pics[0]) if base and pics else ""
    return _page(f"{product.title} · {brand}", body, description=product.description or product.title,
                 image=image, url=page_url(base, product.id) if base else "")


LOCAL_RE = re.compile(r'(src|poster|href)="/p/([0-9a-f]{6,32})(?:/([^"/]+))?"')


def localize(html: str, folder_of, store_file: Path | None = None) -> str:
    """For ``vw shop preview``: point /p/<id>/<file> at the local files and /p/<id> at the saved preview page."""
    def swap(m: re.Match) -> str:
        folder = Path(folder_of(m.group(2)))
        target = folder / unquote(m.group(3)) if m.group(3) else folder / "page.html"
        return f'{m.group(1)}="{target.resolve().as_uri()}"'

    html = LOCAL_RE.sub(swap, html)
    if store_file is not None:
        html = html.replace('href="/store"', f'href="{store_file.resolve().as_uri()}"')
    return html
