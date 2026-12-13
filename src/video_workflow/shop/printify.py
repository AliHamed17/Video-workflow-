"""Printify: print-on-demand t-shirts.

The flow for one design:
1. ``upload`` both print files (light inks for dark garments, dark inks for light ones);
2. ``create_product`` as a draft: Printify answers with each variant's cost and real mockup photos;
3. ``price_variants``: every size clears its cost by ``min_margin``; a size that can't under ``max_price`` is
   switched off;
4. on your approval ``publish``: the listing goes to the sales channel the Printify shop is connected to
   (Etsy, Shopify, TikTok Shop, eBay ...). An API ("custom") shop has no store of its own, so the product page
   is ours (``/p/<id>``) and Printify is told publishing succeeded.

API reference: https://developers.printify.com. Token: Printify → My account → Connections → API tokens
(scopes: shops.read, catalog.read, uploads.write, products.read, products.write).
"""

from __future__ import annotations

import base64
import contextlib
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .. import net
from .tee import GARMENTS, luminance

BASE = "https://api.printify.com/v1"
USER_AGENT = "video-workflow-shop"
CUSTOM_CHANNELS = {"custom_integration", "custom", "api", "disconnected", ""}

# Shop-friendly colour names → the names print providers use for the same shirt.
COLOR_SYNONYMS = {
    "heather grey": ["athletic heather", "sport grey", "heather gray", "heather grey", "ash", "athletic grey"],
    "grey": ["dark grey heather", "dark grey", "asphalt", "athletic heather", "heather grey"],
    "charcoal": ["dark grey heather", "charcoal", "asphalt", "dark heather"],
    "navy": ["navy", "heather navy", "navy blue", "midnight navy"],
    "black": ["black", "solid black blend", "black heather", "vintage black"],
    "white": ["white", "solid white blend", "vintage white"],
    "cream": ["natural", "soft cream", "cream", "ivory"],
    "blue": ["true royal", "royal", "royal blue", "heather true royal"],
    "green": ["kelly", "forest", "heather forest", "military green", "army"],
}
SIZE_ALIASES = {"xxl": "2xl", "xxxl": "3xl", "xxxxl": "4xl", "small": "s", "medium": "m", "large": "l",
                "x-large": "xl", "extra large": "xl"}


class PrintifyError(RuntimeError):
    pass


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text).lower().replace("gray", "grey")).strip()


def _size(text: str) -> str:
    s = _norm(text).replace(" ", "")
    return SIZE_ALIASES.get(_norm(text), SIZE_ALIASES.get(s, s))


def charm(value: float) -> float:
    """The lowest ``x.99`` price at or above ``value`` (17.42 → 17.99, 18.0 → 18.99)."""
    price = math.floor(value) + 0.99
    return round(price if price >= value - 1e-9 else price + 1, 2)


def match_color(wanted: str, available: list[str]) -> str | None:
    """The provider's name for a colour: exact, then a known synonym, then a name that contains it."""
    by_norm = {_norm(a): a for a in available}
    w = _norm(wanted)
    if w in by_norm:
        return by_norm[w]
    for alias in COLOR_SYNONYMS.get(w, []):
        if _norm(alias) in by_norm:
            return by_norm[_norm(alias)]
    contains = sorted((a for n, a in by_norm.items() if w in n or n in w), key=len)
    return contains[0] if contains else None


@dataclass
class VariantPick:
    """The variants a product uses, grouped by which print file they get."""
    dark: list[int] = field(default_factory=list)      # dark garments: the light-ink file
    light: list[int] = field(default_factory=list)
    colors: dict[str, str] = field(default_factory=dict)   # wanted colour -> provider colour
    missing: list[str] = field(default_factory=list)        # wanted colours / sizes the provider doesn't have
    titles: dict[int, str] = field(default_factory=dict)

    @property
    def ids(self) -> list[int]:
        return self.dark + self.light


def pick_variants(variants: list[dict], colors: list[str], sizes: list[str]) -> VariantPick:
    """Choose the provider's variants for the wanted colours × sizes."""
    pick = VariantPick()
    # only colours the provider can print now: a sold-out colour falls through to a synonym, or counts as missing
    available = list(dict.fromkeys(str((v.get("options") or {}).get("color", "")) for v in variants
                                   if v.get("is_available") is not False))
    wanted_sizes = {_size(s) for s in sizes}
    seen_sizes: set[str] = set()
    for wanted in colors:
        name = match_color(wanted, [a for a in available if a])
        if not name:
            pick.missing.append(wanted)
            continue
        pick.colors[wanted] = name
        dark = garment_dark(name, wanted)
        for v in variants:
            opts = v.get("options") or {}
            if str(opts.get("color", "")) != name or _size(opts.get("size", "")) not in wanted_sizes:
                continue
            if v.get("is_available") is False:
                continue
            seen_sizes.add(_size(opts.get("size", "")))
            (pick.dark if dark else pick.light).append(int(v["id"]))
            pick.titles[int(v["id"])] = str(v.get("title") or f"{name} / {opts.get('size')}")
    pick.missing += sorted(s.upper() for s in wanted_sizes - seen_sizes)
    return pick


DARK_WORDS = ("black", "navy", "dark", "charcoal", "asphalt", "forest", "maroon", "army", "brown", "midnight",
              "military", "oxblood", "royal", "purple", "red", "teal", "kelly")


def garment_dark(provider_name: str, wanted: str = "") -> bool:
    """Does this shirt colour take the light-ink file? Known colours by their shade, others by name."""
    known = {_norm(k): v for k, v in GARMENTS.items()}
    for name in (provider_name, wanted):
        if _norm(name) in known:
            return luminance(known[_norm(name)]) < 0.3
    return any(word in _norm(provider_name) for word in DARK_WORDS)


def price_variants(variants: list[dict], target: float, min_margin: float, max_price: float,
                   enabled: set[int]) -> tuple[list[dict], list[str]]:
    """Every enabled variant priced so (price - cost) / price >= min_margin; ``target`` where it already is.

    Returns the variants payload (prices in cents) and a note per size priced up or switched off."""
    out, notes = [], []
    for v in variants:
        vid = int(v["id"])
        if vid not in enabled:
            out.append({"id": vid, "price": int(v.get("price") or round(target * 100)), "is_enabled": False})
            continue
        cost = float(v.get("cost") or 0) / 100
        floor = cost / (1 - min_margin) if cost and min_margin < 1 else 0.0
        price = target if target >= floor else charm(floor)
        title = str(v.get("title") or vid)
        if price > max_price + 1e-9:
            out.append({"id": vid, "price": int(round(price * 100)), "is_enabled": False})
            notes.append(f"{title}: off (cost {cost:.2f} needs {price:.2f} > max {max_price:.2f})")
            continue
        if price != target:
            notes.append(f"{title}: {price:.2f} (cost {cost:.2f})")
        out.append({"id": vid, "price": int(round(price * 100)), "is_enabled": True})
    return out, notes


def margin_summary(variants: list[dict]) -> dict[str, float]:
    """Cost and margin range over the enabled variants of a Printify product."""
    rows = [(float(v.get("cost") or 0) / 100, float(v.get("price") or 0) / 100)
            for v in variants if v.get("is_enabled") and v.get("cost")]
    if not rows:
        return {}
    margins = [(p - c) / p for c, p in rows if p]
    return {"cost_min": min(c for c, _ in rows), "cost_max": max(c for c, _ in rows),
            "price_min": min(p for _, p in rows), "price_max": max(p for _, p in rows),
            "margin_min": min(margins) if margins else 0.0}


def mockup_urls(product: dict, limit: int = 8) -> list[str]:
    """Printify's photo mockups: the default first, front views before others."""
    images = product.get("images") or []
    ranked = sorted(images, key=lambda i: (not i.get("is_default"), i.get("position") != "front"))
    return list(dict.fromkeys(str(i["src"]) for i in ranked if i.get("src")))[:limit]


def external_url(product: dict) -> str | None:
    handle = str((product.get("external") or {}).get("handle") or "")
    return handle if handle.startswith("http") else None


class PrintifyClient:
    def __init__(self, token: str, shop_id: str | None = None, http: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.token, self.shop_id = token, shop_id
        self.http = http or net.default_client()
        self.sleep = sleep

    # ---- plumbing ----------------------------------------------------------------------
    def _call(self, method: str, path: str, what: str, *, idempotent: bool = True, **kwargs) -> dict | list:
        headers = {"Authorization": f"Bearer {self.token}", "User-Agent": USER_AGENT,
                   "Content-Type": "application/json;charset=utf-8"}
        resp = net.send(self.http, method, f"{BASE}{path}", headers=headers, idempotent=idempotent,
                        sleep=self.sleep, **kwargs)
        if resp.status_code >= 400:
            raise PrintifyError(f"Printify {what}: HTTP {resp.status_code} {resp.text[:400]}")
        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError:
            return {}

    def _shop(self) -> str:
        if not self.shop_id:
            shops = self.shops()
            if not shops:
                raise PrintifyError("This Printify account has no shop: add one (Printify → My stores)")
            self.shop_id = str(shops[0]["id"])
        return str(self.shop_id)

    # ---- catalog -----------------------------------------------------------------------
    def shops(self) -> list[dict]:
        return list(self._call("GET", "/shops.json", "list shops") or [])

    def shop(self) -> dict:
        sid = self._shop()
        return next((s for s in self.shops() if str(s.get("id")) == sid), {"id": sid, "sales_channel": ""})

    def providers(self, blueprint_id: int) -> list[dict]:
        return list(self._call("GET", f"/catalog/blueprints/{blueprint_id}/print_providers.json",
                               "list print providers") or [])

    def variants(self, blueprint_id: int, provider_id: int) -> list[dict]:
        data = self._call("GET", f"/catalog/blueprints/{blueprint_id}/print_providers/{provider_id}/variants.json",
                          "list variants")
        return list((data or {}).get("variants") or []) if isinstance(data, dict) else list(data or [])

    def provider_for(self, blueprint_id: int, provider_id: int = 0) -> int:
        if provider_id:
            return provider_id
        providers = self.providers(blueprint_id)
        if not providers:
            raise PrintifyError(f"No print provider makes blueprint {blueprint_id}")
        return int(providers[0]["id"])

    # ---- products ----------------------------------------------------------------------
    def upload(self, path: Path) -> dict:
        data = base64.b64encode(Path(path).read_bytes()).decode()
        return dict(self._call("POST", "/uploads/images.json", f"upload {Path(path).name}", idempotent=False,
                               json={"file_name": Path(path).name, "contents": data}))

    def create_product(self, body: dict) -> dict:
        return dict(self._call("POST", f"/shops/{self._shop()}/products.json", "create product",
                               idempotent=False, json=body))

    def product(self, product_id: str) -> dict:
        return dict(self._call("GET", f"/shops/{self._shop()}/products/{product_id}.json", "read product"))

    def update_product(self, product_id: str, body: dict) -> dict:
        return dict(self._call("PUT", f"/shops/{self._shop()}/products/{product_id}.json", "update product",
                               json=body))

    def delete_product(self, product_id: str) -> None:
        self._call("DELETE", f"/shops/{self._shop()}/products/{product_id}.json", "delete product")

    def publish(self, product_id: str) -> None:
        flags = {k: True for k in ("title", "description", "images", "variants", "tags", "keyFeatures",
                                   "shipping_template")}
        self._call("POST", f"/shops/{self._shop()}/products/{product_id}/publish.json", "publish",
                   idempotent=False, json=flags)

    def publishing_succeeded(self, product_id: str, external_id: str, url: str) -> None:
        self._call("POST", f"/shops/{self._shop()}/products/{product_id}/publishing_succeeded.json",
                   "mark published", json={"external": {"id": external_id, "handle": url}})

    def unpublish(self, product_id: str) -> None:
        self._call("POST", f"/shops/{self._shop()}/products/{product_id}/unpublish.json", "unpublish",
                   idempotent=False)


@dataclass
class TeeListing:
    product_id: str
    shop_id: str
    sales_channel: str
    variants: int
    mockups: list[str]
    notes: list[str]
    margins: dict[str, float]
    colors: dict[str, str]
    missing: list[str]


def body_for(title: str, description: str, tags: list[str], blueprint_id: int, provider_id: int,
             pick: VariantPick, images: dict[str, str], price: float) -> dict:
    """The create-product payload: one print area per print file."""
    cents = int(round(price * 100))
    areas = []
    for ids, role in ((pick.dark, "dark"), (pick.light, "light")):
        if ids and images.get(role):
            areas.append({"variant_ids": ids, "placeholders": [{"position": "front", "images": [
                {"id": images[role], "x": 0.5, "y": 0.5, "scale": 1, "angle": 0}]}]})
    return {"title": title[:140], "description": description, "tags": tags[:13], "blueprint_id": blueprint_id,
            "print_provider_id": provider_id,
            "variants": [{"id": vid, "price": cents, "is_enabled": True} for vid in pick.ids],
            "print_areas": areas}


def create_tee(client: PrintifyClient, *, title: str, description: str, tags: list[str], files: dict[str, str],
               colors: list[str], sizes: list[str], blueprint_id: int, provider_id: int, price: float,
               min_margin: float, max_price: float) -> TeeListing:
    """Upload the print files and make a draft (unpublished) product priced above cost."""
    provider = client.provider_for(blueprint_id, provider_id)
    pick = pick_variants(client.variants(blueprint_id, provider), colors, sizes)
    if not pick.ids:
        raise PrintifyError(f"Provider {provider} has none of {', '.join(colors)} in {', '.join(sizes)}")
    uploaded = {}
    for role, key in (("dark", "print_dark"), ("light", "print_light")):
        if (pick.dark if role == "dark" else pick.light) and files.get(key):
            uploaded[role] = str(client.upload(Path(files[key]))["id"])
    product = client.create_product(body_for(title, description, tags, blueprint_id, provider, pick, uploaded,
                                             price))
    pid = str(product["id"])
    variants, notes = price_variants(product.get("variants") or [], price, min_margin, max_price, set(pick.ids))
    if notes:
        product = client.update_product(pid, {"variants": variants}) or product
        if not product.get("variants"):
            product = client.product(pid)
    enabled = [v for v in product.get("variants") or [] if v.get("is_enabled")]
    shop = client.shop()
    return TeeListing(product_id=pid, shop_id=str(client.shop_id), sales_channel=str(shop.get("sales_channel") or ""),
                      variants=len(enabled), mockups=mockup_urls(product), notes=notes,
                      margins=margin_summary(product.get("variants") or []), colors=pick.colors, missing=pick.missing)


def publish_tee(client: PrintifyClient, product_id: str, page_url: str = "") -> str | None:
    """Publish to the shop's sales channel; returns the live listing URL when Printify has one."""
    shop = client.shop()
    client.publish(product_id)
    if str(shop.get("sales_channel") or "").lower() in CUSTOM_CHANNELS and page_url:
        with contextlib.suppress(PrintifyError):   # an API shop: we are the store, so say where it lives
            client.publishing_succeeded(product_id, product_id, page_url)
        return page_url
    try:
        return external_url(client.product(product_id))
    except PrintifyError:
        return None
