"""The merch shop, end to end:

    trends + the holiday calendar ──strategist (1 LLM call)──▶ product ideas
        ──IP screen (local list + 1 LLM review)──▶ the best safe idea
        ──design: t-shirt (Pillow, print-ready files + mockups) or 3D print (Blender: model, checks, renders)
        ──promo video (Reels / TikTok) · Printify draft (t-shirts)──▶ ready
        ──you approve (WhatsApp · Telegram · dashboard · `vw shop approve`)──▶ live:
            Printify publishes · the Meta catalog lists it (WhatsApp + Instagram) · the promo is scheduled

Customers who message the WhatsApp number reach you as leads (with the product they asked about). Nothing is
listed or posted before you approve unless ``shop.auto_publish`` is on and every check passed.
Products are kept in the store's ``products`` table (models.Product); their files in ``data/products/<id>/``.
"""

from __future__ import annotations

import contextlib
import logging
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..models import (
    IPCheck,
    Listing,
    Packaging,
    PrintIdea,
    Product,
    ProductCheck,
    SocialMeta,
    Stage,
    TeeIdea,
    YouTubeMeta,
)
from ..notify import Notice

log = logging.getLogger(__name__)

LEADS_KEY = "shop_leads"
IDEAS_KEY = "shop_ideas"
SNAPSHOT_KEY = "shop"           # what the cloud dashboard shows (products + recent leads)
MAX_LEADS = 300


def charm(value: float) -> float:
    """The lowest x.99 price at or above ``value``."""
    price = math.floor(value) + 0.99
    return round(price if price >= value - 1e-9 else price + 1, 2)


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def hashtag(text: str) -> str:
    return "".join(ch for ch in text.title() if ch.isalnum())


class ShopFlow:
    # ---- connections -----------------------------------------------------------------------------
    def _secret(self, name: str) -> str | None:
        value = getattr(self.secrets, name, None) if self.secrets is not None else None
        value = value.get_secret_value() if hasattr(value, "get_secret_value") else value
        return str(value) if value not in (None, "") else None

    def _graph_version(self) -> str:
        return getattr(self.secrets, "instagram_graph_version", None) or "v25.0"

    def printify(self):
        token = self._secret("printify_api_token")
        if not token:
            return None
        from ..shop.printify import PrintifyClient
        return PrintifyClient(token, self._secret("printify_shop_id"), self.http)

    def meta_catalog(self):
        cid = self._secret("meta_catalog_id")
        token = self._secret("meta_catalog_token") or self._secret("whatsapp_token")
        if not (cid and token and self.config.shop.catalog):
            return None
        from ..shop.catalog import CatalogClient
        return CatalogClient(cid, token, self._graph_version(), self.http)

    def whatsapp(self):
        token, phone = self._secret("whatsapp_token"), self._secret("whatsapp_phone_number_id")
        if not (token and phone):
            return None
        from ..shop.whatsapp import WhatsAppClient
        return WhatsAppClient(token, phone, self._graph_version(), self.http)

    def blender_runner(self):
        from ..shop.blender import BlenderRunner
        cfg = self.config.shop.print3d
        return BlenderRunner(cfg.blender, cfg.timeout_s)

    @property
    def shop_brand(self) -> str:
        return self.config.shop.brand or self.config.channel.name

    def shop_base(self) -> str:
        """The public site product pages live on: the cloud dashboard (``/store``, ``/p/<id>``)."""
        return (self._secret("vw_cloud_url") or "").rstrip("/")

    def product_link(self, product: Product) -> str:
        from ..shop.storefront import buy_url, page_url
        base = self.shop_base()
        return page_url(base, product.id) if base else (buy_url(product) or self.config.shop.store_url or "")

    def store_link(self) -> str:
        base = self.shop_base()
        return self.config.shop.store_url or (f"{base}/store" if base else "")

    def order_link(self, product: Product) -> str:
        from ..shop.storefront import order_message
        from ..shop.whatsapp import order_link
        number = self.config.shop.whatsapp.number
        return order_link(number, order_message(self.config.shop.whatsapp.order_text, product)) if number else ""

    # ---- ideas -----------------------------------------------------------------------------------
    def shop_signals(self) -> list[str]:
        """Trend lines for the strategist: the shop's own sources, else the channel's radar (cached)."""
        sc = self.config.shop
        if sc.trends is None:
            try:
                return self.trend_lines(min_fit=0, top=12)
            except Exception as exc:          # no trends is no reason to stop: the calendar still works
                log.warning("trend radar unavailable for the shop: %s", exc)
                return []
        cached = self.store.kv_get("shop_signals")
        if cached and self.clock() - datetime.fromisoformat(cached["at"]) < timedelta(hours=sc.trends.refresh_hours):
            return cached["lines"]
        from .. import trends
        key = self._secret("youtube_api_key")
        sigs, errors = trends.collect_signals(sc.trends, self.http, key, self.clock())
        lines = [s.line() for s in sigs[:40]]
        self.store.kv_set("shop_signals", {"at": self.clock().isoformat(), "lines": lines, "errors": errors})
        return lines

    def shop_lessons(self) -> list[str]:
        """What the strategist should learn from: what you rejected, what people asked about, promo views."""
        products = self.store.list_products()
        leads: dict[str, int] = {}
        for lead in self.store.kv_get(LEADS_KEY, []):
            if lead.get("product_id"):
                leads[lead["product_id"]] = leads.get(lead["product_id"], 0) + 1
        views = {i.product_id: i.total_views for i in self.store.list() if i.kind == "promo" and i.product_id}
        out = []
        for p in products[-40:]:
            if p.status == "rejected":
                note = next((h.note for h in reversed(p.history) if h.status == "rejected"), "")
                out.append(f"The owner rejected “{p.title}”" + (f": {note}" if note else ""))
            elif p.status == "live":
                bits = [f"{leads.get(p.id, 0)} WhatsApp lead(s)"]
                if views.get(p.id):
                    bits.append(f"promo {views[p.id]:,} views")
                out.append(f"Live: “{p.title}” at {p.price:.2f}: " + ", ".join(bits))
        return out[-10:]

    def _kinds(self) -> list[str]:
        sc = self.config.shop
        return [k for k in sc.kinds if (k == "tee" and sc.tee.enabled) or (k == "print" and sc.print3d.enabled)]

    def shop_ideas(self, tees: int | None = None, prints: int | None = None) -> list[dict]:
        """Ask the strategist for ideas, screen them (local list + AI review) and keep the safe ones, best first.

        Saved in kv ``shop_ideas`` for make_product; returns every idea with its verdict."""
        sc = self.config.shop
        kinds = self._kinds()
        n = max(1, sc.ideas_per_run)
        if tees is None and prints is None:
            both = "tee" in kinds and "print" in kinds
            tees = (n + 1) // 2 if both else n if "tee" in kinds else 0
            prints = n - tees if both else n if "print" in kinds else 0
        tees, prints = max(0, tees or 0), max(0, prints or 0)
        if not tees and not prints:
            raise ValueError("No product kind is enabled (shop.kinds, shop.tee.enabled, shop.print3d.enabled)")
        from ..shop import calendar, ip
        today = self.local_now().date()
        with self.tracer.span("shop.ideas", None) as span:
            ideas = self.merch.ideas(today=today.isoformat(), trends=self.shop_signals(),
                                     moments=calendar.lines(today), recent=[p.title for p in
                                                                            self.store.list_products()[-20:]],
                                     lessons=self.shop_lessons(), tees=tees, prints=prints)
            candidates: list[tuple[str, TeeIdea | PrintIdea]] = (
                [("tee", i) for i in ideas.tees[:tees]] + [("print", i) for i in ideas.prints[:prints]])
            span.detail = f"{len(candidates)} idea(s)"
        if not candidates:
            return []
        banned = [*self.config.channel.banned_topics, *sc.banned]
        flags = {i: hits for i, (_, idea) in enumerate(candidates) if (hits := ip.screen(*ip.idea_texts(idea),
                                                                                         extra=banned))}
        with self.tracer.span("shop.ipcheck", None) as span:
            reviews = {r.index: r for r in self.ip_checker.review([c[1] for c in candidates], flags).reviews}
            span.detail = ", ".join(f"#{i} {r.verdict}" for i, r in sorted(reviews.items()))
        out = []
        for i, (kind, idea) in enumerate(candidates):
            review = reviews.get(i) or IPCheck(index=i, title=idea.title, verdict="revise",
                                               risks=["the reviewer skipped it"], fix="")
            if review.verdict == "revise":
                idea, review = self._apply_fix(kind, idea, review, banned)
            if flags.get(i) and review.verdict == "ok" and ip.screen(*ip.idea_texts(idea), extra=banned):
                review = review.model_copy(update={"verdict": "reject", "risks": [
                    *review.risks, *(f"protected or unsafe term: {t}" for t in flags[i])]})
            out.append({"kind": kind, "idea": idea.model_dump(), "ip": review.model_dump(), "flags": flags.get(i, []),
                        "score": float(idea.score), "at": self.clock().isoformat(), "used": False})
        out.sort(key=lambda d: (d["ip"]["verdict"] != "ok", -d["score"]))
        saved = [d for d in self.store.kv_get(IDEAS_KEY, []) if not d.get("used")
                 and self.clock() - datetime.fromisoformat(d["at"]) < timedelta(days=10)]
        self.store.kv_set(IDEAS_KEY, (out + saved)[:30])
        return out

    def _apply_fix(self, kind: str, idea, review: IPCheck, banned: list[str]):
        """A 'revise' verdict with exact safe wording: use it, then screen again."""
        from ..shop import ip
        fix = review.fix.strip().strip("\"“”'")
        field = "slogan" if kind == "tee" else "text"
        limit = 26 if kind == "tee" else 16
        if not fix or len(fix) > limit:
            return idea, review
        fixed = idea.model_copy(update={field: fix})
        if ip.screen(*ip.idea_texts(fixed), extra=banned):
            return idea, review
        return fixed, review.model_copy(update={"verdict": "ok", "risks": [*review.risks, f"revised to “{fix}”"]})

    def next_idea(self, kind: str | None = None) -> tuple[str, TeeIdea | PrintIdea, IPCheck] | None:
        """The best unused safe idea (asks the strategist when none is waiting)."""
        for attempt in (0, 1):
            pool = self.store.kv_get(IDEAS_KEY, [])
            kinds = [kind] if kind else self._kinds()
            done = {p.title.lower() for p in self.store.list_products()}
            for entry in pool:
                if entry.get("used") or entry["ip"]["verdict"] != "ok" or entry["kind"] not in kinds:
                    continue
                if entry["idea"]["title"].lower() in done:
                    continue
                entry["used"] = True
                self.store.kv_set(IDEAS_KEY, pool)
                model = TeeIdea if entry["kind"] == "tee" else PrintIdea
                return entry["kind"], model.model_validate(entry["idea"]), IPCheck.model_validate(entry["ip"])
            if attempt == 0:
                if kind == "tee":
                    self.shop_ideas(tees=max(2, self.config.shop.ideas_per_run // 2), prints=0)
                elif kind == "print":
                    self.shop_ideas(tees=0, prints=max(2, self.config.shop.ideas_per_run // 2))
                else:
                    self.shop_ideas()
        return None

    # ---- making ------------------------------------------------------------------------------------
    def products_today(self) -> int:
        today = self.local_now().date()
        return sum(1 for p in self.store.list_products() if p.created_at.astimezone(self.tz).date() == today
                   and p.status != "failed")

    def make_product(self, kind: str | None = None, idea: TeeIdea | PrintIdea | None = None,
                     review: IPCheck | None = None, render: bool = True) -> Product:
        """Design one product: from ``idea``, else the best waiting idea (asking for ideas when none wait)."""
        if idea is None:
            picked = self.next_idea(kind)
            if picked is None:
                raise ValueError("No safe product idea to make (every idea was rejected by the IP review)")
            kind, idea, review = picked
        kind = "tee" if isinstance(idea, TeeIdea) else "print"
        product = Product(kind=kind, title=_short(idea.title, 140), description=idea.description.strip(),
                          tags=[t.strip().lower() for t in idea.tags if t.strip()][:13],
                          currency=self.config.shop.currency, ip=review,
                          tee=idea if kind == "tee" else None, model3d=idea if kind == "print" else None)
        product.move("designing", f"idea: {idea.why_it_will_sell[:200]}")
        self.store.save_product(product)
        return self._design(product, render=render)

    def _design(self, product: Product, render: bool = True) -> Product:
        sc = self.config.shop
        out = self.store.product_dir(product.id)
        product.checks, product.files, product.specs, product.error, product.attention = [], {}, {}, None, None
        try:
            with self.tracer.span(f"shop.design.{product.kind}", None, product=product.id) as span:
                if product.kind == "tee":
                    self._design_tee(product, out)
                else:
                    self._design_print(product, out, render)
                bad = product.failed_checks
                span.detail = f"{product.title[:60]} · {len(product.checks) - len(bad)}/{len(product.checks)} checks"
                span.status = "warn" if bad else "ok"
        except Exception as exc:
            log.exception("designing %s failed", product.id)
            product.error = f"design: {type(exc).__name__}: {exc}"[:500]
            product.move("failed", product.error[:300])
            self.store.save_product(product)
            self.notify(Notice(kind="failed", title=f"Shop: couldn't make {product.title[:60]}",
                               lines=[product.error, f"Retry: vw shop retry {product.id}"]))
            raise
        if sc.promo.enabled:
            self._make_promo(product, out)
        if product.kind == "tee":
            self._printify_draft(product)
        self._attention(product)
        product.move("ready", "designed" + (f" · {product.attention[:120]}" if product.attention else ""))
        self.store.save_product(product)
        self.shop_snapshot()
        if sc.auto_publish and not product.attention:
            return self.approve_product(product, note="auto-publish: every check passed")
        self._ask_approval(product)
        return product

    def _design_tee(self, product: Product, out: Path) -> None:
        from ..shop import tee
        sc, idea = self.config.shop, product.tee
        result = tee.make(idea, out, list(sc.tee.colors), tuple(sc.tee.print_px), sc.tee.font, self.shop_brand)
        product.files, product.checks = dict(result.files), list(result.checks)
        product.specs = {**result.specs, "sizes": ", ".join(sc.tee.sizes)}
        if not result.colors:
            product.checks.append(ProductCheck(name="colours", ok=False, detail="no shirt colour passes the contrast check"))
        price = idea.price if idea.price and idea.price > 0 else sc.tee.price
        product.price = charm(min(max(price, sc.tee.min_price), sc.tee.max_price))
        product.specs["colours"] = ", ".join(result.colors) or product.specs.get("colours", "")

    def _design_print(self, product: Product, out: Path, render: bool) -> None:
        from ..shop import blender
        sc, idea = self.config.shop, product.model3d
        cfg = sc.print3d
        if idea.template not in cfg.templates:
            product.checks.append(ProductCheck(name="template", ok=False,
                                               detail=f"{idea.template} is not in shop.print3d.templates"))
        result = blender.make(idea, cfg, out, runner=self.blender_runner(), brand=self.shop_brand, render=render)
        product.files, product.specs = dict(result.files), dict(result.specs)
        product.checks.extend(result.checks)
        price = idea.price if idea.price and idea.price > 0 else cfg.min_price
        price = max(min(max(price, cfg.min_price), cfg.max_price), result.price_floor)
        product.price = charm(min(price, cfg.max_price)) if result.price_floor <= cfg.max_price else charm(price)

    def promo_copy(self, product: Product):
        from ..shop.promo import PromoCopy, money
        idea, sc = product.idea, self.config.shop
        occasion = (idea.occasion or "").strip()
        evergreen = not occasion or occasion.lower() == "evergreen"
        headline = (f"{occasion.title()} gift idea" if not evergreen and len(occasion) <= 16 else
                    f"For {idea.audience}" if idea.audience and len(idea.audience) <= 22 else "Made for you")
        if product.kind == "tee":
            colours = [c for c in product.specs.get("colours", "").split(", ") if c]
            points = [f"{len(colours)} colours · {sc.tee.sizes[0]}–{sc.tee.sizes[-1]}" if colours else "Unisex fit",
                      "Soft cotton tee", "Printed to order"]
            badge, note = (f"{len(colours)} colours" if len(colours) > 1 else ""), "Mockup · printed on demand"
        else:
            points = ["Personalised with any name" if idea.personalized and idea.text else
                      idea.template.replace("_", " ").title(),
                      product.specs.get("size", "").replace(" x ", "×"), f"{idea.material.upper()} · {idea.color}"]
            badge, note = "360°", "3D render · printed to order"
        number = sc.whatsapp.number
        return PromoCopy(headline=_short(headline, 28), subline=_short(product.title, 60),
                         points=[_short(p, 26) for p in points if p][:3], price=money(product.price, product.currency),
                         cta="Order on WhatsApp" if number else "Shop now · link in bio", whatsapp=bool(number),
                         brand=self.shop_brand, note=note, badge=badge)

    def _make_promo(self, product: Product, out: Path) -> None:
        from ..shop import promo
        sc = self.config.shop
        try:
            with self.tracer.span("shop.promo", None, product=product.id) as span:
                copy = self.promo_copy(product)
                accent = self._accent(product)
                builder = promo.tee_promo if product.kind == "tee" else promo.print_promo
                result = builder(product.files, copy, out / "promo.mp4", sc.promo.seconds, accent,
                                 promo.seed_of(product.id))
                product.files["promo"], product.files["promo_cover"] = str(result.video), str(result.cover)
                span.detail = f"{result.duration:.1f}s · {result.size_bytes / 1e6:.1f} MB"
        except Exception as exc:           # the product is still sellable without its video
            log.warning("promo for %s failed: %s", product.id, exc)
            product.checks.append(ProductCheck(name="promo", ok=False, detail=f"promo video failed: {exc}"[:300]))

    def _accent(self, product: Product) -> str:
        if product.kind == "tee":
            from ..shop.tee import PALETTES
            return PALETTES.get(product.tee.palette, PALETTES["sunset"])[0][0]
        from ..shop.blender import FILAMENTS
        return FILAMENTS.get(product.model3d.color.lower(), FILAMENTS["white"])[0]

    def _printify_draft(self, product: Product) -> None:
        client, sc = self.printify(), self.config.shop
        if client is None:
            product.set_listing(Listing(channel="printify", status="skipped",
                                        detail="Printify isn't connected (PRINTIFY_API_TOKEN)"))
            return
        colours = [c for c in product.specs.get("colours", "").split(", ") if c]
        if not colours:
            product.set_listing(Listing(channel="printify", status="skipped", detail="no shirt colour passed"))
            return
        from ..shop.printify import create_tee
        try:
            with self.tracer.span("shop.printify.create", None, product=product.id) as span:
                made = create_tee(client, title=product.title, description=self._listing_text(product),
                                  tags=product.tags, files=product.files, colors=colours, sizes=list(sc.tee.sizes),
                                  blueprint_id=sc.tee.blueprint_id, provider_id=sc.tee.print_provider_id,
                                  price=product.price, min_margin=sc.tee.min_margin, max_price=sc.tee.max_price)
                span.detail = f"product {made.product_id}: {made.variants} variants"
        except Exception as exc:
            product.set_listing(Listing(channel="printify", status="failed", detail=str(exc)[:400]))
            return
        detail = [f"{made.variants} variants on shop {made.shop_id} ({made.sales_channel or 'API'})"]
        if made.notes:
            detail.append("priced up / off: " + "; ".join(made.notes[:6]))
        if made.missing:
            detail.append("not offered: " + ", ".join(made.missing))
        product.set_listing(Listing(channel="printify", status="draft", remote_id=made.product_id,
                                    images=made.mockups, detail=" · ".join(detail)[:600]))
        if made.margins:
            m = made.margins
            product.specs["margin"] = (f"cost {m['cost_min']:.2f}–{m['cost_max']:.2f}, price {m['price_min']:.2f}–"
                                       f"{m['price_max']:.2f}, lowest margin {m['margin_min']:.0%}")
        product.specs["colours"] = ", ".join(made.colors) or product.specs.get("colours", "")

    def _listing_text(self, product: Product) -> str:
        idea = product.idea
        lines = [product.description.strip()]
        if product.kind == "tee":
            lines.append("Unisex tee, printed to order and shipped by our print partner.")
        elif idea.personalized and idea.text:
            lines.append("Personalised: tell us your text when you order.")
        return "\n\n".join(x for x in lines if x)

    def _attention(self, product: Product) -> None:
        reasons = [f"{c.name}: {c.detail}" for c in product.failed_checks]
        if product.ip and product.ip.verdict != "ok":
            reasons.insert(0, f"IP review: {product.ip.verdict} ({'; '.join(product.ip.risks)[:200]})")
        failed = [entry for entry in product.listings if entry.status == "failed"]
        reasons += [f"{entry.channel}: {entry.detail[:160]}" for entry in failed]
        product.attention = "; ".join(reasons)[:1000] or None

    def _ask_approval(self, product: Product) -> None:
        idea = product.idea
        lines = [f"{product.kind == 'tee' and 'T-shirt' or '3D print'} · {product.price:.2f} {product.currency}",
                 idea.why_it_will_sell]
        for key in ("colours", "size", "material", "margin", "cost to make", "print time"):
            if product.specs.get(key):
                lines.append(f"{key}: {product.specs[key]}")
        ok = len(product.checks) - len(product.failed_checks)
        lines.append(f"Checks: {ok}/{len(product.checks)} passed" + (f" — ⚠️ {product.attention}" if product.attention
                                                                      else ""))
        lines.append("Publish → Printify + catalog (WhatsApp/Instagram) + promo on "
                     + ", ".join(self.config.shop.promo.platforms))
        notice = Notice(kind="shop", title=f"New product: {product.title}", item_id=product.id,
                        image=product.files.get("hero"), lines=lines, actions=True, action="shop")
        self.notify(notice)
        sc = self.config.shop
        if sc.whatsapp.approvals and "whatsapp" not in self.config.notify.channels:
            self._whatsapp_owner(notice)

    def _whatsapp_owner(self, notice: Notice) -> bool:
        client, owner = self.whatsapp(), self._secret("whatsapp_owner")
        if not (client and owner):
            return False
        from ..shop.whatsapp import WhatsAppNotifier
        sc = self.config.shop.whatsapp
        try:
            WhatsAppNotifier(client, owner, sc.template, sc.template_language).send(notice)
            return True
        except Exception as exc:
            log.warning("whatsapp to the owner failed: %s", exc)
            self.tracer.event("shop.whatsapp", "error", detail=str(exc)[:300])
            return False

    # ---- approving -----------------------------------------------------------------------------------
    def approve_product(self, product: Product, note: str = "") -> Product:
        """Go live: Printify publishes, the catalog lists it, the promo is scheduled."""
        if product.status == "live":
            return product
        if product.status != "ready":
            raise ValueError(f"{product.id} is {product.status}: only a ready product can go live"
                             + (" (retry it first)" if product.status in ("failed", "rejected") else ""))
        self._fetch_files(product)
        with self.tracer.span("shop.approve", None, product=product.id) as span:
            self._go_live_printify(product)
            self._push_product_media(product)
            self._go_live_catalog(product)
            self._go_live_promo(product)
            span.detail = " · ".join(f"{e.channel} {e.status}" for e in product.listings)
        self._attention(product)
        product.move("live", note or "approved")
        self.store.save_product(product)
        self.shop_snapshot()
        links = [("Product page", self.product_link(product))] if self.product_link(product) else []
        if self.order_link(product):
            links.append(("WhatsApp order link", self.order_link(product)))
        self.notify(Notice(kind="shop", title=f"Live: {product.title}", image=product.files.get("hero"),
                           lines=[f"{e.channel}: {e.status}" + (f" — {e.detail[:150]}" if e.detail else "")
                                  for e in product.listings], links=links, item_id=product.id))
        return product

    def _go_live_printify(self, product: Product) -> None:
        entry = product.listing("printify")
        if product.kind != "tee" or entry is None or entry.status not in ("draft", "failed") or not entry.remote_id:
            return
        client = self.printify()
        if client is None:
            entry.detail = "Printify isn't connected on this worker"
            return
        from ..shop.printify import publish_tee
        try:
            url = publish_tee(client, entry.remote_id, self.product_link(product) if self.shop_base() else "")
            product.set_listing(entry.model_copy(update={"status": "live", "url": url, "at": datetime.now(UTC),
                                                         "detail": entry.detail}))
        except Exception as exc:
            product.set_listing(entry.model_copy(update={"status": "failed", "detail": f"publish: {exc}"[:400]}))

    def _public_image(self, product: Product) -> str:
        from ..shop.storefront import gallery, image_url
        entry = product.listing("printify")
        if entry and entry.images:
            return entry.images[0]
        pics = gallery(product)
        return image_url(self.shop_base(), product.id, pics[0]) if self.shop_base() and pics else ""

    def _go_live_catalog(self, product: Product) -> None:
        if not self.config.shop.catalog:
            return
        client = self.meta_catalog()
        if client is None:
            product.set_listing(Listing(channel="catalog", status="skipped",
                                        detail="the Meta catalog isn't connected (META_CATALOG_ID)"))
            return
        link, image = self.product_link(product), self._public_image(product)
        if not (link.startswith("http") and image.startswith("http")):
            product.set_listing(Listing(channel="catalog", status="skipped",
                                        detail="needs public pages: set VW_CLOUD_URL (the dashboard) or shop.store_url"))
            return
        from ..shop.catalog import item_data
        try:
            handle = client.upsert(item_data(product, link=link, image=image, brand=self.shop_brand))
            product.set_listing(Listing(channel="catalog", status="live", remote_id=product.id, url=link,
                                        detail=f"batch {handle}"[:200]))
        except Exception as exc:
            product.set_listing(Listing(channel="catalog", status="failed", detail=str(exc)[:400]))

    def _go_live_promo(self, product: Product) -> None:
        sc = self.config.shop
        promo = product.files.get("promo")
        if not sc.promo.enabled or not promo or not Path(promo).is_file():
            if sc.promo.enabled:
                product.set_listing(Listing(channel="promo", status="skipped", detail="no promo video"))
            return
        if product.promo_item:
            with contextlib.suppress(KeyError):
                existing = self.store.get(product.promo_item)
                if existing.stage not in (Stage.REJECTED, Stage.FAILED):
                    return
        item = self.promo_item(product)
        self._assign_slot(item)
        product.promo_item = item.id
        when = item.scheduled_for.astimezone(self.tz).strftime("%a %d %b %H:%M") if item.scheduled_for else "now"
        product.set_listing(Listing(channel="promo", status="draft", remote_id=item.id,
                                    detail=f"{', '.join(item.platforms or [])} at {when}"))

    def promo_item(self, product: Product):
        """The product's promo as a finished video item (EDITED): it publishes in its slot like any video."""
        from ..models import ContentItem, Idea
        sc, idea = self.config.shop, product.idea
        copy = self.promo_copy(product)
        item = ContentItem(channel=self.config.channel.name, kind="promo", product_id=product.id,
                           platforms=list(sc.promo.platforms), render_phase="final",
                           idea=Idea(title=_short(product.title, 100), hook=copy.headline, angle=idea.why_it_will_sell,
                                     pillar="shop", why_it_will_perform=f"product promo ({idea.occasion})",
                                     fact_check_notes="", predicted_score=0, timely_for_hours=0))
        item.packaging = self.promo_packaging(product)
        item.final_video = product.files["promo"]
        item.thumbnail = item.cover = product.files.get("promo_cover") or product.files.get("hero")
        item.cover_time_s = 1.2
        item.move(Stage.EDITED, f"shop promo for {product.id}")
        return self.store.save(item)

    def promo_packaging(self, product: Product) -> Packaging:
        sc, idea = self.config.shop, product.idea
        tags = list(dict.fromkeys(t for t in [*(hashtag(x) for x in product.tags[:6]), *sc.promo.hashtags] if t))
        order, page = self.order_link(product), self.product_link(product)
        lines = [f"{self.promo_copy(product).headline}: {product.title}", "", _short(product.description, 300), ""]
        if order:
            lines.append(f"💬 Order on WhatsApp: {order}")
        if page:
            lines.append(f"🛍️ {page}")
        lines.append("Link in bio ✨")
        caption = "\n".join(lines).strip()
        tiktok = f"{_short(product.title, 90)} — {self.promo_copy(product).price}. Order on WhatsApp, link in bio 💬"
        description = caption + ("\n\nProduct visuals are computer-generated." if self.config.publish.ai_disclosure
                                 else "")
        return Packaging(
            youtube=YouTubeMeta(title=_short(product.title, 100), description=description[:5000],
                                tags=product.tags[:15], alt_titles=[]),
            instagram=SocialMeta(caption=caption[:2000], hashtags=tags[:12]),
            tiktok=SocialMeta(caption=tiktok, hashtags=[t for t in [hashtag(idea.audience), *tags] if t][:6]))

    # ---- rejecting / retrying ------------------------------------------------------------------------
    def reject_product(self, product: Product, note: str = "") -> Product:
        """Drop it: the Printify draft is deleted, a live listing is taken down, the promo is cancelled."""
        printify = product.listing("printify")
        if printify and printify.remote_id and printify.status in ("draft", "live", "failed"):
            client = self.printify()
            if client is not None:
                try:
                    if printify.status == "live":
                        client.unpublish(printify.remote_id)
                    client.delete_product(printify.remote_id)
                    product.set_listing(printify.model_copy(update={"status": "removed", "at": datetime.now(UTC)}))
                except Exception as exc:
                    product.set_listing(printify.model_copy(update={"detail": f"remove failed: {exc}"[:300]}))
        catalog = product.listing("catalog")
        if catalog and catalog.status == "live":
            client = self.meta_catalog()
            if client is not None:
                try:
                    client.remove(product.id)
                    product.set_listing(catalog.model_copy(update={"status": "removed", "at": datetime.now(UTC)}))
                except Exception as exc:
                    product.set_listing(catalog.model_copy(update={"detail": f"remove failed: {exc}"[:300]}))
        if product.promo_item:
            with contextlib.suppress(KeyError, ValueError):
                item = self.store.get(product.promo_item)
                if item.stage not in (Stage.PUBLISHED, Stage.REJECTED):
                    self.reject(item, note=f"its product {product.id} was rejected")
        product.move("rejected", note or "rejected")
        self.store.save_product(product)
        self.shop_snapshot()
        return product

    def retry_product(self, product: Product, render: bool = True) -> Product:
        """Design it again from the same idea (after a failure, or a rejection you changed your mind about)."""
        if product.status in ("live", "designing"):
            raise ValueError(f"{product.id} is {product.status}")
        product.listings = [e for e in product.listings if e.status in ("removed", "live")]
        product.move("designing", "retry")
        self.store.save_product(product)
        return self._design(product, render=render)

    # ---- files on a fresh machine --------------------------------------------------------------------
    def _fetch_files(self, product: Product) -> None:
        """Bring back the files a product needs (made on another machine) from the cloud dashboard."""
        missing = {role: path for role, path in product.files.items() if path and not Path(path).exists()}
        if not missing:
            return
        cloud = getattr(self, "cloud", None)
        folder = self.store.product_dir(product.id)
        for role, path in missing.items():
            target = folder / Path(path).name
            data = None
            if cloud is not None:
                try:
                    data = cloud.client.get_media(product.id, Path(path).name)
                except Exception as exc:
                    log.info("could not fetch %s/%s: %s", product.id, Path(path).name, exc)
            if data:
                target.write_bytes(data)
                product.files[role] = str(target)
        self.store.save_product(product)

    def _push_product_media(self, product: Product) -> None:
        """Upload the public pictures before the catalog asks Meta to download them."""
        cloud = getattr(self, "cloud", None)
        if cloud is None:
            return
        try:
            cloud.upload_product_media(product)
        except Exception as exc:
            log.warning("product media upload failed for %s: %s", product.id, exc)

    # ---- customers -----------------------------------------------------------------------------------
    def shop_message(self, args: dict, product_id: str | None = None) -> str:
        """A customer's WhatsApp message or cart order: kept as a lead, sent to you, answered if you want."""
        product = None
        if product_id:
            with contextlib.suppress(KeyError):
                product = self.store.get_product(product_id)
        sender, name = str(args.get("from", "")), str(args.get("name", ""))[:80]
        items = list(args.get("items") or [])
        lead = {"at": self.clock().isoformat(), "from": sender, "name": name, "text": str(args.get("text", ""))[:1000],
                "kind": args.get("kind", "text"), "items": items[:20], "product_id": product.id if product else None,
                "title": product.title if product else "", "message_id": args.get("message_id", "")}
        leads = self.store.kv_get(LEADS_KEY, [])
        if lead["message_id"] and any(x.get("message_id") == lead["message_id"] for x in leads):
            return "already seen"
        self.store.kv_set(LEADS_KEY, (leads + [lead])[-MAX_LEADS:])
        total = sum(float(i.get("item_price") or 0) * int(i.get("quantity") or 1) for i in items)
        who = f"{name} (+{sender})" if name else f"+{sender}"
        title = (f"🛒 Order from {who}" if items else f"💬 {who}") + (f": {product.title}" if product else "")
        lines = [lead["text"]] if lead["text"] else []
        if items:
            lines.append(f"{sum(int(i.get('quantity') or 1) for i in items)} item(s), {total:.2f} "
                         f"{items[0].get('currency', self.config.shop.currency)}")
        lines.append(f"Reply: https://wa.me/{sender}")
        self.notify(Notice(kind="shop", title=title, lines=lines, item_id=product.id if product else None))
        if self.config.shop.whatsapp.auto_reply:
            self._auto_reply(sender, name, product, bool(items))
        self.shop_snapshot()
        return f"lead from {who}" + (f" about {product.id}" if product else "")

    def _auto_reply(self, to: str, name: str, product: Product | None, order: bool) -> None:
        client = self.whatsapp()
        if client is None:
            return
        hello = f"Hi {name.split()[0]}!" if name else "Hi!"
        if product and order:
            text = f"{hello} Thanks for your order of {product.title}. We'll confirm the details here shortly."
        elif product:
            from ..shop.promo import money
            text = (f"{hello} {product.title} is {money(product.price, product.currency)}. "
                    + ("Tell us the name or text you'd like on it. " if product.model3d and product.model3d.personalized
                       else "Tell us the size and colour you'd like. " if product.kind == "tee" else "")
                    + "We'll confirm your order here shortly.")
        else:
            text = f"{hello} Thanks for your message — we'll reply here shortly."
            if self.store_link():
                text += f" Browse everything: {self.store_link()}"
        try:
            client.text(to, text)
        except Exception as exc:
            log.warning("auto-reply failed: %s", exc)

    # ---- commands (dashboard, Telegram, WhatsApp, the cloud queue) -----------------------------------
    def shop_command(self, op: str, product_id: str | None = None, args: dict | None = None) -> tuple[bool, str]:
        args = args or {}
        try:
            if op == "message":
                return True, self.shop_message(args, product_id)
            if op in ("status", "help"):
                return True, self._owner_reply(self.shop_status_text(help_=op == "help"), args)
            if op == "ideas":
                ideas = self.shop_ideas()
                safe = [d for d in ideas if d["ip"]["verdict"] == "ok"]
                return True, f"{len(ideas)} idea(s), {len(safe)} safe" + (
                    f"; best: {safe[0]['idea']['title'][:60]}" if safe else "")
            if op == "make":
                kind = args.get("kind") if args.get("kind") in ("tee", "print") else None
                product = self.make_product(kind)
                return True, f"made {product.id}: {product.title[:60]} ({product.status})"
            if product_id is None and op == "approve":
                ready = self.store.list_products("ready")
                if len(ready) != 1:
                    return False, self._owner_reply(
                        "Which one? " + ("; ".join(f"approve {p.id} — {p.title[:40]}" for p in ready[-5:])
                                         if ready else "Nothing is waiting for approval."), args)
                product_id = ready[0].id
            if not product_id:
                return False, f"shop {op}: which product?"
            product = self.store.get_product(product_id)
            if op == "approve":
                product = self.approve_product(product, note=f"approved via {args.get('via', 'the dashboard')}")
                msg = f"✅ Live: {product.title[:60]} — " + ", ".join(f"{e.channel} {e.status}" for e in product.listings)
            elif op == "reject":
                product = self.reject_product(product, note=f"rejected via {args.get('via', 'the dashboard')}")
                msg = f"🗑️ Rejected {product.id}: {product.title[:60]}"
            elif op == "retry":
                product = self.retry_product(product)
                msg = f"🔁 {product.id} designed again: {product.status}"
            else:
                return False, f"unknown shop op {op}"
            if args.get("via") == "whatsapp":
                self._owner_reply(msg, args)
            return True, msg
        except KeyError as exc:
            return False, str(exc)[:300]
        except ValueError as exc:
            return False, self._owner_reply(str(exc)[:300], args)

    def _owner_reply(self, text: str, args: dict) -> str:
        """Answer the owner on WhatsApp when the command came from there."""
        if args.get("via") == "whatsapp":
            client, owner = self.whatsapp(), self._secret("whatsapp_owner")
            if client and owner:
                with contextlib.suppress(Exception):
                    client.text(owner, text)
        return text

    def shop_status_text(self, help_: bool = False) -> str:
        products = self.store.list_products()
        ready = [p for p in products if p.status == "ready"]
        live = [p for p in products if p.status == "live"]
        leads = self.store.kv_get(LEADS_KEY, [])
        week = (self.clock() - timedelta(days=7)).isoformat()
        lines = [f"🛍️ {self.shop_brand}: {len(live)} live, {len(ready)} waiting, "
                 f"{sum(1 for x in leads if x.get('at', '') >= week)} lead(s) this week"]
        lines += [f"• {p.id} — {p.title[:50]} ({p.price:.2f})" for p in ready[-5:]]
        if help_ or ready:
            lines.append("Reply 'approve <id>' or 'reject <id>' ('approve' alone when only one waits); 'shop' for this.")
        return "\n".join(lines)

    # ---- the autopilot hook + what the dashboard shows ------------------------------------------------
    def shop_day(self) -> dict:
        """Design today's products (shop.per_day); returns what was made."""
        sc = self.config.shop
        report: dict = {"made": [], "errors": []}
        if not sc.enabled or sc.per_day <= 0 or getattr(self, "autopilot_paused", False):
            return report
        kinds = self._kinds()
        while self.products_today() < sc.per_day and kinds:
            kind = kinds[self.products_today() % len(kinds)]     # alternate tees and prints
            try:
                report["made"].append(self.make_product(kind).id)
            except Exception as exc:              # a product that fails never stops the day
                log.warning("shop product failed: %s", exc)
                report["errors"].append(str(exc)[:200])
                break
        return report

    def shop_snapshot(self) -> dict:
        """Products and recent leads for the dashboards (kv ``shop``; synced to the cloud)."""
        products = sorted(self.store.list_products(), key=lambda p: p.updated_at, reverse=True)[:80]
        snap = {"at": self.clock().isoformat(), "brand": self.shop_brand,
                "whatsapp": self.config.shop.whatsapp.number, "order_text": self.config.shop.whatsapp.order_text,
                "tagline": self.config.shop.niche or self.config.channel.audience,
                "products": [p.model_dump(mode="json") for p in products],
                "leads": self.store.kv_get(LEADS_KEY, [])[-60:]}
        self.store.kv_set(SNAPSHOT_KEY, snap)
        return snap
