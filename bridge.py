import asyncio, os, time, uuid
from collections import deque
import aiohttp
from aiohttp import web

TOKENS = {"tg": os.environ["TG_TOKEN"], "bale": os.environ["BALE_TOKEN"]}
HOSTS = {"tg": "https://api.telegram.org", "bale": "https://tapi.bale.ai"}
OWNER = int(os.environ["TG_OWNER"])
LIMIT = 20 * 1024 * 1024
cfg = {"tg": int(os.getenv("TG_GROUP") or 0), "bale": int(os.getenv("BALE_GROUP") or 0), "on": True}
found = {"tg": {}, "bale": {}}          # groups seen: id -> title
history = deque(maxlen=10)
links = {"tg": {}, "bale": {}}          # message id on one side -> id on the other
pending = {}                            # waiting for confirmation
S = None


async def api(side, method, data=None, file=None):
    url = f"{HOSTS[side]}/bot{TOKENS[side]}/{method}"
    for attempt in range(4):
        if file:
            kw = {"data": aiohttp.FormData()}
            for k, v in data.items():
                kw["data"].add_field(k, str(v))
            kw["data"].add_field(file[0], file[1], filename=file[2])
        else:
            kw = {"json": data or {}}
        try:
            async with S.post(url, **kw) as r:
                res = await r.json(content_type=None)
                status = r.status
        except aiohttp.ClientConnectorError:
            await asyncio.sleep(2 ** attempt)
            continue
        if res.get("ok"):
            return res["result"]
        wait = (res.get("parameters") or {}).get("retry_after")
        if not wait and status < 500:
            print(side, method, res.get("description"), flush=True)
            return None
        await asyncio.sleep(wait or 2 ** attempt)
    return None


def kb(*rows):
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


async def say(side, chat, text, markup=None, reply=None):
    data = {"chat_id": chat, "text": text[:4000]}
    if markup:
        data["reply_markup"] = markup
    if reply:
        data["reply_to_message_id"] = reply
    return await api(side, "sendMessage", data)


def media_of(m):
    """(kind, file info) or None"""
    if m.get("photo"):
        return "photo", m["photo"][-1]
    for kind in ("animation", "video", "voice", "audio", "video_note", "sticker", "document"):
        if m.get(kind):
            return kind, m[kind]
    return None


def describe(m):
    found_media = media_of(m)
    text = m.get("text") or m.get("caption") or ""
    if found_media:
        return f"[{found_media[0]}] {text}".strip()
    if text:
        return text
    for kind in ("location", "contact", "poll"):
        if kind in m:
            return f"[{kind}]"
    return ""


async def copy(m, src, dst, chat, header="", reply=None):
    """Copy one message from src to dst. Returns the new message or None."""
    media = media_of(m)
    text = header + (m.get("text") or m.get("caption") or "")
    if not media:
        if not (m.get("text") or m.get("caption")):
            text = header + describe(m)
        return await say(dst, chat, text, reply=reply)
    kind, info = media
    if info.get("file_size", 0) > LIMIT:
        return await say(dst, chat, f"{text}\n⚠️ فایل بزرگ‌تر از ۲۰ مگابایت است و منتقل نشد.", reply=reply)
    meta = await api(src, "getFile", {"file_id": info["file_id"]})
    if not meta:
        return None
    async with S.get(f"{HOSTS[src]}/file/bot{TOKENS[src]}/{meta['file_path']}") as r:
        if r.status != 200:
            return None
        blob = await r.read()
    ext = {"photo": "jpg", "video": "mp4", "voice": "ogg", "audio": "mp3", "animation": "mp4",
           "video_note": "mp4", "sticker": "webp", "document": "bin"}[kind]
    name = info.get("file_name") or f"{kind}.{ext}"
    field = kind if kind in ("photo", "video", "voice", "audio", "animation") else "document"
    data = {"chat_id": chat, "caption": text[:1000]}
    if reply:
        data["reply_to_message_id"] = reply
    sent = await api(dst, "send" + field.capitalize(), data, (field, blob, name))
    if not sent and field != "document":
        sent = await api(dst, "sendDocument", data, ("document", blob, name))
    if sent and len(text) > 1000:
        await say(dst, chat, text[1000:])
    return sent


def link(tg_id, bale_id):
    links["tg"][tg_id], links["bale"][bale_id] = bale_id, tg_id
    for d in links.values():
        if len(d) > 3000:
            d.pop(next(iter(d)))


def status():
    name = lambda s: f"{found[s].get(cfg[s], 'نامشخص')} ({cfg[s]})" if cfg[s] else "تنظیم نشده"
    return (f"📊 وضعیت\nگروه تلگرام: {name('tg')}\nگروه بله: {name('bale')}\n"
            f"انتقال به بله: {'✅ روشن' if cfg['on'] else '⏸ متوقف'}")


def last_ten():
    if not history:
        return "از آخرین راه‌اندازی پیامی ثبت نشده است."
    return "🕘 ۱۰ پیام آخر\n\n" + "\n\n".join(history)


def panel(side):
    rows = [[("📊 وضعیت", "status"), ("🕘 ۱۰ پیام آخر", "last")],
            [("⏯ روشن / توقف", "toggle"), ("🧹 پاک‌کردن تاریخچه", "clear")],
            [("انتخاب گروه تلگرام", "list:tg")]]
    if side == "tg":
        rows += [[("انتخاب گروه بله", "list:bale")], [("❌ قطع اتصال گروه‌ها", "reset")]]
    return kb(*rows)


async def discover(side, chat):
    cid = chat["id"]
    new = cid not in found[side]
    if new and len(found[side]) >= 10:
        found[side].pop(next(iter(found[side])))
    found[side][cid] = chat.get("title", str(cid))
    if new and cid != cfg[side]:
        label = "تلگرام" if side == "tg" else "بله"
        await say("tg", OWNER, f"گروه {label} پیدا شد:\n{found[side][cid]}\n{cid}",
                  kb([("✅ استفاده از این گروه", f"use:{side}:{cid}")]))


def record(who, body):
    history.append(f"{time.strftime('%H:%M', time.gmtime(time.time() + 12600))} {who}: {body[:250]}")


async def button(side, q):
    msg, user = q.get("message"), q["from"]
    await api(side, "answerCallbackQuery", {"callback_query_id": q["id"]})
    if not msg:
        return
    chat, data = msg["chat"]["id"], q.get("data", "")
    if side == "tg" and (user["id"] != OWNER or chat != OWNER):
        return
    if side == "bale" and chat != cfg["bale"]:
        return
    if data == "status":
        await say(side, chat, status())
    elif data == "last":
        await say(side, chat, last_ten())
    elif data == "toggle":
        cfg["on"] = not cfg["on"]
        await say(side, chat, status())
    elif data == "clear":
        history.clear()
        await say(side, chat, "تاریخچه پاک شد.")
    elif data == "reset" and side == "tg":
        cfg.update(tg=0, bale=0)
        await say(side, chat, status())
    elif data.startswith("list:"):
        target = data[5:]
        if target == "bale" and side != "tg":
            return
        rows = [[(title, f"use:{target}:{cid}")] for cid, title in found[target].items()]
        await say(side, chat, "یک گروه را انتخاب کن:" if rows else
                  "گروهی دیده نشده. ربات را اضافه کن و در گروه پیام بده.", kb(*rows) if rows else None)
    elif data.startswith("use:"):
        _, target, cid = data.split(":")
        if target == "bale" and side != "tg":
            return
        cfg[target] = int(cid)
        history.clear(), pending.clear(), links["tg"].clear(), links["bale"].clear()
        await say(side, chat, status() + "\n\nبرای ماندن بعد از ری‌استارت، در Render بگذار:\n"
                  f"{target.upper()}_GROUP = {cid}")
    elif data.startswith(("ok:", "no:")):
        item = pending.pop(data[3:], None)     # pop first: no double send
        if not item:
            await say(side, chat, "این درخواست منقضی شده یا قبلاً انجام شده است.")
        elif data.startswith("no:"):
            await say(side, chat, "ارسال لغو شد.")
        else:
            await send_to_tg(item)


async def send_to_tg(m, reply=None):
    start, target = time.monotonic(), cfg["tg"]
    sent = None
    try:
        if target:
            sent = await copy(m, "bale", "tg", target, reply=reply)
    except Exception as e:
        print("send failed", type(e).__name__, flush=True)
    took = f"{time.monotonic() - start:.1f} ثانیه"
    if sent:
        link(sent["message_id"], m["message_id"])
        record("من", describe(m))
        result = f"✅ با موفقیت ارسال شد ({took})"
    else:
        result = f"❌ تأیید ارسال دریافت نشد ({took}). قبل از تلاش دوباره گروه تلگرام را بررسی کن."
    await say("bale", cfg["bale"], result, reply=m["message_id"])


async def on_tg(m):
    chat, user = m["chat"], m.get("from", {})
    text = m.get("text", "")
    if chat["type"] == "private":
        if user.get("id") != OWNER:
            return
        parts = text.split()
        if len(parts) == 2 and parts[0] in ("/settg", "/setbale") and parts[1].lstrip("-").isdecimal():
            cfg[parts[0][4:]] = int(parts[1])
            await say("tg", OWNER, status())
        else:
            await say("tg", OWNER, "⚙️ پنل مدیریت\nتنظیم دستی: /settg عدد یا /setbale عدد", panel("tg"))
        return
    await discover("tg", chat)
    body = describe(m)
    if chat["id"] != cfg["tg"] or not body:
        return
    who = " ".join(filter(None, [user.get("first_name"), user.get("last_name")])) or "ناشناس"
    record(who, body)
    if not (cfg["on"] and cfg["bale"]):
        return
    reply = links["tg"].get(m.get("reply_to_message", {}).get("message_id"))
    sent = await copy(m, "tg", "bale", cfg["bale"], header=f"👤 {who}:\n", reply=reply)
    if sent:
        link(m["message_id"], sent["message_id"])
    else:
        await say("bale", cfg["bale"], f"⚠️ یک پیام از {who} منتقل نشد.")


async def on_bale(m):
    chat = m["chat"]
    if chat["type"] == "private" or m.get("from", {}).get("is_bot"):
        return
    await discover("bale", chat)
    body = describe(m)
    if chat["id"] != cfg["bale"] or not body:
        return
    text = m.get("text", "").strip()
    if text in ("پنل", "/panel", "/start"):
        await say("bale", chat["id"], "⚙️ پنل مدیریت", panel("bale"))
    elif text in ("۱۰ پیام آخر", "10 پیام آخر", "/last"):
        await say("bale", chat["id"], last_ten())
    elif not cfg["tg"]:
        await say("bale", chat["id"], "گروه تلگرام هنوز تنظیم نشده است.")
    else:
        reply = links["bale"].get(m.get("reply_to_message", {}).get("message_id"))
        if reply:
            await send_to_tg(m, reply)
        else:
            key = uuid.uuid4().hex[:10]
            pending[key] = m
            if len(pending) > 50:
                pending.pop(next(iter(pending)))
            title = found["tg"].get(cfg["tg"], str(cfg["tg"]))
            await say("bale", chat["id"], f"این پیام به «{title}» فرستاده شود؟",
                      kb([("✅ تأیید", f"ok:{key}"), ("❌ لغو", f"no:{key}")]), reply=m["message_id"])


async def poll(side):
    offset = 0
    while True:
        try:
            updates = await api(side, "getUpdates", {"offset": offset, "timeout": 25})
            if updates is None:
                await asyncio.sleep(10)
                continue
        except Exception as e:      # never print the URL: it contains the token
            print("poll", side, type(e).__name__, flush=True)
            await asyncio.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                if "callback_query" in u:
                    await button(side, u["callback_query"])
                elif "message" in u:
                    await (on_tg if side == "tg" else on_bale)(u["message"])
            except Exception as e:
                print("handler", side, type(e).__name__, flush=True)


async def main():
    global S
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="ok"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", 10000))).start()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as S:
        await asyncio.gather(poll("tg"), poll("bale"))


if __name__ == "__main__":
    asyncio.run(main())
