import html
import os

import requests
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import defence_bot as bot
from travian_bot import parse_map_data, SERVER_URL

SNAPSHOT_DIR = Path("data/snapshots")
STATE_FILE = bot.DATA_DIR / "state.json"
SERVER_TZ = ZoneInfo("Europe/London")
DEFENCE_WORKER_URL = os.environ.get("DEFENCE_WORKER_URL", "http://127.0.0.1:18788").rstrip("/")
# The Russian VPS may not have reliable direct HTTPS access to Cloudflare.
# Reuse the already configured Telegram HTTPS proxy for Worker traffic unless
# a dedicated DEFENCE_WORKER_PROXY_URL is provided.
DEFENCE_WORKER_PROXY_URL = os.environ.get("DEFENCE_WORKER_PROXY_URL") or os.environ.get("TELEGRAM_PROXY_URL")
DEFENCE_WORKER_PROXIES = {"https": DEFENCE_WORKER_PROXY_URL} if DEFENCE_WORKER_PROXY_URL else None
if DEFENCE_WORKER_URL == "http://127.0.0.1:18788":
    DEFENCE_WORKER_PROXIES = {"http": "", "https": ""}
_snapshot_cache_path = None
_snapshot_cache = None

_original_process_text = bot.process_text
_original_callback_query = bot.callback_query


def delegated_accounts(data, actor_id):
    if not isinstance(data, dict):
        return []
    return [(str(key), value) for key, value in data.items() if isinstance(value, dict)
            and str(key) != str(actor_id) and str(actor_id) in {str(x) for x in value.get("substitutes", [])}]


def defence_source_player(data, actor, actor_id, request_id):
    context = actor.get("defence_send_account") or {}
    if not context:
        return actor
    if str(context.get("request_id")) != str(request_id):
        return None
    return next((value for key, value in delegated_accounts(data, actor_id) if key == str(context.get("owner_id"))), None)


def pledge_identity(actor, source, user):
    context = actor.get("defence_send_account") or {}
    owner_id = int(context.get("owner_id") or user["id"])
    result = {"telegram_id": owner_id, "username": source.get("username", user.get("username", "")),
              "first_name": bot.telegram_member_tag(owner_id) or source.get("first_name", user.get("first_name", ""))}
    if owner_id != int(user["id"]):
        result.update({"recorded_by_telegram_id": int(user["id"]), "recorded_by_username": user.get("username", ""),
                       "recorded_by_name": bot.telegram_member_tag(user["id"]) or user.get("first_name", ""),
                       "reminder_telegram_id": int(user["id"])})
    return result


def pledge_account_text(contribution):
    if not contribution.get("recorded_by_telegram_id"):
        return ""
    owner = html.escape(str(contribution.get("first_name") or contribution["telegram_id"]))
    actor = html.escape(str(contribution.get("recorded_by_name") or contribution["recorded_by_telegram_id"]))
    return (bot.tr('\n👤 Войска: <a href="tg://user?id=') + f'{int(contribution['telegram_id'])}' + '">' + f'{owner}' + bot.tr('</a> · записал <a href="tg://user?id=') + f'{int(contribution['recorded_by_telegram_id'])}' + '">' + f'{actor}' + '</a>\n')


def schedule_defence_reminders(req, contribution):
    """Queue exact private reminders without any permanent GitHub cron."""
    token = os.environ.get("DEFENCE_TELEGRAM_TOKEN")
    if not token:
        print("Reminder scheduling skipped: DEFENCE_TELEGRAM_TOKEN is missing", flush=True)
        return False

    players = bot.players()
    player = players.get(str(contribution.get("reminder_telegram_id") or contribution.get("telegram_id"))) or {}
    private_chat_id = player.get("private_chat_id")
    if not private_chat_id or not player.get("private_notifications", True):
        print("Reminder scheduling skipped: private notifications are unavailable", flush=True)
        return False

    reminders = []
    for item in contribution.get("plan", []):
        reminder_at = item.get("reminder_at")
        if not reminder_at or item.get("reminder_sent"):
            continue
        reminders.append({
            "request_id": req.get("id"),
            "language": "en" if player.get("telegram_language")=="en" else "ru",
            "telegram_id": contribution.get("reminder_telegram_id") or contribution.get("telegram_id"),
            "private_chat_id": int(private_chat_id),
            "village": item.get("village"),
            "def_points": int(item.get("def_points", 0) or 0),
            "speed_mode": item.get("speed_mode", "normal"),
            "reminder_at": reminder_at,
            "reminder_at_ms": item.get("reminder_at_ms"),
            "deadline_at_ms": item.get("deadline_at_ms"),
            "deadline_at": item.get("deadline_at"),
            "deadline": item.get("deadline"),
            "target_x": req.get("target_x"),
            "target_y": req.get("target_y"),
            "attack_time": req.get("attack_time"),
            "attack_time_display": req.get("attack_time_display"),
        })

    if not reminders:
        return True

    try:
        response = requests.post(
            f"{DEFENCE_WORKER_URL}/schedule-reminders",
            json={"reminders": reminders},
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
            proxies=DEFENCE_WORKER_PROXIES,
        )
        response.raise_for_status()
        print(
            f"Queued {len(reminders)} defence reminder(s) for request #{req.get('id')}",
            flush=True,
        )
        return True
    except Exception as exc:
        # The contribution itself must remain saved even if reminder scheduling
        # temporarily fails.
        print(f"Reminder scheduling failed: {exc}", flush=True)
        return False


def load_state():
    return bot.load_json(STATE_FILE, {})


def save_state(state):
    """Save centre metadata locally; the GitHub session flushes it once at exit."""
    bot.save_json(STATE_FILE, state)


def request_menu():
    return bot.kb([
        [{"text": bot.tr('➕ Запросить деф'), "callback_data": "request_def"}],
        [{"text": bot.tr('🛡 Отправить деф'), "callback_data": "send_def"}],
        [{"text": bot.tr('✏️ Изменить нужный деф'), "callback_data": "required_def_menu"}],
        [{"text": bot.tr('🗑 Удалить заявку'), "callback_data": "delete_request_menu"}],
        [{"text": bot.tr('⚙️ Мои настройки'), "callback_data": "settings"}],
        [{"text": bot.tr('📖 Инструкция'), "callback_data": "def_guide"}],
        [{"text": "🌐 Язык / Language", "callback_data": "def_language:menu"}],
    ])


def latest_snapshot():
    global _snapshot_cache_path, _snapshot_cache
    # Snapshot files live under data/snapshots/YYYY/MM. Sort by the date
    # encoded in the filename, with the full path as a deterministic fallback.
    paths = sorted(
        SNAPSHOT_DIR.rglob("map_*.sql"),
        key=lambda p: (p.stem.removeprefix("map_"), str(p)),
        reverse=True,
    )
    if not paths:
        return None, None
    path = paths[0]
    if _snapshot_cache_path == path and _snapshot_cache is not None:
        return path, _snapshot_cache
    try:
        raw = path.read_text(encoding="utf-8")
        villages, _ = parse_map_data(raw)
    except Exception as exc:
        print(f"Defence snapshot parse error: {exc}", flush=True)
        return path, None
    _snapshot_cache_path = path
    _snapshot_cache = villages
    return path, villages


RACE_BY_TRIBE = {1: "roman", 2: "teuton", 3: "gaul"}

def race_from_village(village):
    try:
        return RACE_BY_TRIBE.get(int(village.get("tribe_id")))
    except (TypeError, ValueError):
        return None

def sync_player_race(player):
    _, villages = latest_snapshot()
    if villages is None:
        return player.get("race")
    for owned in player.get("villages", []):
        parts = str(owned.get("coordinates", "")).split()
        if len(parts) != 2:
            continue
        try:
            x, y = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        for village in villages.values():
            try:
                if int(village.get("x")) == x and int(village.get("y")) == y:
                    race = race_from_village(village)
                    if race:
                        player["race"] = race
                        return race
            except (TypeError, ValueError):
                continue
    return player.get("race")


def find_target(coords):
    parts = coords.split()
    x, y = int(parts[0]), int(parts[1])
    path, villages = latest_snapshot()
    if villages is None:
        return None, path
    for village in villages.values():
        try:
            if int(village.get("x")) == x and int(village.get("y")) == y:
                return village, path
        except (TypeError, ValueError):
            continue
    return None, path


def localize_game_datetime(value):
    # Reject non-existent/repeated wall times instead of silently guessing an hour.
    candidates = {}
    for fold in (0, 1):
        aware = value.replace(tzinfo=SERVER_TZ, fold=fold)
        back = datetime.fromtimestamp(aware.timestamp(), SERVER_TZ)
        if back.replace(tzinfo=None) == value:
            candidates[aware.timestamp()] = aware
    if len(candidates) != 1:
        raise ValueError(bot.tr('Время атаки попадает на перевод часов Travian: укажите однозначное время.'))
    return next(iter(candidates.values()))


def shift_game_seconds(value, seconds):
    return datetime.fromtimestamp(value.timestamp() + seconds, SERVER_TZ)


def game_seconds_between(later, earlier):
    return later.timestamp() - earlier.timestamp()


def parse_attack_time(text):
    try:
        return localize_game_datetime(datetime.strptime(text, "%d.%m.%Y %H:%M:%S"))
    except ValueError:
        return None


def parse_attack_clock(text):
    try:
        return datetime.strptime(text, "%H:%M:%S").time()
    except ValueError:
        return None


def village_link(x, y):
    url = f"{SERVER_URL}/karte.php?x={x}&y={y}"
    return f'<a href="{html.escape(url, quote=True)}">{x} {y}</a>'


def map_distance(x1, y1, x2, y2):
    size = int(bot.settings().get("map_size", 401) or 401)
    dx = min(abs(int(x2) - int(x1)), size - abs(int(x2) - int(x1)))
    dy = min(abs(int(y2) - int(y1)), size - abs(int(y2) - int(y1)))
    return (dx * dx + dy * dy) ** 0.5


def format_duration(seconds):
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return (f'{hours}' + bot.tr('ч ') + f'{minutes:02d}' + bot.tr('м'))
    if minutes:
        return (f'{minutes}' + bot.tr('м ') + f'{secs:02d}' + bot.tr('с'))
    return (f'{secs}' + bot.tr('с'))


def travel_seconds(distance, unit_speed, village, with_hero=False, standard_bonus=None, boots_bonus=None):
    cfg = bot.settings()
    world_speed = float(cfg.get("world_speed_multiplier", 1.0) or 1.0)
    arena = int(village.get("arena", 0) or 0)
    hero = village.get("hero", {}) or {}

    base_speed = float(unit_speed) * world_speed
    if with_hero and hero.get("present"):
        standard = float(standard_bonus if standard_bonus is not None else hero.get("standard_bonus", 0) or 0)
        boots = float(boots_bonus if boots_bonus is not None else hero.get("boots_bonus", 0) or 0)
    else:
        standard = 0.0
        boots = 0.0

    after20_bonus = (arena * 0.20) + boots
    first_leg = min(distance, 20.0)
    seconds = first_leg * 3600.0 / (base_speed * (1.0 + standard))
    if distance > 20:
        second_leg = distance - 20.0
        seconds += second_leg * 3600.0 / (
            base_speed * (1.0 + standard) * (1.0 + after20_bonus)
        )
    return seconds


def hero_gear_options(player, village, distance, unit_speed):
    """Outbound hero gear combinations from the saved inventory."""
    if not (village.get("hero") or {}).get("present"):
        return []
    inv = bot.hero_inventory(player)
    standards = [0] + list(inv.get("standards", []))
    boots_values = [0] + list(inv.get("boots", []))
    best_map = max(inv.get("maps", []) or [0])
    options = []
    seen = set()
    for std in standards:
        for boots in boots_values:
            seconds = travel_seconds(
                distance, unit_speed, village, with_hero=True,
                standard_bonus=std / 100.0, boots_bonus=boots / 100.0,
            )
            # Equal travel times do not need duplicate buttons. Prefer the
            # strongest boots and, without a standard, the best return map.
            rounded = int(round(seconds))
            label_parts = [bot.tr('🦸 Герой')]
            if std:
                label_parts.append(f"🚩 +{std}%")
            elif best_map:
                label_parts.append(f"🗺 +{best_map}%")
            if boots:
                label_parts.append(f"🥾 +{boots}%")
            item = {
                "seconds": seconds,
                "standard": std,
                "boots": boots,
                "map": best_map if std == 0 else 0,
                "label": " · ".join(label_parts),
            }
            old = next((x for x in options if x["_rounded"] == rounded and x["standard"] == std), None)
            if old is not None:
                if boots > old["boots"]:
                    options.remove(old)
                else:
                    continue
            item["_rounded"] = rounded
            options.append(item)
    for item in options:
        item.pop("_rounded", None)
    return options


CAVALRY_UNITS = {
    "druidrider", "haeduan", "theutates_thunder",
    "equites_legati", "equites_imperatoris", "equites_caesaris",
    "paladin", "teutonic_knight",
}


TROOP_SLOTS = {
    "gaul": {
        "phalanx": 1, "swordsman": 2, "pathfinder": 3,
        "theutates_thunder": 4, "druidrider": 5, "haeduan": 6,
    },
    "teuton": {
        "clubswinger": 1, "spearman": 2, "axeman": 3,
        "scout": 4, "paladin": 5, "teutonic_knight": 6,
    },
    "roman": {
        "legionnaire": 1, "praetorian": 2, "imperian": 3,
        "equites_legati": 4, "equites_imperatoris": 5, "equites_caesaris": 6,
    },
}


def unit_value(unit_key):
    return 2 if unit_key in CAVALRY_UNITS else 1


def request_datetime(req):
    try:
        return localize_game_datetime(datetime.strptime(req["attack_time"], "%Y-%m-%d %H:%M:%S"))
    except (KeyError, TypeError, ValueError):
        return None


def source_village_units(player, village, req):
    target_x, target_y = int(req["target_x"]), int(req["target_y"])
    parts = str(village.get("coordinates", "")).split()
    if len(parts) != 2:
        return []
    try:
        source_x, source_y = int(parts[0]), int(parts[1])
    except ValueError:
        return []

    distance = map_distance(source_x, source_y, target_x, target_y)
    units = bot.settings().get("units", {})
    result = []
    for unit_key in bot.allowed_units(player):
        amount = int(village.get("troops", {}).get(unit_key, 0) or 0)
        if amount <= 0:
            continue
        unit = units.get(unit_key) or {}
        speed = float(unit.get("speed", 0) or 0)
        if speed <= 0:
            continue

        no_hero_seconds = travel_seconds(distance, speed, village, with_hero=False)
        gear = hero_gear_options(player, village, distance, speed)
        hero_seconds = min((x["seconds"] for x in gear), default=None)
        result.append({
            "key": unit_key,
            "name": unit.get("name", unit_key),
            "amount": amount,
            "speed": speed,
            "distance": distance,
            "no_hero_seconds": no_hero_seconds,
            "hero_seconds": hero_seconds,
            "value": unit_value(unit_key),
        })
    return result


def source_village_status(player, village, req):
    attack = request_datetime(req)
    if attack is None:
        return "⚪", bot.tr('нет времени')
    units = source_village_units(player, village, req)
    if not units:
        return "⚪", bot.tr('нет указанных войск')

    now = datetime.now(SERVER_TZ)
    remaining = game_seconds_between(attack, now)
    best = None

    for item in units:
        for with_hero, seconds in ((False, item["no_hero_seconds"]), (True, item["hero_seconds"])):
            if seconds is None:
                continue
            if best is None or seconds < best["seconds"]:
                best = {
                    "seconds": seconds,
                    "name": item["name"],
                    "with_hero": with_hero,
                    "arrival": shift_game_seconds(now, seconds),
                }

    if best is None:
        return "⚪", bot.tr('нет доступных войск')

    if best["seconds"] <= remaining:
        hero_text = bot.tr(' +герой') if best["with_hero"] else ""
        return "🟢", f"{best['name']}{hero_text} • {best['arrival'].strftime('%H:%M:%S')}"
    return "🔴", (bot.tr('ближайшее: ') + f'{best['name']}' + ' • ' + f'{format_duration(best['seconds'])}')


def request_remaining(req):
    return max(0, int(req.get("required_def", 0) or 0) - int(req.get("collected_def", 0) or 0))


def request_closed(req):
    return request_remaining(req) <= 0


def best_source_options(player, req):
    attack = request_datetime(req)
    if attack is None:
        return []
    now = datetime.now(SERVER_TZ)
    options = []
    for idx, village in enumerate(player.get("villages", [])):
        eligible = []
        for item in source_village_units(player, village, req):
            variants = [(False, item["no_hero_seconds"])]
            if item["hero_seconds"] is not None:
                variants.append((True, item["hero_seconds"]))
            for with_hero, seconds in variants:
                arrival = shift_game_seconds(now, seconds)
                if arrival.timestamp() <= attack.timestamp():
                    eligible.append({
                        "idx": idx,
                        "village": village,
                        "unit_key": item["key"],
                        "name": item["name"],
                        "amount": item["amount"],
                        "value": item["value"],
                        "arrival": arrival,
                        "seconds": seconds,
                        "with_hero": with_hero,
                        "max_def": item["amount"] * item["value"],
                    })
        if eligible:
            options.append(sorted(
                eligible,
                key=lambda x: (x["max_def"], -x["seconds"]),
                reverse=True,
            )[0])
    return sorted(options, key=lambda x: (x["seconds"], -x["max_def"]))


def village_send_options(player, req):
    """Available timing variants. The no-hero option is always considered."""
    attack = request_datetime(req)
    if attack is None:
        return []
    now = datetime.now(SERVER_TZ)
    remaining = game_seconds_between(attack, now)
    if remaining <= 0:
        return []

    result = []
    for idx, village in enumerate(player.get("villages", [])):
        units = source_village_units(player, village, req)
        if not units:
            continue
        variants = []

        # Always offer a no-hero route when the registered troops can arrive.
        normal_units = [x for x in units if x["no_hero_seconds"] <= remaining]
        if normal_units:
            seconds = max(x["no_hero_seconds"] for x in normal_units)
            variants.append({
                "key": "normal", "label": bot.tr('⚡ Без героя'), "seconds": seconds,
                "deadline": shift_game_seconds(attack, -seconds), "arrival": attack,
                "max_def": sum(int(x["amount"]) * int(x["value"]) for x in normal_units),
                "with_hero": False,
            })

        # Build useful hero+inventory combinations. A combination must work for
        # every registered unit included in that variant; the slowest governs.
        if (village.get("hero") or {}).get("present"):
            inv = bot.hero_inventory(player)
            standards = [0] + list(inv.get("standards", []))
            boots_values = [0] + list(inv.get("boots", []))
            best_map = max(inv.get("maps", []) or [0])
            candidates = []
            for std in standards:
                for boots in boots_values:
                    eligible = []
                    for item in units:
                        seconds = travel_seconds(
                            item["distance"], item["speed"], village, with_hero=True,
                            standard_bonus=std / 100.0, boots_bonus=boots / 100.0,
                        )
                        if seconds <= remaining:
                            eligible.append((item, seconds))
                    if not eligible:
                        continue
                    seconds = max(x[1] for x in eligible)
                    label = bot.tr('🦸 Герой')
                    if std:
                        label += f" · 🚩 +{std}%"
                    elif best_map:
                        label += f" · 🗺 +{best_map}%"
                    if boots:
                        label += f" · 🥾 +{boots}%"
                    candidates.append({
                        "key": f"h{std}b{boots}m{best_map if std == 0 else 0}",
                        "label": label,
                        "seconds": seconds,
                        "deadline": shift_game_seconds(attack, -seconds),
                        "arrival": attack,
                        "max_def": sum(int(x[0]["amount"]) * int(x[0]["value"]) for x in eligible),
                        "with_hero": True,
                        "standard": std, "boots": boots, "map": best_map if std == 0 else 0,
                    })

            # Remove combinations that produce the same deadline/max capacity.
            unique = {}
            for item in candidates:
                sig = (int(round(item["seconds"])), int(item["max_def"]))
                current = unique.get(sig)
                score = (item.get("standard", 0), item.get("boots", 0), item.get("map", 0))
                if current is None or score > (
                    current.get("standard", 0), current.get("boots", 0), current.get("map", 0)
                ):
                    unique[sig] = item
            variants.extend(sorted(unique.values(), key=lambda x: x["deadline"]))

        # Slowing tools remain separate no-hero timing variants.
        for key, label, speed in (
            ("ram", bot.tr('🐏 + 1 таран'), 4.0),
            ("catapult", bot.tr('🪨 + 1 катапульта'), 3.0),
        ):
            eligible = []
            for item in units:
                seconds = travel_seconds(item["distance"], min(float(item["speed"]), speed), village, with_hero=False)
                if seconds <= remaining:
                    eligible.append((item, seconds))
            if eligible:
                seconds = max(x[1] for x in eligible)
                variants.append({
                    "key": key, "label": label, "seconds": seconds,
                    "deadline": shift_game_seconds(attack, -seconds), "arrival": attack,
                    "max_def": sum(int(x[0]["amount"]) * int(x[0]["value"]) for x in eligible),
                    "with_hero": False,
                })

        if variants:
            result.append({
                "idx": idx, "village": village, "units": units,
                "max_def": max(int(v["max_def"]) for v in variants), "variants": variants,
            })
    return result


def send_village_keyboard(player, req, exclude=None):
    exclude = set(exclude or [])
    rows = []
    for item in village_send_options(player, req):
        if item["idx"] in exclude:
            continue
        rows.append([{
            "text": ('🏘 ' + f'{item['village'].get('coordinates', '?')}' + bot.tr(' — до ') + f'{item['max_def']}'),
            "callback_data": f"send_village:{req['id']}:{item['idx']}",
        }])
    rows.insert(0, [{"text": bot.tr('⚡ Быстрая отправка'), "callback_data": f"send_untimed:{req['id']}"}])
    rows.append([{"text": bot.tr('⬅️ К заявке'), "callback_data": f"send_req:{req['id']}"}])
    return bot.kb(rows)


def speed_variant_keyboard(req_id, village_idx, variants):
    rows = []
    for item in variants:
        rows.append([{
            "text": f"{item['label']} — {item['deadline'].strftime('%H:%M:%S')}",
            "callback_data": f"send_speed:{req_id}:{village_idx}:{item['key']}",
        }])
    rows.append([{"text": bot.tr('❌ Отмена'), "callback_data": f"send_req:{req_id}"}])
    return bot.kb(rows)


def draft_summary(state, req=None):
    lines = [bot.tr('<b>🛡 ПЛАН ОТПРАВКИ</b>'), ""]
    if req is not None:
        lines.extend([
            (bot.tr('🎯 Цель: ') + f'{village_link(req['target_x'], req['target_y'])}'),
            (bot.tr('⚔️ Атака: <b>') + f'{req['attack_time_display']}' + '</b>'),
            "",
        ])
    total = 0
    for item in state.get("draft", []):
        mode = ""
        if item.get("gear_label"):
            mode = " · " + bot.gear_label(item["gear_label"])
        elif str(item.get("speed_mode", "")).startswith("h"):
            mode = bot.tr(' · 🦸 с героем')
        elif item["speed_mode"] == "ram":
            mode = bot.tr(' · 🐏 + 1 таран')
        elif item["speed_mode"] == "catapult":
            mode = bot.tr(' · 🪨 + 1 катапульта')
        total += int(item.get("def_points", 0) or 0)
        lines.append(
            ('🏘 <b>' + f'{html.escape(item['village'])}' + '</b>\n🛡 <b>' + f'{item['def_points']}' + bot.tr('</b> очков') + f'{mode}' + bot.tr('\n🚨 Отправить: <b>') + f'{item['deadline']}' + bot.tr('</b>\n🔔 Напомню: <b>') + f'{item['reminder_time']}' + '</b>')
        )
        lines.append("")
    lines.append((bot.tr('<b>Итого: ') + f'{total}' + bot.tr(' очков</b>')))
    return "\n".join(lines)


def draft_actions_keyboard(req_id, can_add=True):
    rows = []
    if can_add:
        rows.append([{"text": bot.tr('➕ Добавить ещё деревню'), "callback_data": f"send_add:{req_id}"}])
    rows.append([{"text": bot.tr('✅ Готово'), "callback_data": f"send_finish:{req_id}"}])
    rows.append([{"text": bot.tr('❌ Отмена'), "callback_data": f"send_req:{req_id}"}])
    return bot.kb(rows)


def send_def_requests_keyboard(requests):
    rows = []
    for req in requests:
        if req.get("status") == "active" and not request_closed(req):
            rows.append([{
                "text": (bot.tr('🛡 Отправить деф #') + f'{req['id']}' + ' — ' + f'{req['target_x']}' + '|' + f'{req['target_y']}'),
                "callback_data": f"send_req:{req['id']}",
            }])
    rows.append([{"text": bot.tr('⬅️ Назад'), "callback_data": "menu"}])
    return bot.kb(rows)


def send_def_plan_text(player, req):
    remaining = request_remaining(req)
    options = best_source_options(player, req)
    lines = [
        (bot.tr('<b>🛡 ОТПРАВИТЬ ДЕФ #') + f'{req['id']}' + '</b>'),
        "",
        (bot.tr('📍 Цель: ') + f'{village_link(req['target_x'], req['target_y'])}'),
        (bot.tr('⚔️ Прибыть до: <b>') + f'{req['attack_time_display']}' + '</b>'),
        (bot.tr('🛡 Осталось закрыть: <b>') + f'{remaining}' + bot.tr('</b> очков')),
        "",
    ]
    if not options:
        lines.extend([
            bot.tr('⚪ В настройках нет подходящих данных для расчёта времени отправки.'),
            "",
            bot.tr('Фактический деф всё равно можно указать кнопкой ниже.'),
        ])
    else:
        lines.append(bot.tr('<b>По данным настроек можно отправить из:</b>'))
        for item in options:
            hero = bot.tr(' + герой') if item["with_hero"] else ""
            lines.append(
                ('🟢 <b>' + f'{item['village'].get('coordinates', '?')}' + '</b> — ' + f'{item['name']}' + f'{hero}' + bot.tr(', до <b>') + f'{item['max_def']}' + bot.tr('</b> очков, прибытие <b>') + f'{item['arrival'].strftime('%H:%M:%S')}' + '</b>')
            )
        lines.extend([
            "",
            bot.tr('Нажми «Отправить деф» и сначала укажи фактическое количество.'),
            bot.tr('💡 Пехота = 1 очко · Конница = 2 очка.'),
        ])
    return "\n".join(lines)


def send_def_plan_keyboard(player, req, players_data=None):
    # A player may pledge defence even when troop settings are empty or stale.
    # Settings are advisory: they are used for travel-time calculations and
    # notifications, never as a prerequisite for declaring an actual send.
    rows = [[{
        "text": bot.tr('🛡 Отправить деф от себя'),
        "callback_data": f"send_amount:{req['id']}",
    }]]
    if delegated_accounts(players_data if players_data is not None else bot.players(), player.get("telegram_id")):
        rows.append([{"text": bot.tr('👥 Отправить деф с другого аккаунта'), "callback_data": f"send_other:{req['id']}"}])
    rows.insert(0, [{"text": bot.tr('⚡ Быстрая отправка'), "callback_data": f"send_quick:{req['id']}"}])
    rows.append([{"text": bot.tr('⬅️ К заявкам'), "callback_data": "send_def"}])
    return bot.kb(rows)


def send_def_amount_text(req, village, unit_name, max_def, arrival):
    return (
        (bot.tr('<b>🛡 Отправка дефа</b>\n\n🏘 Деревня: <b>') + f'{village.get('coordinates', '?')}' + bot.tr('</b>\n⚔️ Войска: <b>') + f'{unit_name}' + bot.tr('</b>\n⏱ Прибытие: <b>') + f'{arrival.strftime('%H:%M:%S')}' + bot.tr('</b>\n📦 Максимум: <b>') + f'{max_def}' + bot.tr('</b> очков\n\nВведите количество дефа. Например: <code>10000</code>'))
    )

def request_text(req):
    return (
        (bot.tr('<b>🛡 ЗАПРОС НА ДЕФ #') + f'{req['id']}' + bot.tr('</b>\n\n📍 Деревня: ') + f'{village_link(req['target_x'], req['target_y'])}' + bot.tr('\n👤 Игрок: <b>') + f'{html.escape(req['target_player'])}' + bot.tr('</b>\n⚔️ Атака: <b>') + f'{req['attack_time_display']}' + bot.tr('</b>\n🛡 Требуется: <b>') + f'{req['required_def']}' + bot.tr('</b> очков дефа\n\nДеф должен прибыть <b>ДО</b> указанного времени.'))
    )


def confirm_keyboard():
    return bot.kb([
        [{"text": bot.tr('✅ Создать заявку'), "callback_data": "request_confirm"}],
        [{"text": bot.tr('❌ Отмена'), "callback_data": "request_cancel"}],
    ])


def date_keyboard():
    now = datetime.now(SERVER_TZ)
    today = now.strftime("%d.%m")
    tomorrow = (now + timedelta(days=1)).strftime("%d.%m")
    return bot.kb([
        [{"text": (bot.tr('📅 Сегодня — ') + f'{today}'), "callback_data": "request_date_today"}],
        [{"text": (bot.tr('📅 Завтра — ') + f'{tomorrow}'), "callback_data": "request_date_tomorrow"}],
        [{"text": bot.tr('❌ Отмена'), "callback_data": "request_cancel"}],
    ])


def request_summary(player):
    state = player.get("state", {})
    return (
        (bot.tr('<b>🛡 ЗАПРОС НА ДЕФ</b>\n\n📍 Деревня: ') + f'{village_link(state['target_x'], state['target_y'])}' + bot.tr('\n👤 Игрок: <b>') + f'{html.escape(state['target_player'])}' + bot.tr('</b>\n⚔️ Атака: <b>') + f'{state['attack_time_display']}' + bot.tr('</b>\n🛡 Требуется: <b>') + f'{state['required_def']}' + bot.tr('</b> очков дефа\n\nПехота = 1\nКонница = 2\n\nДеф должен прибыть <b>ДО</b> указанного времени.\n\nВсё верно?'))
    )


def sync_request_to_worker(request):
    """Persist a Telegram request through the Worker and return its saved form."""
    token = os.environ.get("DEFENCE_TELEGRAM_TOKEN")
    if not token:
        print("Direct Discord request sync skipped: DEFENCE_TELEGRAM_TOKEN is missing", flush=True)
        return None
    try:
        response = requests.post(
            f"{DEFENCE_WORKER_URL}/discord/request-sync",
            json={"request": request},
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
            proxies=DEFENCE_WORKER_PROXIES,
        )
        response.raise_for_status()
        payload = response.json()
        saved = payload.get("request") if isinstance(payload, dict) else None
        if isinstance(saved, dict):
            request.clear()
            request.update(saved)
        print(f"Direct Discord request sync completed: request=#{request.get('id')}", flush=True)
        return request
    except Exception as exc:
        print(f"Direct Discord request sync failed for #{request.get('id')}: {exc}", flush=True)
        return None


def _player_label(player):
    # Keep Telegram-facing names consistent with the defender ranking:
    # administrator-assigned member tag first, then stored Travian/display name.
    return bot.player_name(player)


def _previously_declared_by_village(req):
    """Informational only: never subtract these amounts from theoretical availability."""
    result = {}
    if req.get("status") != "active":
        return result
    for contribution in req.get("contributions", []):
        for leg in contribution.get("plan", []):
            coords = str(leg.get("village", "")).strip()
            if not coords:
                continue
            result[coords] = result.get(coords, 0) + int(leg.get("def_points", 0) or 0)
    return result


def build_optimal_plan(req):
    """Build a recommendation from declared settings, without reserving troops.

    Priority: infantry first, then shorter distance. Cavalry is used only for
    the remainder that eligible infantry cannot cover. Confirmed sends reduce
    only the request's remaining need; they never reduce a village's declared
    theoretical troop pool.
    """
    if req.get("status") != "active":
        return None
    attack = request_datetime(req)
    now = datetime.now(SERVER_TZ)
    remaining = request_remaining(req)
    if attack is None or attack.timestamp() <= now.timestamp() or remaining <= 0:
        return None

    candidates = []
    players = bot.players()
    for player_key, player in players.items() if isinstance(players, dict) else []:
        if not isinstance(player, dict):
            continue
        # Candidate sorting needs only a stable local label. Chat tags are
        # fetched for the selected owners after the troop calculation.
        label = str(player.get("player_name") or player.get("first_name") or player.get("username") or player_key)
        for village in player.get("villages", []):
            coords = str(village.get("coordinates", "?"))
            for item in source_village_units(player, village, req):
                normal_deadline = shift_game_seconds(attack, -item["no_hero_seconds"])
                with_hero = False
                deadline = normal_deadline
                seconds = item["no_hero_seconds"]

                # The hero is used in the recommendation only when the same
                # troops would otherwise be too late.
                if deadline.timestamp() <= now.timestamp() and item.get("hero_seconds") is not None:
                    hero_deadline = shift_game_seconds(attack, -item["hero_seconds"])
                    if hero_deadline.timestamp() > now.timestamp():
                        with_hero = True
                        deadline = hero_deadline
                        seconds = item["hero_seconds"]

                if deadline.timestamp() <= now.timestamp():
                    continue

                cavalry = item["key"] in CAVALRY_UNITS
                candidates.append({
                    "player": label,
                    "_player_key": player_key,
                    "telegram_id": player.get("telegram_id"),
                    "village": coords,
                    "unit_key": item["key"],
                    "unit_name": item["name"],
                    "available_units": int(item["amount"]),
                    "value": int(item["value"]),
                    "max_def": int(item["amount"]) * int(item["value"]),
                    "distance": float(item["distance"]),
                    "seconds": float(seconds),
                    "deadline": deadline,
                    "with_hero": with_hero,
                    "cavalry": cavalry,
                })

    # Preserve mobile cavalry whenever eligible infantry can do the job.
    candidates.sort(key=lambda x: (
        1 if x["cavalry"] else 0,
        x["distance"],
        x["seconds"],
        x["player"].lower(),
        x["village"],
        x["unit_name"],
    ))

    need = remaining
    chosen = []
    for item in candidates:
        if need <= 0:
            break
        points = min(need, item["max_def"])
        # Cavalry contributes two defence points per registered unit.
        units = min(item["available_units"], (points + item["value"] - 1) // item["value"])
        points = min(need, units * item["value"])
        if points <= 0 or units <= 0:
            continue
        picked = dict(item)
        picked["units"] = units
        picked["def_points"] = points
        chosen.append(picked)
        need -= points

    labels = {}
    for item in chosen:
        player_key = item.pop("_player_key")
        if player_key not in labels:
            labels[player_key] = _player_label(players[player_key])
        item["player"] = labels[player_key]

    return {
        "remaining": remaining,
        "covered": remaining - need,
        "deficit": need,
        "items": chosen,
    }


def optimal_plan_text(req, plan):
    previous = _previously_declared_by_village(req)
    lines = [
        (bot.tr('<b>🤖 ОПТИМАЛЬНЫЙ ПЛАН ЗАЩИТЫ #') + f'{req['id']}' + '</b>'),
        "",
        (bot.tr('🎯 Цель: ') + f'{village_link(req['target_x'], req['target_y'])}' + ' — <b>' + f'{html.escape(req['target_player'])}' + '</b>'),
        (bot.tr('⚔️ Атака: <b>') + f'{req['attack_time_display']}' + '</b>'),
        (bot.tr('🛡 Осталось закрыть: <b>') + f'{plan['remaining']}' + bot.tr('</b> очков')),
        "",
    ]

    if plan["items"]:
        lines.append(bot.tr('<b>Рекомендуется:</b>'))
        lines.append("")
        for item in plan["items"]:
            troop_icon = "🐎" if item["cavalry"] else "🚶"
            hero = bot.tr(' + герой') if item["with_hero"] else ""
            lines.extend([
                f"🏘 <b>{html.escape(item['village'])}</b> — {html.escape(item['player'])}",
                f"{troop_icon} <b>{item['units']}</b> {html.escape(item['unit_name'])}{hero}"
                + ((' = <b>' + f'{item['def_points']}' + bot.tr('</b> очков')) if item["value"] != 1 else ""),
                ('📏 ' + f'{item['distance']:.1f}' + bot.tr(' поля · отправить до <b>') + f'{item['deadline'].strftime('%H:%M:%S')}' + '</b>'),
            ])
            already = previous.get(item["village"], 0)
            if already:
                lines.append((bot.tr('📩 По этой заявке ранее заявлено из деревни: <b>') + f'{already}' + bot.tr('</b> очков')))
            lines.append("")

    infantry_points = sum(x["def_points"] for x in plan["items"] if not x["cavalry"])
    cavalry_points = sum(x["def_points"] for x in plan["items"] if x["cavalry"])
    lines.append((bot.tr('📊 План: <b>') + f'{plan['covered']}' + ' / ' + f'{plan['remaining']}' + '</b>'))
    lines.append((bot.tr('🚶 Пехота: <b>') + f'{infantry_points}' + bot.tr('</b> · 🐎 Конница: <b>') + f'{cavalry_points}' + '</b>'))
    if plan["deficit"] > 0:
        lines.append((bot.tr('⚠️ По указанным в настройках войскам не хватает: <b>') + f'{plan['deficit']}' + bot.tr('</b> очков')))
    elif cavalry_points == 0:
        lines.append(bot.tr('✅ Заявка теоретически закрывается только пехотой.'))
    else:
        lines.append(bot.tr('⚠️ Для полного закрытия по текущему расчёту требуется конница.'))

    lines.extend([
        "",
        bot.tr('ℹ️ План рекомендательный. Он рассчитан по войскам, указанным игроками в настройках; их фактическая доступность боту неизвестна.'),
    ])
    return "\n".join(lines)


def _delete_plan_message(req, chat_id=None):
    message_id = req.get("optimal_plan_message_id")
    plan_chat_id = req.get("optimal_plan_chat_id") or chat_id
    if message_id and plan_chat_id:
        try:
            bot.tg("deleteMessage", chat_id=int(plan_chat_id), message_id=int(message_id))
        except Exception as exc:
            print(f"Optimal plan delete failed: request=#{req.get('id')}: {exc}", flush=True)
    req.pop("optimal_plan_message_id", None)
    req.pop("optimal_plan_chat_id", None)
    req.pop("optimal_plan_signature", None)


@bot.shared_language
def refresh_optimal_plans(chat_id=None, force=False):
    """Recalculate active recommendations and repost only when the plan changed."""
    state = load_state()
    target_chat_id = chat_id if chat_id is not None and int(chat_id) < 0 else state.get("center_chat_id")
    if not target_chat_id:
        return False

    requests = bot.load_json(bot.REQUESTS_FILE, [])
    if not isinstance(requests, list):
        return False

    changed_data = False
    now = datetime.now(SERVER_TZ)
    for req in requests:
        attack = request_datetime(req)
        active = (
            req.get("status") == "active"
            and attack is not None
            and attack.timestamp() > now.timestamp()
            and request_remaining(req) > 0
        )
        if not active:
            if req.get("optimal_plan_message_id"):
                _delete_plan_message(req, target_chat_id)
                changed_data = True
            continue

        plan = build_optimal_plan(req)
        if plan is None:
            continue
        text = optimal_plan_text(req, plan)
        # The rendered text is also a stable signature. Deadlines are fixed,
        # so a periodic run changes it only when eligibility/recommendations change.
        signature = text
        if not force and req.get("optimal_plan_signature") == signature:
            continue

        if req.get("optimal_plan_message_id"):
            _delete_plan_message(req, target_chat_id)

        try:
            message = bot.send(int(target_chat_id), text)
            message_id = message.get("message_id") if isinstance(message, dict) else None
            if message_id:
                req["optimal_plan_message_id"] = int(message_id)
                req["optimal_plan_chat_id"] = int(target_chat_id)
                req["optimal_plan_signature"] = signature
                req["optimal_plan_updated_at"] = datetime.now(SERVER_TZ).strftime("%Y-%m-%d %H:%M:%S")
                changed_data = True
        except Exception as exc:
            print(f"Optimal plan publish failed: request=#{req.get('id')}: {exc}", flush=True)

    if changed_data:
        bot.save_json(bot.REQUESTS_FILE, requests)
        bot.persist_data() if os.environ.get("DEFENCE_ENABLE_GIT_PERSIST") == "1" and os.environ.get("DEFENCE_DEFER_GIT") != "1" else None
    return changed_data

def notification_source_options(player, req):
    """Return every troop type from every village that can still arrive in time.

    Notification eligibility is based only on arrival time. Troop amount is
    displayed for information and never filters a defender out.
    """
    attack = request_datetime(req)
    if attack is None:
        return []

    now = datetime.now(SERVER_TZ)
    options = []

    for idx, village in enumerate(player.get("villages", [])):
        for item in source_village_units(player, village, req):
            # Show the normal movement time. If the hero is available, also
            # show the faster hero-assisted time as the useful variant.
            variants = [(False, item["no_hero_seconds"])]
            if item["hero_seconds"] is not None:
                variants.append((True, item["hero_seconds"]))

            best = None
            for with_hero, seconds in variants:
                if seconds is None:
                    continue
                deadline = shift_game_seconds(attack, -seconds)
                if deadline.timestamp() <= now.timestamp():
                    continue

                candidate = {
                    "idx": idx,
                    "village": village,
                    "unit_key": item["key"],
                    "name": item["name"],
                    "amount": item["amount"],
                    "value": item["value"],
                    "seconds": seconds,
                    "arrival": shift_game_seconds(now, seconds),
                    "deadline": deadline,
                    "remaining": game_seconds_between(deadline, now),
                    "with_hero": with_hero,
                }

                if best is None or candidate["seconds"] < best["seconds"]:
                    best = candidate

            if best is not None:
                options.append(best)

    return sorted(
        options,
        key=lambda x: (x["idx"], x["remaining"], x["name"]),
    )

def notify_eligible_defenders(req):
    """Privately notify every registered player with at least one village that still theoretically arrives in time."""
    data = bot.players()
    if not isinstance(data, dict):
        return

    sent = 0
    for player in data.values():
        if not isinstance(player, dict):
            continue
        private_chat_id = player.get("private_chat_id")
        if not private_chat_id or not player.get("private_notifications", True):
            continue

        with bot.language_scope(player):
            options = notification_source_options(player, req)
            if not options:
                continue

            lines = [
                bot.tr('<b>🛡 НОВАЯ ЗАЯВКА НА ДЕФ</b>'),
                "",
                (bot.tr('🎯 Цель: <b>') + f'{req['target_x']}' + '|' + f'{req['target_y']}' + '</b>'),
                (bot.tr('👤 Игрок: <b>') + f'{html.escape(req['target_player'])}' + '</b>'),
                (bot.tr('⚔️ Атака: <b>') + f'{req['attack_time_display']}' + '</b>'),
                (bot.tr('🛡 Требуется: <b>') + f'{req['required_def']}' + bot.tr('</b> очков')),
                "",
                bot.tr('<b>Ты можешь успеть из:</b>'),
                "",
            ]

            current_village = None
            for item in options:
                coords = item["village"].get("coordinates", "?")
                if coords != current_village:
                    if current_village is not None:
                        lines.append("")
                    lines.append(f"🏘 <b>{html.escape(coords)}</b>")
                    current_village = coords

                hero = bot.tr(' + герой') if item["with_hero"] else ""
                points = int(item["amount"]) * int(item.get("value", 1))
                lines.extend([
                    ('🛡 ' + f'{item['amount']}' + ' ' + f'{item['name']}' + f'{hero}' + ' — <b>' + f'{points}' + bot.tr('</b> очков')),
                    (bot.tr('🚨 Отправить до: <b>') + f'{item['deadline'].strftime('%H:%M:%S')}' + '</b>'),
                ])

            lines.append(bot.tr('Если можешь помочь, открой «Отправить деф» в Центре дефа.'))

            try:
                bot.tg("sendMessage", chat_id=int(private_chat_id), text="\n".join(lines), parse_mode="HTML")
                sent += 1
                print(
                    f"Defence notification sent: request=#{req.get('id')} player={player.get('telegram_id')} options={len(options)}",
                    flush=True,
                )
            except Exception as exc:
                print(
                    f"Defence notification failed: request=#{req.get('id')} player={player.get('telegram_id')}: {exc}",
                    flush=True,
                )

    print(f"Defence notifications complete: request=#{req.get('id')} sent={sent}", flush=True)




def save_request_wizard_state(data):
    """Save wizard state locally; the active polling session keeps it immediately available."""
    bot.save_json(bot.PLAYERS_FILE, data)


def start_request(chat_id, player, data):
    player["state"] = {"type": "request_target_coords"}
    save_request_wizard_state(data)
    bot.send(
        chat_id,
        bot.tr('<b>🛡 Запросить деф</b>\n\nВведите координаты деревни назначения.\nНапример: <code>45 -62</code>'),
        force_reply=True,
    )


def active_requests_text(requests):
    now = datetime.now(SERVER_TZ)
    active = []
    changed = False

    for req in requests:
        if req.get("status") != "active":
            continue
        try:
            attack = request_datetime(req)
        except (KeyError, TypeError, ValueError):
            attack = None
        if attack is not None and attack.timestamp() <= now.timestamp():
            req["status"] = "expired"
            req["expired_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
            changed = True
            continue
        active.append(req)

    active.sort(key=lambda r: r.get("attack_time", ""))

    lines = [bot.tr('<b>🛡 ЦЕНТР ДЕФА</b>'), "", bot.tr('<b>📋 АКТИВНЫЕ ЗАЯВКИ</b>'), ""]
    if not active:
        lines.append(bot.tr('Активных заявок нет.'))
    else:
        for req in active:
            try:
                attack = request_datetime(req)
                urgent = attack is not None and game_seconds_between(attack, now) <= 30 * 60
            except (KeyError, TypeError, ValueError):
                urgent = False
            icon = "🔴" if urgent else "🟡"
            lines.extend([
                f"{icon} <b>#{req['id']}</b>",
                f"📍 {village_link(req['target_x'], req['target_y'])} — <b>{html.escape(req['target_player'])}</b>",
                (bot.tr('⚔️ Атака: <b>') + f'{req['attack_time_display']}' + '</b>'),
                (bot.tr('🛡 Собрано: <b>') + f'{req.get('collected_def', 0)}' + '</b> / <b>' + f'{req['required_def']}' + bot.tr('</b> очков')),
                (bot.tr('⏳ Осталось собрать: <b>') + f'{request_remaining(req)}' + bot.tr('</b> очков')),
                "",
            ])

    lines.append(bot.tr('🛡 Чтобы помочь, нажмите «Отправить деф».'))
    return "\n".join(lines), changed


def unpin_center(chat_id, message_id):
    if not chat_id or not message_id:
        return
    try:
        bot.tg(
            "unpinChatMessage",
            chat_id=chat_id,
            message_id=message_id,
        )
        print(f"Previous centre unpinned: {message_id}", flush=True)
    except Exception as exc:
        print(f"Previous centre unpin failed for {message_id}: {exc}", flush=True)


@bot.shared_language
def refresh_center(chat_id=None, create_if_missing=False):
    state = load_state()
    center_chat_id = state.get("center_chat_id") or (chat_id if chat_id is not None and int(chat_id) < 0 else None)
    center_message_id = state.get("center_message_id")
    if center_chat_id is None:
        return False

    requests = bot.load_json(bot.REQUESTS_FILE, [])
    if not isinstance(requests, list):
        requests = []

    text, changed = active_requests_text(requests)
    if changed:
        # Expiry is derived from attack time. Save it locally without blocking
        # Telegram centre refresh on GitHub connectivity.
        bot.save_json(bot.REQUESTS_FILE, requests)

    if center_message_id:
        try:
            bot.edit(center_chat_id, center_message_id, text, request_menu())
            return True
        except Exception as exc:
            # HTTP 400 from editMessageText is a permanent problem with the
            # saved centre message (deleted, inaccessible, or no longer
            # editable).  In create_if_missing mode replace that stale centre.
            # Network errors/timeouts keep the stored ID to avoid duplicates.
            response = getattr(exc, "response", None)
            status_code = getattr(response, "status_code", None)
            details = ""
            if response is not None:
                try:
                    details = (response.text or "").lower()
                except Exception:
                    details = ""
            if status_code == 400 and "message is not modified" in details:
                return True
            stale = status_code == 400 or (
                "message to edit not found" in details
                or "message_id_invalid" in details
                or "message identifier is not specified" in details
                or "message can't be edited" in details
                or "message cannot be edited" in details
            )
            if not (create_if_missing and stale):
                print(f"Centre edit failed, keeping existing centre {center_message_id}: {exc}", flush=True)
                return False
            print(f"Saved centre {center_message_id} is stale; recreating it.", flush=True)
            state.pop("center_message_id", None)
            save_state(state)
            center_message_id = None

    if not create_if_missing:
        return False

    message = bot.send(center_chat_id, text, request_menu())
    center_message_id = message.get("message_id") if isinstance(message, dict) else None
    if not center_message_id:
        return False

    state["center_chat_id"] = int(center_chat_id)
    state["center_message_id"] = int(center_message_id)
    save_state(state)

    # This Telegram topic is dedicated to the defence centre. Whenever a new
    # centre has to be created, remove every old pin in this topic first so
    # there can be only one authoritative pinned centre.
    try:
        bot.tg(
            "unpinAllForumTopicMessages",
            chat_id=center_chat_id,
            message_thread_id=bot.THREAD_ID,
        )
        print(f"Cleared old defence-centre pins in topic {bot.THREAD_ID}", flush=True)
    except Exception as exc:
        print(f"Failed to clear old defence-centre pins: {exc}", flush=True)

    try:
        bot.tg("pinChatMessage", chat_id=center_chat_id, message_id=center_message_id, disable_notification=True)
    except Exception as exc:
        print(f"Pin centre failed: {exc}", flush=True)
    return True


def adopt_pinned_centre(message):
    pinned=message.get('pinned_message')
    if not isinstance(pinned,dict):return False
    chat=message.get('chat',{})
    topic=pinned.get('message_thread_id') or message.get('message_thread_id')
    bot_id=str(bot.TELEGRAM_TOKEN or '').split(':',1)[0]
    if chat.get('type')=='private' or topic!=bot.THREAD_ID or not bot_id.isdigit():return False
    if str(pinned.get('from',{}).get('id'))!=bot_id or not str(pinned.get('text','')).startswith(bot.tr('🛡 ЦЕНТР ДЕФА')):return False
    state=load_state()
    if str(state.get('center_chat_id'))!=str(chat.get('id')) or not pinned.get('message_id'):return False
    if state.get('center_message_id')!=pinned['message_id']:
        state['center_message_id']=pinned['message_id'];save_state(state)
    refresh_center(chat_id=chat['id'],create_if_missing=True)
    return True


def required_def_editable(req):
    if not req or req.get('status')!='active':return False
    try:attack=request_datetime(req)
    except (KeyError,ValueError,TypeError):return False
    return attack is not None and attack.timestamp()>datetime.now(SERVER_TZ).timestamp()


def process_text(message):
    if bot.ignore_telegram_command(message):return
    if adopt_pinned_centre(message):return
    user = message.get("from", {})
    text = (message.get("text") or "").strip()
    is_private = message.get("chat", {}).get("type") == "private"
    if not text:
        return
    if is_private:
        _, private_player = bot.get_player(user)
        private_state = private_player.get("state")
        private_type = private_state.get("type") if isinstance(private_state, dict) else None
        if private_type not in {"send_total_amount", "send_village_amount", "send_draft", "edit_required_def"} or text.startswith("/"):
            return _original_process_text(message)
    if not is_private and not bot.in_def_thread(message):
        return

    data, player = bot.get_player(user)
    sync_player_race(player)
    chat_id = message["chat"]["id"]
    state = player.get("state")

    if bot.telegram_command(message) == "/start":
        return
    if bot.telegram_command(message) == "/def":
        # Keep the pinned centre authoritative, but also show the current
        # requests in the freshly opened control message. This makes /def useful
        # even when the pinned message is outside the user's current viewport.
        player["state"] = None
        bot.save_json(bot.PLAYERS_FILE, data)
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        if not isinstance(requests, list):
            requests = []
        menu_text, changed = active_requests_text(requests)
        if changed:
            bot.save_json(bot.REQUESTS_FILE, requests)
        bot.send(chat_id, menu_text + bot.tr('\n\nВыберите действие:'), request_menu())
        refresh_center(chat_id=chat_id, create_if_missing=True)
        return

    if not isinstance(state, dict):
        return _original_process_text(message)

    typ = state.get("type")
    if typ == 'edit_required_def':
        if not bot.is_owner(user):
            player['state']=None;bot.save_players(data)
            bot.send(chat_id,bot.tr('⛔ Изменять нужный деф может только координатор.'))
            return
        if state.get('chat_id')!=chat_id:
            bot.send(chat_id,bot.tr('Вернитесь в чат, где начали изменение заявки.'))
            return
        compact=text.replace(' ','').replace('\u00a0','')
        if len(compact)>10 or not compact.isascii() or not compact.isdigit() or not 0<int(compact)<=2147483647:
            bot.send(chat_id,bot.tr('Введите положительное целое количество очков дефа, например 50000.'),force_reply=True)
            return
        required=int(compact);req_id=state['request_id']
        requests=bot.load_json(bot.REQUESTS_FILE,[])
        req=next((r for r in requests if int(r.get('id',-1))==req_id),None)
        if not required_def_editable(req):
            player['state']=None;bot.save_players(data)
            bot.send(chat_id,bot.tr('❌ Эта заявка уже закрыта или недоступна.'),request_menu())
            return
        previous=int(req.get('required_def',0))
        req['required_def']=required
        from defence_store import Conflict
        try:bot.save_json(bot.REQUESTS_FILE,requests)
        except Conflict:
            bot.send(chat_id,bot.tr('Заявка изменилась во время сохранения. Проверьте её и повторите ввод количества дефа.'),force_reply=True)
            return
        player['state']=None;bot.save_players(data)
        bot.send(chat_id,f'✅ Заявка #{req_id}: требуется <b>{required}</b> очков дефа (было {previous}).\nСобрано: <b>{int(req.get("collected_def",0) or 0)}</b>.',request_menu())
        sync_request_to_worker(req)
        refresh_optimal_plans(chat_id=chat_id)
        refresh_center(chat_id=chat_id,create_if_missing=False)
        return
    source_player = player
    if typ in {"send_total_amount", "send_village_amount", "send_draft"}:
        source_player = defence_source_player(data, player, user["id"], state.get("request_id"))
        if source_player is None:
            player["state"] = None
            player.pop("defence_send_account", None)
            bot.save_players(data)
            bot.send(chat_id, bot.tr('❌ Доступ к аккаунту больше недоступен. Выберите отправку заново.'), request_menu())
            return
    if typ == "send_total_amount":
        amount = bot.to_int(text)
        req_id = int(state.get("request_id", 0) or 0)
        if amount is None or amount <= 0:
            bot.send(chat_id, bot.tr('Введите положительное количество очков дефа.'), force_reply=True)
            return
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        req = next((r for r in requests if int(r.get("id", -1)) == req_id and r.get("status") == "active"), None)
        if req is None or request_closed(req):
            player["state"] = None
            bot.save_players(data)
            bot.send(chat_id, bot.tr('❌ Эта заявка уже закрыта или недоступна.'), request_menu())
            return

        options = [] if state.get("without_timing") else village_send_options(source_player, req)
        if options:
            player["state"] = {
                "type": "send_draft",
                "request_id": req_id,
                "draft": [],
                "pending_amount": amount,
            }
            bot.save_players(data)
            bot.send(
                chat_id,
                (bot.tr('<b>🛡 Указано: ') + f'{amount}' + bot.tr(' очков дефа</b>\n\nТеперь выберите деревню отправки. Настройки используются только для расчёта времени отправки:')),
                send_village_keyboard(source_player, req),
            )
            return

        # No usable troop settings: still accept the player's real pledge.
        # We cannot calculate a departure deadline without a configured source
        # village/unit speed, so save the contribution without a timing plan.
        contribution = {
            **pledge_identity(player, source_player, user),
            "def_points": amount,
            "timing_mode": "none",
            "plan": [],
            "created_at": datetime.now(SERVER_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        }
        req.setdefault("contributions", []).append(contribution)
        req["collected_def"] = sum(int(x.get("def_points", 0) or 0) for x in req.get("contributions", []))
        player["state"] = None
        bot.save_players(data)
        bot.save_json(bot.REQUESTS_FILE, requests)
        sync_request_to_worker(req)
        refresh_optimal_plans(chat_id=chat_id)
        refresh_center(chat_id=chat_id, create_if_missing=True)
        bot.send(
            chat_id,
            (bot.tr('✅ Принято: <b>') + f'{amount}' + bot.tr('</b> очков дефа в заявку #') + f'{req_id}' + '.\n')
            + pledge_account_text(contribution) + bot.tr('\n⏱ Записаны только очки дефа. Время отправки и напоминание не назначены.'),
            request_menu(),
        )
        return

    if typ == "send_village_amount":
        amount = bot.to_int(text)
        req_id = int(state.get("request_id", 0) or 0)
        village_idx = int(state.get("village_idx", -1))
        if amount is None or amount <= 0:
            bot.send(chat_id, bot.tr('Введите положительное количество очков дефа.'), force_reply=True)
            return
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        req = next((r for r in requests if int(r.get("id", -1)) == req_id and r.get("status") == "active"), None)
        if req is None or request_closed(req):
            player["state"] = None
            bot.save_players(data)
            bot.send(chat_id, bot.tr('❌ Эта заявка уже закрыта или недоступна.'), request_menu())
            return
        option = next((x for x in village_send_options(source_player, req) if x["idx"] == village_idx), None)
        if option is None:
            bot.send(chat_id, bot.tr('❌ Эта деревня уже не успевает.'), request_menu())
            return
        # Registered troop counts are advisory and may be stale. They are used
        # to determine which village/timing variants can theoretically arrive,
        # but never cap the amount a player says they are actually sending.
        eligible_variants = list(option["variants"])
        state["pending_amount"] = amount
        player["state"] = state
        bot.save_players(data)
        bot.send(
            chat_id,
            (bot.tr('<b>🚨 Когда отправлять</b>\n\n🏘 <b>') + f'{option['village'].get('coordinates', '?')}' + '</b> → 🎯 <b>' + f'{req['target_x']}' + ' ' + f'{req['target_y']}' + '</b>\n🛡 <b>' + f'{amount}' + bot.tr('</b> очков\n\nВыбери вариант:')),
            speed_variant_keyboard(req_id, village_idx, eligible_variants),
        )
        return

    if not isinstance(state, dict):
        return _original_process_text(message)

    typ = state.get("type")
    if typ == "request_target_coords":
        coords = bot.parse_coords(text)
        if coords is None:
            bot.send(chat_id, bot.tr('Неверный формат. Введите координаты через пробел, например: <code>45 -62</code>'), force_reply=True)
            return
        village, path = find_target(coords)
        if village is None:
            if path is None:
                bot.send(chat_id, bot.tr('❌ В репозитории не найден ни одного сохранённого слепка карты.'), force_reply=True)
            else:
                bot.send(chat_id, (bot.tr('❌ Деревня с координатами <code>') + f'{coords}' + bot.tr('</code> не найдена в последнем слепке карты (<code>') + f'{path.name}' + bot.tr('</code>).\n\nПроверьте координаты и попробуйте ещё раз.')), force_reply=True)
            return
        player_name = str(village.get("player") or bot.tr('Неизвестно'))
        player["state"] = {
            "type": "request_attack_date",
            "target_coords": coords,
            "target_x": int(village["x"]),
            "target_y": int(village["y"]),
            "target_player": player_name,
        }
        save_request_wizard_state(data)
        bot.send(
            chat_id,
            (bot.tr('📍 Деревня: ') + f'{village_link(village['x'], village['y'])}' + bot.tr('\n👤 Игрок: <b>') + f'{html.escape(player_name)}' + bot.tr('</b>\n\n📅 Выберите дату атаки:')),
            date_keyboard(),
        )
        return

    if typ == "request_attack_time":
        # Backward compatibility for an unfinished old request.
        attack_time = parse_attack_time(text)
        if attack_time is None:
            bot.send(chat_id, bot.tr('Некорректное или неоднозначное время. Используйте время Travian: <code>17.09.2026 21:30:45</code>. В час перевода часов выберите однозначное время.'), force_reply=True)
            return
        player["state"]["attack_time"] = attack_time.strftime("%Y-%m-%d %H:%M:%S")
        player["state"]["attack_time_display"] = attack_time.strftime("%d.%m.%Y %H:%M:%S")
        player["state"]["type"] = "request_def_amount"
        save_request_wizard_state(data)
        bot.send(
            chat_id,
            bot.tr('Введите требуемое количество дефа.\n\n<b>Пехота = 1\nКонница = 2</b>\n\nНапример:\n5000 пехоты = 5000\n2500 конницы = 5000\n1000 пехоты + 2000 конницы = 5000'),
            force_reply=True,
        )
        return

    if typ == "request_def_amount":
        required = bot.to_int(text)
        if required is None or required <= 0:
            bot.send(chat_id, bot.tr('Введите целое положительное число, например <code>5000</code>.'), force_reply=True)
            return
        player["state"]["required_def"] = required
        player["state"]["type"] = "request_confirm"
        save_request_wizard_state(data)
        progress = bot.send(chat_id, bot.tr('⏳ Сохраняю заявку…'))
        if isinstance(progress, dict) and progress.get('message_id'):
            player['state']['confirmation_message_id'] = progress['message_id']
            player['state']['confirmation_chat_id'] = chat_id
            save_request_wizard_state(data)
            callback_query({'from': user, 'data': 'request_confirm', 'message': dict(message, message_id=progress['message_id'])})
        else:
            bot.send(chat_id, bot.tr('Не удалось начать сохранение. Попробуйте ещё раз.'), confirm_keyboard())
        return

    return _original_process_text(message)


def callback_query(q):
    if bot.handle_guide_callback(q):
        return
    message = q.get("message", {})
    is_private = message.get("chat", {}).get("type") == "private"
    if is_private:
        private_action = q.get("data", "")
        if private_action not in ("send_def","required_def_menu") and not private_action.startswith(("required_def_edit:","required_def_cancel:","send_quick:", "send_untimed:", "send_other:", "send_account:", "send_req:", "send_amount:", "send_village:", "send_speed:", "send_add:", "send_finish:")):
            return _original_callback_query(q)
    if not is_private and message.get("message_thread_id") != bot.THREAD_ID:
        return
    action = q.get("data", "")
    user = q.get("from", {})
    data, player = bot.get_player(user)
    sync_player_race(player)
    chat_id, msg_id = message["chat"]["id"], message["message_id"]
    if is_private and player.get("private_chat_id") != chat_id:
        player["private_chat_id"] = chat_id
        bot.save_json(bot.PLAYERS_FILE, data)
    if q.get("id"):
        bot.answer_callback(q.get("id"))

    if action=='required_def_menu' or action.startswith(('required_def_edit:','required_def_cancel:')):
        if not bot.is_owner(user):
            bot.send(chat_id,bot.tr('⛔ Изменять нужный деф может только координатор.'))
            return
        if action.startswith('required_def_cancel:'):
            req_s=action.split(':',1)[1];current=player.get('state') or {}
            if current.get('type')=='edit_required_def' and str(current.get('request_id'))==req_s and current.get('chat_id')==chat_id:
                player['state']=None;bot.save_players(data)
                bot.send(chat_id,bot.tr('Изменение количества дефа отменено.'),request_menu())
            return
        requests=bot.load_json(bot.REQUESTS_FILE,[])
        active=[r for r in requests if required_def_editable(r)]
        if action=='required_def_menu':
            rows=[[{'text':f'#{r["id"]} · {r["target_x"]}|{r["target_y"]} · {r["required_def"]}',
                    'callback_data':f'required_def_edit:{r["id"]}'}] for r in active]
            bot.send(chat_id,bot.tr('✏️ Выберите заявку для изменения нужного дефа:') if active else bot.tr('Активных заявок нет.'),bot.kb(rows) if rows else request_menu())
            return
        req_s=action.split(':',1)[1]
        req=next((r for r in active if str(r.get('id'))==req_s),None)
        if req is None:
            bot.send(chat_id,bot.tr('❌ Эта заявка уже закрыта или недоступна.'),request_menu())
            return
        player['state']={'type':'edit_required_def','request_id':int(req['id']),'chat_id':chat_id}
        bot.save_players(data)
        bot.send(chat_id,f'✏️ <b>Заявка #{req["id"]} · {req["target_x"]}|{req["target_y"]}</b>\nТребуется: <b>{req["required_def"]}</b> · собрано: <b>{int(req.get("collected_def",0) or 0)}</b>\nВведите новое общее количество необходимых очков дефа.',force_reply=True)
        bot.send(chat_id,bot.tr('Можно отменить изменение.'),bot.kb([[{'text':bot.tr('❌ Отмена'),'callback_data':f'required_def_cancel:{req["id"]}'}]]))
        return

    source_player = player
    selected_account = False
    without_timing = action.startswith("send_quick:")
    if without_timing:
        action = "send_amount:" + action.split(":", 1)[1]
    if action.startswith("send_other:"):
        req_id = int(action.split(":")[1])
        accounts = delegated_accounts(data, user["id"])
        if not accounts:
            bot.edit(chat_id, msg_id, bot.tr('Вам пока не доверили другие аккаунты. Владелец должен добавить ваш Telegram ID в «Мои настройки → Заместители».'), request_menu())
            return
        if len(accounts) > 1:
            rows = [[{"text": str(bot.player_name(owner))[:60], "callback_data": f"send_account:{req_id}:{key}"}] for key, owner in accounts]
            rows.append([{"text": bot.tr('⬅️ К заявке'), "callback_data": f"send_req:{req_id}"}])
            bot.edit(chat_id, msg_id, bot.tr('👥 С какого аккаунта отправить деф?'), bot.kb(rows))
            return
        action = f"send_account:{req_id}:{accounts[0][0]}"
    if action.startswith("send_account:"):
        _, req_s, owner_id = action.split(":")
        source_player = next((owner for key, owner in delegated_accounts(data, user["id"]) if key == owner_id), None)
        if source_player is None:
            bot.edit(chat_id, msg_id, bot.tr('❌ У вас нет доступа к этому аккаунту.'), request_menu())
            return
        player["defence_send_account"] = {"request_id": int(req_s), "owner_id": int(owner_id)}
        selected_account = True
        action = f"send_amount:{req_s}"
    if action in {"send_def", "menu"} or action.startswith("send_req:") or (action.startswith("send_amount:") and not selected_account):
        player.pop("defence_send_account", None)
    if action.startswith(("send_amount:", "send_village:", "send_speed:", "send_add:", "send_finish:", "send_untimed:")):
        source_player = defence_source_player(data, player, user["id"], action.split(":")[1])
        if source_player is None:
            player["state"] = None
            player.pop("defence_send_account", None)
            bot.save_players(data)
            bot.edit(chat_id, msg_id, bot.tr('❌ Доступ к аккаунту отозван. Выберите отправку заново.'), request_menu())
            return

    if action.startswith("send_untimed:"):
        req_id = int(action.split(":", 1)[1])
        state = player.get("state") or {}
        amount = state.get("pending_amount", 0)
        if state.get("type") != "send_draft" or int(state.get("request_id", 0)) != req_id or not amount:
            bot.edit(chat_id, msg_id, bot.tr('Эта форма уже завершена. Выберите отправку заново.'), request_menu())
            return
        player["state"] = {"type": "send_total_amount", "request_id": req_id, "without_timing": True}
        bot.save_players(data)
        process_text(dict(message, text=str(amount), **{"from": user}))
        return

    if action == "menu":
        # Return only the transient control message to the main view.  The
        # separately pinned centre remains authoritative and untouched.
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        if not isinstance(requests, list):
            requests = []
        menu_text, changed = active_requests_text(requests)
        if changed:
            bot.save_json(bot.REQUESTS_FILE, requests)
        bot.edit(chat_id, msg_id, menu_text + bot.tr('\n\nВыберите действие:'), request_menu())
        refresh_center(chat_id=chat_id, create_if_missing=True)
        return

    if action == "settings":
        private_chat_id = player.get("private_chat_id")
        if private_chat_id:
            bot.send_private(
                private_chat_id,
                bot.settings_text(player),
                bot.settings_kb(bot.is_owner(user)),
            )
            bot.answer_callback(q.get("id"), bot.tr('Настройки отправлены вам в личные сообщения'))
        else:
            bot.answer_callback(q.get("id"), bot.tr('Сначала откройте личный чат с ботом и нажмите /start'))
        return

    if action == "private_notify":
        if player.get("private_chat_id") and player.get("private_notifications", True):
            bot.send(
                chat_id,
                bot.tr('<b>🔔 Личные уведомления подключены.</b>\n\nКогда появляется новая заявка на деф, бот будет писать вам в личку, если хотя бы одна из настроенных деревень теоретически успевает прибыть до атаки.'),
                bot.settings_kb(),
            )
        else:
            bot.send(
                chat_id,
                bot.tr('<b>🔔 Личные уведомления</b>\n\nЧтобы подключить уведомления, откройте личный чат с этим ботом и отправьте команду <code>/start</code>.\n\nПосле этого бот сможет писать вам в личку о новых заявках, если ваш деф теоретически успевает прибыть вовремя.'),
                bot.settings_kb(),
            )
        return

    if action == "request_def":
        start_request(chat_id, player, data)
        return

    if action == "send_def":
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        if not isinstance(requests, list):
            requests = []
        now = datetime.now(SERVER_TZ)
        active = []
        changed = False
        for req in requests:
            if req.get("status") != "active":
                continue
            attack = request_datetime(req)
            if attack is not None and attack.timestamp() <= now.timestamp():
                req["status"] = "expired"
                changed = True
            else:
                active.append(req)
        if changed:
            # Expiry is derived state; never block this menu on Git.
            bot.save_json(bot.REQUESTS_FILE, requests)

        # Never edit the pinned defence-centre message into a wizard/menu.
        # Send the interactive flow as a separate topic message instead.
        if not active:
            bot.send(chat_id, bot.tr('<b>🛡 ОТПРАВИТЬ ДЕФ</b>\n\nАктивных заявок нет.'), request_menu())
            return
        bot.send(chat_id, bot.tr('<b>🛡 ОТПРАВИТЬ ДЕФ</b>\n\nВыберите заявку:'), send_def_requests_keyboard(active))
        return

    if action == "delete_request_menu":
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        if not isinstance(requests, list):
            requests = []
        now = datetime.now(SERVER_TZ)
        active = []
        changed = False
        for req in requests:
            if req.get("status") != "active":
                continue
            attack = request_datetime(req)
            if attack is not None and attack.timestamp() <= now.timestamp():
                req["status"] = "expired"
                changed = True
                continue
            active.append(req)
        if changed:
            bot.save_json(bot.REQUESTS_FILE, requests)
            bot.persist_data() if os.environ.get("DEFENCE_ENABLE_GIT_PERSIST") == "1" and os.environ.get("DEFENCE_DEFER_GIT") != "1" else None

        if not active:
            bot.send(
                chat_id,
                bot.tr('<b>🗑 УДАЛИТЬ ЗАЯВКУ</b>\n\nАктивных заявок нет.'),
                request_menu(),
            )
            return

        rows = []
        for req in active:
            rows.append([{
                "text": (bot.tr('🗑 Заявка #') + f'{req['id']}' + ' — ' + f'{req['target_x']}' + '|' + f'{req['target_y']}'),
                "callback_data": f"delete_req:{req['id']}",
            }])
        rows.append([{"text": bot.tr('⬅️ Назад'), "callback_data": "menu"}])
        # Never turn the pinned defence centre into a delete wizard.  All
        # interactive delete navigation lives in a separate transient message.
        bot.send(
            chat_id,
            bot.tr('<b>🗑 УДАЛИТЬ ЗАЯВКУ</b>\n\nВыберите заявку:'),
            bot.kb(rows),
        )
        return

    if action.startswith("delete_req:"):
        req_id = int(action.split(":", 1)[1])
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        req = next(
            (r for r in requests if int(r.get("id", -1)) == req_id and r.get("status") == "active"),
            None,
        )
        if req is None:
            bot.edit(chat_id, msg_id, bot.tr('❌ Эта заявка уже не активна.'), request_menu())
            return

        if int(req.get("requester_id", -1)) != int(user.get("id", -2)):
            bot.edit(
                chat_id,
                msg_id,
                bot.tr('❌ Удалить заявку может только её создатель.'),
                request_menu(),
            )
            return

        bot.edit(
            chat_id,
            msg_id,
            (
                (bot.tr('<b>🗑 УДАЛЕНИЕ ЗАЯВКИ #') + f'{req_id}' + bot.tr('</b>\n\n📍 Цель: ') + f'{village_link(req['target_x'], req['target_y'])}' + bot.tr('\n👤 Игрок: <b>') + f'{html.escape(req['target_player'])}' + bot.tr('</b>\n⚔️ Атака: <b>') + f'{req['attack_time_display']}' + bot.tr('</b>\n🛡 Деф: <b>') + f'{req.get('collected_def', 0)}' + '</b> / <b>' + f'{req['required_def']}' + bot.tr('</b> очков\n\nЗаявка больше не нужна? Она будет снята с активных заявок.'))
            ),
            bot.kb([
                [{"text": bot.tr('✅ Да, удалить заявку'), "callback_data": f"delete_confirm:{req_id}"}],
                [{"text": bot.tr('❌ Отмена'), "callback_data": f"delete_cancel:{req_id}"}],
            ]),
        )
        return

    if action.startswith("delete_cancel:"):
        # Cancellation only closes the delete confirmation. Do not rebuild or
        # re-pin the defence centre from a button click.
        bot.edit(
            chat_id,
            msg_id,
            bot.tr('<b>🛡 ЦЕНТР ДЕФА</b>\n\nУдаление заявки отменено.'),
            request_menu(),
        )
        return

    if action.startswith("delete_confirm:"):
        req_id = int(action.split(":", 1)[1])
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        if not isinstance(requests, list):
            requests = []
        req = next(
            (r for r in requests if int(r.get("id", -1)) == req_id and r.get("status") == "active"),
            None,
        )
        if req is None:
            bot.edit(chat_id, msg_id, bot.tr('❌ Эта заявка уже не активна.'), request_menu())
            return

        if int(req.get("requester_id", -1)) != int(user.get("id", -2)):
            bot.edit(
                chat_id,
                msg_id,
                bot.tr('❌ Удалить заявку может только её создатель.'),
                request_menu(),
            )
            return

        req["status"] = "cancelled"
        req["cancelled_at"] = datetime.now(SERVER_TZ).strftime("%Y-%m-%d %H:%M:%S")
        req["cancelled_by"] = int(user.get("id", 0))
        req["cancelled_by_username"] = user.get("username", "")
        req["cancelled_by_first_name"] = user.get("first_name", "")

        # Save immediately on the VPS. The Worker receives the changed request
        # directly, so deleting a request does not block on VPS git pull/push.
        bot.save_json(bot.REQUESTS_FILE, requests)
        sync_request_to_worker(req)
        refresh_optimal_plans(chat_id=chat_id)

        bot.edit(
            chat_id,
            msg_id,
            (bot.tr('<b>✅ Заявка #') + f'{req_id}' + bot.tr(' удалена.</b>\n\nОна больше не отображается среди активных заявок.')),
            request_menu(),
        )
        # Refresh the existing Telegram centre after the action is complete.
        # Do not create/re-pin another centre merely because a request was deleted.
        refresh_center(chat_id=chat_id, create_if_missing=False)
        return

    if action.startswith("send_req:"):
        req_id = int(action.split(":", 1)[1])
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        req = next((r for r in requests if int(r.get("id", -1)) == req_id and r.get("status") == "active"), None)
        if req is None or request_closed(req):
            bot.edit(chat_id, msg_id, bot.tr('❌ Эта заявка уже закрыта.'), request_menu())
            return
        player["state"] = None
        # This is transient wizard state. Do not block a Telegram button on
        # GitHub pull/rebase/push just to clear it.
        bot.save_json(bot.PLAYERS_FILE, data)
        bot.edit(chat_id, msg_id, send_def_plan_text(player, req), send_def_plan_keyboard(player, req, data))
        return

    if action.startswith("send_amount:"):
        req_id = int(action.split(":", 1)[1])
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        req = next((r for r in requests if int(r.get("id", -1)) == req_id and r.get("status") == "active"), None)
        if req is None or request_closed(req):
            bot.edit(chat_id, msg_id, bot.tr('❌ Эта заявка уже закрыта.'), request_menu())
            return
        player["state"] = {"type": "send_total_amount", "request_id": req_id, "without_timing": without_timing}
        # Wizard state is local runtime state; saving it must be immediate.
        bot.save_json(bot.PLAYERS_FILE, data)
        bot.send(
            chat_id,
            (bot.tr('<b>🛡 ОТПРАВИТЬ ДЕФ #') + f'{req_id}' + bot.tr('</b>\n👤 Аккаунт: <b>') + f'{html.escape(str(bot.player_name(source_player)))}' + bot.tr('</b>\n\n📍 Цель: ') + f'{village_link(req['target_x'], req['target_y'])}' + bot.tr('\n🛡 Осталось закрыть: <b>') + f'{request_remaining(req)}' + bot.tr('</b> очков\n\n'))
            + (bot.tr('⚡ Только учёт очков: без расчёта времени и напоминания.\n') if without_timing else "")
            + bot.tr('Сколько дефа вы фактически отправите?\nВведите количество очков дефа, например: <code>10000</code>'),
            force_reply=True,
        )
        return

    if action.startswith("send_village:"):
        _, req_s, idx_s = action.split(":")
        req_id, village_idx = int(req_s), int(idx_s)
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        req = next((r for r in requests if int(r.get("id", -1)) == req_id and r.get("status") == "active"), None)
        option = next((x for x in village_send_options(source_player, req) if x["idx"] == village_idx), None) if req else None
        if option is None:
            bot.edit(chat_id, msg_id, bot.tr('❌ Эта деревня уже не успевает.'), request_menu())
            return
        old = player.get("state") if isinstance(player.get("state"), dict) else {}
        draft = old.get("draft", []) if int(old.get("request_id", 0) or 0) == req_id else []
        pending_amount = int(old.get("pending_amount", 0) or 0)
        if pending_amount > 0:
            player["state"] = {
                "type": "send_village_amount",
                "request_id": req_id,
                "village_idx": village_idx,
                "draft": draft,
                "pending_amount": pending_amount,
            }
            bot.save_players(data)
            bot.edit(
                chat_id,
                msg_id,
                (bot.tr('<b>🚨 Когда отправлять</b>\n\n🏘 <b>') + f'{option['village'].get('coordinates', '?')}' + '</b> → 🎯 <b>' + f'{req['target_x']}' + ' ' + f'{req['target_y']}' + '</b>\n🛡 <b>' + f'{pending_amount}' + bot.tr('</b> очков\n\nВыбери вариант:')),
                speed_variant_keyboard(req_id, village_idx, list(option["variants"])),
            )
            return
        player["state"] = {"type": "send_village_amount", "request_id": req_id, "village_idx": village_idx, "draft": draft}
        bot.save_players(data)
        bot.send(
            chat_id,
            ('<b>🏘 ' + f'{option['village'].get('coordinates', '?')}' + bot.tr('</b>\n🛡 В настройках указано: <b>') + f'{option['max_def']}' + bot.tr('</b> очков дефа\n\nСколько отправите фактически?\n\n💡 Пехота = 1 очко · Конница = 2 очка')),
            force_reply=True,
        )
        return

    if action.startswith("send_speed:"):
        _, req_s, idx_s, mode = action.split(":")
        req_id, village_idx = int(req_s), int(idx_s)
        state = player.get("state") or {}
        if state.get("type") != "send_village_amount" or int(state.get("request_id", 0)) != req_id or int(state.get("village_idx", -1)) != village_idx:
            bot.edit(chat_id, msg_id, bot.tr('❌ План отправки устарел. Начните выбор заново.'), request_menu())
            return
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        req = next((r for r in requests if int(r.get("id", -1)) == req_id and r.get("status") == "active"), None)
        option = next((x for x in village_send_options(source_player, req) if x["idx"] == village_idx), None) if req else None
        variant = next((v for v in option["variants"] if v["key"] == mode), None) if option else None
        pending_amount = int(state.get("pending_amount", 0) or 0)
        if variant is None:
            bot.edit(chat_id, msg_id, bot.tr('❌ Этот вариант уже не успевает.'), request_menu())
            return
        deadline = variant["deadline"]
        reminder = shift_game_seconds(deadline, -300)
        draft = list(state.get("draft", []))
        draft.append({
            "village_idx": village_idx,
            "village": option["village"].get("coordinates", ""),
            "def_points": int(state["pending_amount"]),
            "speed_mode": mode,
            "gear_label": variant.get("label", ""),
            "deadline_at": deadline.strftime("%Y-%m-%d %H:%M:%S"),
            "deadline": deadline.strftime("%H:%M:%S"),
            "reminder_at": reminder.strftime("%Y-%m-%d %H:%M:%S"),
            "reminder_at_ms": int(reminder.timestamp() * 1000),
            "deadline_at_ms": int(deadline.timestamp() * 1000),
            "reminder_time": reminder.strftime("%H:%M:%S"),
            "reminder_sent": False,
        })
        player["state"] = {"type": "send_draft", "request_id": req_id, "draft": draft}
        bot.save_players(data)
        used = [x["village_idx"] for x in draft]
        can_add = any(x["idx"] not in used for x in village_send_options(source_player, req))
        callback_query(dict(q, id=None, data=f"send_finish:{req_id}"))
        return

    if action.startswith("send_add:"):
        req_id = int(action.split(":", 1)[1])
        state = player.get("state") or {}
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        req = next((r for r in requests if int(r.get("id", -1)) == req_id and r.get("status") == "active"), None)
        if req is None or int(state.get("request_id", 0) or 0) != req_id:
            bot.edit(chat_id, msg_id, bot.tr('❌ План отправки устарел.'), request_menu())
            return
        used = [x["village_idx"] for x in state.get("draft", [])]
        bot.edit(chat_id, msg_id, bot.tr('<b>🏘 Выберите ещё одну деревню:</b>'), send_village_keyboard(source_player, req, used))
        return

    if action.startswith("send_finish:"):
        req_id = int(action.split(":", 1)[1])
        state = player.get("state") or {}
        draft = list(state.get("draft", []))
        requests = bot.load_json(bot.REQUESTS_FILE, [])
        req = next((r for r in requests if int(r.get("id", -1)) == req_id and r.get("status") == "active"), None)
        if req is None or not draft or int(state.get("request_id", 0) or 0) != req_id:
            bot.edit(chat_id, msg_id, bot.tr('❌ План отправки пуст или заявка уже закрыта.'), request_menu())
            return
        total = sum(int(x["def_points"]) for x in draft)
        req.setdefault("contributions", []).append({
            **pledge_identity(player, source_player, user), "def_points": total,
            "plan": draft, "created_at": datetime.now(SERVER_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        })
        req["collected_def"] = int(req.get("collected_def", 0) or 0) + total
        if request_closed(req):
            req["status"] = "closed"
        bot.save_json(bot.REQUESTS_FILE, requests)
        if sync_request_to_worker(req) is None:
            bot.edit(chat_id, msg_id, bot.tr('❌ Не удалось сохранить отправку дефа. Попробуйте ещё раз.'), request_menu())
            return
        bot.save_json(bot.REQUESTS_FILE, requests)
        accepted_contribution = req.get("contributions", [])[-1] if req.get("contributions") else None
        if accepted_contribution:
            schedule_defence_reminders(req, accepted_contribution)
        refresh_optimal_plans(chat_id=chat_id)
        player["state"] = None
        bot.save_players(data)
        accepted_total = int(accepted_contribution.get("def_points", 0) or 0) if accepted_contribution else 0
        accepted_draft = accepted_contribution.get("plan", []) if accepted_contribution else []
        result = draft_summary({"draft": accepted_draft or draft}, req) + pledge_account_text(accepted_contribution or {}) + (bot.tr('\n\n✅ Записано: <b>') + f'{accepted_total}' + bot.tr('</b> очков.'))
        if req.get("status") != "closed":
            result += (bot.tr('\nОсталось: <b>') + f'{request_remaining(req)}' + bot.tr('</b> очков.'))
        menu = request_menu()
        if req.get("status") == "active":
            menu = bot.kb([[{"text": bot.tr('➕ Отправить ещё деф'), "callback_data": f"send_req:{req_id}"}]])
        bot.edit(chat_id, msg_id, result, menu)
        refresh_center(chat_id=chat_id, create_if_missing=True)
        return

    if action == "request_cancel":
        player["state"] = None
        save_request_wizard_state(data)
        bot.edit(chat_id, msg_id, bot.tr('<b>🛡 ЗАПРОС НА ДЕФ</b>\n\nЗаявка отменена.'), request_menu())
        return

    if action in ("request_date_today", "request_date_tomorrow"):
        now = datetime.now(SERVER_TZ)
        selected = now if action == "request_date_today" else now + timedelta(days=1)
        selected_date = selected.date()
        player["state"]["attack_date"] = selected_date.strftime("%Y-%m-%d")
        player["state"]["attack_date_display"] = selected_date.strftime("%d.%m.%Y")
        player["state"]["type"] = "request_attack_time"
        save_request_wizard_state(data)
        try:
            bot.edit(
                chat_id,
                msg_id,
                (bot.tr('📅 Дата атаки: <b>') + f'{selected_date.strftime('%d.%m.%Y')}' + '</b>'),
            )
        except Exception:
            pass
        bot.send(
            chat_id,
            (bot.tr('📅 Дата атаки: <b>') + f'{selected_date.strftime('%d.%m.%Y')}' + bot.tr('</b>\n\n⏰ Введите время атаки по времени сервера Travian.\nФормат: <code>22:30:45</code>')),
            force_reply=True,
        )
        return

    if action == "request_confirm":
        submission_key=f"telegram:{chat_id}:{msg_id}:{user['id']}"
        requests=bot.load_json(bot.REQUESTS_FILE,[])
        if not isinstance(requests,list):requests=[]
        saved=next((r for r in requests if r.get('submission_key')==submission_key and str(r.get('requester_id'))==str(user['id'])),None)
        receipt=player.get('last_request_confirmation') or {}
        if saved is None and receipt.get('submission_key')==submission_key:
            saved=next((r for r in requests if r.get('id')==receipt.get('request_id')),None)
        if saved is not None:
            current_state=player.get('state') or {}
            if current_state.get('type')=='request_confirm' and current_state.get('confirmation_message_id',msg_id)==msg_id and current_state.get('confirmation_chat_id',chat_id)==chat_id:
                player['state']=None
            player['last_request_confirmation']={'submission_key':submission_key,'request_id':saved['id']}
            save_request_wizard_state(data)
            try:bot.edit(chat_id,msg_id,(bot.tr('<b>✅ Заявка #') + f'{saved['id']}' + bot.tr(' уже создана.</b>\n\nПовторно создавать её не нужно.')),request_menu())
            except Exception:print('Request already committed; repeated confirmation edit skipped',flush=True)
            try:refresh_center(chat_id=chat_id,create_if_missing=True)
            except Exception:print('Request committed; centre refresh deferred',flush=True)
            return
        state=player.get('state') or {}
        bound_message=state.get('confirmation_message_id')
        bound_chat=state.get('confirmation_chat_id')
        if state.get('type')!='request_confirm' or (bound_message is not None and (bound_message!=msg_id or bound_chat!=chat_id)):
            # Old/shared confirmation buttons must never overwrite a successful
            # confirmation or submit the user's newer unrelated wizard.
            bot.answer_callback(q.get('id'),bot.tr('Это старое подтверждение. Откройте актуальную форму заявки.'))
            return
        fields=('target_x','target_y','attack_time','required_def')
        saved=next((r for r in requests if r.get('status')=='active' and str(r.get('requester_id'))==str(user['id']) and all(r.get(k)==state.get(k) for k in fields)),None)
        created=saved is None
        if saved is None:
            req={
                'id':None,'submission_key':submission_key,
                'requester_id':int(user['id']),'requester_username':user.get('username',''),
                'requester_first_name':bot.telegram_member_tag(user.get('id')) or user.get('first_name',''),
                'target_x':state['target_x'],'target_y':state['target_y'],'target_player':state['target_player'],
                'attack_time':state['attack_time'],'attack_time_display':state['attack_time_display'],
                'required_def':state['required_def'],'status':'active',
                'created_at':datetime.now(SERVER_TZ).strftime('%Y-%m-%d %H:%M:%S')}
            result=sync_request_to_worker(req)
            if result is None or req.get('id') is None:
                # A timeout may happen after the local service committed.
                current=bot.load_json(bot.REQUESTS_FILE,[])
                req=next((r for r in current if r.get('submission_key')==submission_key),None)
                if req is None:
                    bot.edit(chat_id,msg_id,bot.tr('❌ Не удалось сохранить заявку. Повторите попытку — дубликат не создастся.'),bot.kb([[{'text':bot.tr('🔄 Повторить сохранение'),'callback_data':'request_confirm'}]]))
                    return
            saved=req
        player['last_request_confirmation']={'submission_key':submission_key,'request_id':saved['id']}
        player['state']=None
        save_request_wizard_state(data)
        # Acknowledge the committed request before slow notification/planning work.
        try:bot.edit(chat_id,msg_id,(bot.tr('<b>✅ Заявка #') + f'{saved['id']}' + bot.tr(' создана.</b>\n\nОна добавлена в Центр дефа.')),request_menu())
        except Exception:print('Request committed; confirmation edit will recover on retry',flush=True)
        try:refresh_center(chat_id=chat_id,create_if_missing=True)
        except Exception:print('Request committed; centre refresh deferred',flush=True)
        if created:
            try:notify_eligible_defenders(saved)
            except Exception:print('Request committed; notification step failed',flush=True)
            try:refresh_optimal_plans(chat_id=chat_id)
            except Exception:print('Request committed; planning refresh deferred',flush=True)
        return

    return _original_callback_query(q)


def handle_update(message=None, callback=None):
    if message is not None and bot.ignore_telegram_command(message):return
    current=message or (callback or {}).get('message') or {}
    user=(callback or {}).get('from') or current.get('from') or {}
    profile=bot.players().get(str(user.get('id'))) or {}
    with bot.language_scope(profile):
        if bot.handle_language(message,callback):return
        return _handle_localized_update(message,callback)


def _handle_localized_update(message=None, callback=None):
    if callback is not None:
        callback_query(callback)
    elif message is not None:
        process_text(message)


def env_message():
    text = os.environ.get("MESSAGE_TEXT", "")
    if not text:
        return None
    return {
        "message_id": int(os.environ.get("MESSAGE_ID", "0") or 0),
        "chat": {"id": int(os.environ.get("CHAT_ID", "0") or 0)},
        "from": {
            "id": int(os.environ.get("USER_ID", "0") or 0),
            "username": os.environ.get("USERNAME", ""),
            "first_name": os.environ.get("FIRST_NAME", ""),
        },
        "text": text,
        "message_thread_id": int(os.environ.get("THREAD_ID", str(bot.THREAD_ID)) or bot.THREAD_ID),
    }


def env_callback():
    data = os.environ.get("CALLBACK_DATA", "")
    if not data:
        return None
    return {
        "id": os.environ.get("CALLBACK_ID", ""),
        "data": data,
        "from": {
            "id": int(os.environ.get("USER_ID", "0") or 0),
            "username": os.environ.get("USERNAME", ""),
            "first_name": os.environ.get("FIRST_NAME", ""),
        },
        "message": {
            "message_id": int(os.environ.get("MESSAGE_ID", "0") or 0),
            "chat": {"id": int(os.environ.get("CHAT_ID", "0") or 0)},
            "message_thread_id": int(os.environ.get("THREAD_ID", str(bot.THREAD_ID)) or bot.THREAD_ID),
        },
    }


bot.main_menu = request_menu
bot.process_text = process_text
bot.callback_query = callback_query

if __name__ == "__main__":
    action = os.environ.get("ACTION", "refresh_center")
    if action == "refresh_center":
        refresh_center(chat_id=os.environ.get("CHAT_ID") or None, create_if_missing=False)
    elif action == "callback":
        callback = env_callback()
        if callback:
            handle_update(callback=callback)
        refresh_center(chat_id=os.environ.get("CHAT_ID") or None, create_if_missing=False)
    elif action == "message":
        message = env_message()
        if message:
            handle_update(message=message)
        refresh_center(chat_id=os.environ.get("CHAT_ID") or None, create_if_missing=False)


