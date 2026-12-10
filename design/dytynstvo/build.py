"""Презентація «Дитинство» (груповий сеанс 23.12.2026).
Робить: анонс (6 вертикальних картинок 1080x1920) і слайди сеансу (16:9) у PowerPoint.
Запуск: python3 design/dytynstvo/build.py  (потрібні playwright, python-pptx, segno).
Тексти беремо з PREZENTATSII.md; кольори й шрифти як у чек-листі (design/chek-lyst.html).
"""
import base64, io, re, pathlib
import segno
from playwright.sync_api import sync_playwright
from pptx import Presentation
from pptx.util import Emu

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUT = ROOT / "prezentatsii" / "dytynstvo"
OUT.mkdir(parents=True, exist_ok=True)
SRC = ROOT / "design" / "dytynstvo"

BOT_LINK = "t.me/Testvariant_Olena_bot?start=seans_dytynstvo"
GROUP_LINK = "t.me/+gU5LCVtU-6g4YTgy"

# гілочка з чек-листа
chek = (ROOT / "design" / "chek-lyst.html").read_text(encoding="utf-8")
BRANCH_DEFS = re.search(r'<svg width="0" height="0".*?</svg>', chek, re.S).group(0)


def img64(path):
    return "data:image/jpeg;base64," + base64.b64encode(pathlib.Path(path).read_bytes()).decode()


def qr64(text):
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="png", scale=12, border=2, dark="#5C1426", light="#FFFFFF")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


PHOTO = img64(ROOT / "images" / "about.jpg")
QR_BOT = qr64("https://" + BOT_LINK)

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
:root{--wine:#7A1F33;--wine2:#5C1426;--rose:#C9566F;--gold:#C08A3E;--sage:#6E8B4E}
body{font-family:Montserrat,sans-serif;color:var(--wine2);background:#eee}
.s{position:relative;overflow:hidden;background:linear-gradient(160deg,#FFF6EE 0%,#FCE6E0 55%,#F9DCD6 100%);margin:20px}
.v{width:1080px;height:1920px;padding:280px 96px 320px;display:flex;flex-direction:column;justify-content:center}
.v>*{flex:none}
.h{width:1920px;height:1080px;padding:100px 150px;display:flex;flex-direction:column;justify-content:center}
.h>*{flex:none}
.leaf{position:absolute;opacity:.75;pointer-events:none}
.kick{font-size:30px;letter-spacing:.14em;font-weight:600;color:var(--gold)}
.h .kick{font-size:28px}
h1{font-family:'Cormorant Garamond',serif;font-weight:700;color:var(--wine);line-height:1.05}
h2{font-family:'Cormorant Garamond',serif;font-weight:700;color:var(--wine);line-height:1.1}
.v h1{font-size:150px;margin:24px 0 20px}
.v h2{font-size:86px;margin:20px 0 44px}
.h h1{font-size:120px;margin:18px 0 16px}
.h h2{font-size:92px;margin:10px 0 40px;max-width:1560px}
.lead{font-size:44px;line-height:1.45}
.h .lead{font-size:48px;line-height:1.5;max-width:1560px}
.card{background:#fff;border-radius:28px;padding:40px 46px;box-shadow:0 10px 26px rgba(122,31,51,.10);border-left:14px solid var(--rose);position:relative;z-index:1}
.v .card{margin-bottom:34px;font-size:48px;line-height:1.4}
.h .card{font-size:42px;line-height:1.45;padding:36px 44px}
.card b{color:var(--rose)}
.quote{font-family:'Cormorant Garamond',serif;font-style:italic;font-weight:600;color:var(--wine)}
.cta{background:linear-gradient(135deg,#8A2439,#6A1729);color:#fff;border-radius:28px;padding:44px 50px;box-shadow:0 12px 30px rgba(106,23,41,.25);position:relative;z-index:1}
.cta h2{color:#fff}
.cta p{color:#FBE3E3}
.sign{font-family:'Cormorant Garamond',serif;font-style:italic;font-weight:600;color:var(--wine)}
.pill{display:inline-block;background:#fff;border:3px solid var(--rose);color:var(--wine);border-radius:60px;padding:22px 44px;font-weight:600}
.num{display:inline-block;width:64px;height:64px;border-radius:50%;background:var(--rose);color:#fff;font-weight:700;text-align:center;line-height:64px;font-size:34px;margin-right:22px;vertical-align:middle}
.row{display:flex;gap:40px}
.col{flex:1}
.chat{display:inline-block;align-self:flex-start;margin-top:34px;background:#fff;border:3px dashed var(--rose);border-radius:20px;padding:20px 34px;font-size:34px;color:var(--wine);font-weight:600}
.foot{position:absolute;left:0;right:0;bottom:56px;text-align:center;font-size:26px;letter-spacing:.12em;color:var(--gold);font-weight:600}
"""


def leaf(style, w=320, h=720):
    return f'<svg class="leaf" style="{style}" width="{w}" height="{h}" viewBox="-60 -10 180 320"><use href="#br"/></svg>'


LEAF_R = leaf("right:-30px;top:120px")
LEAF_L = leaf("left:-40px;bottom:120px;transform:scaleX(-1)")
LEAF_RH = leaf("right:-20px;top:-20px", 260, 580)
LEAF_LH = leaf("left:-30px;bottom:-40px;transform:scaleX(-1)", 240, 540)

# ---------- Анонс: 6 вертикальних ----------
V = []
V.append(f"""
<div class="kick">Груповий сеанс регресії</div>
<h1>Дитинство</h1>
<p class="lead">з Оленою Оберемчук</p>
<div style="margin-top:60px;border-radius:40px;overflow:hidden;height:820px;box-shadow:0 16px 40px rgba(106,23,41,.18);position:relative;z-index:1">
<img src="{PHOTO}" style="width:100%;height:100%;object-fit:cover;object-position:50% 25%"></div>
<p class="lead" style="margin-top:44px;text-align:center"><b style="color:var(--rose)">23 грудня, 18:00</b> · онлайн · безкоштовно</p>
""")
V.append("""
<div class="kick">Дитинство · груповий сеанс</div>
<h2>Цей сеанс для вас, якщо…</h2>
<p class="lead" style="margin-bottom:44px">ви досі живете за правилами з дитинства:</p>
<div class="card"><span class="quote" style="font-size:62px">«не висовуйся»</span></div>
<div class="card"><span class="quote" style="font-size:62px">«треба заслужити любов»</span></div>
<div class="card"><span class="quote" style="font-size:62px">«мені не можна помилятися»</span></div>
""" + LEAF_L)
V.append("""
<div class="kick">Дитинство · груповий сеанс</div>
<h2>На сеансі ми</h2>
<div class="card"><span class="num">1</span>повернемося в пам'ять дитинства</div>
<div class="card"><span class="num">2</span>побачимо, звідки почалося те, що заважає зараз</div>
<div class="card"><span class="num">3</span>м'яко відпустимо те, що вже не потрібне</div>
""" + LEAF_R)
V.append("""
<div class="kick">Дитинство · груповий сеанс</div>
<h2>Як це проходить</h2>
<p class="lead" style="margin-bottom:44px">Онлайн у Zoom. Ви вдома, у своєму темпі.</p>
<div class="card"><b>Що підготувати:</b><br>тихе місце, де вас не потурбують<br>навушники<br>зошит і ручку</div>
""" + LEAF_L)
V.append("""
<div class="kick">Дитинство · груповий сеанс</div>
<h2>Коли</h2>
<div class="cta" style="text-align:center;margin-top:40px">
<p style="font-size:44px">середа</p>
<h2 style="font-size:150px;margin:10px 0">23 грудня</h2>
<p style="font-size:64px;color:#fff;font-weight:600">18:00 за Києвом</p>
</div>
<p class="lead" style="text-align:center;margin-top:70px">Участь <b style="color:var(--rose)">безкоштовна</b></p>
""" + LEAF_R)
V.append("""
<div class="kick">Дитинство · груповий сеанс</div>
<h2>Як долучитися</h2>
<p class="lead">Посилання на Zoom буде в групі</p>
<div style="text-align:center;margin:60px 0"><span class="pill" style="font-size:48px">Регресолог Олена</span></div>
<p class="lead">Вступ у групу за заявкою: так у групі лише свої.</p>
<p class="sign" style="font-size:64px;text-align:center;margin-top:80px">Чекаю на вас</p>
""" + LEAF_L)

# ---------- Сеанс: горизонтальні 16:9 ----------
H = []
H.append(f"""
<div class="row" style="align-items:center;height:100%">
<div class="col"><div class="kick">Груповий сеанс регресії · 23 грудня</div>
<h1 style="font-size:170px">Дитинство</h1>
<p class="lead">Олена Оберемчук, регресолог</p></div>
<div style="width:560px;height:760px;border-radius:40px;overflow:hidden;box-shadow:0 16px 40px rgba(106,23,41,.18);position:relative;z-index:1">
<img src="{PHOTO}" style="width:100%;height:100%;object-fit:cover;object-position:50% 25%"></div></div>
""")
H.append("""
<div class="kick">Дитинство</div>
<h2>Вітаю вас</h2>
<p class="lead">Давайте познайомимось. Напишіть у чат, як вас звати і з чим ви сьогодні прийшли.</p>
<div class="chat">Чат: ім'я і з чим прийшли</div>
""" + LEAF_RH)
H.append("""
<div class="kick">Приклади з практики</div>
<h2 style="font-size:64px">«У мене немає вибору»</h2>
<div class="card" style="max-width:1620px;font-size:38px">Жінка прийшла з роздратуванням на батьків і відчуттям: «в мене немає вибору, якщо я в цьому роду, то так буде завжди».
На сеансі вона побачила себе трирічною. У сім'ї народилась хвора сестричка, мамі було дуже важко, і дівчинка вирішила:
«треба мовчати, бути тихою, тоді мене похвалять». Вона «вимкнула» свої почуття.<br><br>
На сеансі доросла жінка обійняла ту дівчинку, і вони разом виплакали все, що роками сиділо всередині. Після цього вона сказала:
<span class="quote" style="font-size:44px">«Я дозволяю собі бути собою. Я дозволяю собі робити свої вибори».</span></div>
""")
# блок «Ефір», коротка версія
H.append("""
<div class="kick">Емоційна холодність батьків</div>
<h2>Рана буває не тільки від того, що сталося</h2>
<p class="lead">а й від того, чого не було: обіймів, щирого інтересу, права поплакати, коли страшно.</p>
<div class="chat">Чат: знайомо? Напишіть «+»</div>
""" + LEAF_RH)
H.append("""
<div class="kick">Емоційна холодність батьків</div>
<h2 style="margin-bottom:26px">Як дитина пристосовується</h2>
<div class="row" style="flex-wrap:wrap;gap:22px;max-width:1620px">
<div class="card" style="flex:0 0 31%"><span class="num">1</span>дуже слухняна</div>
<div class="card" style="flex:0 0 31%"><span class="num">2</span>закривається</div>
<div class="card" style="flex:0 0 31%"><span class="num">3</span>злиться</div>
<div class="card" style="flex:0 0 47%"><span class="num">4</span>заслуговує увагу оцінками</div>
<div class="card" style="flex:0 0 47%"><span class="num">5</span>перестає чекати</div>
</div>
<div class="chat">Чат: якою були ви? Напишіть цифру</div>
""")
H.append("""
<div class="kick">Емоційна холодність батьків</div>
<h2>Маленький радар</h2>
<p class="lead">Дитина вгадує настрій мами по кроках, тата по обличчю.<br><br>
Інших вона відчуває дуже тонко. Себе майже ні.</p>
""" + LEAF_RH)
H.append("""
<div class="kick">Емоційна холодність батьків</div>
<h2>«Я сильна, я все сама»</h2>
<div class="row">
<div class="card col"><b>Що бачать інші</b><br>сильна, витримує все,<br>самостійна, спокійна</div>
<div class="card col"><b>Що за цим стоїть</b><br>не було на кого спертися,<br>не було безпечного місця для сліз,<br>звичка справлятися самій</div>
</div>
""")
H.append("""
<div class="kick">Емоційна холодність батьків</div>
<h2>Чому ми обираємо знайоме</h2>
<p class="lead">Знайоме не означає приємне. Воно просто зрозуміле.<br>Тому ми знову опиняємось у схожих стосунках.<br><br>
Розуміти мало. Потрібен новий досвід.</p>
""" + LEAF_RH)
H.append("""
<div class="kick">Емоційна холодність батьків</div>
<h2>Батьки любили, як уміли</h2>
<p class="lead">Вони теж виросли без ніжності. І дитинство не вирок: довіряти, відкриватися й підтримувати себе можна навчитися в будь-якому віці.</p>
<p class="sign" style="font-size:56px;margin-top:50px;max-width:1500px">Зараз ми повернемося до себе маленької і дамо їй те, чого тоді не вистачило.</p>
""" + LEAF_LH)
# далі про сеанс
H.append("""
<div class="kick">Дитинство</div>
<h2>Що таке регресія простими словами</h2>
<p class="lead">Це повернення в пам'ять, щоб побачити, звідки почалося те, що заважає вам сьогодні.</p>
""" + LEAF_RH)
H.append("""
<div class="kick">Дитинство</div>
<h2>Як пройде сеанс</h2>
<div class="row" style="gap:24px">
<div class="card col"><span class="num">1</span>розслаблення</div>
<div class="card col"><span class="num">2</span>подорож у дитинство</div>
<div class="card col"><span class="num">3</span>повернення</div>
<div class="card col"><span class="num">4</span>обмін враженнями</div>
</div>
""")
H.append("""
<div class="kick">Дитинство</div>
<h2>Перед початком</h2>
<div class="card" style="max-width:1100px">вимкніть сповіщення<br>сядьте чи ляжте зручно<br>поставте поруч воду<br>зошит і ручка під рукою</div>
""" + LEAF_RH)
H.append("""
<div class="kick">Дитинство</div>
<h2>Ви в безпеці</h2>
<p class="lead">Зупинитися можна будь-коли: просто розплющіть очі.<br>Ділитися враженнями не обов'язково.</p>
""" + LEAF_LH)
H.append("""
<div style="height:100%;display:flex;align-items:center;justify-content:center">
<p class="sign" style="font-size:110px;opacity:.85">Дитинство</p></div>
""" + LEAF_RH + LEAF_LH)
H.append("""
<div class="kick">Дитинство</div>
<h2>Після сеансу</h2>
<p class="lead">Запишіть, що побачили й відчули: навіть дрібниці.<br>Наступні кілька днів будьте до себе м'якою.</p>
""" + LEAF_RH)
H.append(f"""
<div class="row" style="align-items:center;height:100%">
<div class="col"><div class="kick">Що далі</div>
<h2>Безкоштовна міні-регресія</h2>
<p class="lead">60 хвилин у Telegram: діагностика і відповідь на одне ваше питання.<br><br>
Запис через мого помічника в Telegram: наведіть камеру на код або перейдіть за посиланням.</p>
<p style="font-size:30px;margin-top:30px;color:var(--rose);font-weight:600">{BOT_LINK}</p></div>
<div style="background:#fff;border-radius:30px;padding:30px;box-shadow:0 12px 30px rgba(106,23,41,.15);position:relative;z-index:1">
<img src="{QR_BOT}" style="width:440px;height:440px;display:block"></div></div>
""")

pages = []
for i, body in enumerate(V, 1):
    pages.append(f'<div class="s v" id="v{i}">{body}<div class="foot">23.12 · 18:00 · Zoom</div></div>')
for i, body in enumerate(H, 1):
    pages.append(f'<div class="s h" id="h{i}">{body}</div>')

html = f"""<!doctype html><html lang="uk"><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,600;0,700;1,600&family=Montserrat:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body>{BRANCH_DEFS}{''.join(pages)}</body></html>"""
(SRC / "slides.html").write_text(html, encoding="utf-8")

NOTES = [
    "Вітання, назва сеансу.",
    "Знайомство в чаті. Дати 2-3 хвилини.",
    "Історія з практики. Розповісти своїми словами, без імені.",
    "Почати блок про емоційну холодність. Попросити «+» у чат.",
    "Попросити написати цифру. Прочитати кілька відповідей.",
    "Маленький радар.",
    "Сильна і все сама.",
    "Знайоме не означає приємне.",
    "Міст до практики.",
    "Регресія простими словами.",
    "Як пройде сеанс.",
    "Підготовка: сповіщення, зручно, вода, зошит.",
    "Безпека.",
    "Сам сеанс: цей слайд стоїть, поки йде практика.",
    "Після сеансу.",
    "Запрошення на безкоштовну міні-регресію.",
]

with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/opt/pw-browsers/chromium")
    pg = b.new_page(viewport={"width": 2000, "height": 2000}, device_scale_factor=1)
    pg.goto((SRC / "slides.html").as_uri())
    pg.wait_for_load_state("networkidle")
    pg.evaluate("document.fonts.ready")
    for i in range(1, len(V) + 1):
        pg.locator(f"#v{i}").screenshot(path=str(OUT / f"anons_{i}.png"))
    hpng = []
    for i in range(1, len(H) + 1):
        f = SRC / f"_h{i}.png"
        pg.locator(f"#h{i}").screenshot(path=str(f))
        hpng.append(f)
    b.close()

prs = Presentation()
prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)
for f, note in zip(hpng, NOTES):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    s.shapes.add_picture(str(f), 0, 0, prs.slide_width, prs.slide_height)
    s.notes_slide.notes_text_frame.text = note
    f.unlink()
prs.save(str(OUT / "Dytynstvo_23-12_seans.pptx"))
print("готово:", sorted(x.name for x in OUT.iterdir()))
