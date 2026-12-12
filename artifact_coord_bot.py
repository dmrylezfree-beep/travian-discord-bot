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
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

from artifact_planner import KINDS, SIZES, solve, validate_point

GROUP = -1002493230303
TOPIC = 24395
OWNER = 317595036
USERNAME = 'art_coord_bot'
SERVER_TZ = ZoneInfo('Europe/London')
ROLE = {'all': 'Пробой + снос + захват', 'combined': 'Пробой + снос',
        'clean': 'Пробой', 'cata': 'Снос сокровищницы', 'capture': 'Захват героем'}
STATUS = {'assigned': '⏳ Выдано', 'confirmed': '✅ Подтверждено', 'sent': '🚀 Отправлено',
          'done': '🏁 Выполнено', 'declined': '❌ Отказ', 'cancelled': 'Отменено'}


def esc(s):
    return html.escape(str(s))


def date(ts):
    return datetime.fromtimestamp(ts, SERVER_TZ).strftime('%d.%m %H:%M:%S сервер')


def parse_date(s):
    try:
        d = datetime.strptime(s.strip(), '%d.%m.%Y %H:%M:%S').replace(tzinfo=SERVER_TZ)
    except ValueError:
        raise ValueError('Формат: ДД.ММ.ГГГГ ЧЧ:ММ:СС, серверное время Travian (Europe/London).') from None
    return int(d.timestamp())


def clean_text(s):
    return re.sub('[\u200e\u200f\u202a-\u202e\u2066-\u2069]', '', s).replace('−', '-')


def coords(s):
    m = re.fullmatch(r'\s*\(?\s*([+-]?\d+)\s*[|/,; ]\s*([+-]?\d+)\s*\)?\s*', clean_text(s))
    if not m or not all(-200 <= int(v) <= 200 for v in m.groups()):
        raise ValueError('Введите координаты от −200 до 200, например (74|17).')
    return tuple(map(int, m.groups()))


QUICK_EXAMPLES = ('Отправьте тип и координаты через пробел:\n'
                  '<code>конка 74 17\nкатоточка 75 18\nоффка с катапультами 76 19\n'
                  'сокровищница + герой 10 77 20\nсокровищница + герой 20 78 21</code>\n'
                  'Можно несколько строк сразу. Координаты (74|17) тоже подходят. '
                  'Без уровня сокровищницы будет записан уровень 10.')


def parse_points(text):
    parsed = []
    aliases = {'конка': ('horse', 0), 'катоточка': ('cata', 0),
               'оффка': ('off', 0), 'оффка с катапультами': ('off', 0),
               'сокровищница': ('treasury', 10), 'сокровищница + герой': ('treasury', 10),
               'сокровищница 10': ('treasury', 10), 'сокровищница 20': ('treasury', 20),
               'сокровищница + герой 10': ('treasury', 10), 'сокровищница + герой 20': ('treasury', 20)}
    for i, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        line = clean_text(raw).strip()
        m = re.fullmatch(r'(.+?)\s+(\(?\s*[+-]?\d+\s*[|/,; ]\s*[+-]?\d+\s*\)?)', line)
        if not m:
            raise ValueError(f'Строка {i}: нужен тип и две координаты, например «конка 74 17».')
        label = ' '.join(re.sub(r'\s*\+\s*', ' + ', m[1].casefold()).split())
        if label not in aliases:
            raise ValueError(f'Строка {i}: неизвестный тип. Используйте конка, катоточка, оффка с катапультами или сокровищница + герой 10/20.')
        kind, level = aliases[label]
        x, y = coords(m[2])
        parsed.append({'kind': kind, 'treasury': level, 'x': x, 'y': y})
    if not 1 <= len(parsed) <= 100:
        raise ValueError('Введите от 1 до 100 точек.')
    return parsed


def coordinate_list(text):
    text = clean_text(text).strip()
    if re.fullmatch(r'[+\-\d\s]+', text):
        parts = text.split()
        if len(parts) % 2:
            raise ValueError('Для каждой деревни нужны две координаты: 74 17. Для нескольких: 74 17 75 18.')
        pairs = [coords(' '.join(parts[i:i+2])) for i in range(0, len(parts), 2)]
    else:
        pat = re.compile(r'\(?\s*[+-]?\d+\s*[|/,; ]\s*[+-]?\d+\s*\)?')
        pairs, end = [], 0
        for m in pat.finditer(text):
            if text[end:m.start()].strip(' \r\n\t,;'):
                raise ValueError('Введите только координаты: 74 17 или 74|17 75|18.')
            pairs.append(coords(m[0]))
            end = m.end()
        if text[end:].strip(' \r\n\t,;'):
            raise ValueError('Введите только координаты: 74 17 или 74|17 75|18.')
    if not 1 <= len(pairs) <= 100:
        raise ValueError('Введите от 1 до 100 пар координат.')
    return list(dict.fromkeys(pairs))


def sql_fields(row):
    fields, buf, quote, escape = [], [], None, False
    for c in row:
        if escape:
            buf.append(c)
            escape = False
        elif c == '\\':
            buf.append(c)
            escape = True
        elif quote:
            buf.append(c)
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
            buf.append(c)
        elif c == ',':
            fields.append(''.join(buf).strip())
            buf = []
        else:
            buf.append(c)
    fields.append(''.join(buf).strip())
    def unquote(v):
        if len(v) > 1 and v[0] == v[-1] == "'":
            v = v[1:-1].replace("\\'", "'").replace('\\\\', '\\')
        return html.unescape(v)
    return [unquote(v) for v in fields]


def world_rows(raw):
    # Same public x_world columns used by alliance_ops_bot; no import with side effects.
    for m in re.finditer(r'(?im)^\s*INSERT\s+INTO\s+`?x_world`?\s+VALUES\s*(.*)', raw):
        line = m[1].strip()
        if not line.endswith(';'):
            raise ValueError('Снимок карты ещё записывается или повреждён. Повторите позже.')
        buf, depth, quote, escape = [], 0, None, False
        for c in line:
            if escape:
                if depth:
                    buf.append(c)
                escape = False
            elif c == '\\':
                if depth:
                    buf.append(c)
                escape = True
            elif quote:
                if depth:
                    buf.append(c)
                if c == quote:
                    quote = None
            elif c in "'\"":
                quote = c
                if depth:
                    buf.append(c)
            elif c == '(':
                depth += 1
                if depth == 1:
                    buf = []
                else:
                    buf.append(c)
            elif c == ')':
                depth -= 1
                if not depth:
                    yield sql_fields(''.join(buf))
                elif depth > 0:
                    buf.append(c)
            elif depth:
                buf.append(c)
        if depth or quote:
            raise ValueError('Снимок карты повреждён. Повторите позже.')


class WorldData:
    """Read-only local world snapshot and live operations registrations."""
    def __init__(self, root):
        self.root = Path(root)
        self.cache_key, self.villages, self.snapshot = None, {}, None

    def load(self):
        files = [p for p in (self.root/'data/snapshots').glob('**/map_*.sql')
                 if re.fullmatch(r'map_\d{4}-\d{2}-\d{2}\.sql', p.name)]
        if not files:
            raise ValueError('На сервере нет снимка map.sql: определить владельца деревни пока невозможно.')
        path = max(files, key=lambda p: p.name)
        try:
            st = path.stat()
            key = (str(path), st.st_mtime_ns, st.st_size)
            if key != self.cache_key:
                index = {}
                for f in world_rows(path.read_text(encoding='utf-8-sig')):
                    if len(f) < 11:
                        raise ValueError('Неверные столбцы снимка карты.')
                    village = dict(x=int(f[1]), y=int(f[2]), tribe_id=int(f[3]), village_id=int(f[4]),
                                   village=f[5], player_id=int(f[6]), nick=f[7], alliance_id=int(f[8]), alliance=f[9], snapshot=path.name)
                    index[(village['x'], village['y'])] = village
                if not index:
                    raise ValueError('Снимок карты пуст или не содержит таблицу x_world.')
                self.villages, self.snapshot, self.cache_key = index, path.name, key
        except OSError:
            raise ValueError('Нет доступа к снимку карты на VPS. Сообщите координатору.') from None
        return self.villages

    def offers(self):
        path = self.root/'data/alliance_ops/offers.json'
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            return {}
        except OSError:
            raise ValueError('Нет доступа к данным арены опер-бота на VPS. Сообщите координатору.') from None
        except (ValueError, UnicodeError):
            raise ValueError('Опер-бот обновляет данные. Повторите ввод через несколько секунд.') from None
        if not isinstance(data, dict):
            raise ValueError('Не распознан формат офферов опер-бота.')
        return {key: v for key, v in data.items() if isinstance(v, dict) and not v.get('deleted_at')}

    def resolve(self, pairs, strict=True):
        villages = self.load()
        offers = self.offers()
        matching, contacts = {}, {}
        for key, offer in offers.items():
            try:
                xy = (int(offer['x']), int(offer['y']))
                village = villages.get(xy)
                if not village:
                    continue
                if offer.get('village_id') is not None and int(offer['village_id']) != village['village_id']:
                    continue
                # Ignore old registrations when that village changed its game owner.
                if offer.get('player_id') is not None:
                    if int(offer['player_id']) != village['player_id']:
                        continue
                elif str(offer.get('player', '')).casefold() != village['nick'].casefold():
                    continue
                tg = int(offer.get('telegram_id') or str(key).split('_', 1)[0])
                if tg <= 0:
                    continue
                contacts.setdefault(village['player_id'], set()).add(tg)
                arena = int(offer['arena'])
                if 0 <= arena <= 20:
                    matching.setdefault(xy, set()).add(arena)
            except (KeyError, ValueError, TypeError):
                continue
        result = []
        for xy in pairs:
            v = villages.get(xy)
            if not v:
                if not strict:
                    result.append(None)
                    continue
                raise ValueError(f'Деревня ({xy[0]}|{xy[1]}) не найдена в последнем снимке мира. Ничего не сохранено.')
            if v['player_id'] <= 0 or v['tribe_id'] in (4, 5):
                if not strict:
                    result.append(None)
                    continue
                raise ValueError(f'({xy[0]}|{xy[1]}) — деревня натар/природы. Выберите деревню игрока.')
            v = dict(v)
            arenas = matching.get(xy, set())
            v['ops_arena'] = next(iter(arenas)) if len(arenas) == 1 else None
            if len(arenas) > 1:
                raise ValueError(f'У ({xy[0]}|{xy[1]}) разные арены в опер-боте. Исправьте дубли там.')
            owners = contacts.get(v['player_id'], set())
            v['ops_contact'] = next(iter(owners)) if len(owners) == 1 else None
            result.append(v)
        return result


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
    def __init__(self, path, call, clock=time.time, world=None):
        self.call, self.clock = call, clock
        self.path = Path(path)
        self.world = world or WorldData(Path(__file__).resolve().parent)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, nick TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bookings(id INTEGER PRIMARY KEY AUTOINCREMENT, x INTEGER NOT NULL, y INTEGER NOT NULL, owner INTEGER NOT NULL, name TEXT NOT NULL, created REAL NOT NULL, UNIQUE(x,y));
        CREATE TABLE IF NOT EXISTS booking_sessions(uid INTEGER PRIMARY KEY, topic INTEGER NOT NULL, created REAL NOT NULL);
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
        self.migrate_ui()

    def migrate_ui(self):
        if self.get('ui_version', 1) >= 3:
            return
        # Epoch values are already absolute: changing display must not move any wave.
        with self.db:
            self.db.execute('DELETE FROM sessions')
            self.db.execute("UPDATE plans SET phase='superseded' WHERE phase='draft'")
            for row in list(self.db.execute("SELECT id,tag FROM outbox WHERE delivered=0 AND (tag LIKE 'task:%' OR tag LIKE 'remind:%')")):
                try:
                    task_id = int(row['tag'].split(':')[1])
                except (ValueError, IndexError):
                    continue
                task = self.db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
                if task:
                    prefix = '⏰ Напоминание. Время сервера Travian.\n' if row['tag'].startswith('remind:') else ''
                    self.db.execute('UPDATE outbox SET text=?,rows=? WHERE id=?',
                                    (prefix + self.task_text(task), json.dumps(self.task_rows(task)), row['id']))
            for row in self.db.execute("SELECT DISTINCT t.owner FROM tasks t JOIN plans p ON p.id=t.plan WHERE p.phase='published'") if self.get('ui_version', 1) < 2 else []:
                self.queue(f'timezone-v2:{row[0]}', row[0],
                           'Время в боте теперь серверное Travian (Europe/London). '
                           'Моменты отправки и прихода существующих заданий не изменены. Откройте «Мои задания» для обновлённого отображения.')
            self.put('ui_version', 3)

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

    def type_rows(self, edit=None):
        suffix = ':' + str(edit) if edit else ''
        return [[button('🐎 Конка', 'choose:horse:0' + suffix), button('🎯 Катоточка', 'choose:cata:0' + suffix)],
                [button('⚔️ Оффка с катапультами', 'choose:off:0' + suffix)],
                [button('🏺 Сокровищница 10 + герой', 'choose:treasury:10' + suffix)],
                [button('🏺 Сокровищница 20 + герой', 'choose:treasury:20' + suffix)]]

    def type_menu(self, uid, edit=None):
        self.send(uid, '<b>Выберите тип точки</b>\nЗатем введите только координаты через пробел. '
                  'Можно добавить несколько деревень выбранного типа; затем выбрать другой тип.', self.type_rows(edit))

    def menu(self, uid):
        rows = self.type_rows() + [[button('📍 Мои точки', 'points'), button('📋 Мои задания', 'mine')],
                                 [button('🔄 Синхронизировать арены', 'sync'), button('📖 Инструкция', 'help')]]
        if self.admin(uid):
            rows += [[button('👥 Все точки', 'allpoints'), button('🎯 Артефакты', 'targets')],
                     [button('⚙️ Настройки', 'settings'), button('🧮 Рассчитать', 'plan')],
                     [button('📊 Текущая операция', 'operation'), button('📣 Меню в тему', 'group')]]
        self.send(uid, '<b>🏺 Координатор артефактов</b>\n'
                  'Выберите тип, затем введите координаты. Игрок и деревня определяются по снимку мира, '
                  'арена — по координатам из опер-бота. Можно добавить несколько разных типов точек.\n'
                  'Все даты и времена — серверные (Europe/London).', rows)

    def help(self, uid):
        self.send(uid, '<b>Как добавить точки</b>\n'
                  '1. Выберите тип в меню: конка, катоточка, оффка с катапультами или сокровищница 10/20 + герой.\n'
                  '2. Введите координаты: <code>74 17</code>. Несколько деревень одного типа: <code>74 17 75 18</code> '
                  'или <code>74|17 75|18</code>.\n'
                  '3. Для другого типа снова выберите кнопку. Все точки сохраняются.\n\n'
                  'Владелец и игровой ник берутся из последнего снимка мира; вручную ник вводить не нужно. '
                  'Арена синхронизируется с опер-ботом для ТОЙ ЖЕ деревни, в том числе перед расчётом и выдачей. '
                  'Арена соседней деревни того же игрока не переносится. Если данных нет, это будет показано.\n'
                  'При наличии однозначной связи с игроком в опер-боте задания направляются этому Telegram-профилю; '
                  'иначе их получает добавивший точку. Один герой учитывается на игровой аккаунт, даже если его деревни добавили разные участники.\n'
                  'Без уточнения состава/снаряжения время предварительное: скорость конки 9, катапульт 3, героя 14. '
                  'Силу пробоя и катапульты проверяет координатор. Перед отправкой сверяйте время пути в игре. '
                  'Координатор может уточнить данные командой /params. '
                  'Все часы — серверные Travian (Europe/London). /cancel отменяет текущий ввод.',
                  [[button('🏠 Меню', 'menu')]])

    def point_list(self, uid, all_points=False, page=0):
        if all_points:
            self.require_admin(uid)
        try:
            self.sync_points()
        except ValueError as error:
            self.send(uid, '⚠️ ' + esc(error) + '\nПоказаны сохранённые данные.')
        values = [p for p in self.points() if all_points or p['owner'] == uid or p.get('registered_by') == uid]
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
        arena = f'{p["arena"]} · из опер-бота' if p.get('arena_source') == 'ops' else f'{p["arena"]} · задана ранее' if p.get('arena_source') == 'manual' else 'не найдена в опер-боте'
        text = (f'<b>#{p["id"]} {esc(p["nick"])} · {KINDS[p["kind"]]}</b>\n'
                f'{esc(p.get("village", ""))} ({p["x"]}|{p["y"]}) · {"активна" if p.get("active", True) else "выключена"}\n'
                f'🏟 Арена: {arena}')
        if p['kind'] == 'treasury':
            text += f'\nСокровищница {p["treasury"]} + герой'
        if p.get('source_error'):
            text += '\n⚠️ ' + esc(p['source_error'])
        if p.get('quick'):
            text += '\nВремя предварительное: состав и снаряжение не уточнены.'
        else:
            text += f'\nСкорость {p["speed"]} · сила {p["power"]:,} · катапульт {p["cats"]}'
        return text

    def enrich_point(self, point, source):
        point = dict(point)
        point.setdefault('registered_by', point['owner'])
        point.update({k: v for k, v in source.items() if not k.startswith('ops_')})
        if source['ops_arena'] is not None:
            point.update(arena=source['ops_arena'], arena_source='ops')
        elif point.get('arena_source') == 'ops':
            point.update(arena=0, arena_source='unknown')
        elif not point.get('arena_source'):
            point['arena_source'] = 'unknown' if point.get('quick') else 'manual'
        if source['ops_contact']:
            point.update(owner=source['ops_contact'], contact_source='ops')
        else:
            point.setdefault('contact_source', 'registered')
        return point

    def sync_points(self):
        if self.db.execute("SELECT 1 FROM plans WHERE phase='published'").fetchone():
            return 0  # Published departures are frozen; refresh before the next plan.
        points = self.points()
        if not points:
            return 0
        sources = self.world.resolve([(p['x'], p['y']) for p in points], strict=False)
        changes = []
        for p, source in zip(points, sources):
            if source is None:
                current = dict(p, active=False, source_error='Деревня не найдена среди деревень игроков в текущем снимке мира.')
            elif ((p.get('player_id') and p['player_id'] != source['player_id']) or
                  (p.get('village_id') and p['village_id'] != source['village_id'])):
                current = dict(p, active=False, source_error='Владелец деревни изменился. Добавьте точку заново для подтверждения её возможностей.')
            else:
                current = self.enrich_point(p, source)
            if current != p:
                changes.append(current)
        if changes:
            with self.db:
                for p in changes:
                    self.db.execute('UPDATE points SET owner=?,data=? WHERE id=?', (p['owner'], json.dumps(p), p['id']))
                self.changed()
        return len(changes)

    def select_type(self, uid, kind, level=0, edit=None):
        self.mutable()
        if kind not in KINDS or (kind == 'treasury' and level not in (10, 20)):
            raise ValueError('Выберите тип кнопкой в меню.')
        self.session(uid, {'mode': 'coordinates', 'kind': kind, 'treasury': level, 'edit': edit})
        label = KINDS[kind] + (f' {level} + герой' if kind == 'treasury' else '')
        self.send(uid, f'<b>{label}</b>\nВведите координаты через пробел: <code>74 17</code>.\n'
                  'Несколько деревень: <code>74 17 75 18</code> или <code>74|17 75|18</code>. '
                  'Игрок определится автоматически, арена загрузится из опер-бота.', [[button('⬅️ Другой тип', 'add')]])

    def register_entries(self, uid, entries, edit=None):
        self.mutable()
        if edit and len(entries) != 1:
            raise ValueError('Для изменения одной точки введите одну пару координат.')
        sources = self.world.resolve([(p['x'], p['y']) for p in entries])
        known = self.points()
        old = next((p for p in known if p['id'] == edit), None) if edit else None
        if edit and (not old or not self.can_edit(uid, old)):
            raise ValueError('Точка недоступна.')
        saved = []
        # Resolve all villages and permissions before the first database write.
        for entry, source in zip(entries, sources):
            same = [p for p in known if (p['x'], p['y']) == (entry['x'], entry['y'])]
            for previous in same:
                if previous.get('player_id') not in (None, source['player_id']) and not self.can_edit(uid, previous):
                    raise ValueError('Деревня зарегистрирована с другим владельцем. Обратитесь к координатору.')
                if not self.can_edit(uid, previous):
                    raise ValueError('Одна из деревень уже зарегистрирована другим участником. Ничего не сохранено.')
        with self.db:
            for entry, source in zip(entries, sources):
                previous = next((p for p in known if p['x'] == entry['x'] and p['y'] == entry['y'] and p['kind'] == entry['kind']), None)
                if (previous and previous.get('player_id') in (None, source['player_id']) and
                        previous.get('village_id') in (None, source['village_id'])):
                    point = dict(previous)
                    point.update({k: v for k, v in entry.items() if k != 'treasury' or entry['kind'] == 'treasury'}, active=True)
                    point.pop('source_error', None)
                else:
                    point = dict(entry, owner=source['ops_contact'] or (old['owner'] if old else uid),
                                 nick=source['nick'], arena=0,
                                 speed={'horse': 9, 'cata': 3, 'off': 3, 'treasury': 14}[entry['kind']],
                                 power=0, cats=0, hero=entry['kind'] == 'treasury', boots=0,
                                 multiplier=1, ready=0, active=True, quick=True)
                point.setdefault('registered_by', uid)
                point = self.enrich_point(point, source)
                ident = edit or (previous['id'] if previous else None)
                if ident:
                    self.db.execute('UPDATE points SET owner=?,data=? WHERE id=?', (point['owner'], json.dumps(point), ident))
                else:
                    ident = self.db.execute('INSERT INTO points(owner,data) VALUES(?,?)', (point['owner'], json.dumps(point))).lastrowid
                point['id'] = ident
                known = [p for p in known if p['id'] != ident] + [point]
                saved.append(point)
            self.db.execute('DELETE FROM sessions WHERE uid=?', (uid,))
            self.changed()
            self.record(uid, 'registration ' + ','.join(str(p['id']) for p in saved))
        self.send(uid, '✅ Сохранено:\n' + '\n\n'.join(self.point_text(p) for p in saved),
                  [[button('➕ Добавить другой тип', 'add'), button('📍 Мои точки', 'points')]])

    def can_edit(self, uid, point):
        return self.admin(uid) or uid in (point['owner'], point.get('registered_by'))

    def quick_register(self, uid, text, nickname=None, edit=None):
        # Compatibility for previously accepted complete type/coordinate messages.
        self.register_entries(uid, parse_points(text), edit)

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
        self.sync_points()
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
        if any(w.get('provisional') for c in result['choices'] for w in c['waves']):
            text += ('\n⚠️ Предварительный план: найденные арены взяты из опер-бота; без данных применяется арена 0. '
                     'скорость конки 9, катапульт 3, героя 14. Сила пробоя и число катапульт не подтверждены. '
                     'Координатор проверяет достаточность войск, игроки сверяют время пути в игре.\n')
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
        if w.get('provisional'):
            text += '⚠️ Время предварительное по типу и координатам. Сила пробоя и наличие нужных катапульт проверяются координатором.\n'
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
        self.sync_points()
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

    def booking_send(self, topic, text, rows=None, force=False):
        payload=dict(chat_id=GROUP,text=text,parse_mode='HTML')
        if topic:payload['message_thread_id']=topic
        if force:payload['reply_markup']={'force_reply':True,'selective':True}
        elif rows:payload['reply_markup']={'inline_keyboard':rows}
        return self.call('sendMessage',**payload)

    def booking_menu(self, topic, uid, page=0, deleting=False):
        records=list(self.db.execute('SELECT * FROM bookings ORDER BY id'))
        if deleting:records=[r for r in records if r['owner']==uid or self.admin(uid)]
        pages=max(1,(len(records)+9)//10);page=max(0,min(page,pages-1));rows=[]
        lines=['<b>🏺 Бронь координат артефактов</b>','Ввод: X Y через пробел, например <code>25 38</code>. Несколько пар — с новой строки.',f'Всего: {len(records)} · Страница {page+1}/{pages}']
        for r in records[page*10:(page+1)*10]:
            lines.append(f'<code>{r["x"]}/{r["y"]}</code> — <a href="tg://user?id={r["owner"]}">{esc(r["name"])}</a>')
            if deleting:rows.append([button(f'🗑 {r["x"]}/{r["y"]}',f'bookdel:{r["id"]}')])
        if not records:lines.append('Броней пока нет.' if not deleting else 'Нет доступных для удаления броней.')
        action='bookremove' if deleting else 'booklist'
        nav=[]
        if page:nav.append(button('⬅️',f'{action}:{page-1}'))
        if page+1<pages:nav.append(button('➡️',f'{action}:{page+1}'))
        if nav:rows.append(nav)
        rows.extend([[button('➕ Забронировать координаты','bookadd')],
                     [button('📋 Все брони','booklist:0'),button('🗑 Удалить бронь','bookremove:0')],
                     [{'text':'📍 Регистрация и задания','url':f'https://t.me/{USERNAME}?start=register'}]])
        self.booking_send(topic,'\n'.join(lines),rows)

    def booking_handle(self, uid, sender, msg, cb=None):
        topic=msg.get('message_thread_id',0)
        text=msg.get('text','').strip()
        parts=text.split(maxsplit=1);command=parts[0].split('@') if text.startswith('/') else []
        action=(cb or {}).get('data','')
        if cb and not action.startswith('art:book'):return
        if command and len(command)>1 and command[1].lower()!=USERNAME:return
        if not cb and command and command[0] not in ('/start','/art','/book','/cancel'):return
        session=self.db.execute('SELECT * FROM booking_sessions WHERE uid=?',(uid,)).fetchone()
        if not cb and not command and (not session or session['topic']!=topic or self.clock()-session['created']>1800):return
        if cb:self.call('answerCallbackQuery',callback_query_id=cb['id'])
        display_name=('@'+str(sender['username'])) if sender.get('username') else str(sender.get('first_name') or uid)
        with self.db:self.db.execute('UPDATE bookings SET name=? WHERE owner=?',(display_name[:80],uid))
        try:
            if cb:
                action=action[4:];bits=action.split(':')
                if bits[0] in ('booklist','bookremove'):
                    self.booking_menu(topic,uid,int(bits[1]) if len(bits)>1 else 0,bits[0]=='bookremove');return
                if action=='bookadd':
                    with self.db:self.db.execute('INSERT OR REPLACE INTO booking_sessions VALUES(?,?,?)',(uid,topic,self.clock()))
                    self.booking_send(topic,f'<a href="tg://user?id={uid}">{esc(display_name)}</a>, введите координаты артефактов, например:\n<code>25 38\n-12 9</code>\nФормат: X Y, два числа через пробел. Каждую следующую пару вводите с новой строки. Проверки деревни по карте нет. /cancel — отмена.',force=True);return
                if bits[0]=='bookdel':
                    row=self.db.execute('SELECT * FROM bookings WHERE id=?',(int(bits[1]),)).fetchone()
                    if not row:raise ValueError('Эта бронь уже удалена.')
                    if row['owner']!=uid and not self.admin(uid):raise ValueError('Можно удалить только свою бронь.')
                    with self.db:
                        self.db.execute('DELETE FROM bookings WHERE id=?',(row['id'],));self.record(uid,f'booking delete {row["x"]}/{row["y"]}')
                    self.booking_send(topic,f'✅ Бронь {row["x"]}/{row["y"]} удалена.');self.booking_menu(topic,uid);return
                return
            if command and command[0] in ('/start','/art','/cancel'):
                with self.db:self.db.execute('DELETE FROM booking_sessions WHERE uid=?',(uid,))
                self.booking_menu(topic,uid);return
            if command and command[0]=='/book':
                if len(parts)<2:raise ValueError('Пример: /book 25 38 -12 9')
                text=parts[1]
            pairs=coordinate_list(text);name=display_name[:80]
            with self.db:
                existing={(r['x'],r['y']):r for r in self.db.execute('SELECT * FROM bookings')}
                conflicts=[existing[p] for p in pairs if p in existing and existing[p]['owner']!=uid]
                if conflicts:raise ValueError('Ничего не добавлено. Уже заняты: '+', '.join(f'{r["x"]}/{r["y"]} — {r["name"]}' for r in conflicts[:10]))
                for x,y in pairs:self.db.execute('INSERT OR IGNORE INTO bookings(x,y,owner,name,created) VALUES(?,?,?,?,?)',(x,y,uid,name,self.clock()))
                self.db.execute('DELETE FROM booking_sessions WHERE uid=?',(uid,));self.record(uid,'booking add '+str(pairs))
            self.booking_send(topic,'✅ Забронировано: '+', '.join(f'{x}/{y}' for x,y in pairs));self.booking_menu(topic,uid)
        except ValueError as error:self.booking_send(topic,esc(error))

    def group_menu(self):
        self.send(GROUP, '<b>🏺 Координатор артефактов</b>\n'
                  'Зарегистрируйте катоточки, оффки, конки и сокровищницы заранее. '
                  'Регистрация и задания — в личных сообщениях бота. Время в планах — серверное.',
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
            if chat.get('id') != GROUP:return
            self.booking_handle(uid,sender,msg,cb)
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
                self.message(uid, msg.get('text', '').strip(), sender.get('first_name'))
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
            self.send(uid, 'Игровой ник теперь определяется автоматически по координатам деревни.')
            self.type_menu(uid)
        elif action == 'add':
            self.mutable()
            self.clear_session(uid)
            self.type_menu(uid)
        elif action == 'choose':
            self.select_type(uid, parts[1], int(parts[2]), int(parts[3]) if len(parts) > 3 else None)
        elif action in ('kind', 'input'):
            self.type_menu(uid)
        elif action == 'sync':
            self.clear_session(uid)
            if self.db.execute("SELECT 1 FROM plans WHERE phase='published'").fetchone():
                self.send(uid, 'План уже выдан: его времена зафиксированы. Арены синхронизируются перед расчётом следующей операции.')
                return
            count = self.sync_points()
            self.send(uid, f'Синхронизация завершена. Обновлено точек: {count}.')
            self.point_list(uid)
        elif action in ('toggle', 'edit'):
            self.mutable()
            p = next((p for p in self.points() if p['id'] == int(parts[1])), None)
            if not p or not self.can_edit(uid, p):
                raise ValueError('Точка недоступна.')
            if action == 'edit':
                self.type_menu(uid, edit=p['id'])
            else:
                if p.get('source_error'):
                    raise ValueError('Добавьте точку заново: сначала нужно подтвердить смену владельца.')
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
                'release': 'Введите объявленное время появления артефактов: ДД.ММ.ГГГГ ЧЧ:ММ:СС (серверное время).',
                'import': 'Вставьте цели, по одной в строке:\n<code>(25|38); малый; обучение; 1\n(42|17); большой; диета; 2\n(12|9); уникальный; скорость; 1</code>\n'
                          'Приоритет: 1 — главный, 2 — обычный, 3 — по возможности. '
                          'Можно добавить пятое поле: крайнее время захвата ДД.ММ.ГГГГ ЧЧ:ММ:СС (серверное время). '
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

    def message(self, uid, text, nickname=None):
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
        if cmd == '/params':
            self.require_admin(uid)
            self.mutable()
            args = text.split()
            if len(args) not in (6, 8):
                raise ValueError('/params ID АРЕНА СКОРОСТЬ СИЛА КАТАПУЛЬТЫ [ГЕРОЙ_0_1 САПОГИ_0_0.25_0.5_0.75]. Необязательно: уточняет точку без пошаговой анкеты.')
            try:
                ident, arena = int(args[1]), int(args[2])
                speed, power, cats = float(args[3]), int(args[4]), int(args[5])
                point = next((p for p in self.points() if p['id'] == ident), None)
                if not point:
                    raise ValueError('Точка не найдена.')
                point.update(arena=arena, arena_source='manual', speed=speed, power=power, cats=cats, quick=False)
                if len(args) == 8:
                    if args[6] not in ('0', '1'):
                        raise ValueError('Герой: 0 или 1.')
                    point.update(hero=args[6] == '1', boots=float(args[7]))
                validate_point(point)
            except (ValueError, OverflowError) as error:
                raise ValueError('Не удалось уточнить точку: ' + str(error)) from None
            with self.db:
                self.db.execute('UPDATE points SET data=? WHERE id=?', (json.dumps(point), ident))
                self.changed()
                self.record(uid, f'point parameters {ident}')
            self.send(uid, 'Параметры уточнены.\n' + self.point_text(point))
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
            self.type_menu(uid)
            return
        mode = s['mode']
        if mode == 'coordinates':
            entries = [dict(kind=s['kind'], treasury=s['treasury'], x=x, y=y) for x, y in coordinate_list(text)]
            self.register_entries(uid, entries, s.get('edit'))
            return
        if mode in ('nick', 'quick', 'point'):
            self.clear_session(uid)
            self.type_menu(uid)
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
            dest = backup / ('coordinator-' + datetime.fromtimestamp(now, SERVER_TZ).strftime('%Y%m%d') + '.sqlite')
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
                                   {'command': 'book', 'description': 'Бронь координат: /book 25 38 -12 9'},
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

