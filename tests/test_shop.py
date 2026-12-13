"""The shop end to end with simulated Printify / Meta catalog / WhatsApp APIs and a stand-in for Blender:
ideas → IP screen → t-shirt and 3D-print designs → your approval → live everywhere → taken down; the WhatsApp
webhook, the storefront, the dashboards and the cloud's commands. No network, no Blender, no credits."""

import hashlib
import hmac
import json
import shutil
import threading
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr

from video_workflow.config import Secrets
from video_workflow.llm import LLMRouter
from video_workflow.models import IPCheck, Product, Stage
from video_workflow.pipeline import Pipeline
from video_workflow.shop import printify, storefront, whatsapp
from video_workflow.store import Store
from video_workflow.testing import FakeBlender, FakePlatforms, shop_fixtures
from video_workflow.video.editor import probe
from video_workflow.video.mock import MockGenerator

from .conftest import FakeProvider, default_responses, requires_ffmpeg

OWNER, SHOP_NUMBER = "15550001111", "15550002222"


class Inbox:
    def __init__(self):
        self.notices = []

    def send(self, notice):
        self.notices.append(notice)


def _secrets(**extra) -> Secrets:
    values = dict(printify_api_token=SecretStr("pf-token"), whatsapp_token=SecretStr("wa-token"),
                  whatsapp_phone_number_id="PH123", whatsapp_owner=OWNER, meta_catalog_id="CAT9",
                  meta_catalog_token=SecretStr("cat-token"), whatsapp_app_secret=SecretStr("app-secret"),
                  whatsapp_verify_token=SecretStr("verify-me"), vw_cloud_url="https://shop.test")
    values.update(extra)
    return Secrets(_env_file=None, **values)


def _pipe(config, tmp_path, *, connected=True, promo=False, platforms=None, publishers=None):
    sc = config.shop
    sc.enabled, sc.per_day = True, 1
    sc.tee.print_px = [1200, 1440]       # small print files: the same checks in a fraction of the time
    sc.promo.enabled, sc.promo.seconds = promo, 3.0
    sc.print3d.turntable_frames = 8
    sc.whatsapp.number = SHOP_NUMBER
    platforms = platforms or FakePlatforms()
    provider = FakeProvider({**default_responses(), **shop_fixtures()})
    pipe = Pipeline(config=config, store=Store(tmp_path), generator=MockGenerator(width=360, height=640),
                    router=LLMRouter(config.llm, providers={"fake": provider}), http=platforms.client(),
                    notifier=Inbox(), secrets=_secrets() if connected else Secrets(_env_file=None),
                    publishers=publishers or {})
    blender = FakeBlender()
    pipe.blender_runner = lambda: blender
    pipe.shop_signals = lambda: ["octopus intelligence (Google Trends, rising)"]
    return pipe, platforms, provider, blender


# ---- the pure parts -----------------------------------------------------------------------------------

def test_prices_clear_printify_cost_and_end_in_99():
    assert printify.charm(17.42) == 17.99 and printify.charm(18.0) == 18.99 and printify.charm(18.99) == 18.99
    variants = [{"id": 1, "title": "Black / M", "cost": 1180}, {"id": 2, "title": "Black / 2XL", "cost": 1750},
                {"id": 3, "title": "Black / 5XL", "cost": 2600}, {"id": 4, "title": "Kelly / M", "cost": 1180}]
    out, notes = printify.price_variants(variants, 24.99, 0.35, 34.99, enabled={1, 2, 3})
    by = {v["id"]: v for v in out}
    assert by[1] == {"id": 1, "price": 2499, "is_enabled": True}
    assert by[2]["price"] == 2699 and (by[2]["price"] / 100 - 17.5) / (by[2]["price"] / 100) >= 0.35
    assert by[3]["is_enabled"] is False and by[4]["is_enabled"] is False      # too dear for the cap / not chosen
    assert any("Black / 2XL: 26.99" in n for n in notes) and any("5XL: off" in n for n in notes)


def test_variants_use_the_providers_colour_names_and_skip_sold_out_colours():
    pick = printify.pick_variants(FakePlatforms().printify_variants(), ["Black", "Heather Grey", "Green"],
                                  ["S", "M", "XXL"])
    assert pick.colors == {"Black": "Black", "Heather Grey": "Athletic Heather"}
    assert "Green" in pick.missing                          # Kelly is the only green, and it is sold out
    assert len(pick.dark) == 3 and len(pick.light) == 3      # black takes the light-ink file, heather the dark ink
    assert all("3XL" not in t for t in pick.titles.values()) and any(t.endswith("2XL") for t in pick.titles.values())


def test_whatsapp_webhook_signature_challenge_and_commands():
    body = b'{"entry": []}'
    good = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
    assert whatsapp.valid_signature(body, good, "app-secret")
    assert not whatsapp.valid_signature(body + b" ", good, "app-secret")
    assert not whatsapp.valid_signature(body, good, None) and not whatsapp.valid_signature(body, None, "app-secret")
    params = {"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "1158201444"}
    assert whatsapp.verify_challenge(params, "verify-me") == "1158201444"
    assert whatsapp.verify_challenge({**params, "hub.verify_token": "guess"}, "verify-me") is None

    def msg(sender, **m):
        return {"from": sender, "id": f"wamid.{len(m)}{sender[-2:]}", "timestamp": "1765600000", **m}

    payload = {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": "4915112345678", "profile": {"name": "Lena"}}],
        "messages": [
            msg(OWNER, type="interactive", interactive={"type": "button_reply", "button_reply": {
                "id": "shop_approve:3f9a2c1b0d", "title": "✅ Publish"}}),
            msg(OWNER, type="text", text={"body": "reject"}),                        # no id: never a guess
            msg(OWNER, type="text", text={"body": "ok sounds good, go ahead with all of it"}),
            msg("4915112345678", type="text", text={"body": "Hi! I'd like to order: Tee (ref 3f9a2c1b0d)"}),
            msg("4915112345678", type="order", order={"catalog_id": "CAT9", "text": "", "product_items": [
                {"product_retailer_id": "3f9a2c1b0d", "quantity": 2, "item_price": 24.99, "currency": "USD"}]}),
            msg("4915112345678", type="reaction", reaction={"emoji": "👍"}),
        ]}}]}]}
    cmds = whatsapp.commands_for(whatsapp.parse_events(payload), OWNER)
    assert cmds[0] == ("shop", "3f9a2c1b0d", {"op": "approve"})
    assert cmds[1] == ("shop", None, {"op": "help"}) and cmds[2] == ("shop", None, {"op": "help"})
    assert cmds[3][1] == "3f9a2c1b0d" and cmds[3][2]["op"] == "message" and cmds[3][2]["name"] == "Lena"
    assert cmds[4][1] == "3f9a2c1b0d" and cmds[4][2]["kind"] == "order" and cmds[4][2]["items"][0]["quantity"] == 2
    assert len(cmds) == 5                                                       # the reaction is ignored


def test_the_storefront_shows_only_marketing_media(tmp_path):
    hero, art = tmp_path / "hero.jpg", tmp_path / "print_dark.png"
    Image.new("RGB", (40, 40), "orange").save(hero)
    Image.new("RGBA", (40, 40)).save(art)
    product = Product(kind="tee", title="Stay Curious Tee", description="Bold.\nSoft.", price=24.99, status="live",
                      files={"hero": str(hero), "print_dark": str(art), "stl": str(tmp_path / "model.stl")},
                      specs={"colours": "Black, White", "sizes": "S, M", "margin": "lowest margin 41%",
                             "cost to make": "11.80"})
    page = storefront.product_page(product, brand="Mind Blown Daily", whatsapp=SHOP_NUMBER,
                                   order_text="Hi! I'd like to order: {title} (ref {id})", base="https://shop.test")
    assert f"https://wa.me/{SHOP_NUMBER}?text=" in page and quote(f"(ref {product.id})") in page
    assert f'/p/{product.id}/hero.jpg' in page and "print_dark" not in page and "model.stl" not in page
    assert "lowest margin" not in page and "11.80" not in page and "Black, White" in page
    assert f'og:image" content="https://shop.test/p/{product.id}/hero.jpg"' in page
    assert storefront.media_path(product, "hero.jpg") == str(hero)
    assert storefront.media_path(product, "print_dark.png") is None and storefront.media_path(product, "../x") is None
    draft = product.model_copy(update={"status": "ready", "id": "b" * 10})
    store = storefront.store_page([product, draft], brand="Mind Blown Daily")
    assert product.title in store and draft.id not in store          # only live products are for sale
    assert draft.id in storefront.store_page([product, draft], brand="X", preview=True)
    local = storefront.localize(store, lambda pid: tmp_path / pid, tmp_path / "store.html")
    assert (tmp_path / product.id / "hero.jpg").as_uri() in local and 'href="/store"' not in local


# ---- the flow -----------------------------------------------------------------------------------------

def test_ideas_are_screened_for_ip_risk_and_ranked(config, tmp_path):
    pipe, _, provider, _ = _pipe(config, tmp_path)
    ideas = pipe.shop_ideas()
    verdict = {d["idea"]["title"]: d["ip"]["verdict"] for d in ideas}
    assert verdict == {"Stay Curious Atom T-Shirt for Science Teachers": "ok", "Just Do Science Shirt": "reject",
                       "Personalised Planet Name Keychain": "ok", "Spiral Galaxy Twist Vase": "revise"}
    assert [d["ip"]["verdict"] for d in ideas][:2] == ["ok", "ok"] and ideas[0]["score"] >= ideas[1]["score"]
    risky = next(d for d in ideas if d["ip"]["verdict"] == "reject")
    assert risky["flags"] == ["just do it"]                         # the local list caught it before the AI
    ask = next(p for s, p in provider.calls if s == "ProductIdeas")
    assert "octopus intelligence" in ask
    review = next(p for s, p in provider.calls if s == "IPReviews")
    assert "just do it" in review.lower()
    # a 'revise' with exact safe words is applied (and screened again); a fix that is itself a brand is not
    tee = shop_fixtures()[next(iter(shop_fixtures()))].tees[0]
    fixed, ok = pipe._apply_fix("tee", tee, IPCheck(index=0, title=tee.title, verdict="revise", risks=["x"],
                                                     fix="“STAY BRIGHT”"), [])
    assert fixed.slogan == "STAY BRIGHT" and ok.verdict == "ok"
    same, still = pipe._apply_fix("tee", tee, IPCheck(index=0, title=tee.title, verdict="revise", risks=["x"],
                                                       fix="JUST DO IT"), [])
    assert same.slogan == "STAY CURIOUS" and still.verdict == "revise"


def test_a_tshirt_goes_from_idea_to_live_everywhere_and_back_down(config, tmp_path):
    pipe, fake, _, _ = _pipe(config, tmp_path)
    product = pipe.make_product("tee")
    assert product.status == "ready" and product.title.startswith("Stay Curious") and product.price == 24.99
    with Image.open(product.files["print_dark"]) as im:
        assert im.size == (1200, 1440) and im.mode == "RGBA" and im.getpixel((0, 0))[3] == 0
    assert any(k.startswith("mockup_") for k in product.files) and Path(product.files["hero"]).is_file()
    # Printify: both print files uploaded, a draft priced above cost (2XL priced up), its mockups kept
    draft = product.listing("printify")
    assert draft.status == "draft" and draft.remote_id == "pf1" and draft.images[0].endswith("/pf1/1.jpg")
    assert [u["png"] for u in fake.shop["uploads"]] == [True, True]
    enabled = {v["title"]: v["price"] for v in fake.shop["products"]["pf1"]["variants"] if v["is_enabled"]}
    assert enabled["Black / M"] == 2499 and enabled["Navy / 2XL"] == 2699 and "White / S" in enabled
    # heather grey failed the contrast check (the accent ink vanishes on it), so it is not offered
    assert not any(t.startswith(("Athletic Heather", "Kelly")) or t.endswith("3XL") for t in enabled)
    assert len(enabled) == 15 and "heather" in product.attention.lower()
    assert "lowest margin" in product.specs["margin"] and "2XL" in draft.detail
    # You're asked on WhatsApp with Publish / Reject buttons (and on the other notify channels)
    ask = pipe.notifier.notices[-1]
    assert ask.kind == "shop" and ask.action == "shop" and ask.actions and ask.item_id == product.id
    buttons = fake.shop["whatsapp"][-1]
    assert buttons["to"] == OWNER and buttons["interactive"]["header"]["image"]["id"].startswith("media")
    assert [b["reply"]["id"] for b in buttons["interactive"]["action"]["buttons"]] == [
        f"shop_approve:{product.id}", f"shop_reject:{product.id}"]
    assert pipe.products_today() == 1 and pipe.shop_day()["made"] == []      # today's quota is met

    ok, msg = pipe.shop_command("approve", None, {"via": "whatsapp"})      # the only one waiting
    assert ok and msg.startswith("✅ Live")
    live = pipe.store.get_product(product.id)
    page = f"https://shop.test/p/{product.id}"
    assert live.status == "live" and fake.shop["published"] == ["pf1"]
    assert live.listing("printify").url == page and fake.shop["external"]["pf1"]["handle"] == page
    item = fake.shop["catalog"][product.id]
    assert item["price"] == "24.99 USD" and item["link"] == page and item["availability"] == "in stock"
    assert item["image_link"].startswith("https://images-api.printify.com/") and live.listing("catalog").status == "live"
    assert fake.shop["whatsapp"][-1]["text"]["body"].startswith("✅ Live")        # the answer goes back to you
    assert pipe.notifier.notices[-1].title.startswith("Live:")
    snap = pipe.store.kv_get("shop")
    assert snap["products"][0]["status"] == "live" and snap["whatsapp"] == SHOP_NUMBER

    ok, msg = pipe.shop_command("reject", product.id, {"via": "telegram"})     # take it down everywhere
    down = pipe.store.get_product(product.id)
    assert ok and down.status == "rejected" and fake.shop["unpublished"] == ["pf1"] and fake.shop["deleted"] == ["pf1"]
    assert product.id not in fake.shop["catalog"] and down.listing("catalog").status == "removed"
    assert down.listing("printify").status == "removed"
    assert "rejected via telegram" in down.history[-1].note
    assert any("“Stay Curious" in line for line in pipe.shop_lessons())         # the strategist learns from it


def test_without_connections_a_product_still_gets_made_and_says_what_is_missing(config, tmp_path):
    pipe, fake, _, _ = _pipe(config, tmp_path, connected=False)
    product = pipe.make_product("tee")
    assert product.status == "ready" and product.listing("printify").status == "skipped"
    assert "PRINTIFY_API_TOKEN" in product.listing("printify").detail and fake.shop["whatsapp"] == []
    product = pipe.approve_product(product)
    assert product.status == "live" and product.listing("catalog").status == "skipped"
    assert storefront.buy_url(product) is None and pipe.product_link(product) == ""    # no public site yet


@requires_ffmpeg
def test_a_3d_print_is_checked_packed_promoted_and_its_promo_posts_after_approval(config, tmp_path):
    from video_workflow.publishers import InstagramPublisher, TikTokPublisher

    platforms = FakePlatforms()
    kw = {"http": platforms.client(), "sleep": lambda s: None}
    config.shop.promo.platforms = ["instagram", "tiktok"]
    pubs = {"instagram": InstagramPublisher("t", "42", config.publish.instagram, poll_interval_s=0, **kw),
            "tiktok": TikTokPublisher("ck", "cs", "tt", "rt", config.publish.tiktok, poll_interval_s=0,
                                      token_path=Path(tmp_path) / "tt.json", **kw)}
    pipe, fake, _, blender = _pipe(config, tmp_path, promo=True, platforms=platforms, publishers=pubs)
    product = pipe.make_product("print")
    spec = blender.specs[-1]
    assert spec["template"] == "keychain" and spec["text"] == "NOVA" and spec["turntable_frames"] == 8
    assert product.status == "ready" and not product.failed_checks
    assert {"watertight", "fits_bed", "price_floor", "renders"} <= {c.name for c in product.checks}
    assert product.files["hero"].endswith(".jpg") and not Path(product.files["hero"]).with_suffix(".png").exists()
    with zipfile.ZipFile(product.files["pack"]) as zf:
        assert {"model.stl", "model.glb", "hero.jpg", "print_settings.txt", "LICENSE.txt"} <= set(zf.namelist())
    assert product.specs["personalised"].startswith("yes") and f"{product.price:.2f}".endswith(".99")
    assert "printify" not in {x.channel for x in product.listings}               # prints are made by you, not Printify
    info = probe(product.files["promo"])
    assert (info["width"], info["height"]) == (1080, 1920) and info["has_audio"]
    assert info["duration"] == pytest.approx(3.0, abs=0.35) and Path(product.files["promo_cover"]).is_file()

    product = pipe.approve_product(product, note="looks great")
    item = pipe.store.get(product.promo_item)
    assert item.kind == "promo" and item.stage == Stage.EDITED and item.platforms == ["instagram", "tiktok"]
    caption = item.packaging.instagram.caption
    assert f"https://wa.me/{SHOP_NUMBER}?text=" in caption and f"https://shop.test/p/{product.id}" in caption
    assert "Product visuals are computer-generated." in item.packaging.youtube.description
    assert fake.shop["catalog"][product.id]["image_link"] == f"https://shop.test/p/{product.id}/hero.jpg"
    assert product.listing("promo").status == "draft"
    pipe.run()                                                     # the promo posts in its slot like any video
    item = pipe.store.get(item.id)
    assert item.stage == Stage.PUBLISHED and set(item.published_platforms()) == {"instagram", "tiktok"}
    assert pipe.products_today() == 1


def test_a_blender_failure_marks_the_product_failed_and_retry_designs_it_again(config, tmp_path):
    pipe, _, _, _ = _pipe(config, tmp_path)
    pipe.blender_runner = lambda: FakeBlender(fail="Blender exited 1 without a result")
    with pytest.raises(Exception, match="Blender exited 1"):
        pipe.make_product("print")
    failed = pipe.store.list_products("failed")[0]
    assert "Blender exited 1" in failed.error and pipe.notifier.notices[-1].kind == "failed"
    ok, msg = pipe.shop_command("approve", failed.id)
    assert not ok and "only a ready product" in msg
    pipe.blender_runner = lambda: FakeBlender(watertight=False)
    ok, msg = pipe.shop_command("retry", failed.id)
    again = pipe.store.get_product(failed.id)
    assert ok and again.status == "ready" and "watertight" in again.attention    # it waits for you, flagged


def test_customer_messages_become_leads_and_the_owner_hears_about_orders(config, tmp_path):
    pipe, fake, _, _ = _pipe(config, tmp_path)
    config.shop.whatsapp.auto_reply = True
    product = pipe.approve_product(pipe.make_product("tee"))
    args = {"op": "message", "from": "4915112345678", "name": "Lena Weber", "kind": "order", "message_id": "wamid.9",
            "text": "", "items": [{"product_retailer_id": product.id, "quantity": 2, "item_price": 24.99,
                                   "currency": "USD"}]}
    ok, detail = pipe.shop_command("message", product.id, dict(args))
    assert ok and detail.startswith("lead from Lena Weber")
    assert pipe.shop_command("message", product.id, dict(args))[1] == "already seen"     # Meta retries deliveries
    lead = pipe.store.kv_get("shop_leads")[-1]
    assert lead["product_id"] == product.id and lead["items"][0]["quantity"] == 2 and len(pipe.store.kv_get("shop_leads")) == 1
    note = pipe.notifier.notices[-1]
    assert note.title.startswith("🛒 Order from Lena Weber") and "2 item(s), 49.98 USD" in note.lines
    reply = fake.shop["whatsapp"][-1]
    assert reply["to"] == "4915112345678" and "Thanks for your order" in reply["text"]["body"]
    assert "1 lead(s) this week" in pipe.shop_status_text()


def test_the_owner_is_reached_by_template_when_the_24_hour_window_is_closed(config, tmp_path):
    pipe, fake, _, _ = _pipe(config, tmp_path)
    config.shop.whatsapp.template = "shop_update"
    fake.shop["window_closed"] = True
    product = pipe.make_product("tee")
    sent = fake.shop["whatsapp"][-1]
    assert sent["type"] == "template" and sent["template"]["name"] == "shop_update"
    text = sent["template"]["components"][0]["parameters"][0]["text"]
    assert f"approve {product.id}" in text and "\n" not in text


# ---- the dashboards, Telegram and the cloud -------------------------------------------------------------

def test_telegram_buttons_and_shop_command(config, tmp_path):
    from video_workflow.telegram_bot import TelegramBot

    pipe, _, _, _ = _pipe(config, tmp_path)
    product = pipe.make_product("tee")
    platforms = FakePlatforms()
    bot = TelegramBot("T", "42", pipe, http=platforms.client())
    bot.handle({"message": {"chat": {"id": 42}, "text": "/shop"}})
    assert product.id in platforms.telegram_messages[-1]["text"]
    bot.handle({"message": {"chat": {"id": 42}, "text": "/shop make print"}})
    assert pipe.store.kv_get("pending_requests")[-1] == {"shop": {"op": "make", "via": "telegram", "kind": "print"}}
    bot.handle({"callback_query": {"id": "cb1", "data": f"shop_approve:{product.id}",
                                   "message": {"chat": {"id": 42}, "message_id": 7}}})
    assert pipe.store.get_product(product.id).status == "live"
    assert any(m["method"] == "answerCallbackQuery" and m["text"].startswith("✅ Live") for m in platforms.telegram_messages)


def test_the_local_dashboard_shop_page_store_and_webhook(config, tmp_path):
    from video_workflow.web.server import make_handler

    pipe, _, _, _ = _pipe(config, tmp_path)
    product = pipe.make_product("tee")
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(pipe))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with httpx.Client(base_url=base, timeout=20) as web:
            page = web.get("/shop").text
            assert product.title in page and "Waiting for you (1)" in page and "Printify: connected" in page
            assert f"/media/{product.id}/hero.jpg" in page and web.get(f"/media/{product.id}/hero.jpg").status_code == 200
            assert web.get(f"/p/{product.id}").status_code == 404                     # not live yet
            assert web.get(f"/p/{product.id}/hero.jpg").status_code == 200            # Meta may fetch it while approving
            assert web.get(f"/p/{product.id}/print_dark.png").status_code == 404
            assert web.get("/api/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me",
                                                    "hub.challenge": "42"}).text == "42"
            body = json.dumps({"entry": [{"changes": [{"value": {"messages": [
                {"from": OWNER, "id": "wamid.1", "type": "text", "text": {"body": f"approve {product.id}"}}]}}]}]}).encode()
            assert web.post("/api/whatsapp", content=body).status_code == 401
            sig = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
            assert web.post("/api/whatsapp", content=body, headers={"X-Hub-Signature-256": sig}).status_code == 200
            for _ in range(100):                                   # applied in the background
                if pipe.store.get_product(product.id).status == "live":
                    break
                threading.Event().wait(0.05)
            assert pipe.store.get_product(product.id).status == "live"
            assert product.title in web.get("/store").text and "Order on WhatsApp" in web.get(f"/p/{product.id}").text
    finally:
        server.shutdown()
        server.server_close()


def test_the_cloud_serves_the_store_and_turns_whatsapp_into_commands(config, tmp_path, monkeypatch):
    from video_workflow.cloud.app import make_cloud_handler
    from video_workflow.cloud.sync import CloudClient, CloudSync

    monkeypatch.setenv("WHATSAPP_APP_SECRET", "app-secret")
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "verify-me")
    monkeypatch.setenv("WHATSAPP_OWNER", OWNER)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_cloud_handler(
        db_url=str(tmp_path / "cloud.sqlite3"), token="pw", secret="s3cret"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cloud = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        pipe, _, _, _ = _pipe(config, tmp_path / "worker")
        live = pipe.approve_product(pipe.make_product("tee"))
        waiting = pipe.make_product("print", render=True)
        sync = CloudSync(pipe, CloudClient(cloud, "s3cret"))
        assert sync.sync()["media"] >= 3
        with httpx.Client(base_url=cloud, timeout=20, follow_redirects=False) as web:
            store = web.get("/store")
            assert store.status_code == 200 and live.title in store.text and waiting.title not in store.text
            page = web.get(f"/p/{live.id}").text
            assert "Order on WhatsApp" in page and f"wa.me/{SHOP_NUMBER}" in page
            assert web.get(f"/p/{waiting.id}").status_code == 404
            assert web.get(f"/p/{live.id}/hero.jpg").headers["content-type"].startswith("image/")
            assert web.get(f"/p/{live.id}/print_dark.png").status_code == 404
            assert web.get(f"/p/{waiting.id}/print_pack.zip").status_code == 404          # never public
            web.cookies.set("vw_token", "pw")
            shop = web.get("/shop").text
            assert waiting.title in shop and "Waiting for you (1)" in shop
            assert web.get("/api/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me",
                                                    "hub.challenge": "77"}).text == "77"
            body = json.dumps({"entry": [{"changes": [{"value": {
                "contacts": [{"wa_id": "4915112345678", "profile": {"name": "Lena"}}],
                "messages": [{"from": "4915112345678", "id": "wamid.c1", "type": "text",
                              "text": {"body": f"Hi! I'd like to order: tee (ref {live.id})"}},
                             {"from": OWNER, "id": "wamid.o1", "type": "interactive", "interactive": {
                                 "type": "button_reply", "button_reply": {"id": f"shop_approve:{waiting.id}",
                                                                          "title": "✅ Publish"}}}]}}]}]}).encode()
            assert web.post("/api/whatsapp", content=body, headers={"X-Hub-Signature-256": "sha256=00"}).status_code == 401
            sig = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
            assert web.post("/api/whatsapp", content=body, headers={"X-Hub-Signature-256": sig}).status_code == 200
        sync.sync()                                               # the worker picks the commands up
        assert pipe.store.get_product(waiting.id).status == "live"
        assert pipe.store.kv_get("shop_leads")[-1]["product_id"] == live.id
        # a fresh worker (another machine) gets the products back, and their files from the cloud
        fresh, _, _, _ = _pipe(config, tmp_path / "fresh")
        report = CloudSync(fresh, CloudClient(cloud, "s3cret")).restore()
        assert report["products"] >= 2 and fresh.store.get_product(live.id).status == "live"
        restored = fresh.store.get_product(waiting.id)
        shutil.rmtree(tmp_path / "worker" / "products")          # another machine: the first one's files are not here
        fresh._fetch_files(restored)
        assert Path(restored.files["hero"]).is_file() and str(tmp_path / "fresh") in restored.files["hero"]
    finally:
        server.shutdown()
        server.server_close()
