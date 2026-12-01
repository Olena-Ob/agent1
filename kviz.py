"""Тести (квізи): тексти в texts.py (QUIZ_... і QUIZ2_...), надсилання в bot.py.
Тест 1 «Що насправді керує вашими виборами?» (кнопки qz:...), тест 2 «Що ви відчуваєте,
коли в житті щось іде не так?» (кнопки qy:...).
Тут: як виглядають питання і результат, підрахунок балів і статистика для /test_stat.
Відповіді людини зберігаються в базі (db.kv quiz:<id> і quiz2:<id>), тож після оновлення агента тест не губиться."""
from collections import Counter

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

import db
import texts as T

QUIZZES = {
    "qz": {"db": "quiz", "ev": "quiz", "topic": "quiz", "title": T.QUIZ_TITLE, "intro": T.QUIZ_INTRO,
           "questions": T.QUIZ_QUESTIONS, "results": T.QUIZ_RESULTS, "result": T.QUIZ_RESULT,
           "practice_for": T.QUIZ_PRACTICE_FOR, "ask_btn": T.BTN_QUIZ_ASK},
    "qy": {"db": "quiz2", "ev": "quiz2", "topic": "quiz2", "title": T.QUIZ2_TITLE, "intro": T.QUIZ2_INTRO,
           "questions": T.QUIZ2_QUESTIONS, "results": T.QUIZ2_RESULTS, "result": T.QUIZ2_RESULT,
           "practice_for": [], "ask_btn": T.BTN_QUIZ2_ASK},
}
KEYS = list(T.QUIZ_RESULTS)  # A, B, C, D: відповідь з номером i дає бал результату KEYS[i]
BY_EV = {c["ev"]: c for c in QUIZZES.values()}


def _kb(rows):
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, url=d) if d.startswith("http") else
                                  InlineKeyboardButton(t, callback_data=d) for t, d in r] for r in rows if r])


def answers(p, uid, value=None):
    key = f"{QUIZZES[p]['db']}:{uid}"
    if value is None:
        return db.kv(key) or ""
    return db.kv(key, value)


def choose():
    """Кнопка «🧭 Пройти тест» у меню: обидва тести на вибір."""
    return T.QUIZ_CHOOSE, _kb([[(T.BTN_QUIZ1, "qz:intro")], [(T.BTN_QUIZ2, "qy:intro")], [(T.BTN_HOME, "home")]])


def intro(p="qz"):
    return QUIZZES[p]["intro"], _kb([[(T.BTN_QUIZ_GO, f"{p}:go")], [(T.BTN_HOME, "home")]])


def question(p, n):
    qs = QUIZZES[p]["questions"]
    q, opts = qs[n]
    lines = [T.QUIZ_PROGRESS.format(n=n + 1, total=len(qs)), "", f"<b>{q}</b>", ""]
    lines += [f"{T.QUIZ_LETTERS[i]}) {o}" for i, o in enumerate(opts)]
    buttons = [(T.QUIZ_LETTERS[i], f"{p}:{n}:{i}") for i in range(len(opts))]
    return "\n".join(lines), _kb([buttons, [(T.BTN_QUIZ_OWN, f"{p}:own:{n}")],
                                   [(T.BTN_QUIZ_RESTART, f"{p}:re"), (T.BTN_HOME, "home")]])


OWN = "-"  # «свій варіант» у рядку відповідей: на результат не впливає


def score(ans):
    """ans: рядок з букв результатів, напр. "AAB-DC..". Найбільше балів; якщо порівну, то остання відповідь кнопкою.
    «-» (свій варіант) не рахується. Якщо відповідей кнопками немає зовсім: None."""
    letters = [x for x in ans if x in KEYS]
    if not letters:
        return None
    c = Counter(letters)
    best = max(c.values())
    top = [k for k in KEYS if c.get(k) == best]
    return letters[-1] if letters[-1] in top else top[0]


def result(p, key):
    cfg = QUIZZES[p]
    if key is None:  # людина всюди писала свій варіант
        return T.QUIZ_NO_RESULT, _kb([[(T.BTN_QUIZ_PRODUCT, f"{p}:prod")], [(cfg["ask_btn"], f"write:{cfg['topic']}")],
                                      [(T.BTN_QUIZ_RESTART, f"{p}:re"), (T.BTN_HOME, "home")]])
    title, text, advice = cfg["results"][key]
    rows = [[(T.BTN_QUIZ_PRODUCT, f"{p}:prod")]]  # новим повідомленням, щоб результат лишився в чаті
    if key in cfg["practice_for"] and T.PRACTICE_FILE:
        rows.append([(T.BTN_QUIZ_PRACTICE, f"{p}:prak")])
    rows += [[(cfg["ask_btn"], f"write:{cfg['topic']}")], [(T.BTN_QUIZ_RESTART, f"{p}:re"), (T.BTN_HOME, "home")]]
    return cfg["result"].format(title=title, text=text, advice=advice), _kb(rows)


def result_title(ev, key):
    """Назва результату для звітів: ev = quiz_done або quiz2_done."""
    cfg = BY_EV.get(ev.rsplit("_", 1)[0])
    return cfg["results"][key][0] if cfg and key in cfg["results"] else ""


def stats(admins):
    """Для кожного тесту: почали (натиснули «Почати»), дійшли до кінця, останній результат кожної людини."""
    out = []
    for cfg in QUIZZES.values():
        ev = cfg["ev"]
        with db.conn() as c:
            rows = c.execute("SELECT user_id, ev, extra FROM events WHERE ev IN (?, ?) ORDER BY at, rowid",
                             (f"{ev}_start", f"{ev}_done")).fetchall()
        started, last = set(), {}
        for uid, e, extra in rows:
            if uid in admins:
                continue
            if e.endswith("_start"):
                started.add(uid)
            elif extra in cfg["results"]:
                last[uid] = extra
        per = Counter(last.values())
        res = "\n".join(f"• {cfg['results'][k][0]}: {per.get(k, 0)}" for k in KEYS)
        out.append(T.QUIZ_STAT.format(title=cfg["title"], started=len(started), done=len(last), results=res))
    return "\n\n➖➖➖\n\n".join(out)
