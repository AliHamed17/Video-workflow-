"""The Meta catalog: one product list behind WhatsApp (the catalog in your chat profile, product messages,
cart orders) and Instagram Shopping (product tags, the shop tab). Commerce Manager → Catalogs.

Items go in with the Catalog Batch API (``POST /{catalog_id}/items_batch``, ``item_type=PRODUCT_ITEM``): an
UPDATE with ``allow_upsert`` creates or refreshes the item whose ``id`` (the retailer id) is our product id.
Meta downloads ``image_link`` itself, so it has to be a public URL (the dashboard's ``/p/<id>/hero.jpg`` or
Printify's mockup photo).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

import httpx

from .. import net
from ..models import Product

CATEGORIES = {   # Google product categories (Meta accepts the path)
    "tee": "Apparel & Accessories > Clothing > Shirts & Tops",
    "keychain": "Apparel & Accessories > Handbag & Wallet Accessories > Keychains",
    "ornament": "Home & Garden > Decor > Seasonal & Holiday Decorations > Holiday Ornaments",
    "desk_sign": "Home & Garden > Decor",
    "phone_stand": "Electronics > Communications > Telephony > Mobile Phone Accessories",
    "twist_vase": "Home & Garden > Decor > Vases",
}


class CatalogError(RuntimeError):
    pass


def category(product: Product) -> str:
    if product.kind == "tee":
        return CATEGORIES["tee"]
    return CATEGORIES.get(product.model3d.template if product.model3d else "", "Home & Garden > Decor")


def item_data(product: Product, *, link: str, image: str, brand: str, available: bool = True) -> dict:
    """One PRODUCT_ITEM in the batch API's shape."""
    data = {
        "id": product.id,
        "title": product.title[:150],
        "description": (product.description or product.title)[:5000],
        "availability": "in stock" if available else "out of stock",
        "condition": "new",
        "price": f"{product.price:.2f} {product.currency}",
        "link": link,
        "image_link": image,
        "brand": brand[:100] or "Shop",
        "google_product_category": category(product),
    }
    if product.kind == "print" and product.model3d and product.model3d.personalized:
        data["custom_label_0"] = "personalised"
    return data


class CatalogClient:
    def __init__(self, catalog_id: str, token: str, version: str = "v25.0", http: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.catalog_id, self.token, self.version = catalog_id, token, version
        self.http = http or net.default_client()
        self.sleep = sleep

    @property
    def base(self) -> str:
        return f"https://graph.facebook.com/{self.version}"

    def _call(self, method: str, path: str, what: str, **kwargs) -> dict:
        resp = net.send(self.http, method, f"{self.base}/{path}", headers={"Authorization": f"Bearer {self.token}"},
                        sleep=self.sleep, **kwargs)
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code >= 400 or (isinstance(body, dict) and body.get("error")):
            err = (body or {}).get("error") or {}
            raise CatalogError(f"Meta catalog {what}: HTTP {resp.status_code} "
                               f"{err.get('message') or resp.text[:300]}")
        return body if isinstance(body, dict) else {}

    def batch(self, requests: list[dict]) -> dict:
        body = self._call("POST", f"{self.catalog_id}/items_batch", "batch",
                          data={"item_type": "PRODUCT_ITEM", "allow_upsert": "true",
                                "requests": json.dumps(requests)})
        problems = []
        for status in body.get("validation_status") or []:
            for err in status.get("errors") or []:
                problems.append(f"{status.get('retailer_id', '?')}: {err.get('message', err)}")
        if problems:
            raise CatalogError("Meta catalog refused: " + "; ".join(problems)[:600])
        return body

    def upsert(self, data: dict) -> str:
        """Create or refresh one item; returns the batch handle."""
        body = self.batch([{"method": "UPDATE", "data": data}])
        return str((body.get("handles") or [""])[0])

    def remove(self, retailer_id: str) -> None:
        self.batch([{"method": "DELETE", "data": {"id": retailer_id}}])

    def status(self, handle: str) -> dict:
        body = self._call("GET", f"{self.catalog_id}/check_batch_request_status", "batch status",
                          params={"handle": handle})
        return (body.get("data") or [{}])[0]

    def find(self, retailer_id: str) -> dict | None:
        """The catalog's own record of an item (its Meta id and review status), if it is there yet."""
        body = self._call("GET", f"{self.catalog_id}/products", "find item",
                          params={"filter": json.dumps({"retailer_id": {"eq": retailer_id}}),
                                  "fields": "id,retailer_id,review_status,availability,url"})
        rows = body.get("data") or []
        return rows[0] if rows else None

    def info(self) -> dict:
        return self._call("GET", self.catalog_id, "read catalog", params={"fields": "id,name,product_count"})
