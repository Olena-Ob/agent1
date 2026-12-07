"""Кістяк AI-агента в Telegram: меню, про мене, продукти, кабінет, питання власниці, розсилки, фото, подарунок,
підписка на канал (за бажанням), звіт власниці о 9:00, «Агента оновлено».
Запуск: python bot.py. Тексти в texts.py, налаштування в config.py, база в db.py.
Додаток продажів (launch.py + wfp.py + texts_launch.py) підключається сам, якщо ці файли є в папці."""
import asyncio
import html
import json
import re
import random
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from collections import Counter
from datetime import datetime, timedelta
from types import SimpleNamespace

from telegram import (BotCommand, BotCommandScopeChat, InlineKeyboardButton, InlineKeyboardMarkup,
                      MessageEntity, ReplyKeyboardMarkup, Update, WebAppInfo)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Conflict, Forbidden, NetworkError
from telegram.ext import (Application, ApplicationBuilder, CallbackQueryHandler, ChatJoinRequestHandler,
                          ChatMemberHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

import advent
import config
import db
import kviz
import texts as T

# Додаток продажів: якщо в папці є launch.py, агент уміє запуски й оплату. Помилки в ньому не ховаємо.
if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "launch.py")):
    import launch
else:
    launch = None

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("agent")
HTML = ParseMode.HTML
HERE = os.path.dirname(os.path.abspath(__file__))


# ================== клавіатури ==================

def main_button():
    return T.BTN_LAUNCH if launch else T.BTN_MAIN


def menu_buttons():
    b = [main_button(), T.BTN_MAIN, T.BTN_QUIZ, T.BTN_PRODUCTS, T.BTN_ASK, T.BTN_CABINET, T.BTN_CONTACTS, T.BTN_ADMIN,
         T.BTN_ADVENT]  # кнопка адвенту працює і після того, як зникне з меню
    return set(b)


def kb_bottom(uid):
    """Нижнє меню: широка головна кнопка зверху, далі по 2 в ряд. Власниці ще «Керування»."""
    rows = [[main_button()], [T.BTN_QUIZ], [T.BTN_PRODUCTS, T.BTN_ASK], [T.BTN_CABINET, T.BTN_CONTACTS]]
    if advent.menu_on():
        rows.insert(1, [T.BTN_ADVENT])
    if config.is_admin(uid):
        rows.append([T.BTN_ADMIN])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True)


def kb(rows):
    """rows: [[("Текст", "callback, https://посилання або webapp:https://сторінка"), ...], ...]"""
    def btn(t, d):
        if d.startswith("webapp:"):
            return InlineKeyboardButton(t, web_app=WebAppInfo(d[7:]))
        return InlineKeyboardButton(t, url=d) if d.startswith("http") else InlineKeyboardButton(t, callback_data=d)
    return InlineKeyboardMarkup([[btn(t, d) for t, d in r] for r in rows if r])


def kb_nav(back=None):
    row = [(T.BTN_BACK, back)] if back else []
    return kb([row + [(T.BTN_HOME, "home")]])


def esc(s):
    return html.escape(str(s or ""))


def who(u):
    name = esc(u.full_name if hasattr(u, "full_name") else u.get("name"))
    nick = u.username if hasattr(u, "username") else u.get("username")
    return f"{name} (@{nick})" if nick else name


# ================== стан людини (зберігається в базі, не губиться після оновлення) ==================

def state(uid, value=None):
    if value is None:
        return db.kv(f"st:{uid}") or ""
    return db.kv(f"st:{uid}", value)


# ================== надсилання з фото / відео ==================

def media_path(rel):
    p = os.path.join(HERE, rel or "")
    return p if rel and os.path.isfile(p) else ""


async def send(bot, chat_id, text, markup=None, media=""):
    """Текст, а якщо є файл у images/, то фото чи відео з текстом. Telegram дає під фото до 1024 знаків:
    довший текст іде окремим повідомленням після фото. file_id запам'ятовуємо, щоб не вантажити файл щоразу."""
    path = media_path(media)
    if path:
        fid_key = f"fid:{media}:{int(os.path.getmtime(path))}"
        fid = db.kv(fid_key)
        short = len(text) <= 1000
        is_video = path.lower().endswith((".mp4", ".mov"))
        try:
            src = fid or open(path, "rb")
            k = dict(caption=text if short else None, parse_mode=HTML, reply_markup=markup if short else None)
            m = await (bot.send_video(chat_id, src, **k) if is_video else bot.send_photo(chat_id, src, **k))
            if not fid:
                got = m.video.file_id if is_video and m.video else (m.photo[-1].file_id if m.photo else "")
                if got:
                    db.kv(fid_key, got)
            if short:
                return m
        except Exception as e:
            log.warning("media %s: %s", media, e)
    return await bot.send_message(chat_id, text, parse_mode=HTML, reply_markup=markup, disable_web_page_preview=True)


# ================== власниці ==================

async def notify_admins(bot, text, **k):
    for a in config.ADMIN_IDS:
        try:
            await bot.send_message(a, text, parse_mode=HTML, disable_web_page_preview=True, **k)
        except Exception as e:
            log.warning("admin notify %s: %s", a, e)


# ================== підписка на канал (за бажанням) ==================

async def gate_ok(bot, chat_id, uid, what=None):
    """True, якщо можна видати подарунок. Перевіряємо тільки перед чек-листом і практикою.
    Якщо група не задана, людина вже в групі або агент не може перевірити, пропускаємо."""
    if not T.CHANNEL or config.is_admin(uid) or db.kv(f"gate:{uid}") == "1" or db.kv(f"jr:{uid}"):
        return True
    try:
        m = await bot.get_chat_member(T.CHANNEL, uid)
        if m.status in ("member", "administrator", "creator", "restricted"):
            db.kv(f"gate:{uid}", "1")
            db.log_ev(uid, "gate_ok")
            return True
    except Exception as e:
        log.warning("gate %s: %s", T.CHANNEL, e)
        day = datetime.now(config.TZ).strftime("%Y-%m-%d")
        if db.kv("gate_warn") != day:  # власниці раз на добу
            db.kv("gate_warn", day)
            await notify_admins(bot, T.ADMIN_GATE_WARN.format(channel=esc(T.CHANNEL_NAME)))
        return True
    if what:  # запам'ятати, який подарунок людина хотіла, щоб видати його після підписки
        db.kv(f"gate_src:{uid}", what)
    url = group_link() or "https://t.me/" + str(T.CHANNEL).lstrip("@")
    await bot.send_message(chat_id, T.GATE, parse_mode=HTML,
                           reply_markup=kb([[(T.BTN_GATE_SUB, url)], [(T.BTN_GATE_CHECK, "gate")]]))
    return False


def group_link():
    """Посилання в групу: з заявками (агент створив сам), а поки його немає, звичайне."""
    return (T.JOIN_APPROVAL and db.kv("jr_link")) or T.CHANNEL_LINK


def glink(text):
    """Підставити посилання з заявками замість старого в будь-якому тексті чи кнопці."""
    new = group_link()
    return text.replace(T.CHANNEL_LINK, new) if T.CHANNEL_LINK and new else text


async def give(bot, chat_id, uid, what):
    """Видати подарунок (gift = чек-лист, practice = практика) після перевірки підписки, потім запросити в канал з медитаціями."""
    if not await gate_ok(bot, chat_id, uid, what):
        return
    if what == "practice":
        await send_practice(bot, chat_id, uid)
    else:
        await send_gift(bot, chat_id, uid)
    await send_medit_invite(bot, chat_id, uid)


async def send_medit_invite(bot, chat_id, uid):
    """Запрошення в канал з практиками й медитаціями: кожній людині один раз."""
    if not T.MEDIT_LINK or db.kv(f"medit:{uid}") == "1":
        return
    db.kv(f"medit:{uid}", "1")
    try:
        await bot.send_message(chat_id, T.MEDIT_INVITE, parse_mode=HTML,
                               reply_markup=kb([[(T.BTN_MEDIT, T.MEDIT_LINK)]]))
        db.log_ev(uid, "medit_inv")
    except Exception as e:
        log.warning("medit invite: %s", e)


async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Агента додали адміністратором у групу чи канал (або прибрали): запам'ятовуємо і пишемо власниці."""
    upd = update.my_chat_member
    if not upd or upd.chat.type == "private":
        return
    chat, new_m = upd.chat, upd.new_chat_member
    known = str(chat.id) in pb_chats()
    if new_m.status == "administrator":
        pb_chat_save(chat)
        if not known:
            await notify_admins(context.bot, T.ADMIN_CHAT_ADDED.format(title=esc(chat.title or ""), id=chat.id))
        if chat.type == "channel" and not getattr(new_m, "can_post_messages", False):
            await notify_admins(context.bot, T.ADMIN_CHAT_NO_POST.format(title=esc(chat.title or "")))
    elif known:
        pb_chat_del(chat.id)
        await notify_admins(context.bot, T.ADMIN_CHAT_REMOVED.format(title=esc(chat.title or "")))


# ================== агент-адміністратор: публікації в групи й канали ==================
# Список груп і каналів: db.kv("pb_chats") = {"id": {"title", "type", "username"}}.
# Чернетка поста власниці: db.kv("pb:<uid>") = {"chat": id, "post": {...}}.
# Заплановані пости: db.kv("pb_sched") = [{"n", "at", "chat", "post"}]: з базою не губляться після оновлення.

def _jload(key, default):
    try:
        return json.loads(db.kv(key) or "")
    except Exception:
        return default


def pb_chats():
    return _jload("pb_chats", {})


def pb_chat_save(chat):
    chats = pb_chats()
    chats[str(chat.id)] = {"title": chat.title or str(chat.id), "type": chat.type, "username": chat.username or ""}
    db.kv("pb_chats", json.dumps(chats, ensure_ascii=False))


def pb_chat_del(chat_id):
    chats = pb_chats()
    chats.pop(str(chat_id), None)
    db.kv("pb_chats", json.dumps(chats, ensure_ascii=False))


def pb_title(chat_id):
    return (pb_chats().get(str(chat_id)) or {}).get("title") or str(chat_id)


def pb_link(chat_id, mid):
    """Посилання на пост: у публічному каналі через @назву, у приватному через номер."""
    c = pb_chats().get(str(chat_id)) or {}
    if c.get("username"):
        return f"https://t.me/{c['username']}/{mid}"
    sid = str(chat_id)
    return f"https://t.me/c/{sid[4:]}/{mid}" if sid.startswith("-100") else ""


async def pb_seed(bot):
    """Групу з T.CHANNEL агент уже адмініструє: додаємо її в список один раз, без повторного додавання."""
    if not T.CHANNEL or db.kv("pb_seeded"):
        return
    try:
        chat = await bot.get_chat(T.CHANNEL)
        me = await bot.get_chat_member(T.CHANNEL, bot.id)
        if me.status == "administrator":
            pb_chat_save(chat)
        db.kv("pb_seeded", "1")
    except Exception as e:
        log.warning("pb seed: %s", e)


def pb_dash(s):
    # «—» і «-» займають однаково місця, тож жирний і курсив не зсуваються
    return (s or "").replace("—", "-")


def pb_from_msg(msg):
    """Пост з повідомлення власниці. Повертає (пост, помилка)."""
    if msg.media_group_id:
        return None, T.PB_ALBUM
    text = msg.text or ""
    if re.match(r"\s*опитування\s*:", text, re.I):
        lines = [l.strip() for l in text.split(":", 1)[1].splitlines()]
        lines = [re.sub(r"^[-•*]\s*", "", l) for l in lines if l]
        if len(lines) < 3 or len(lines) > 11:
            return None, T.PB_POLL_BAD
        q, opts = pb_dash(lines[0])[:300], [pb_dash(o)[:100] for o in lines[1:]]
        return {"kind": "poll", "q": q, "opts": opts, "what": q}, None
    # Преміум-емодзі агент надіслати не може: лишаємо звичайний емодзі замість нього
    ents = lambda es: [e.to_dict() for e in (es or []) if e.type != "custom_emoji"]
    if msg.text:
        return {"kind": "text", "text": pb_dash(msg.text), "ent": ents(msg.entities), "what": msg.text}, None
    cap = {"text": pb_dash(msg.caption or ""), "ent": ents(msg.caption_entities)}
    what = msg.caption or ""
    for kind in ("photo", "video", "animation", "document", "audio"):
        m = getattr(msg, kind)
        if m:
            fid = m[-1].file_id if kind == "photo" else m.file_id
            name = {"photo": "фото", "video": "відео", "animation": "гіфка", "document": "файл", "audio": "аудіо"}[kind]
            return {"kind": kind, "fid": fid, "what": f"({name}) {what}", **cap}, None
    return {"kind": "copy", "src": [msg.chat_id, msg.message_id], "what": "[файл]"}, None


async def pb_deliver(bot, chat_id, p):
    """Надсилає пост у чат. Повертає номер повідомлення."""
    ents = [MessageEntity.de_json(e, bot) for e in p.get("ent") or []] or None
    k = p["kind"]
    if k == "poll":
        m = await bot.send_poll(chat_id, p["q"], p["opts"], is_anonymous=True)
    elif k == "text":
        m = await bot.send_message(chat_id, p["text"], entities=ents)
    elif k == "copy":
        m = await bot.copy_message(chat_id, p["src"][0], p["src"][1])
    else:
        send_fn = {"photo": bot.send_photo, "video": bot.send_video, "animation": bot.send_animation,
                   "document": bot.send_document, "audio": bot.send_audio}[k]
        m = await send_fn(chat_id, p["fid"], caption=p.get("text") or None, caption_entities=ents if p.get("text") else None)
    return m.message_id


async def pb_choose(bot, chat_id):
    chats = pb_chats()
    if not chats:
        await bot.send_message(chat_id, T.PB_NO_CHATS)
        return
    rows = [[(("📣 " if c["type"] == "channel" else "👥 ") + c["title"][:40], f"pbto:{cid}")] for cid, c in chats.items()]
    rows.append([(T.BTN_PB_NO, "pbno")])
    await bot.send_message(chat_id, T.PB_CHOOSE, reply_markup=kb(rows))


async def pb_on_post(bot, msg, uid, target):
    post, err = pb_from_msg(msg)
    if err:
        await msg.reply_text(err, parse_mode=HTML)
        return
    try:
        await pb_deliver(bot, msg.chat_id, post)
    except Exception as e:
        log.warning("pb preview: %s", e)
        await msg.reply_text(T.PB_PREVIEW_FAIL.format(err=esc(str(e)[:200])), parse_mode=HTML)
        return
    db.kv(f"pb:{uid}", json.dumps({"chat": target, "post": post}, ensure_ascii=False))
    state(uid, "pb_ready")
    await bot.send_message(msg.chat_id, T.PB_PREVIEW.format(title=esc(pb_title(target))),
                           reply_markup=kb([[(T.BTN_PB_GO, "pbgo")], [(T.BTN_PB_TIME, "pbtime"), (T.BTN_PB_EDIT, "pbedit")],
                                            [(T.BTN_PB_NO, "pbno")]]))


async def pb_publish(bot, chat_id, post):
    """Публікує і повертає текст звіту власниці."""
    title = esc(pb_title(chat_id))
    try:
        mid = await pb_deliver(bot, int(chat_id), post)
    except Exception as e:
        log.warning("publish %s: %s", chat_id, e)
        return T.PB_FAIL.format(title=title, err=esc(str(e)[:200]))
    link = pb_link(chat_id, mid)
    return T.PB_DONE_LINK.format(title=title, link=link) if link else T.PB_DONE.format(title=title)


def pb_parse_when(s, now):
    """«завтра 10:00», «сьогодні 19:30», «5.12 10:00», «10:00» → дата й час за Києвом (або None)."""
    s = (s or "").lower().strip()
    t = re.search(r"(\d{1,2})[:](\d{2})", s)
    if not t:
        return None
    hh, mm = int(t.group(1)), int(t.group(2))
    if hh > 23 or mm > 59:
        return None
    rest = s[:t.start()] + " " + s[t.end():]
    day = now.date()
    d = re.search(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?", rest)
    try:
        if d:
            y = int(d.group(3)) if d.group(3) else now.year
            y = y + 2000 if y < 100 else y
            day = day.replace(year=y, month=int(d.group(2)), day=int(d.group(1)))
            if not d.group(3) and day < now.date():
                day = day.replace(year=y + 1)
        elif "післязавтра" in rest:
            day = day + timedelta(days=2)
        elif "завтра" in rest:
            day = day + timedelta(days=1)
    except ValueError:
        return None
    when = datetime(day.year, day.month, day.day, hh, mm, tzinfo=config.TZ)
    if not d and "сьогодні" not in rest and "завтра" not in rest and when <= now:
        when += timedelta(days=1)  # просто «10:00», а цей час уже минув: значить, завтра
    return when


def pb_when_str(ts):
    return datetime.fromtimestamp(ts, config.TZ).strftime("%d.%m о %H:%M")


async def pb_on_time(bot, msg, uid):
    when = pb_parse_when(msg.text, datetime.now(config.TZ))
    if not when:
        await msg.reply_text(T.PB_TIME_BAD, parse_mode=HTML)
        return
    if when <= datetime.now(config.TZ):
        await msg.reply_text(T.PB_TIME_PAST)
        return
    draft = _jload(f"pb:{uid}", None)
    state(uid, "")
    db.kv(f"pb:{uid}", "")
    if not draft:
        await msg.reply_text(T.PB_EXPIRED)
        return
    sched = _jload("pb_sched", [])
    n = int(db.kv("pb_n") or 0) + 1
    db.kv("pb_n", n)
    sched.append({"n": n, "at": int(when.timestamp()), "chat": draft["chat"], "post": draft["post"]})
    db.kv("pb_sched", json.dumps(sched, ensure_ascii=False))
    await msg.reply_text(T.PB_SCHEDULED.format(when=pb_when_str(when.timestamp()), title=esc(pb_title(draft["chat"]))),
                         parse_mode=HTML, reply_markup=kb([[(T.BTN_PB_UNSCHED.format(n=n), f"pbx:{n}")]]))


async def pb_sched_job(context):
    """Раз на хвилину: публікує пости, час яких настав. Зі списку прибираємо ДО відправки, щоб після оновлення не було повтору."""
    sched = _jload("pb_sched", [])
    now = int(datetime.now(config.TZ).timestamp())
    due = [x for x in sched if x["at"] <= now]
    if not due:
        return
    db.kv("pb_sched", json.dumps([x for x in sched if x["at"] > now], ensure_ascii=False))
    for x in due:
        await notify_admins(context.bot, await pb_publish(context.bot, x["chat"], x["post"]))


def grupy_text():
    chats = pb_chats()
    lines = [T.GRUPY_LINE.format(icon="📣" if c["type"] == "channel" else "👥", title=esc(c["title"])) for c in chats.values()]
    text = T.GRUPY_TITLE + "\n" + ("\n".join(lines) or T.GRUPY_EMPTY)
    sched = sorted(_jload("pb_sched", []), key=lambda x: x["at"])
    if sched:
        items = "\n".join(T.GRUPY_SCHED_LINE.format(n=x["n"], when=pb_when_str(x["at"]), title=esc(pb_title(x["chat"])),
                                                    what=esc((x["post"].get("what") or "")[:50])) for x in sched)
        text += T.GRUPY_SCHED.format(items=items)
    rows = [[(T.BTN_PUBLISH, "pb")]] + [[(T.BTN_PB_UNSCHED.format(n=x["n"]), f"pbx:{x['n']}")] for x in sched]
    return text + T.GRUPY_HINT, kb(rows)


async def grupy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not config.is_admin(update.effective_user.id):
        return
    text, markup = grupy_text()
    await update.message.reply_text(text, parse_mode=HTML, reply_markup=markup)


async def pb_callback(bot, q, uid, chat_id, data):
    if data == "pb":
        state(uid, "")
        await pb_choose(bot, chat_id)
    elif data == "grupy":
        text, markup = grupy_text()
        await bot.send_message(chat_id, text, parse_mode=HTML, reply_markup=markup)
    elif data.startswith("pbto:"):
        target = data[5:]
        if target not in pb_chats():
            await bot.send_message(chat_id, T.PB_EXPIRED)
            return
        state(uid, f"pb_wait:{target}")
        await bot.send_message(chat_id, T.PB_ASK.format(title=esc(pb_title(target))), parse_mode=HTML,
                               reply_markup=kb([[(T.BTN_PB_NO, "pbno")]]))
    elif data == "pbgo":
        draft = _jload(f"pb:{uid}", None)
        db.kv(f"pb:{uid}", "")  # одразу: повторне натискання нічого не опублікує
        state(uid, "")
        if not draft:
            await bot.send_message(chat_id, T.PB_EXPIRED)
            return
        try:
            await q.message.edit_reply_markup(None)
        except Exception:
            pass
        await bot.send_message(chat_id, await pb_publish(bot, draft["chat"], draft["post"]), parse_mode=HTML,
                               reply_markup=kb_bottom(uid))
    elif data == "pbtime":
        if not db.kv(f"pb:{uid}"):
            await bot.send_message(chat_id, T.PB_EXPIRED)
            return
        state(uid, "pb_time")
        await bot.send_message(chat_id, T.PB_TIME_ASK, parse_mode=HTML, reply_markup=kb([[(T.BTN_PB_NO, "pbno")]]))
    elif data == "pbedit":
        draft = _jload(f"pb:{uid}", None)
        if not draft:
            await bot.send_message(chat_id, T.PB_EXPIRED)
            return
        state(uid, f"pb_wait:{draft['chat']}")
        await bot.send_message(chat_id, T.PB_ASK.format(title=esc(pb_title(draft["chat"]))), parse_mode=HTML,
                               reply_markup=kb([[(T.BTN_PB_NO, "pbno")]]))
    elif data == "pbno":
        state(uid, "")
        db.kv(f"pb:{uid}", "")
        await bot.send_message(chat_id, T.PB_CANCELLED, reply_markup=kb_bottom(uid))
    elif data.startswith("pbx:"):
        n = int(data[4:])
        sched = _jload("pb_sched", [])
        db.kv("pb_sched", json.dumps([x for x in sched if x["n"] != n], ensure_ascii=False))
        if any(x["n"] == n for x in sched):
            await bot.send_message(chat_id, T.PB_UNSCHEDULED.format(n=n))
        else:
            await bot.send_message(chat_id, T.PB_EXPIRED)


# ================== заявки в групу: тільки зі схваленням власниці ==================

async def jr_link_job(context):
    """Один раз створити посилання в групу з заявками. Без дозволу «Додавати учасників» нагадати власниці раз на добу."""
    if not (T.JOIN_APPROVAL and T.CHANNEL) or db.kv("jr_link"):
        return
    try:
        link = await context.bot.create_chat_invite_link(T.CHANNEL, name="Агент: вхід за заявкою", creates_join_request=True)
    except Exception as e:
        log.warning("jr link: %s", e)
        day = datetime.now(config.TZ).strftime("%Y-%m-%d")
        if db.kv("jr_link_warn") != day:
            db.kv("jr_link_warn", day)
            await notify_admins(context.bot, T.ADMIN_JR_NO_RIGHT.format(channel=esc(T.CHANNEL_NAME)))
        return
    db.kv("jr_link", link.invite_link)
    await notify_admins(context.bot, T.ADMIN_JR_LINK.format(link=esc(link.invite_link)))


def user_acts(uid):
    """Що людина робила в агенті: коротко, для повідомлення про заявку."""
    with db.conn() as c:
        rows = c.execute("SELECT ev, extra FROM events WHERE user_id=? ORDER BY at", (uid,)).fetchall()
    seen, out = set(), []
    for ev, extra in rows:
        if ev in ("start", "join_req", "gate_ok", "medit_inv"):
            continue
        name = T.EV_NAMES.get(ev, ev)
        if ev == "product" and extra in T.PRODUCTS:
            name = f"{name} «{T.PRODUCTS[extra][0]}»"
        elif ev in ("quiz_done", "quiz2_done") and kviz.result_title(ev, extra):
            name = f"{name} ({kviz.result_title(ev, extra)})"
        if name not in seen:
            seen.add(name)
            out.append(name)
    return ", ".join(esc(x) for x in out[:8]) or T.JR_NO_ACTS


async def on_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Людина подала заявку в групу: одразу віддаємо подарунок (якщо чекала), а власниці кнопки «Пустити / Відхилити»."""
    req = update.chat_join_request
    if not req or not T.CHANNEL or str(req.chat.id) != str(T.CHANNEL).strip():
        return
    u, bot = req.from_user, context.bot
    if banned(u.id):
        try:
            await req.decline()
        except Exception as e:
            log.warning("jr decline banned: %s", e)
    else:
        db.kv(f"jr:{u.id}", "1")
        db.log_ev(u.id, "join_req")
        what = db.kv(f"gate_src:{u.id}")
        if what:  # людина чекала на подарунок: віддаємо одразу, не чекаючи схвалення
            db.kv(f"gate_src:{u.id}", "")
            try:
                await bot.send_message(u.id, T.GATE_REQ_OK, reply_markup=kb_bottom(u.id))
                await give(bot, u.id, u.id, "practice" if what == "practice" else "gift")
            except Exception as e:
                log.warning("jr gift %s: %s", u.id, e)
    du = db.user(u.id)
    if du:
        date = datetime.fromtimestamp(du["joined"] or 0, config.TZ).strftime("%d.%m.%Y")
        came = T.JR_CAME.format(date=date, src=esc(du["src"] if du["src"] not in ("", "direct") else "напряму"))
    else:
        came = T.JR_NOT_IN_BOT
    text = T.ADMIN_JR.format(name=esc(u.full_name), nick=f"@{esc(u.username)}" if u.username else T.JR_NO_NICK,
                             came=came, acts=user_acts(u.id) if du else T.JR_NO_ACTS)
    if banned(u.id):
        await notify_admins(bot, text + T.JR_BANNED)
    else:
        await notify_admins(bot, text, reply_markup=kb([[(T.BTN_JR_OK, f"jr_ok:{u.id}"), (T.BTN_JR_NO, f"jr_no:{u.id}")]]))


async def jr_decide(q, bot, data):
    ok = data.startswith("jr_ok:")
    target = int(data.split(":")[1])
    try:
        if ok:
            await bot.approve_chat_join_request(T.CHANNEL, target)
        else:
            await bot.decline_chat_join_request(T.CHANNEL, target)
        add = T.JR_DONE_OK if ok else T.JR_DONE_NO
    except Exception as e:
        log.warning("jr decide %s: %s", target, e)
        add = T.JR_GONE
    try:
        await q.message.edit_text(q.message.text_html + add, parse_mode=HTML)
    except Exception:
        await bot.send_message(q.message.chat_id, add.strip())


# ================== блокування в агенті ==================

def banned(uid):
    return db.kv(f"ban:{uid}") == "1" and not config.is_admin(uid)


def ban_ids():
    with db.conn() as c:
        return [int(r[0][4:]) for r in c.execute("SELECT key FROM kv WHERE key LIKE 'ban:%' AND value='1'").fetchall()]


async def ban_decide(q, bot, data):
    on = data.startswith("ban:")
    target = int(data.split(":")[1])
    if config.is_admin(target):
        return
    db.kv(f"ban:{target}", "1" if on else "")
    btn = (T.BTN_UNBAN, f"unban:{target}") if on else (T.BTN_BAN, f"ban:{target}")
    base = q.message.text_html.replace(T.BAN_DONE.strip(), "").replace(T.UNBAN_DONE.strip(), "").rstrip()
    try:
        await q.message.edit_text(base + (T.BAN_DONE if on else T.UNBAN_DONE), parse_mode=HTML, reply_markup=kb([[btn]]))
    except Exception:
        await bot.send_message(q.message.chat_id, (T.BAN_DONE if on else T.UNBAN_DONE).strip())


async def show_banlist(bot, chat_id):
    ids = ban_ids()
    if not ids:
        await bot.send_message(chat_id, T.BANLIST_EMPTY)
        return
    rows = []
    for i in ids[:40]:
        u = db.user(i) or {"name": str(i), "username": ""}
        label = (u.get("name") or str(i)) + (f" @{u['username']}" if u.get("username") else "")
        rows.append([(f"{T.BTN_UNBAN}: {label}"[:60], f"unban:{i}")])
    await bot.send_message(chat_id, T.BANLIST_TITLE, parse_mode=HTML, reply_markup=kb(rows))


# ================== старт і меню ==================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    chat_id = update.effective_chat.id
    if banned(u.id):
        return
    src = (context.args[0] if context.args else "")[:40]
    is_new = db.touch_user(u.id, u.full_name, u.username or "", src)
    state(u.id, "")
    db.log_ev(u.id, "start", src)
    if is_new:
        await send(context.bot, chat_id, T.WELCOME.format(name=esc(u.first_name), owner=T.OWNER_ROD),
                   kb_bottom(u.id), T.PHOTOS.get("welcome"))
        total, _, _ = db.stats()
        if not config.is_admin(u.id):
            await notify_admins(context.bot, T.ADMIN_NEW_USER.format(who=who(u), src=esc(src or "напряму"), total=total),
                                reply_markup=kb([[(T.BTN_BAN, f"ban:{u.id}")]]))
    else:
        await update.message.reply_text(T.WELCOME_BACK.format(name=esc(u.first_name)), parse_mode=HTML,
                                        reply_markup=kb_bottom(u.id))
    await after_start(context, chat_id, u.id, src, is_new)


async def after_start(context, chat_id, uid, src, is_new):
    """Що робити після старту (і після підписки на канал): подарунок і розділ за міткою ?start=...
    Мітка може мати хвіст «_звідки»: rid_direct → чек-лист, prak_stories → практика, seans_kanal1 → міні-сеанс."""
    word = src.split("_")[0]
    product = T.ENTRY_PRODUCTS.get(word) or (word if word in T.PRODUCTS else "")
    came_for = word in (T.ENTRY_PRACTICE, "test", T.ENTRY_QUIZ2) or product  # прийшла по конкретне: чек-лист разом не шлемо, щоб не завалювати
    if T.GIFT_FILE and (word in ("gift", T.ENTRY_GIFT) or (is_new and not came_for)):
        await give(context.bot, chat_id, uid, "gift")
    if launch and await launch.on_start(context, chat_id, uid, src):
        pass  # продажі: картка запуску, воронка-магніт або тест за міткою
    elif word == T.ENTRY_PRACTICE:
        await give(context.bot, chat_id, uid, "practice")
    elif word == "test":
        await quiz_intro(context.bot, chat_id)
    elif word == T.ENTRY_QUIZ2:
        await quiz_intro(context.bot, chat_id, p="qy")
    elif word == "advent":
        await adv_open(context.bot, chat_id, uid)
    elif product:
        db.log_ev(uid, "product", product)
        await show_product(chat_id, context, product)
    elif word == "ask":
        await ask_start(chat_id, context, uid)
    elif word == "about":
        await show_about(chat_id, context, uid)


async def send_practice(bot, chat_id, uid):
    path = media_path(T.PRACTICE_FILE)
    if not path:
        return
    fid_key = f"fid:{T.PRACTICE_FILE}:{int(os.path.getmtime(path))}"
    fid = db.kv(fid_key)
    markup = kb([[(T.BTN_ASK, "write:practice")], [(T.BTN_HOME, "home")]])
    try:
        m = await bot.send_audio(chat_id, fid or open(path, "rb"), caption=T.PRACTICE_TEXT, parse_mode=HTML,
                                 title=T.PRACTICE_TITLE, performer=T.OWNER_NAME, reply_markup=markup)
        if not fid and m.audio:
            db.kv(fid_key, m.audio.file_id)
        db.log_ev(uid, "practice")
    except Exception as e:
        log.warning("practice: %s", e)


async def send_gift(bot, chat_id, uid):
    path = media_path(T.GIFT_FILE)
    if not path:
        return
    fid_key = f"fid:{T.GIFT_FILE}:{int(os.path.getmtime(path))}"
    fid = db.kv(fid_key)
    try:
        markup = kb([[(T.BTN_GIFT_NEXT, f"prod:{T.GIFT_NEXT_PRODUCT}")], [(T.BTN_HOME, "home")]]) \
            if T.GIFT_NEXT_PRODUCT in T.PRODUCTS else None
        m = await bot.send_document(chat_id, fid or open(path, "rb"), caption=T.GIFT_TEXT, parse_mode=HTML,
                                    reply_markup=markup)
        if not fid and m.document:
            db.kv(fid_key, m.document.file_id)
        db.log_ev(uid, "gift")
    except Exception as e:
        log.warning("gift: %s", e)


async def menu_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state(update.effective_user.id, "")
    await update.message.reply_text(T.MENU_HINT, reply_markup=kb_bottom(update.effective_user.id))


async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Ваш Telegram ID: <code>{update.effective_user.id}</code>", parse_mode=HTML)


# ================== розділи ==================

async def show_about(chat_id, context, uid=0):
    db.log_ev(uid, "about")
    await send(context.bot, chat_id, T.ABOUT, kb_nav(), T.PHOTOS.get("about"))


async def show_products(chat_id, context, edit_msg=None, uid=0):
    db.log_ev(uid, "products")
    rows = [[(name, f"prod:{key}")] for key, (name, _) in T.PRODUCTS.items()]
    if launch:
        rows = launch.product_rows() + rows
    rows.append([(T.BTN_HOME, "home")])
    if edit_msg and edit_msg.text:
        try:
            await edit_msg.edit_text(T.PRODUCTS_TITLE, parse_mode=HTML, reply_markup=kb(rows))
            return
        except Exception:
            pass
    await context.bot.send_message(chat_id, T.PRODUCTS_TITLE, parse_mode=HTML, reply_markup=kb(rows))


async def show_product(chat_id, context, key, edit_msg=None):
    name, text = T.PRODUCTS[key]
    first = T.PRODUCT_LINKS.get(key) or (T.BTN_WRITE_ME, f"write:{key}")
    first = (first[0], glink(first[1]))
    markup = kb([[first], [(T.BTN_BACK, "products"), (T.BTN_HOME, "home")]])
    media = T.PRODUCT_PHOTOS.get(key)
    if edit_msg and edit_msg.text and not media_path(media):
        try:
            await edit_msg.edit_text(text, parse_mode=HTML, reply_markup=markup, disable_web_page_preview=True)
            return
        except Exception:
            pass
    await send(context.bot, chat_id, text, markup, media)


async def show_cabinet(chat_id, context, uid):
    db.log_ev(uid, "cabinet")
    u = db.user(uid) or {}
    since = datetime.fromtimestamp(u.get("joined") or 0, config.TZ).strftime("%d.%m.%Y") if u.get("joined") else "сьогодні"
    extra, markup = "", None
    if launch:
        extra = launch.cabinet_line(uid)
        m = launch.member(uid)
        markup = (launch.pay_more_kb(m) if m else None) or kb([[(T.BTN_LAUNCH, "lc:card")], [(T.BTN_HOME, "home")]])
    markup = markup or kb([[(T.BTN_PRODUCTS, "products")], [(T.BTN_HOME, "home")]])
    await context.bot.send_message(chat_id, T.CABINET.format(name=esc(u.get("name")), since=since, extra=extra or T.CABINET_EMPTY_EXTRA),
                                   parse_mode=HTML, reply_markup=markup)


async def show_contacts(chat_id, context, uid=0):
    db.log_ev(uid, "contacts")
    rows = [[(T.BTN_WRITE_ME, "write:contacts")], [(T.BTN_HOME, "home")]]
    if launch:  # у агенті з продажами «Про мене» живе тут, бо головна кнопка меню зайнята запуском
        rows[1].insert(0, (T.BTN_MAIN, "about"))
    await send(context.bot, chat_id, glink(T.CONTACTS), kb(rows), T.PHOTOS.get("contacts"))


async def ask_start(chat_id, context, uid, topic=""):
    state(uid, f"ask:{topic}")
    await context.bot.send_message(chat_id, T.ASK, parse_mode=HTML,
                                   reply_markup=kb([[(T.BTN_CANCEL, "ask_cancel")]]))


# ================== тест (квіз) ==================

async def _show(bot, chat_id, text, markup, edit_msg=None):
    """Питання тесту міняються в тому самому повідомленні, щоб чат не засмічувався."""
    if edit_msg is not None and edit_msg.text:
        try:
            return await edit_msg.edit_text(text, parse_mode=HTML, reply_markup=markup)
        except Exception:
            pass
    return await bot.send_message(chat_id, text, parse_mode=HTML, reply_markup=markup)


async def quiz_intro(bot, chat_id, edit_msg=None, p="qz"):
    await _show(bot, chat_id, *kviz.intro(p), edit_msg)


async def quiz_callback(context, q, uid, chat_id, data):
    """Кнопки тестів: qz:... (тест 1) і qy:... (тест 2 «Що ви відчуваєте…»)."""
    bot = context.bot
    p, rest = data[:2], data[3:]
    cfg = kviz.QUIZZES[p]
    if rest == "intro":
        await quiz_intro(bot, chat_id, q.message, p)
        return
    if rest in ("go", "re"):
        kviz.answers(p, uid, "")
        db.log_ev(uid, f"{cfg['ev']}_start")
        await _show(bot, chat_id, *kviz.question(p, 0), q.message)
        return
    if rest == "prak":
        await give(bot, chat_id, uid, "practice")
        return
    if rest == "prod" and T.QUIZ_PRODUCT in T.PRODUCTS:
        db.log_ev(uid, "product", T.QUIZ_PRODUCT)
        await show_product(chat_id, context, T.QUIZ_PRODUCT)
        return
    if rest.startswith("own:"):  # «✍️ Свій варіант»: чекаємо текст (стан у базі)
        n = int(rest[4:]) if rest[4:].isdigit() else -1
        if n != len(kviz.answers(p, uid)):
            return
        state(uid, f"qown:{p}:{n}")
        await bot.send_message(chat_id, T.QUIZ_OWN_ASK, parse_mode=HTML)
        return
    try:
        n, i = (int(x) for x in rest.split(":"))
    except ValueError:
        return
    ans = kviz.answers(p, uid)
    if n != len(ans) or not 0 <= i < len(kviz.KEYS):  # старе повідомлення або подвійне натискання
        return
    if state(uid).startswith("qown:"):
        state(uid, "")
    await quiz_next(bot, chat_id, uid, q.from_user, p, ans + kviz.KEYS[i], q.message)


async def quiz_next(bot, chat_id, uid, user, p, ans, edit_msg=None):
    """Зберегти відповідь і показати наступне питання або результат."""
    cfg = kviz.QUIZZES[p]
    kviz.answers(p, uid, ans)
    if len(ans) < len(cfg["questions"]):
        await _show(bot, chat_id, *kviz.question(p, len(ans)), edit_msg)
        return
    key = kviz.score(ans)
    db.log_ev(uid, f"{cfg['ev']}_done", key or "")
    await _show(bot, chat_id, *kviz.result(p, key), edit_msg)
    # власниця теж отримує, коли проходить сама: так видно, як це виглядає
    title = cfg["results"][key][0] if key else T.QUIZ_NO_RESULT_ADMIN
    await notify_admins(bot, T.ADMIN_QUIZ.format(who=who(user), title=esc(title), quiz=esc(cfg["title"])))


async def quiz_own_answer(bot, chat_id, uid, user, st, text):
    """Людина написала свій варіант відповіді: власниці повідомлення (можна «Відповісти»), тест іде далі."""
    state(uid, "")
    _, p, n = st.split(":")
    cfg = kviz.QUIZZES.get(p)
    ans = kviz.answers(p, uid) if cfg else ""
    if not cfg or int(n) != len(ans):
        return
    db.log_ev(uid, "quiz_own", p)
    head = T.ADMIN_QUIZ_OWN.format(quiz=esc(cfg["title"]), n=int(n) + 1, q=esc(cfg["questions"][int(n)][0]),
                                   who=who(user), uid=uid, text=esc(text))
    for a in config.ADMIN_IDS:
        try:
            m = await bot.send_message(a, head, parse_mode=HTML)
            db.kv(f"q:{m.message_id}", uid)  # власниця може натиснути «Відповісти»
        except Exception as e:
            log.warning("quiz own to admin: %s", e)
    await bot.send_message(chat_id, T.QUIZ_OWN_THANKS)
    await quiz_next(bot, chat_id, uid, user, p, ans + kviz.OWN)


async def test_stat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not config.is_admin(update.effective_user.id):
        return
    await update.message.reply_text(kviz.stats(set(config.ADMIN_IDS)), parse_mode=HTML)


# ================== адвент «Грудень до себе» ==================

async def adv_give(bot, uid, kind):
    """Подарунок з віконця адвенту приходить у чат з агентом (і з календаря-сторінки теж)."""
    ctx = SimpleNamespace(bot=bot)
    db.log_ev(uid, "advent_gift", kind)
    if kind == "practice":
        await send_practice(bot, uid, uid)
    elif kind == "gift":
        await send_gift(bot, uid, uid)
    elif kind == "quiz":
        await quiz_intro(bot, uid)
    elif kind == "quiz2":
        await quiz_intro(bot, uid, p="qy")
    elif kind == "medit" and T.MEDIT_LINK:
        await bot.send_message(uid, T.ADV_MEDIT, parse_mode=HTML,
                               reply_markup=kb([[(T.BTN_MEDIT, T.MEDIT_LINK)], [(T.BTN_HOME, "home")]]))
    elif kind in ("group", "mini") and kind in T.PRODUCTS:
        await show_product(uid, ctx, kind)


def adv_day_markup(uid, n):
    d = advent.day(n)
    done = n in advent.done_days(uid)
    rows = [[(T.BTN_ADV_DONE_ALREADY if done else T.BTN_ADV_DONE, f"adv:done:{n}")]]
    if d["media_btn"]:
        rows.append([(d["media_btn"], f"adv:media:{n}")])
    if d["gift"]:
        rows.append([(d["gift_btn"], f"adv:gift:{n}")])
    url = advent.webapp_url()
    rows.append([(T.BTN_ADV_OPEN, "webapp:" + url) if url else (T.BTN_ADV_ALL, "adv:list"), (T.BTN_HOME, "home")])
    return kb(rows)


async def adv_show_day(bot, chat_id, uid, n, edit_msg=None):
    if not 1 <= n <= advent.TOTAL:
        return
    if n > advent.visible(uid):
        await bot.send_message(chat_id, T.ADV_LOCKED.format(date=advent.open_date(n)))
        return
    d = advent.day(n)
    text = T.ADV_DAY.format(week=d["week"], n=n, title=d["title"], text=d["text"], task=d["task"])
    db.log_ev(uid, "advent_open", str(n))
    await _show(bot, chat_id, text, adv_day_markup(uid, n), edit_msg)
    # відео чи аудіо від власниці: перший раз одразу під віконцем, далі кнопкою
    if advent.media(n) and not db.kv(f"adv_ms:{uid}:{n}"):
        db.kv(f"adv_ms:{uid}:{n}", "1")
        await adv_send_media(bot, chat_id, uid, n)


async def adv_send_media(bot, chat_id, uid, n):
    try:
        if await advent.send_media(bot, chat_id, n):
            db.log_ev(uid, "advent_media", str(n))
    except Exception as e:
        log.warning("advent media %s: %s", n, e)


async def adv_list(bot, chat_id, uid, edit_msg=None):
    done = set(advent.done_days(uid))
    vis = advent.visible(uid)
    btns = []
    for n in range(1, vis + 1):
        mark = "✅" if n in done else ("🎁" if T.ADVENT_DAYS[n - 1][3] else "")
        btns.append((f"{mark}{n}", f"adv:day:{n}"))
    rows = [btns[i:i + 6] for i in range(0, len(btns), 6)]
    rows.append([(T.BTN_HOME, "home")])
    await _show(bot, chat_id, T.ADV_LIST.format(done=len(done)), kb(rows), edit_msg)


async def adv_open(bot, chat_id, uid):
    """Кнопка меню і ?start=advent: записує в адвент і показує календар або сьогоднішнє віконце."""
    advent.join(uid)
    vis = advent.visible(uid)
    url = advent.webapp_url()
    if vis == 0:
        rows = [[(T.BTN_ADV_OPEN, "webapp:" + url)]] if url else []
        await bot.send_message(chat_id, T.ADV_SOON, parse_mode=HTML, reply_markup=kb(rows + [[(T.BTN_HOME, "home")]]))
        return
    if url:
        await bot.send_message(chat_id, T.ADV_INTRO.format(done=len(advent.done_days(uid))), parse_mode=HTML,
                               reply_markup=kb([[(T.BTN_ADV_OPEN, "webapp:" + url)],
                                                [(T.BTN_ADV_TODAY, f"adv:day:{advent.opened() or 1}")],
                                                [(T.BTN_HOME, "home")]]))
        return
    await adv_show_day(bot, chat_id, uid, advent.opened() or 1)


async def adv_callback(bot, q, uid, chat_id, data):
    parts = data.split(":")
    try:
        n = int(parts[2]) if len(parts) > 2 else 0
    except ValueError:
        return
    if parts[1] == "list":
        await adv_list(bot, chat_id, uid, q.message)
    elif parts[1] == "day":
        await adv_show_day(bot, chat_id, uid, n, q.message)
    elif parts[1] == "done" and 1 <= n <= advent.visible(uid):
        new = advent.mark_done(uid, n)
        try:
            await q.message.edit_reply_markup(adv_day_markup(uid, n))
        except Exception:
            pass
        await bot.send_message(chat_id, T.ADV_DONE_OK.format(done=len(advent.done_days(uid))), parse_mode=HTML)
        if new:
            await adv_after_done(bot, uid)
    elif parts[1] == "disc":
        await adv_discount(bot, q.from_user)
    elif parts[1] == "ask":
        await ask_start(chat_id, SimpleNamespace(bot=bot), uid, "raffle")
    elif parts[1] == "media" and 1 <= n <= advent.visible(uid):
        await adv_send_media(bot, chat_id, uid, n)
    elif parts[1] == "gift" and 1 <= n <= advent.visible(uid) and T.ADVENT_DAYS[n - 1][3]:
        await adv_give(bot, uid, T.ADVENT_DAYS[n - 1][3])


async def adv_after_done(bot, uid):
    """Коли людина позначила ✅ усі 31 віконце: знижка 15% (один раз)."""
    if len(advent.done_days(uid)) < advent.TOTAL or db.kv(f"adv_full:{uid}"):
        return
    db.kv(f"adv_full:{uid}", "1")
    db.log_ev(uid, "advent_full")
    await bot.send_message(uid, T.ADV_FULL, parse_mode=HTML,
                           reply_markup=kb([[(T.BTN_ADV_DISCOUNT, "adv:disc")], [(T.BTN_HOME, "home")]]))
    await notify_admins(bot, T.ADMIN_ADV_FULL.format(who=user_who(uid)))


async def adv_discount(bot, u):
    db.log_ev(u.id, "advent_discount")
    await bot.send_message(u.id, T.ADV_DISCOUNT_SENT, reply_markup=kb_bottom(u.id))
    await notify_admins(bot, T.ADMIN_ADV_DISCOUNT.format(who=who(u), uid=u.id))


def user_who(uid):
    with db.conn() as c:
        r = c.execute("SELECT name, username FROM users WHERE user_id=?", (uid,)).fetchone()
    return who({"name": r[0], "username": r[1]}) if r else str(uid)


async def raffle_job(context):
    """24.12 о 20:00: розіграш ченелінгів серед тих, хто виконав від 15 віконець. Один раз."""
    t = advent.now()
    if (t.year, t.month, t.day) != (T.ADVENT_YEAR, 12, T.ADV_RAFFLE_DAY) or t.hour < T.ADV_RAFFLE_HOUR:
        return
    key = f"adv_raffle:{T.ADVENT_YEAR}"
    if db.kv(key):
        return
    db.kv(key, "1")  # ДО відправки: після перезапуску повтору не буде
    pool = advent.raffle_pool(ban_ids())
    if not pool:
        await notify_admins(context.bot, T.ADMIN_RAFFLE_NONE.format(min=T.ADV_RAFFLE_MIN_DONE))
        return
    winners = random.sample(pool, min(T.ADV_RAFFLE_WINNERS, len(pool)))
    db.kv(f"adv_raffle_win:{T.ADVENT_YEAR}", ",".join(map(str, winners)))
    ok = fail = 0
    for target in pool:
        win = target in winners
        if win:
            db.log_ev(target, "raffle_win")
        try:
            if win:
                await context.bot.send_message(target, T.ADV_RAFFLE_WIN, parse_mode=HTML, reply_markup=kb(
                    [[(T.BTN_RAFFLE_ASK, "adv:ask")], [(T.BTN_HOME, "home")]]))
            else:
                await context.bot.send_message(target, T.ADV_RAFFLE_LOSE)
            ok += 1
        except Forbidden:
            db.set_blocked(target)
            fail += 1
        except Exception as e:
            log.warning("raffle %s: %s", target, e)
            fail += 1
        await asyncio.sleep(0.06)
    names = "\n".join(f"• {user_who(w)}, ID <code>{w}</code>" for w in winners)
    await notify_admins(context.bot, T.ADMIN_RAFFLE.format(min=T.ADV_RAFFLE_MIN_DONE, total=len(pool),
                                                           winners=names, ok=ok, fail=fail))


def adv_stats():
    names = {}
    with db.conn() as c:
        for r in c.execute("SELECT user_id, name, username FROM users").fetchall():
            names[r[0]] = who({"name": r[1], "username": r[2]})
    return advent.stats_text(names)


async def advent_stat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if config.is_admin(update.effective_user.id):
        await update.message.reply_text(adv_stats(), parse_mode=HTML)


async def video_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/video N (тільки власниця): додати чи замінити відео або аудіо у віконці N. /video без номера: список."""
    uid = update.effective_user.id
    if not config.is_admin(uid):
        return
    chat_id = update.effective_chat.id
    try:
        n = int(context.args[0]) if context.args else 0
    except ValueError:
        n = 0
    if not 1 <= n <= advent.TOTAL:
        days = ", ".join(str(i) for i in range(1, advent.TOTAL + 1) if advent.media(i)) or "поки нічого"
        await update.message.reply_text(T.ADMIN_MEDIA_HELP.format(days=days), parse_mode=HTML)
        return
    state(uid, f"advmedia:{n}")
    rows = [[(T.BTN_MEDIA_CANCEL, "advm:no")]]
    if advent.media(n):
        await advent.send_media(context.bot, chat_id, n)
        rows.insert(0, [(T.BTN_MEDIA_DEL, f"advm:del:{n}")])
        await context.bot.send_message(chat_id, T.ADMIN_MEDIA_HAS.format(n=n), reply_markup=kb(rows))
        return
    cap = T.ADV_MEDIA_CAPTIONS.get(n, T.ADV_MEDIA_CAPTION)
    await context.bot.send_message(chat_id, T.ADMIN_MEDIA_ASK.format(n=n, cap=esc(cap)), parse_mode=HTML,
                                   reply_markup=kb(rows))


def msg_media(msg):
    """Яке відео чи аудіо в повідомленні: (тип, номер файлу в Telegram) або (None, None)."""
    if msg.video:
        return "video", msg.video.file_id
    if msg.video_note:
        return "video_note", msg.video_note.file_id
    if msg.voice:
        return "voice", msg.voice.file_id
    if msg.audio:
        return "audio", msg.audio.file_id
    if msg.animation:
        return "animation", msg.animation.file_id
    if msg.photo:
        return "photo", msg.photo[-1].file_id
    if msg.document:
        return "document", msg.document.file_id
    return None, None


async def advent_job(context):
    """Щоранку о 9:00 у грудні: нагадування всім учасницям адвенту про нове віконце."""
    n = advent.opened()
    if not 1 <= n <= advent.TOTAL or advent.now().year != T.ADVENT_YEAR or advent.now().month != 12:
        return
    key = f"adv_sent:{T.ADVENT_YEAR}-{n}"
    if db.kv(key):
        return
    db.kv(key, "1")  # ДО відправки: після перезапуску повтору не буде
    d = advent.day(n)
    text = T.ADV_NEW_DAY.format(n=n, title=esc(d["title"]), gift=T.ADV_NEW_DAY_GIFT if d["gift"] else "")
    text += T.ADV_NEW_DAY_EXTRA.get(n, "")
    url = advent.webapp_url()
    rows = [[(T.BTN_ADV_TODAY, f"adv:day:{n}")]]
    if url:
        rows.append([(T.BTN_ADV_OPEN, "webapp:" + url)])
    markup = kb(rows)
    ok = fail = 0
    skip = set(ban_ids())
    for target in advent.participants():
        if target in skip:
            continue
        try:
            await context.bot.send_message(target, text, parse_mode=HTML, reply_markup=markup)
            ok += 1
        except Forbidden:
            db.set_blocked(target)
            fail += 1
        except Exception as e:
            log.warning("advent %s: %s", target, e)
            fail += 1
        await asyncio.sleep(0.06)
    await notify_admins(context.bot, T.ADMIN_ADV_SENT.format(n=n, ok=ok, fail=fail))


async def show_admin(chat_id, context, edit_msg=None):
    total, week, src = db.stats()
    sources = "\n".join(f"• {esc(s)}: {n}" for s, n in src) or "• поки нікого"
    text = T.ADMIN_MENU.format(total=total, week=week, sources=sources)
    rows = [[(T.BTN_BROADCAST, "bc"), (T.BTN_REPORT, "report")], [(T.BTN_BANLIST, "banlist"), (T.BTN_STATS, "adm")],
            [(T.BTN_PUBLISH, "pb"), (T.BTN_GRUPY, "grupy")], [(T.BTN_ADV_STAT, "advstat")]]
    if launch:
        rows = launch.admin_rows() + rows
    markup = kb(rows)
    if edit_msg:
        try:
            await edit_msg.edit_text(text, parse_mode=HTML, reply_markup=markup)
            return
        except Exception:
            pass
    await context.bot.send_message(chat_id, text, parse_mode=HTML, reply_markup=markup)


# ================== кнопки під повідомленнями ==================

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    try:
        await q.answer()
    except Exception:
        pass
    uid, chat_id, data = update.effective_user.id, q.message.chat_id, q.data or ""
    if banned(uid):
        return
    if data == "gate":
        if db.kv(f"jr:{uid}") and not db.kv(f"gate_src:{uid}"):  # заявку подала, подарунок уже прийшов
            await context.bot.send_message(chat_id, T.GATE_ALREADY, reply_markup=kb_bottom(uid))
            return
        if T.CHANNEL and not config.is_admin(uid):
            db.kv(f"gate:{uid}", "")
        if await gate_ok(context.bot, chat_id, uid):
            what = db.kv(f"gate_src:{uid}") or "gift"
            db.kv(f"gate_src:{uid}", "")
            await context.bot.send_message(chat_id, T.GATE_OK, reply_markup=kb_bottom(uid))
            await give(context.bot, chat_id, uid, "practice" if what == "practice" else "gift")
        else:
            await context.bot.send_message(chat_id, T.GATE_NOT_YET)
        return
    if launch and data.startswith("lc:"):
        await launch.on_callback(update, context, data)
    elif data.startswith(("qz:", "qy:")):
        await quiz_callback(context, q, uid, chat_id, data)
    elif data.startswith("adv:"):
        await adv_callback(context.bot, q, uid, chat_id, data)
    elif config.is_admin(uid) and (data in ("pb", "grupy", "pbgo", "pbtime", "pbedit", "pbno")
                                   or data.startswith(("pbto:", "pbx:"))):
        await pb_callback(context.bot, q, uid, chat_id, data)
    elif config.is_admin(uid) and data.startswith("rst:"):
        await restore_callback(context.bot, q, uid, chat_id, data)
    elif config.is_admin(uid) and data == "advm:no":
        state(uid, "")
        await q.message.edit_reply_markup(None)
    elif config.is_admin(uid) and data.startswith("advm:del:"):
        n = int(data.split(":")[2])
        advent.del_media(n)
        state(uid, "")
        await q.message.edit_text(T.ADMIN_MEDIA_DELETED.format(n=n))
    elif config.is_admin(uid) and data == "advstat":
        await context.bot.send_message(chat_id, adv_stats(), parse_mode=HTML)
    elif data == "home":
        state(uid, "")
        await context.bot.send_message(chat_id, T.MENU_HINT, reply_markup=kb_bottom(uid))
    elif data == "about":
        await show_about(chat_id, context, uid)
    elif data == "products":
        await show_products(chat_id, context, q.message, uid)
    elif data.startswith("prod:") and data[5:] in T.PRODUCTS:
        db.log_ev(uid, "product", data[5:])
        await show_product(chat_id, context, data[5:], q.message)
    elif data.startswith("write:"):
        await ask_start(chat_id, context, uid, data[6:])
    elif data == "ask_cancel":
        state(uid, "")
        await context.bot.send_message(chat_id, T.ASK_CANCELLED, reply_markup=kb_bottom(uid))
    elif config.is_admin(uid) and data.startswith(("jr_ok:", "jr_no:")):
        await jr_decide(q, context.bot, data)
    elif config.is_admin(uid) and data.startswith(("ban:", "unban:")):
        await ban_decide(q, context.bot, data)
    elif config.is_admin(uid) and data == "banlist":
        await show_banlist(context.bot, chat_id)
    elif config.is_admin(uid) and data == "adm":
        await show_admin(chat_id, context, q.message)
    elif config.is_admin(uid) and data == "report":
        await context.bot.send_message(chat_id, report_text(), parse_mode=HTML)
    elif config.is_admin(uid) and launch and data == "members":
        await context.bot.send_message(chat_id, launch.members_text(), parse_mode=HTML)
    elif config.is_admin(uid) and launch and data == "wfptest":
        await launch.wfptest(context.bot, chat_id, uid)
    elif config.is_admin(uid) and data == "bc":
        state(uid, "bc_wait")
        await context.bot.send_message(chat_id, T.BC_ASK, reply_markup=kb([[(T.BTN_CANCEL, "bc_no")]]))
    elif config.is_admin(uid) and data == "bc_go":
        await broadcast(context, chat_id, uid)
    elif config.is_admin(uid) and data == "bc_edit":
        state(uid, "bc_wait")
        await context.bot.send_message(chat_id, T.BC_ASK, reply_markup=kb([[(T.BTN_CANCEL, "bc_no")]]))
    elif config.is_admin(uid) and data == "bc_no":
        state(uid, "")
        db.kv(f"bc_src:{uid}", "")
        await context.bot.send_message(chat_id, T.BC_CANCELLED, reply_markup=kb_bottom(uid))


# ================== повідомлення людей ==================


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or update.effective_chat.type != "private":
        return
    u = update.effective_user
    uid, chat_id = u.id, msg.chat_id
    if banned(uid):
        return
    db.touch_user(uid, u.full_name, u.username or "")
    text = msg.text or ""
    text = T.OLD_BUTTONS.get(text, text)  # старі назви кнопок теж працюють

    # 1) Кнопки нижнього меню завжди першими: людина не «застрягає» в питанні чи розсилці
    if text in menu_buttons():
        state(uid, "")
        if launch and text == T.BTN_LAUNCH:
            await launch.show_card(context.bot, chat_id, uid)
        elif text == T.BTN_QUIZ:
            await _show(context.bot, chat_id, *kviz.choose())
        elif text == T.BTN_ADVENT:
            await adv_open(context.bot, chat_id, uid)
        elif text == T.BTN_MAIN:
            await show_about(chat_id, context, uid)
        elif text == T.BTN_PRODUCTS:
            await show_products(chat_id, context, uid=uid)
        elif text == T.BTN_ASK:
            await ask_start(chat_id, context, uid)
        elif text == T.BTN_CABINET:
            await show_cabinet(chat_id, context, uid)
        elif text == T.BTN_CONTACTS:
            await show_contacts(chat_id, context, uid)
        elif text == T.BTN_ADMIN and config.is_admin(uid):
            await show_admin(chat_id, context)
        return

    # 2) Власниця відповідає на питання: «Відповісти» на повідомлення з питанням
    if config.is_admin(uid) and msg.reply_to_message:
        target = db.kv(f"q:{msg.reply_to_message.message_id}")
        if target:
            try:
                await context.bot.send_message(int(target), T.ANSWER_FROM_OWNER.format(owner=T.OWNER_ROD, text=esc(text or msg.caption)),
                                               parse_mode=HTML)
                if not text:  # голосове, фото, відео: пересилаємо як є
                    await context.bot.copy_message(int(target), chat_id, msg.message_id)
                await msg.reply_text(T.ADMIN_ANSWER_OK)
            except Exception:
                await msg.reply_text(T.ADMIN_ANSWER_FAIL)
            return

    st = state(uid)

    # 3б) Власниця надсилає файл копії для /vidnovyty
    if config.is_admin(uid) and st in ("rst_wait", "rst_ready"):
        await restore_on_file(context.bot, msg, uid)
        return

    # 3а) Власниця надсилає відео чи аудіо для віконця адвенту (/video N)
    if config.is_admin(uid) and st.startswith("advmedia:"):
        n = int(st.split(":")[1])
        kind, fid = msg_media(msg)
        if not kind:
            await msg.reply_text(T.ADMIN_MEDIA_BAD, reply_markup=kb([[(T.BTN_MEDIA_CANCEL, "advm:no")]]))
            return
        state(uid, "")
        cap = msg.caption_html if msg.caption else ""
        advent.set_media(n, kind, fid, cap)
        await msg.reply_text(T.ADMIN_MEDIA_OK.format(n=n))
        db.kv(f"adv_ms:{uid}:{n}", "")  # щоб власниця побачила віконце з відео, як людина вперше
        await adv_show_day(context.bot, chat_id, uid, n)
        return

    # 3в) Власниця готує пост у групу чи канал, або пише час публікації
    if config.is_admin(uid) and st.startswith("pb_wait:"):
        await pb_on_post(context.bot, msg, uid, st.split(":", 1)[1])
        return
    if config.is_admin(uid) and st == "pb_time":
        if text:
            await pb_on_time(context.bot, msg, uid)
        else:
            await msg.reply_text(T.PB_TIME_BAD, parse_mode=HTML)
        return

    # 3) Власниця готує розсилку: показуємо прев'ю
    if config.is_admin(uid) and st == "bc_wait":
        db.kv(f"bc_src:{uid}", f"{chat_id}:{msg.message_id}")
        state(uid, "bc_ready")
        await context.bot.copy_message(chat_id, chat_id, msg.message_id)
        skip = set(ban_ids())
        n = len([i for i in db.active_ids() if not config.is_admin(i) and i not in skip])
        await context.bot.send_message(chat_id, T.BC_PREVIEW.format(n=n),
                                       reply_markup=kb([[(T.BTN_SEND, "bc_go")], [(T.BTN_EDIT, "bc_edit"), (T.BTN_NOT_NOW, "bc_no")]]))
        return

    # 3б) Людина пише свій варіант відповіді в тесті
    if st.startswith("qown:"):
        if text:
            await quiz_own_answer(context.bot, chat_id, uid, u, st, text)
        else:
            await msg.reply_text(T.QUIZ_OWN_TEXT_ONLY)
        return

    # 4) Людина ставить питання: передаємо власниці
    if st.startswith("ask"):
        topic = st.split(":", 1)[1] if ":" in st else ""
        state(uid, "")
        db.log_ev(uid, "question", topic)
        head = T.ADMIN_QUESTION.format(who=who(u), uid=uid, text=esc(text or msg.caption or "(голосове чи файл нижче)"))
        if topic:
            title = launch.topic_title(topic) if launch else ""
            title = title or T.PRODUCTS.get(topic, (T.TOPIC_NAMES.get(topic, topic),))[0]
            head = f"Тема: <b>{esc(title)}</b>\n" + head
        for a in config.ADMIN_IDS:
            try:
                m = await context.bot.send_message(a, head, parse_mode=HTML)
                db.kv(f"q:{m.message_id}", uid)
                if not text:
                    m2 = await context.bot.copy_message(a, chat_id, msg.message_id)
                    db.kv(f"q:{m2.message_id}", uid)
            except Exception as e:
                log.warning("question to admin: %s", e)
        await msg.reply_text(T.ASK_SENT, reply_markup=kb_bottom(uid))
        return

    # 5) Кодові слова продажів (воронки, тест) і службові повідомлення власниці, якщо підключено систему продажів
    if launch and await launch.on_message(context, msg, u):
        return

    # 6) Усе інше: м'яко повертаємо в меню
    await msg.reply_text(T.UNKNOWN, reply_markup=kb_bottom(uid))


# ================== розсилка ==================

async def broadcast(context, chat_id, uid):
    src = db.kv(f"bc_src:{uid}") or ""
    if state(uid) != "bc_ready" or ":" not in src:
        await context.bot.send_message(chat_id, T.BC_CANCELLED)
        return
    state(uid, "")
    db.kv(f"bc_src:{uid}", "")  # одразу: повторне натискання нічого не розішле
    from_chat, mid = src.split(":")
    ok = fail = 0
    skip = set(ban_ids())
    for target in db.active_ids():
        if config.is_admin(target) or target in skip:
            continue
        try:
            await context.bot.copy_message(target, int(from_chat), int(mid))
            ok += 1
        except Forbidden:
            db.set_blocked(target)
            fail += 1
        except Exception as e:
            log.warning("broadcast %s: %s", target, e)
            fail += 1
        await asyncio.sleep(0.06)
    await context.bot.send_message(chat_id, T.BC_DONE.format(ok=ok, fail=fail), reply_markup=kb_bottom(uid))


# ================== звіт власниці о 9:00 ==================

def report_text(day=None):
    """Звіт за вчорашню добу (за Києвом): хто заходив, нові і звідки, що робили. Плюс рядки продажів, якщо є launch."""
    today = (day or datetime.now(config.TZ)).replace(hour=0, minute=0, second=0, microsecond=0)
    a = int((today - timedelta(days=1)).timestamp())
    b = a + 86400
    with db.conn() as c:
        new = [dict(r) for r in c.execute("SELECT src FROM users WHERE joined>=? AND joined<?", (a, b)).fetchall()]
        evs = [dict(r) for r in c.execute("SELECT user_id, ev, extra FROM events WHERE at>=? AND at<?", (a, b)).fetchall()]
    admins = set(config.ADMIN_IDS)
    evs = [e for e in evs if e["user_id"] not in admins and e["user_id"]]
    links = {}
    for e in evs:
        if e["ev"] == "start" and e["extra"]:
            links.setdefault(e["extra"], set()).add(e["user_id"])
    src = Counter((r["src"] if r["src"] not in ("", "direct") else "напряму") for r in new)
    acts = {}
    for e in evs:
        name = T.EV_NAMES.get(e["ev"], e["ev"])
        if e["ev"] == "product" and e["extra"] in T.PRODUCTS:
            name = f"{T.EV_NAMES['product']} «{T.PRODUCTS[e['extra']][0]}»"
        acts.setdefault(name, set()).add(e["user_id"])
    top = sorted(acts.items(), key=lambda x: -len(x[1]))[:10]
    text = T.REPORT.format(
        date=(today - timedelta(days=1)).strftime("%d.%m"), active=len({e["user_id"] for e in evs}), new=len(new),
        questions=sum(1 for e in evs if e["ev"] == "question"),
        sources="\n".join(f"• {esc(k)}: {v}" for k, v in src.most_common(8)) or T.REPORT_NONE,
        links="\n".join(f"• {esc(k)}: {len(v)}" for k, v in sorted(links.items(), key=lambda x: -len(x[1]))[:12])
              or T.REPORT_NONE,
        acts="\n".join(f"• {esc(k)}: {len(v)}" for k, v in top) or T.REPORT_NONE)
    if launch:
        text += "\n\n" + launch.report_lines(a, b)
    return text


async def report_job(context):
    now = datetime.now(config.TZ)
    if now.hour < T.REPORT_HOUR or not config.ADMIN_IDS:
        return
    day = now.strftime("%Y-%m-%d")
    if db.kv("report_day") == day:
        return
    db.kv("report_day", day)  # ДО відправки: після перезапуску другого звіту не буде
    await notify_admins(context.bot, report_text(now))


# ================== /dzherela: звідки приходять люди ==================

def sources_text(now=None):
    """Скільки різних людей прийшло за кожним посиланням ?start=...: сьогодні (за Києвом), 7 днів, весь час."""
    now = now or datetime.now(config.TZ)
    today = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    week = int(now.timestamp()) - 7 * 86400
    with db.conn() as c:
        rows = c.execute("SELECT user_id, extra, at FROM events WHERE ev='start' AND extra!=''").fetchall()
    admins = set(config.ADMIN_IDS)
    per = {}  # мітка → [сьогодні, 7 днів, весь час] (множини людей)
    for uid, extra, at in rows:
        if uid in admins:
            continue
        sets = per.setdefault(extra, (set(), set(), set()))
        sets[2].add(uid)
        if at >= week:
            sets[1].add(uid)
        if at >= today:
            sets[0].add(uid)
    if not per:
        return T.SRC_TITLE + "\n\n" + T.SRC_NONE
    groups = {}
    for label, sets in per.items():
        g = label.split("_")[0]
        groups.setdefault(g if g in T.SRC_GROUPS else "", []).append((label, sets))

    def nums(sets_list):
        return " / ".join(str(len(set().union(*(s[i] for s in sets_list)))) for i in range(3))

    parts = [T.SRC_TITLE]
    for g in list(T.SRC_GROUPS) + [""]:
        if g not in groups:
            continue
        items = sorted(groups[g], key=lambda x: -len(x[1][2]))
        lines = [f"<b>{T.SRC_GROUPS.get(g, T.SRC_OTHER)}:</b> {nums([s for _, s in items])}"]
        lines += [f"• {esc(label)}: {nums([sets])}" for label, sets in items[:15]]
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


async def dzherela(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not config.is_admin(update.effective_user.id):
        return
    await update.message.reply_text(sources_text(), parse_mode=HTML)


# ================== /admin, /stats, копія бази ==================

def disk_line():
    """Чи лежить база на диску Railway (Volume), який не стирається після оновлень."""
    if not any(k.startswith("RAILWAY_") for k in os.environ):
        return T.DISK_UNKNOWN
    vol = (os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or "").rstrip("/")
    path = os.path.abspath(config.DB_PATH)
    return T.DISK_OK if vol and path.startswith(vol + "/") else T.DISK_BAD


def admin_text():
    lines = [T.ADMIN_CMDS_TITLE, ""]
    lines += [f"/{c} {esc(name)}: {esc(what)}" for c, name, what in T.ADMIN_CMDS]
    lines.append(T.ADMIN_CMDS_FOOT)
    d = disk_line()
    if d:
        lines += ["", d]
    return "\n".join(lines)


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not config.is_admin(uid):
        return
    m = await update.message.reply_text(admin_text(), parse_mode=HTML)
    old = db.kv(f"admin_pin:{uid}")
    try:
        if old:
            await context.bot.unpin_chat_message(update.effective_chat.id, int(old))
    except Exception:
        pass
    try:
        await context.bot.pin_chat_message(update.effective_chat.id, m.message_id, disable_notification=True)
        db.kv(f"admin_pin:{uid}", m.message_id)
    except Exception as e:
        log.warning("pin admin: %s", e)


def src_place(src):
    src = (src or "").strip()
    if src in ("", "direct"):
        return T.SRC_PLACES[""]
    place = src.rsplit("_", 1)[-1] if "_" in src else src
    return T.SRC_PLACES.get(place, place)


def stats_text(now=None):
    now = int(now or time.time())
    admins = set(config.ADMIN_IDS)
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT user_id, name, username, src, joined, COALESCE(blocked,0) AS blocked FROM users").fetchall()]
    rows = [r for r in rows if r["user_id"] not in admins]
    day, week = now - 86400, now - 7 * 86400
    per = {}
    for r in rows:
        p = per.setdefault(src_place(r["src"]), [0, 0])
        p[0] += 1
        if (r["joined"] or 0) >= week:
            p[1] += 1
    sources = "\n".join(f"• {esc(k)}: {a} / {w}" for k, (a, w) in sorted(per.items(), key=lambda x: -x[1][0]))
    last = []
    for r in sorted(rows, key=lambda r: -(r["joined"] or 0))[:10]:
        when = datetime.fromtimestamp(r["joined"] or 0, config.TZ).strftime("%d.%m %H:%M")
        label = f" ({esc(r['src'])})" if r["src"] and r["src"] != "direct" else ""
        last.append(f"• {who(r)}: {esc(src_place(r['src']))}{label}, {when}")
    return T.STATS.format(total=len(rows), day=sum(1 for r in rows if (r["joined"] or 0) >= day),
                          week=sum(1 for r in rows if (r["joined"] or 0) >= week),
                          blocked=sum(1 for r in rows if r["blocked"]), banned=len(ban_ids()),
                          sources=sources or T.STATS_NONE, last="\n".join(last) or T.STATS_NONE)


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if config.is_admin(update.effective_user.id):
        await update.message.reply_text(stats_text(), parse_mode=HTML)


def people_in(path):
    """Скільки людей (без власниці) у файлі бази і коли прийшла остання."""
    admins = set(config.ADMIN_IDS)
    c = sqlite3.connect(path)
    try:
        rows = c.execute("SELECT user_id, joined FROM users").fetchall()
    finally:
        c.close()
    rows = [r for r in rows if r[0] not in admins]
    last = max((r[1] or 0 for r in rows), default=0)
    return len(rows), last


def make_backup():
    """Копія бази у тимчасовий файл (безпечно, навіть коли агент саме пише в базу). Повертає шлях."""
    d = tempfile.mkdtemp(prefix="kopiia-")
    path = os.path.join(d, f"kopiia-{datetime.now(config.TZ).strftime('%Y-%m-%d_%H-%M')}.db")
    src, dst = sqlite3.connect(config.DB_PATH), sqlite3.connect(path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return path


async def send_backup(bot, caption=None):
    """Робить копію і надсилає файл ТІЛЬКИ власниці (власницям з ADMIN_ID)."""
    try:
        path = make_backup()
    except Exception as e:
        await notify_admins(bot, T.BACKUP_FAIL.format(err=esc(str(e)[:200])))
        return
    try:
        mb = os.path.getsize(path) / 1024 / 1024
        if mb > 49:
            await notify_admins(bot, T.BACKUP_TOO_BIG.format(mb=round(mb)))
            return
        n, _ = people_in(path)
        cap = caption or T.BACKUP_CAPTION.format(date=datetime.now(config.TZ).strftime("%d.%m.%Y"), n=n)
        d = disk_line()
        if d and d != T.DISK_OK and not caption:
            cap += "\n\n" + d
        for a in config.ADMIN_IDS:
            try:
                with open(path, "rb") as f:
                    await bot.send_document(a, f, filename=os.path.basename(path), caption=cap, parse_mode=HTML)
            except Exception as e:
                log.warning("backup to %s: %s", a, e)
    finally:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)


async def backup_job(context):
    now = datetime.now(config.TZ)
    if now.hour < T.BACKUP_HOUR or not config.ADMIN_IDS:
        return
    day = now.strftime("%Y-%m-%d")
    if db.kv("backup_day") == day:
        return
    db.kv("backup_day", day)  # ДО відправки: після перезапуску копія не повториться
    await send_backup(context.bot)


async def kopiia(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if config.is_admin(update.effective_user.id):
        await send_backup(context.bot)


async def check_backup_file(bot, doc):
    """Завантажує файл копії і перевіряє, що це справжня база агента. Повертає (шлях, людей, остання) або текст помилки."""
    if doc.file_size and doc.file_size > 20 * 1024 * 1024:
        return T.RESTORE_BIG
    d = tempfile.mkdtemp(prefix="vidnov-")
    path = os.path.join(d, "restore.db")
    f = await bot.get_file(doc.file_id)
    await f.download_to_drive(path)
    try:
        c = sqlite3.connect(path)
        try:
            ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            c.close()
        if not ok or not {"users", "kv", "events"} <= tables:
            raise ValueError("not a backup")
        n, last = people_in(path)
        return path, n, last
    except Exception:
        shutil.rmtree(d, ignore_errors=True)
        return T.RESTORE_BAD


async def restore_on_file(bot, msg, uid):
    doc = msg.document
    if not doc:
        await msg.reply_text(T.RESTORE_BAD, reply_markup=kb([[(T.BTN_CANCEL, "rst:no")]]))
        return
    res = await check_backup_file(bot, doc)
    if isinstance(res, str):
        await msg.reply_text(res, reply_markup=kb([[(T.BTN_CANCEL, "rst:no")]]))
        return
    path, n, last = res
    shutil.rmtree(os.path.dirname(path), ignore_errors=True)
    db.kv(f"rst_fid:{uid}", doc.file_id)
    state(uid, "rst_ready")
    when = datetime.fromtimestamp(last, config.TZ).strftime("%d.%m.%Y %H:%M") if last else "-"
    await msg.reply_text(T.RESTORE_CONFIRM.format(n=n, last=when), parse_mode=HTML,
                         reply_markup=kb([[(T.BTN_YES, "rst:yes"), (T.BTN_NO, "rst:no")]]))


async def vidnovyty(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid, msg = update.effective_user.id, update.message
    if not config.is_admin(uid):
        return
    if msg.reply_to_message and msg.reply_to_message.document:  # /vidnovyty відповіддю на файл копії
        await restore_on_file(context.bot, msg.reply_to_message, uid)
        return
    state(uid, "rst_wait")
    await msg.reply_text(T.RESTORE_ASK, parse_mode=HTML, reply_markup=kb([[(T.BTN_CANCEL, "rst:no")]]))


async def restore_callback(bot, q, uid, chat_id, data):
    fid = db.kv(f"rst_fid:{uid}")
    try:
        await q.message.edit_reply_markup(None)
    except Exception:
        pass
    if data != "rst:yes" or not fid or state(uid) != "rst_ready":
        state(uid, "")
        db.kv(f"rst_fid:{uid}", "")
        await bot.send_message(chat_id, T.RESTORE_NO)
        return
    state(uid, "")
    db.kv(f"rst_fid:{uid}", "")
    res = await check_backup_file(bot, SimpleNamespace(file_id=fid, file_size=0))
    if isinstance(res, str):
        await bot.send_message(chat_id, res)
        return
    path = res[0]
    try:
        await send_backup(bot, caption=T.RESTORE_BEFORE)  # про всяк випадок: теперішня база
        keep = {k: db.kv(k) for k in ("version", "report_day", "backup_day")}  # щоб не повторились звіт і копія
        src, dst = sqlite3.connect(path), sqlite3.connect(config.DB_PATH)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        db.init()
        for k, v in keep.items():
            if v is not None:
                db.kv(k, v)
        for a in config.ADMIN_IDS:
            state(a, "")
        n, _ = people_in(config.DB_PATH)
        await bot.send_message(chat_id, T.RESTORE_DONE.format(n=n))
    except Exception as e:
        await bot.send_message(chat_id, T.RESTORE_FAIL.format(err=esc(str(e)[:200])))
    finally:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)


async def ask_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if banned(uid):
        return
    await ask_start(update.effective_chat.id, context, uid)


# ================== помилки, запуск ==================

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.exception("error", exc_info=context.error)
    # Тимчасові збої (обрив зв'язку, дві копії під час оновлення): агент сам відновлюється, власницю не турбуємо
    err = context.error
    if isinstance(err, Conflict) and not isinstance(update, Update):
        return
    # Обрив зв'язку з Telegram (ConnectError, ReadError, TimedOut): власниці не пишемо навіть під час дії людини
    if isinstance(err, NetworkError) and not isinstance(err, BadRequest):
        return
    try:
        if isinstance(update, Update) and update.effective_chat and update.effective_chat.type == "private":
            await context.bot.send_message(update.effective_chat.id, T.ERROR_USER)
    except Exception:
        pass
    await notify_admins(context.bot, T.ADMIN_ERROR.format(err=esc(str(context.error)[:300])))


async def post_init(app: Application):
    db.init()
    advent.GIVE = adv_give
    advent.ON_DONE = adv_after_done
    try:
        app.bot_data["web"] = await advent.start_web(app.bot)
    except Exception as e:  # сторінка календаря не завадить агенту працювати
        log.warning("advent web: %s", e)
    if launch:
        launch.setup()
    await pb_seed(app.bot)
    await app.bot.set_my_commands([BotCommand(c, d) for c, d in T.USER_CMDS])
    admin_cmds = [BotCommand("start", "🌿 Почати")] + [BotCommand(c, name) for c, name, _ in T.ADMIN_CMDS]
    for a in config.ADMIN_IDS:
        try:
            await app.bot.set_my_commands(admin_cmds, scope=BotCommandScopeChat(a))
        except Exception as e:
            log.warning("admin commands %s: %s", a, e)
    # «Агента оновлено»: один раз на кожну нову версію з texts.VERSION
    if db.kv("version") != T.VERSION:
        db.kv("version", T.VERSION)
        await notify_admins(app.bot, T.ADMIN_UPDATED.format(version=T.VERSION, notes="\n".join(f"• {n}" for n in T.NOTES)))


def main():
    if not config.BOT_TOKEN:
        raise SystemExit("Немає BOT_TOKEN. Додайте його в Railway → Variables.")
    app = ApplicationBuilder().token(config.BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("menu", menu_cmd))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(CommandHandler("dzherela", dzherela))
    app.add_handler(CommandHandler("test_stat", test_stat))
    app.add_handler(CommandHandler("advent_stat", advent_stat))
    app.add_handler(CommandHandler("video", video_cmd))
    app.add_handler(CommandHandler("grupy", grupy))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler("kopiia", kopiia))
    app.add_handler(CommandHandler("vidnovyty", vidnovyty))
    app.add_handler(CommandHandler("ask", ask_cmd))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(ChatJoinRequestHandler(on_join_request))
    if launch:
        launch.add_handlers(app)  # /grupa і задачі продажів за розкладом
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, on_message))
    app.job_queue.run_repeating(report_job, interval=600, first=60)
    app.job_queue.run_repeating(advent_job, interval=300, first=90)  # адвент: нове віконце о 9:00
    app.job_queue.run_repeating(raffle_job, interval=300, first=120)  # адвент: розіграш 24.12 о 20:00
    app.job_queue.run_repeating(pb_sched_job, interval=60, first=30)  # пости в групи й канали на час
    app.job_queue.run_repeating(backup_job, interval=300, first=150)  # копія бази щодня о 03:00
    app.job_queue.run_repeating(jr_link_job, interval=600, first=20)  # посилання в групу з заявками  # звіт о 9:00, один раз на день
    app.add_error_handler(on_error)
    log.info("Агент запускається")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
