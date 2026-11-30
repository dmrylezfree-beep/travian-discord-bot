"""Telegram coordinator for manual Travian artefact sorties. Never controls the game."""
import fcntl
import html
import json
import logging
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from artifact_planner import KINDS, SIZES, solve, validate_point

GROUP = -1002493230303
TOPIC = 24395
OWNER = 317595036
USERNAME = 'art_coord_bot'
MSK = timezone(timedelta(hours=3))
ROLE = {'all': 'Пробой + снос + захват', 'combined': 'Пробой + снос',
        'clean': 'Пробой', 'cata': 'Снос сокровищницы', 'capture': 'Захват героем'}
STATUS = {'assigned': '⏳ Выдано', 'confirmed': '✅ Подтверждено', 'sent': '🚀 Отправлено',
          'done': '🏁 Выполнено', 'declined': '❌ Отказ', 'cancelled': 'Отменено'}


def esc(s):
    return html.escape(str(s))


def date(ts):
    return datetime.fromtimestamp(ts, MSK).strftime('%d.%m %H:%M:%S МСК')


def parse_date(s):
    try:
        d = datetime.strptime(s.strip(), '%d.%m.%Y %H:%M:%S').replace(tzinfo=MSK)
    except ValueError:
        raise ValueError('Формат: ДД.ММ.ГГГГ ЧЧ:ММ:СС, московское время.') from None
    return int(d.timestamp())


def clean_text(s):
    return re.sub('[\u200e\u200f\u202a-\u202e\u2066-\u2069]', '', s).replace('−', '-')


def coords(s):
    m = re.fullmatch(r'\s*\(?\s*([+-]?\d+)\s*[|/,; ]\s*([+-]?\d+)\s*\)?\s*', clean_text(s))
    if not m or not all(-200 <= int(v) <= 200 for v in m.groups()):
        raise ValueError('Введите координаты от −200 до 200, например (74|17).')
    return tuple(map(int, m.groups()))


def button(label, data):
    return {'text': label, 'callback_data': 'art:' + data}


def parse_targets(text):
    sizes = {'малый': 'small', 'большой': 'large', 'уникальный': 'unique', **{s: s for s in SIZES}}
    result, seen = [], set()
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = [p.strip() for p in clean_text(line).split(';')]
        if len(parts) not in (4, 5):
            raise ValueError(f'Строка {i}: координаты; размер; название; приоритет 1–3; срок (необязательно).')
        x, y = coords(parts[0])
        size = sizes.get(parts[1].lower())
        if not size or parts[3] not in ('1', '2', '3') or not 1 <= len(parts[2]) <= 100:
            raise ValueError(f'Строка {i}: проверьте размер, название и приоритет 1–3.')
        if (x, y) in seen:
            raise ValueError(f'Строка {i}: координаты повторяются.')
        seen.add((x, y))
        result.append({'x': x, 'y': y, 'size': size, 'name': parts[2], 'priority': int(parts[3]),
                       'deadline': parse_date(parts[4]) if len(parts) == 5 and parts[4] else 0})
    if not 1 <= len(result) <= 100:
        raise ValueError('Вставьте от 1 до 100 целей.')
    return result


class ApiError(Exception):
    def __init__(self, code=0, retry=10):
        self.code, self.retry = code, retry
        super().__init__('Telegram request failed')  # Never include token-bearing URL.


class Telegram:
    def __init__(self, token):
        self.base = 'https://api.telegram.org/bot' + token + '/'

    def __call__(self, method, **kwargs):
        request = urllib.request.Request(self.base + method,
                                         data=json.dumps(kwargs).encode(),
                                         headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                data = json.load(response)
        except urllib.error.HTTPError as error:
            try:
                data = json.loads(error.read())
            except Exception:
                data = {}
            raise ApiError(error.code, data.get('parameters', {}).get('retry_after', 10)) from None
        except Exception:
            raise ApiError() from None
        if not data.get('ok'):
            raise ApiError(data.get('error_code', 0), data.get('parameters', {}).get('retry_after', 10))
        return data['result']


class Bot:
    def __init__(self, path, call, clock=time.time):
        self.call, self.clock = call, clock
        self.path = Path(path)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, nick TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(uid INTEGER PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS points(id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS targets(id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS plans(id INTEGER PRIMARY KEY AUTOINCREMENT, revision INTEGER NOT NULL, data TEXT NOT NULL, phase TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, plan INTEGER NOT NULL, owner INTEGER NOT NULL, target INTEGER NOT NULL, data TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'assigned', reminded INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, tag TEXT UNIQUE NOT NULL, chat INTEGER NOT NULL, text TEXT NOT NULL, rows TEXT NOT NULL, due REAL NOT NULL, tries INTEGER NOT NULL DEFAULT 0, delivered INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, actor INTEGER NOT NULL, action TEXT NOT NULL, created REAL NOT NULL);
        ''')
        self.db.commit()
        self.members = {}

    def get(self, k, default=None):
        row = self.db.execute('SELECT v FROM meta WHERE k=?', (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, k, value):
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (k, json.dumps(value, ensure_ascii=False)))

    def record(self, uid, action):
        self.db.execute('INSERT INTO audit(actor,action,created) VALUES(?,?,?)', (uid, action, self.clock()))

    def settings(self):
        return self.get('settings', {'power': {'small': 0, 'large': 0, 'unique': 0}, 'cats': 55, 'gap': 2, 'release': 0})

    def send(self, chat, text, rows=None):
        chunks, acc = [], ''
        for line in text.splitlines():
            if len(acc) + len(line) > 3500:
                chunks.append(acc)
                acc = ''
            acc += line + '\n'
        if acc:
            chunks.append(acc)
        for i, chunk in enumerate(chunks):
            kwargs = {'chat_id': chat, 'text': chunk.rstrip(), 'parse_mode': 'HTML', 'disable_web_page_preview': True}
            if chat == GROUP:
                kwargs['message_thread_id'] = TOPIC
            if rows and i == len(chunks) - 1:
                kwargs['reply_markup'] = {'inline_keyboard': rows}
            self.call('sendMessage', **kwargs)

    def queue(self, tag, chat, text, rows=None):
        self.db.execute('INSERT OR IGNORE INTO outbox(tag,chat,text,rows,due) VALUES(?,?,?,?,?)',
                        (tag, chat, text, json.dumps(rows or []), self.clock()))

    def member(self, uid):
        if uid == OWNER:
            return True
        cached = self.members.get(uid)
        if cached and cached[0] > self.clock():
            return cached[1]
        try:
            m = self.call('getChatMember', chat_id=GROUP, user_id=uid)
            ok = m.get('status') in ('member', 'administrator', 'creator') or (m.get('status') == 'restricted' and m.get('is_member'))
        except ApiError:
            ok = False
        self.members[uid] = (self.clock() + 60, ok)
        return ok

    def admin(self, uid):
        return uid == OWNER or uid in self.get('coordinators', [])

    def require_admin(self, uid):
        if not self.admin(uid):
            raise ValueError('Этот раздел доступен координатору.')

    def mutable(self):
        if self.db.execute("SELECT 1 FROM plans WHERE phase='published'").fetchone():
            raise ValueError('План уже выдан. Дождитесь завершения операции: выданные задания и точки зафиксированы.')

    def changed(self):
        self.put('revision', self.get('revision', 0) + 1)
        self.db.execute("UPDATE plans SET phase='superseded' WHERE phase='draft'")

    def points(self):
        return [dict(json.loads(r['data']), id=r['id'], owner=r['owner']) for r in self.db.execute('SELECT * FROM points ORDER BY id')]

    def targets(self):
        return [dict(json.loads(r['data']), id=r['id']) for r in self.db.execute('SELECT * FROM targets ORDER BY id')]

    def session(self, uid, data=None):
        if data is None:
            r = self.db.execute('SELECT data FROM sessions WHERE uid=?', (uid,)).fetchone()
            return json.loads(r[0]) if r else None
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO sessions VALUES(?,?)', (uid, json.dumps(data)))

    def clear_session(self, uid):
        with self.db:
            self.db.execute('DELETE FROM sessions WHERE uid=?', (uid,))

    def menu(self, uid):
        nick = self.db.execute('SELECT nick FROM users WHERE id=?', (uid,)).fetchone()
        rows = [[button('➕ Добавить точку', 'add'), button('📍 Мои точки', 'points')],
                [button('📋 Мои задания', 'mine'), button('✍️ Игровой ник', 'nick')],
                [button('📖 Инструкция', 'help')]]
        if self.admin(uid):
            rows += [[button('👥 Все точки', 'allpoints'), button('🎯 Артефакты', 'targets')],
                     [button('⚙️ Настройки', 'settings'), button('🧮 Рассчитать', 'plan')],
                     [button('📊 Текущая операция', 'operation'), button('📣 Меню в тему', 'group')]]
        self.send(uid, '<b>🏺 Координатор артефактов</b>\n' +
                  (f'Игровой ник: {esc(nick[0])}' if nick else 'Сначала укажите игровой ник.') +
                  '\nВсе даты и времена — московские (МСК).\nБот рассчитывает задания. Отправка войск выполняется игроками вручную.', rows)

    def help(self, uid):
        self.send(uid, '<b>Как участвовать</b>\n'
                  '1. Укажите игровой ник. Один аккаунт Travian регистрируйте одним профилем Telegram.\n'
                  '2. Добавьте катоточки, оффки, конки и деревни с пустыми сокровищницами.\n'
                  '3. Введите арену и БАЗОВУЮ скорость самого медленного участника волны, включая героя. '
                  'Для катапульт на ×1 — 3. Бонус действующего артефакта указывается отдельно.\n'
                  '4. Сила пробоя — итоговая сила атаки запланированного состава, с учётом героя, оружия и рога натара. '
                  'Бот не заменяет симулятор боя.\n'
                  '5. У сокровищницы должен находиться доступный герой; сокровищница должна быть пустой. '
                  'Если герой указан в нескольких деревнях одного аккаунта, бот выберет не более одной. '
                  'Каждая указанная деревня должна быть реально доступна к её времени готовности.\n'
                  '6. После выдачи проверьте личное задание, подтвердите и отметьте отправку сразу после отправления.\n'
                  'Катапультные волны отправляйте с сопровождением, целью ставьте только сокровищницу. '
                  'Захват — обычная атака с выжившим героем.\n\n'
                  'Версия 1: один пробой, одна катоволна и один захватчик на цель; волны могут объединяться. '
                  'Армии не суммируются и повторно в одной операции не используются. '
                  'Выданный план фиксируется до завершения операции. /cancel отменяет текущий ввод.',
                  [[button('🏠 Меню', 'menu')]])

    def point_list(self, uid, all_points=False, page=0):
        if all_points:
            self.require_admin(uid)
        values = [p for p in self.points() if all_points or p['owner'] == uid]
        page = max(0, min(page, max(0, (len(values)-1)//8)))
        text = '<b>Зарегистрированные точки</b>\nВсего: ' + str(len(values)) + ('\nПока нет точек.' if not values else '')
        rows = []
        for p in values[page*8:(page+1)*8]:
            text += '\n\n' + self.point_text(p)
            rows.append([button(f'#{p["id"]} ⏸' if p.get('active', True) else f'#{p["id"]} ▶️', f'toggle:{p["id"]}'),
                         button(f'#{p["id"]} ✏️ Изменить', f'edit:{p["id"]}')])
        prefix = 'allpoints' if all_points else 'points'
        nav = []
        if page:
            nav.append(button('⬅️', f'{prefix}:{page-1}'))
        if (page+1)*8 < len(values):
            nav.append(button('➡️', f'{prefix}:{page+1}'))
        if nav:
            rows.append(nav)
        self.send(uid, text, rows)

    def point_text(self, p):
        return (f'<b>#{p["id"]} {esc(p["nick"])} · {KINDS[p["kind"]]}</b>\n'
                f'({p["x"]}|{p["y"]}) · {"активна" if p.get("active", True) else "выключена"}\n'
                f'Арена {p["arena"]} · базовая скорость {p["speed"]} · множитель {p.get("multiplier", 1)}\n'
                f'Сила атаки {p["power"]:,} · катапульт {p["cats"]}\n'
                f'Герой: {"да" if p["hero"] else "нет"} · сапоги +{int(p["boots"] * 100)}% · сокровищница {p["treasury"]}\n'
                f'Готовность: {date(p["ready"]) if p["ready"] else "сейчас"}')

    def fields(self, kind):
        fields = ['coords', 'arena', 'speed']
        if kind in ('off', 'horse'):
            fields += ['power']
        if kind in ('off', 'cata'):
            fields += ['cats']
        if kind != 'treasury':
            fields += ['hero']
        if kind in ('off', 'horse', 'treasury'):
            fields += ['treasury']
        fields += ['boots', 'multiplier', 'ready']
        return fields

    def ask_point(self, uid, s):
        f = self.fields(s['point']['kind'])[s['step']]
        prompts = {
            'coords': 'Координаты деревни, например (74|17).', 'arena': 'Уровень арены: 0–20.',
            'speed': 'Базовая скорость самого медленного юнита/героя в волне, без арены, сапог и артефакта. Для катапульт на ×1 — 3.',
            'power': 'Итоговая сила атаки пробоя целым числом. Возьмите её из расчёта состава с героем и снаряжением. Это не число воинов.',
            'cats': 'Сколько катапульт доступно для этой волны?',
            'hero': 'Герой участвует в этой волне? Тогда он будет занят этой задачей на всю операцию.',
            'treasury': 'Уровень ПУСТОЙ сокровищницы в этой деревне. Для захвата здесь должен быть доступен герой.',
            'boots': 'Бонус сапог после первых 20 клеток. Без героя выберите 0.',
            'multiplier': 'Множитель скорости от уже активного артефакта. Обычно 1.',
            'ready': 'Когда эта точка и указанный герой будут готовы к отправке? Нажмите «Сейчас» либо введите ДД.ММ.ГГГГ ЧЧ:ММ:СС (МСК).'}
        choices = {'hero': [('Да', '1'), ('Нет', '0')],
                   'treasury': [('Нет', '0'), ('10', '10'), ('20', '20')],
                   'boots': [('0', '0'), ('25%', '0.25'), ('50%', '0.5'), ('75%', '0.75')],
                   'multiplier': [('1', '1'), ('1.5', '1.5'), ('2', '2')], 'ready': [('Сейчас', 'now')]}
        if s['point']['kind'] == 'treasury' and f == 'treasury':
            choices[f] = [('10', '10'), ('20', '20')]
        rows = [[button(a, f'input:{s["nonce"]}:{s["step"]}:{v}') for a, v in choices[f]]] if f in choices else None
        self.session(uid, s)
        self.send(uid, f'<b>{KINDS[s["point"]["kind"]]} · шаг {s["step"]+1}/{len(self.fields(s["point"]["kind"]))}</b>\n' + prompts[f], rows)

    def input_point(self, uid, text):
        self.mutable()
        s = self.session(uid)
        p = s['point']
        f = self.fields(p['kind'])[s['step']]
        if f == 'coords':
            p['x'], p['y'] = coords(text)
        elif f == 'ready':
            p['ready'] = 0 if text.lower() == 'now' else parse_date(text)
        elif f == 'hero':
            if text not in ('0', '1'):
                raise ValueError('Выберите «Да» или «Нет».')
            p[f] = text == '1'
        else:
            try:
                v = float(text.replace(',', '.')) if f in ('speed', 'boots', 'multiplier') else int(text.replace(' ', ''))
            except ValueError:
                raise ValueError('Введите число либо используйте кнопку.') from None
            bounds = {'arena': (0, 20), 'speed': (1, 100), 'power': (1, 10**10), 'cats': (1, 10**6),
                      'treasury': (0, 20), 'boots': (0, .75), 'multiplier': (1, 2)}
            lo, hi = bounds[f]
            if not lo <= v <= hi:
                raise ValueError(f'Значение должно быть от {lo} до {hi}.')
            if f in ('treasury', 'boots', 'multiplier') and v not in {'treasury': (0, 10, 20), 'boots': (0, .25, .5, .75), 'multiplier': (1, 1.5, 2)}[f]:
                raise ValueError('Выберите значение кнопкой.')
            if f == 'speed' and p['kind'] in ('off', 'cata') and v > 3:
                raise ValueError('Для волны с катапультами базовая скорость не выше 3. Бонус артефакта вводится отдельно.')
            if f == 'treasury' and p['kind'] == 'treasury' and v == 0:
                raise ValueError('Для захватчика нужна сокровищница уровня 10 или 20.')
            if f == 'boots' and not p['hero'] and v:
                raise ValueError('Сапоги учитываются только при участии героя.')
            p[f] = v
        s['step'] += 1
        if s['step'] < len(self.fields(p['kind'])):
            self.ask_point(uid, s)
            return
        validate_point(p)
        # A village is a single shared resource, even when registered in several roles.
        collision = next((q for q in self.points() if q['x'] == p['x'] and q['y'] == p['y'] and q['owner'] != p['owner']), None)
        if collision:
            raise ValueError('Эта деревня уже зарегистрирована другим участником. Обратитесь к координатору.')
        with self.db:
            if s.get('edit'):
                self.db.execute('UPDATE points SET data=? WHERE id=? AND owner=?', (json.dumps(p), s['edit'], p['owner']))
                ident = s['edit']
            else:
                ident = self.db.execute('INSERT INTO points(owner,data) VALUES(?,?)', (p['owner'], json.dumps(p))).lastrowid
            self.db.execute('DELETE FROM sessions WHERE uid=?', (uid,))
            self.changed()
            self.record(uid, f'point saved {ident}')
        self.send(uid, '✅ Точка сохранена.\n' + self.point_text(dict(p, id=ident)), [[button('➕ Ещё точка', 'add'), button('🏠 Меню', 'menu')]])

    def new_point(self, uid, kind, edit=None):
        self.mutable()
        if kind not in KINDS:
            raise ValueError('Неизвестный тип точки.')
        user = self.db.execute('SELECT nick FROM users WHERE id=?', (uid,)).fetchone()
        if not user:
            self.session(uid, {'mode': 'nick'})
            self.send(uid, 'Сначала введите игровой ник, затем снова нажмите «Добавить точку».')
            return
        p = {'kind': kind, 'owner': uid, 'nick': user[0], 'cats': 0, 'power': 0, 'hero': kind == 'treasury',
             'treasury': 0, 'boots': 0, 'multiplier': 1, 'ready': 0, 'active': True}
        if edit:
            p['owner'], p['nick'] = edit['owner'], edit['nick']
        s = {'mode': 'point', 'point': p, 'step': 0, 'edit': edit['id'] if edit else None,
             'nonce': os.urandom(3).hex()}
        self.ask_point(uid, s)

    def configure(self, uid):
        self.require_admin(uid)
        s = self.settings()
        self.send(uid, '<b>Настройки операции</b>\n'
                  f'Порог силы пробоя: малый {s["power"]["small"]:,}, большой {s["power"]["large"]:,}, уникальный {s["power"]["unique"]:,}.\n'
                  f'Катапульт на снос: {s["cats"]}; интервал приходов: {s["gap"]} с.\n'
                  f'Появление артефактов: {date(s["release"]) if s["release"] else "НЕ ЗАДАНО"}.\n'
                  'Пороги задаются по разведке/симулятору с запасом. Нулевой порог запрещает назначать пробой. '
                  'Число катапульт — минимум, который должен дойти до стрельбы.\n'
                  'План начинается не раньше появления артефактов и не раньше чем через 5 минут после расчёта.',
                  [[button('✏️ Пороги и интервалы', 'configure'), button('📅 Время появления', 'release')]])

    def target_list(self, uid):
        self.require_admin(uid)
        ts = self.targets()
        lines = ['<b>Артефакты</b>'] + [f'#{t["id"]} ({t["x"]}|{t["y"]}) · {SIZES[t["size"]]} · {esc(t["name"])} · приоритет {t["priority"]}' +
                                                      (f' · до {date(t["deadline"])}' if t.get('deadline') else '') for t in ts]
        self.send(uid, '\n'.join(lines) if ts else 'Артефакты пока не внесены.',
                  [[button('➕ Добавить / обновить списком', 'import')], [button('🧮 Рассчитать', 'plan')]])

    def calculate(self, uid):
        self.require_admin(uid)
        self.mutable()
        s, targets = self.settings(), self.targets()
        if not targets:
            raise ValueError('Сначала внесите артефакты.')
        if not s['release']:
            raise ValueError('Задайте время появления артефактов в настройках.')
        self.send(uid, 'Считаю распределение всех целей. Задания участникам пока не отправляются.')
        start = int(max(self.clock() + 300, s['release']))
        result = solve(self.points(), targets, s, start)
        result['targets'] = {str(t['id']): t for t in targets}
        result['settings'] = s
        with self.db:
            self.db.execute("UPDATE plans SET phase='superseded' WHERE phase='draft'")
            ident = self.db.execute("INSERT INTO plans(revision,data,phase) VALUES(?,?,'draft')", (self.get('revision', 0), json.dumps(result))).lastrowid
            self.record(uid, f'calculated {ident}')
        self.preview(uid, ident)

    def plan(self, ident):
        row = self.db.execute('SELECT * FROM plans WHERE id=?', (ident,)).fetchone()
        if not row:
            raise ValueError('План не найден.')
        return dict(row, data=json.loads(row['data']))

    def preview(self, uid, ident):
        p = self.plan(ident)
        result = p['data']
        text = f'<b>План #{ident} · {esc(p["phase"])}</b>\nЦелей назначено: {len(result["choices"])}/{len(result["targets"])}\n'
        text += ('Оптимум доказан для заданной модели.' if result['optimal'] else 'Лучший найденный план; глобальный оптимум не доказан.')
        if result['candidate_limit']:
            text += '\nДля скорости ограничен набор вариантов на цель.'
        text += '\nПриоритет: число целей 1 → 2 → 3, затем суммарное время захвата, затем сила задействованных пробоев.\n'
        for c in result['choices']:
            t = result['targets'][str(c['target'])]
            text += f'\n<b>({t["x"]}|{t["y"]}) {esc(t["name"])} · П{t["priority"]} · захват {date(c["arrival"])}</b>\n'
            for w in c['waves']:
                text += f'{ROLE[w["role"]]} — {esc(w["nick"])} ({w["x"]}|{w["y"]})\nОтправка {date(w["depart"])} → приход {date(w["arrive"])}\n'
        for key, why in result['unassigned'].items():
            t = result['targets'][key]
            text += f'\n⚠️ ({t["x"]}|{t["y"]}) {esc(t["name"])}: {esc(why)}\n'
        rows = [[button('✅ Выдать задания', f'publish:{ident}')]] if p['phase'] == 'draft' and result['choices'] else None
        self.send(uid, text, rows)

    def task_text(self, task):
        w = json.loads(task['data'])
        p = self.plan(task['plan'])['data']
        t = p['targets'][str(task['target'])]
        text = (f'<b>🏺 Задание #{task["id"]} · план #{task["plan"]}</b>\n'
                f'{ROLE[w["role"]]} · {esc(t["name"])} ({SIZES[t["size"]]})\n'
                f'Из ({w["x"]}|{w["y"]}) → ({t["x"]}|{t["y"]})\n'
                f'<b>Отправка: {date(w["depart"])}</b>\nПриход: {date(w["arrive"])}\n'
                f'В пути {w["travel"] // 3600:02}:{w["travel"] // 60 % 60:02}:{w["travel"] % 60:02}\n'
                f'Тип: ОБЫЧНАЯ АТАКА. Герой: {"ДА" if w["hero"] else "нет"}.\n')
        if w['cats']:
            text += f'Катапульт: {w["cats"]}, цель — ТОЛЬКО сокровищница; с сопровождением.\n'
        if w['power']:
            text += f'Зарегистрированная сила волны: {w["power"]:,}.\n'
        if w['role'] in ('capture', 'all'):
            text += 'Проверьте пустую сокровищницу нужного уровня и выживание героя.\n'
        text += 'Перед отправкой сверяйте время пути в игре. Если оно отличается — сообщите координатору.\n' + STATUS[task['status']]
        return text

    def task_rows(self, task):
        i = task['id']
        if task['status'] == 'assigned':
            return [[button('✅ Подтверждаю', f'status:{i}:confirmed'), button('❌ Не могу', f'status:{i}:declined')]]
        if task['status'] == 'confirmed':
            return [[button('🚀 Отправлено', f'status:{i}:sent'), button('❌ Не могу', f'status:{i}:declined')]]
        if task['status'] == 'sent':
            return [[button('🏁 Приход проверен', f'status:{i}:done')]]
        return []

    def publish(self, uid, ident):
        self.require_admin(uid)
        self.mutable()
        p = self.plan(ident)
        if p['phase'] != 'draft' or p['revision'] != self.get('revision', 0):
            raise ValueError('План устарел. Рассчитайте заново.')
        if not p['data']['choices']:
            raise ValueError('В плане нет назначенных целей.')
        waves = [w for c in p['data']['choices'] for w in c['waves']]
        if min(w['depart'] for w in waves) < self.clock() + 45:
            raise ValueError('До первой отправки осталось меньше 45 секунд. Рассчитайте свежий план.')
        with self.db:
            self.db.execute("UPDATE plans SET phase='published' WHERE id=?", (ident,))
            for c in p['data']['choices']:
                for w in c['waves']:
                    i = self.db.execute('INSERT INTO tasks(plan,owner,target,data) VALUES(?,?,?,?)',
                                        (ident, w['owner'], c['target'], json.dumps(w))).lastrowid
                    task = self.db.execute('SELECT * FROM tasks WHERE id=?', (i,)).fetchone()
                    self.queue(f'task:{i}', w['owner'], self.task_text(task), self.task_rows(task))
            self.queue(f'published:{ident}', GROUP, f'🏺 План #{ident} выдан: {len(p["data"]["choices"])} целей, {len(waves)} заданий.\nПроверьте личные сообщения @{USERNAME} и подтвердите задания.')
            self.record(uid, f'published {ident}')
        self.send(uid, 'План зафиксирован. Задания поставлены в очередь личной рассылки. Статус доставки — в «Текущая операция».')

    def status(self, uid, ident, status):
        task = self.db.execute('SELECT * FROM tasks WHERE id=?', (ident,)).fetchone()
        if not task or task['owner'] != uid:
            raise ValueError('Это не ваше задание.')
        if self.plan(task['plan'])['phase'] != 'published':
            raise ValueError('Эта операция уже завершена.')
        allowed = {'assigned': ('confirmed', 'declined'), 'confirmed': ('sent', 'declined'), 'sent': ('done',)}
        if status not in allowed.get(task['status'], ()):
            raise ValueError('Статус уже изменился. Откройте «Мои задания».')
        with self.db:
            self.db.execute('UPDATE tasks SET status=? WHERE id=?', (status, ident))
            self.record(uid, f'task {ident} {status}')
            if status == 'declined':
                for admin in {OWNER, *self.get('coordinators', [])}:
                    self.queue(f'declined:{ident}:{admin}', admin,
                               f'❌ Отказ от задания #{ident} плана #{task["plan"]}. '
                               'Связанные волны НЕ отменены автоматически. Свяжитесь с исполнителями и согласуйте дальнейшие действия.')
        updated = self.db.execute('SELECT * FROM tasks WHERE id=?', (ident,)).fetchone()
        self.send(uid, self.task_text(updated), self.task_rows(updated))

    def my_tasks(self, uid):
        tasks = list(self.db.execute("SELECT t.* FROM tasks t JOIN plans p ON p.id=t.plan WHERE owner=? AND p.phase='published' ORDER BY t.id", (uid,)))
        if not tasks:
            self.send(uid, 'Активных заданий нет.')
        for t in tasks:
            self.send(uid, self.task_text(t), self.task_rows(t))

    def operation(self, uid):
        self.require_admin(uid)
        row = self.db.execute("SELECT id FROM plans WHERE phase IN ('published','draft') ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            self.send(uid, 'Нет текущего плана.')
            return
        p = self.plan(row[0])
        if p['phase'] == 'draft':
            self.preview(uid, p['id'])
            return
        lines = [f'<b>Операция #{p["id"]}</b>']
        for t in self.db.execute('SELECT * FROM tasks WHERE plan=? ORDER BY target,id', (p['id'],)):
            w = json.loads(t['data'])
            o = self.db.execute('SELECT delivered FROM outbox WHERE tag=?', (f'task:{t["id"]}',)).fetchone()
            delivery = 'доставлено' if o and o[0] == 1 else 'ОШИБКА ДОСТАВКИ' if o and o[0] == -1 else 'в очереди'
            lines.append(f'#{t["id"]} {esc(w["nick"])} · {ROLE[w["role"]]} · {STATUS[t["status"]]} · {delivery}')
        lines.append('При отказе согласуйте изменения с участниками вручную. Выданные волны автоматически не отменяются.')
        self.send(uid, '\n'.join(lines), [[button('🔄 Обновить', 'operation'), button('🏁 Завершить операцию', f'close:{p["id"]}')]])

    def group_menu(self):
        self.send(GROUP, '<b>🏺 Координатор артефактов</b>\n'
                  'Зарегистрируйте катоточки, оффки, конки и сокровищницы заранее. '
                  'Регистрация и задания — в личных сообщениях бота. Время в планах — МСК.',
                  [[{'text': '📍 Регистрация и мои задания', 'url': f'https://t.me/{USERNAME}?start=register'}]])

    def handle(self, update):
        cb = update.get('callback_query')
        msg = cb.get('message') if cb else update.get('message')
        sender = cb.get('from', {}) if cb else (msg or {}).get('from', {})
        uid = sender.get('id')
        if not msg or not uid or sender.get('is_bot'):
            return
        chat = msg.get('chat', {})
        private = chat.get('type') == 'private'
        if not private:
            if chat.get('id') != GROUP or msg.get('message_thread_id') != TOPIC:
                return
            text = msg.get('text', '').strip()
            command = text.split()[0].split('@') if text.startswith('/') else []
            if command and (len(command) == 1 or command[1].lower() == USERNAME) and command[0] in ('/art', '/start'):
                self.group_menu()
            return
        if not self.member(uid):
            self.send(uid, 'Доступ только участникам нашей группы. Если вы уже в группе, попросите назначить бота администратором для проверки участия.')
            return
        try:
            if cb:
                self.call('answerCallbackQuery', callback_query_id=cb['id'])
                raw = cb.get('data', '')
                if not raw.startswith('art:'):
                    return
                self.callback(uid, raw[4:])
            else:
                self.message(uid, msg.get('text', '').strip())
        except ValueError as error:
            self.send(uid, esc(error))

    def callback(self, uid, data):
        parts = data.split(':')
        action = parts[0]
        if action in ('menu', 'help', 'points', 'mine', 'allpoints', 'targets', 'settings', 'plan', 'operation'):
            self.clear_session(uid)
            {'menu': self.menu, 'help': self.help, 'points': lambda u: self.point_list(u, page=int(parts[1]) if len(parts)>1 else 0), 'mine': self.my_tasks,
             'allpoints': lambda u: self.point_list(u, True, int(parts[1]) if len(parts)>1 else 0), 'targets': self.target_list,
             'settings': self.configure, 'plan': self.calculate, 'operation': self.operation}[action](uid)
        elif action == 'nick':
            self.mutable()
            self.session(uid, {'mode': 'nick'})
            self.send(uid, 'Введите ваш точный игровой ник. Один игровой аккаунт — один профиль Telegram.')
        elif action == 'add':
            self.mutable()
            self.clear_session(uid)
            self.send(uid, 'Какую точку добавляем?', [[button(v, 'kind:' + k)] for k, v in KINDS.items()])
        elif action == 'kind':
            self.new_point(uid, parts[1])
        elif action == 'input':
            s = self.session(uid)
            if not s or s.get('mode') != 'point' or parts[1] != s.get('nonce') or int(parts[2]) != s['step']:
                raise ValueError('Это кнопка предыдущего шага. Используйте последнее сообщение.')
            self.input_point(uid, parts[3])
        elif action in ('toggle', 'edit'):
            self.mutable()
            p = next((p for p in self.points() if p['id'] == int(parts[1])), None)
            if not p or (p['owner'] != uid and not self.admin(uid)):
                raise ValueError('Точка недоступна.')
            if action == 'edit':
                self.new_point(uid, p['kind'], p)
            else:
                p['active'] = not p.get('active', True)
                with self.db:
                    self.db.execute('UPDATE points SET data=? WHERE id=?', (json.dumps(p), p['id']))
                    self.changed()
                self.send(uid, self.point_text(p))
        elif action in ('configure', 'release', 'import'):
            self.require_admin(uid)
            self.mutable()
            self.session(uid, {'mode': action})
            prompts = {
                'configure': 'Введите пять целых чисел через пробел: минимальная сила для малого, большого, уникального; минимум катапульт; интервал волн в секундах. '
                             'Первые три значения задайте по разведке/симулятору. Катапульт обычно 55 или больше с запасом; интервал от 1 до 60 секунд.',
                'release': 'Введите объявленное время появления артефактов: ДД.ММ.ГГГГ ЧЧ:ММ:СС (МСК).',
                'import': 'Вставьте цели, по одной в строке:\n<code>(25|38); малый; обучение; 1\n(42|17); большой; диета; 2\n(12|9); уникальный; скорость; 1</code>\n'
                          'Приоритет: 1 — главный, 2 — обычный, 3 — по возможности. '
                          'Можно добавить пятое поле: крайнее время захвата ДД.ММ.ГГГГ ЧЧ:ММ:СС (МСК). '
                          'Совпавшие координаты обновляются; остальные цели сохраняются. Удаление: /remove_target ID.'}
            self.send(uid, prompts[action])
        elif action == 'publish':
            self.publish(uid, int(parts[1]))
        elif action == 'status':
            self.status(uid, int(parts[1]), parts[2])
        elif action == 'group':
            self.require_admin(uid)
            self.group_menu()
            self.send(uid, 'Меню размещено в теме артефактов.')
        elif action == 'close':
            self.require_admin(uid)
            p = self.plan(int(parts[1]))
            if p['phase'] != 'published':
                raise ValueError('Операция уже завершена.')
            self.session(uid, {'mode': 'close', 'plan': p['id']})
            self.send(uid, 'Завершение архивирует план и отключает его напоминания. Войска в игре не отменяются. '
                      'Сначала согласуйте завершение со всеми участниками. Для подтверждения введите:\n'
                      f'<code>ЗАВЕРШИТЬ {p["id"]}</code>')

    def message(self, uid, text):
        if not text:
            return
        cmd = text.split()[0].split('@')[0]
        if cmd in ('/start', '/art', '/menu', '/cancel'):
            self.clear_session(uid)
            self.menu(uid)
            return
        if cmd == '/help':
            self.help(uid)
            return
        if cmd == '/id':
            self.send(uid, f'Ваш Telegram ID: <code>{uid}</code>')
            return
        if cmd == '/coordinator':
            if uid != OWNER:
                raise ValueError('Координаторов назначает владелец.')
            args = text.split()
            if len(args) != 3 or args[1] not in ('add', 'remove') or not args[2].isdigit():
                raise ValueError('/coordinator add ID или /coordinator remove ID. Участник узнает ID через /id.')
            ident = int(args[2])
            if args[1] == 'add' and not self.member(ident):
                raise ValueError('Пользователь не найден в группе.')
            admins = set(self.get('coordinators', []))
            admins.add(ident) if args[1] == 'add' else admins.discard(ident)
            with self.db:
                self.put('coordinators', sorted(admins))
                self.record(uid, f'coordinator {args[1]} {ident}')
            self.send(uid, 'Список координаторов обновлён.')
            return
        if cmd == '/remove_target':
            self.require_admin(uid)
            self.mutable()
            args = text.split()
            if len(args) != 2 or not args[1].isdigit():
                raise ValueError('/remove_target ID')
            with self.db:
                self.db.execute('DELETE FROM targets WHERE id=?', (int(args[1]),))
                self.changed()
            self.send(uid, 'Цель удалена. Остальные цели сохранены.')
            return
        s = self.session(uid)
        if not s:
            self.send(uid, 'Откройте /start и выберите действие.')
            return
        mode = s['mode']
        if mode == 'point':
            self.input_point(uid, text)
            return
        if mode == 'nick':
            self.mutable()
            if not 1 <= len(text) <= 60 or '\n' in text or text.startswith('/'):
                raise ValueError('Введите игровой ник длиной 1–60 символов.')
            if any(r['id'] != uid and r['nick'].casefold() == text.casefold() for r in self.db.execute('SELECT * FROM users')):
                raise ValueError('Этот игровой ник уже зарегистрирован другим профилем Telegram.')
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO users VALUES(?,?)', (uid, text))
                for p in self.points():
                    if p['owner'] == uid:
                        p['nick'] = text
                        self.db.execute('UPDATE points SET data=? WHERE id=?', (json.dumps(p), p['id']))
                self.changed()
            self.clear_session(uid)
            self.menu(uid)
            return
        self.require_admin(uid)
        if mode == 'close':
            if text != f'ЗАВЕРШИТЬ {s["plan"]}':
                raise ValueError('Подтверждение не совпало. /cancel отменяет завершение.')
            with self.db:
                self.db.execute("UPDATE plans SET phase='closed' WHERE id=? AND phase='published'", (s['plan'],))
                self.db.execute("UPDATE tasks SET status='cancelled' WHERE plan=? AND status IN ('assigned','confirmed')", (s['plan'],))
                for task in self.db.execute('SELECT id FROM tasks WHERE plan=?', (s['plan'],)):
                    self.db.execute('UPDATE outbox SET delivered=-2 WHERE delivered=0 AND (tag=? OR tag=?)', (f'task:{task[0]}', f'remind:{task[0]}'))
                self.db.execute("UPDATE outbox SET delivered=-2 WHERE delivered=0 AND tag=?", (f'published:{s["plan"]}',))
                owners = [r[0] for r in self.db.execute('SELECT DISTINCT owner FROM tasks WHERE plan=?', (s['plan'],))]
                for owner in owners:
                    self.queue(f'closed:{s["plan"]}:{owner}', owner,
                               f'Операция #{s["plan"]} завершена координатором. '
                               'Невыполненные задания в боте закрыты. Это не отменяет отправленные войска в игре.')
                self.record(uid, f'closed {s["plan"]}')
            self.clear_session(uid)
            self.send(uid, 'Операция завершена. План и статусы сохранены в архиве. Для следующей операции проверьте готовность точек и список целей.')
            return
        self.mutable()
        if mode == 'configure':
            try:
                a, b, c, cats, gap = map(int, text.split())
            except ValueError:
                raise ValueError('Нужно ровно пять целых чисел.') from None
            if not all(0 <= n <= 10**10 for n in (a, b, c)) or not 1 <= cats <= 10000 or not 1 <= gap <= 60:
                raise ValueError('Проверьте пороги; катапульты 1–10000, интервал 1–60 с.')
            settings = self.settings()
            settings.update(power=dict(zip(SIZES, (a, b, c))), cats=cats, gap=gap)
            with self.db:
                self.put('settings', settings)
                self.changed()
        elif mode == 'release':
            settings = self.settings()
            settings['release'] = parse_date(text)
            with self.db:
                self.put('settings', settings)
                self.changed()
        elif mode == 'import':
            targets = parse_targets(text)  # Validate the entire input before any write.
            if len({(t['x'], t['y']) for t in self.targets()} | {(t['x'], t['y']) for t in targets}) > 100:
                raise ValueError('В операции может быть не более 100 целей. Удалите лишние через /remove_target ID.')
            with self.db:
                existing = {(t['x'], t['y']): t['id'] for t in self.targets()}
                for t in targets:
                    ident = existing.get((t['x'], t['y']))
                    if ident:
                        self.db.execute('UPDATE targets SET data=? WHERE id=?', (json.dumps(t), ident))
                    else:
                        self.db.execute('INSERT INTO targets(data) VALUES(?)', (json.dumps(t),))
                self.changed()
            self.send(uid, f'Добавлено/обновлено целей: {len(targets)}. Всего: {len(self.targets())}.')
        self.clear_session(uid)
        if mode in ('configure', 'release'):
            self.configure(uid)

    def tick(self):
        now = self.clock()
        if now - self.get('backup_at', 0) > 86400:
            backup = self.path.parent / 'backups'
            backup.mkdir(mode=0o700, exist_ok=True)
            dest = backup / ('coordinator-' + datetime.fromtimestamp(now, MSK).strftime('%Y%m%d') + '.sqlite')
            connection = sqlite3.connect(dest)
            try:
                self.db.backup(connection)
            finally:
                connection.close()
            with self.db:
                self.put('backup_at', now)
            for old in sorted(backup.glob('coordinator-????????.sqlite'))[:-7]:
                old.unlink()
        tasks = list(self.db.execute("SELECT t.* FROM tasks t JOIN plans p ON p.id=t.plan WHERE p.phase='published' AND t.status IN ('assigned','confirmed') AND reminded=0"))
        with self.db:
            for t in tasks:
                w = json.loads(t['data'])
                if now >= w['depart'] - 300:
                    prefix = '⏰ Отправка через 5 минут или меньше.' if now < w['depart'] else '⚠️ Время отправки прошло. Если вы не отправили войска, свяжитесь с координатором.'
                    self.queue(f'remind:{t["id"]}', t['owner'], prefix + '\n' + self.task_text(t), self.task_rows(t))
                    self.db.execute('UPDATE tasks SET reminded=1 WHERE id=?', (t['id'],))
        for row in list(self.db.execute('SELECT * FROM outbox WHERE delivered=0 AND due<=? ORDER BY id LIMIT 8', (now,))):
            try:
                self.send(row['chat'], row['text'], json.loads(row['rows']))
            except ApiError as error:
                terminal = error.code in (400, 403)
                with self.db:
                    self.db.execute('UPDATE outbox SET tries=tries+1,due=?,delivered=? WHERE id=?',
                                    (now + max(error.retry, min(600, 10 * 2 ** min(row['tries'], 6))), -1 if terminal else 0, row['id']))
                    if terminal and row['chat'] != OWNER:
                        self.queue(f'delivery-failed:{row["id"]}', OWNER,
                                   f'⚠️ Не доставлено сообщение участнику Telegram ID {row["chat"]}. '
                                   'Попросите открыть @art_coord_bot и нажать /start, затем «Мои задания».')
            else:
                with self.db:
                    self.db.execute('UPDATE outbox SET delivered=1 WHERE id=?', (row['id'],))
            time.sleep(.06)


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    token = os.environ.get('ART_COORD_TELEGRAM_TOKEN', '')
    if not re.fullmatch(r'\d+:[A-Za-z0-9_-]{20,}', token):
        raise RuntimeError('Missing or malformed ART_COORD_TELEGRAM_TOKEN')
    root = Path(os.environ.get('ART_COORD_DATA_DIR', '/var/lib/travian-art-coord'))
    root.mkdir(parents=True, exist_ok=True)
    lock = (root / 'poll.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    api = Telegram(token)
    me = api('getMe')
    if me.get('username', '').lower() != USERNAME:
        raise RuntimeError('Token belongs to another bot')
    if api('getWebhookInfo').get('url'):
        raise RuntimeError('Existing webhook: polling not started')
    bot = Bot(root / 'coordinator.sqlite', api)
    api('setMyCommands', commands=[{'command': 'start', 'description': 'Меню координатора артефактов'},
                                   {'command': 'art', 'description': 'Меню артефактов'},
                                   {'command': 'cancel', 'description': 'Отменить ввод'},
                                   {'command': 'id', 'description': 'Мой Telegram ID'}])
    logging.info('Artefact coordinator ready.')
    while True:
        try:
            bot.tick()
            waiting = bot.db.execute('SELECT 1 FROM outbox WHERE delivered=0 AND due<=? LIMIT 1', (bot.clock(),)).fetchone()
            updates = api('getUpdates', offset=bot.get('offset', 0), timeout=1 if waiting else 10,
                          allowed_updates=['message', 'callback_query'])
            for update in updates:
                try:
                    bot.handle(update)
                except ApiError:
                    raise
                except Exception as error:
                    # Do not log request exceptions/URLs or user-provided credentials.
                    logging.error('Update %s failed: %s', update['update_id'], type(error).__name__)
                    with bot.db:
                        bot.queue(f'error:{update["update_id"]}', OWNER,
                                  f'Ошибка обработки события {update["update_id"]}. Проверьте последнее действие; секреты скрыты.')
                with bot.db:
                    bot.put('offset', update['update_id'] + 1)
        except ApiError as error:
            logging.warning('Telegram unavailable (code %s).', error.code)
            time.sleep(min(max(error.retry, 2), 30))


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        logging.error('Coordinator stopped: %s', type(error).__name__)
        raise SystemExit(1)
