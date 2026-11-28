"""Адвент «Грудень до себе: 31 день». Тексти в texts.py (ADVENT_...), кнопки в чаті в bot.py.
Тут: який день відкрито, прогрес людини (у базі: db.kv adv:<id>), статистика і сторінка-календар
(міні-застосунок у Telegram). Сторінка працює, коли в Railway для агента створено домен
(Settings → Networking → Generate Domain): тоді Railway сам дає RAILWAY_PUBLIC_DOMAIN.
Без домену адвент працює кнопками прямо в чаті."""
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import datetime
from urllib.parse import parse_qsl

import config
import db
import texts as T

log = logging.getLogger("advent")
HERE = os.path.dirname(os.path.abspath(__file__))
TOTAL = len(T.ADVENT_DAYS)
GIVE = None  # bot.py підставляє сюди функцію видачі подарунка: async GIVE(bot, uid, kind)


# ================== дні ==================

def now():
    return datetime.now(config.TZ)


def opened(dt=None):
    """Скільки віконець уже відкрито для всіх (0 до 1 грудня 9:00, 31 після грудня)."""
    dt = dt or now()
    start = datetime(T.ADVENT_YEAR, 12, 1, T.ADVENT_HOUR, tzinfo=config.TZ)
    if dt < start:
        return 0
    if dt.year > T.ADVENT_YEAR:
        return TOTAL
    n = dt.day if dt.hour >= T.ADVENT_HOUR else dt.day - 1
    return max(0, min(TOTAL, n))


def visible(uid):
    """Власниця бачить усі віконця одразу, щоб перевірити тексти."""
    return TOTAL if config.is_admin(uid) else opened()


def menu_on():
    return now().strftime("%Y-%m-%d") < T.ADVENT_MENU_UNTIL


def week_name(n):
    name = T.ADVENT_WEEKS[0][1]
    for first, w in T.ADVENT_WEEKS:
        if n >= first:
            name = w
    return name


def day(n):
    title, text, task, gift = T.ADVENT_DAYS[n - 1]
    return {"n": n, "title": title, "text": text, "task": task, "gift": gift,
            "gift_btn": T.ADVENT_GIFT_BTN.get(gift, ""), "week": week_name(n)}


def open_date(n):
    return f"{n:02d}.12"


# ================== прогрес людини ==================

def _get(uid):
    try:
        return json.loads(db.kv(f"adv:{uid}") or "{}")
    except ValueError:
        return {}


def join(uid):
    """Записати в адвент. True, якщо людина нова."""
    d = _get(uid)
    if d:
        return False
    db.kv(f"adv:{uid}", json.dumps({"joined": int(time.time()), "done": []}))
    db.log_ev(uid, "advent_join")
    return True


def done_days(uid):
    return sorted(set(_get(uid).get("done", [])))


def mark_done(uid, n):
    d = _get(uid) or {"joined": int(time.time()), "done": []}
    if n in d["done"]:
        return False
    d["done"] = sorted(set(d["done"]) | {n})
    db.kv(f"adv:{uid}", json.dumps(d))
    db.log_ev(uid, "advent_done", str(n))
    return True


def participants():
    with db.conn() as c:
        rows = c.execute("SELECT key FROM kv WHERE key LIKE 'adv:%'").fetchall()
    out = []
    for (k,) in rows:
        try:
            out.append(int(k[4:]))
        except ValueError:
            pass
    return out


def stats_text(names=None):
    admins = set(config.ADMIN_IDS)
    people = [p for p in participants() if p not in admins]
    per_day = {}
    prog = []
    for p in people:
        dd = done_days(p)
        prog.append((len(dd), p))
        for n in dd:
            per_day[n] = per_day.get(n, 0) + 1
    op = opened()
    days = "\n".join(f"• день {n}: {per_day.get(n, 0)}" for n in range(1, op + 1)) or "• ще не почався"
    prog.sort(reverse=True)
    names = names or {}
    top = "\n".join(f"• {names.get(p, p)}: {k} з {TOTAL}" for k, p in prog[:20] if k) or "• поки ніхто"
    return T.ADV_STAT.format(opened=op, total=len(people), days=days, people=top)


# ================== сторінка-календар (міні-застосунок) ==================

def webapp_url():
    domain = (os.environ.get("WEBAPP_DOMAIN") or os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").strip().strip("/")
    if not domain:
        return ""
    if domain.startswith("http"):
        domain = domain.split("://", 1)[1]
    return f"https://{domain}/advent"


def check_init(init_data):
    """Перевірка, що сторінку відкрили з Telegram саме з цього агента. Повертає ID людини або None."""
    try:
        pairs = dict(parse_qsl(init_data or "", keep_blank_values=True))
        got = pairs.pop("hash", "")
        if not got:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", config.BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, got):
            return None
        if time.time() - int(pairs.get("auth_date", "0")) > 7 * 86400:
            return None
        return int(json.loads(pairs["user"])["id"])
    except Exception:
        return None


def state_json(uid):
    vis = visible(uid)
    return {"title": T.ADVENT_TITLE, "total": TOTAL, "opened": vis, "done": done_days(uid),
            "hour": T.ADVENT_HOUR, "admin": config.is_admin(uid),
            "gifts": [n for n in range(1, TOTAL + 1) if T.ADVENT_DAYS[n - 1][3]],
            "weeks": [{"from": a, "name": b} for a, b in T.ADVENT_WEEKS],
            "days": [day(n) for n in range(1, vis + 1)],
            "soon": T.ADV_SOON if vis == 0 else "", "gift_sent": T.ADV_GIFT_SENT,
            "btn_done": T.BTN_ADV_DONE, "btn_done_already": T.BTN_ADV_DONE_ALREADY}


async def start_web(bot):
    """Запускає маленький вебсервер поруч з агентом. Якщо щось не так, агент працює далі без сторінки."""
    try:
        from aiohttp import web
    except Exception as e:
        log.warning("aiohttp немає, сторінка адвенту вимкнена: %s", e)
        return None

    page = os.path.join(HERE, "webapp", "advent.html")

    async def health(_):
        return web.Response(text="ok")

    async def html_page(_):
        return web.FileResponse(page, headers={"Cache-Control": "no-cache"})

    async def body(request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        return data, check_init(data.get("init", ""))

    async def api_state(request):
        data, uid = await body(request)
        if not uid:
            return web.json_response({"error": "auth"}, status=403)
        join(uid)
        db.log_ev(uid, "advent_open")
        return web.json_response(state_json(uid))

    async def api_done(request):
        data, uid = await body(request)
        if not uid:
            return web.json_response({"error": "auth"}, status=403)
        n = int(data.get("day") or 0)
        if 1 <= n <= visible(uid):
            mark_done(uid, n)
        return web.json_response({"done": done_days(uid)})

    async def api_gift(request):
        data, uid = await body(request)
        if not uid:
            return web.json_response({"error": "auth"}, status=403)
        n = int(data.get("day") or 0)
        if not (1 <= n <= visible(uid)) or not T.ADVENT_DAYS[n - 1][3] or not GIVE:
            return web.json_response({"ok": False})
        try:
            await GIVE(bot, uid, T.ADVENT_DAYS[n - 1][3])
        except Exception as e:
            log.warning("advent gift: %s", e)
            return web.json_response({"ok": False})
        return web.json_response({"ok": True, "msg": T.ADV_GIFT_SENT})

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/advent", html_page)
    app.router.add_post("/api/advent", api_state)
    app.router.add_post("/api/advent/done", api_done)
    app.router.add_post("/api/advent/gift", api_gift)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", "8080"))
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("Сторінка адвенту на порту %s, адреса: %s", port, webapp_url() or "домен не створено")
    return runner
