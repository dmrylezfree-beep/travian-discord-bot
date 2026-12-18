"""Pure, deterministic scheduling primitives; no Telegram or game requests.

One sortie per registered village and one hero per game account per operation.
Unique artefacts have first priority; clearing armies always carry their hero.
Small cases use exhaustive search; large cases return a bounded beam incumbent.
"""
import math
from itertools import combinations
import time

KINDS = {'cata': 'Катоточка', 'off': 'Оффка с катапультами',
         'horse': 'Конка', 'treasury': 'Сокровищница'}
UNIQUE_SINGLE_CROP = 60_000
UNIQUE_PAIR_CROP = 90_000
UNIQUE_CAVALRY_CROP = 40_000
UNIQUE_CROP_HINT = (
    "Для уникального нужен офф от 60000 кропа, конка от 40000 или два пробоя суммарно от 90000."
)

SIZES = {'small': 'малый', 'large': 'большой', 'unique': 'уникальный'}


def distance(a, b):
    dx, dy = abs(a['x'] - b['x']), abs(a['y'] - b['y'])
    return math.hypot(min(dx, 401 - dx), min(dy, 401 - dy))


def travel(point, target):
    d = distance(point, target)
    speed = point['speed'] * point.get('multiplier', 1)
    bonus = 1 + .2 * point['arena'] + (point.get('boots', 0) if point.get('hero') else 0)
    return max(1, math.floor(3600 * (min(d, 20) / speed + max(0, d - 20) / speed / bonus) + .5))


def resources(point, hero=None):
    r = {f"c:{point['x']}:{point['y']}" if point['kind']=='cata' else f"v:{point['x']}:{point['y']}"}
    if point.get('hero') if hero is None else hero:
        account = f"game:{point['player_id']}" if point.get('player_id') else f"telegram:{point['owner']}"
        r.add('h:' + account)
    return r


def validate_point(p):
    if p.get('kind') not in KINDS:
        raise ValueError('Неизвестный тип точки.')
    if not all(type(p.get(k)) is int and -200 <= p[k] <= 200 for k in ('x', 'y')):
        raise ValueError('Координаты должны быть целыми числами от −200 до 200.')
    if not 0 <= p.get('arena', -1) <= 20 or not 1 <= p.get('speed', 0) <= 100:
        raise ValueError('Арена: 0–20. Базовая скорость: 1–100.')
    if p.get('boots', 0) not in (0, .25, .5, .75) or p.get('multiplier', 1) not in (1, 1.5, 2):
        raise ValueError('Неверный бонус скорости.')
    if not 0 <= p.get('cats', 0) <= 1000000 or not 0 <= p.get('power', 0) <= 10**10:
        raise ValueError('Неверная сила армии или число катапульт.')
    if p.get('treasury', 0) not in (0, 10, 20):
        raise ValueError('Сокровищница: 0, 10 или 20.')
    if p['kind'] == 'horse' and p.get('cats', 0):
        raise ValueError('Конка не должна содержать катапульты.')
    if p['kind'] == 'cata' and not p.get('cats') and not p.get('quick'):
        raise ValueError('Укажите число катапульт.')
    if p['kind'] == 'treasury' and (not p.get('hero') or not p.get('treasury')):
        raise ValueError('Для захватчика нужны герой и пустая сокровищница.')
    if (p['kind'] == 'cata' or (p['kind']=='off' and p.get('siege','cata')=='cata')) and p['speed'] > 3:
        raise ValueError('Базовая скорость волны с катапультами на ×1 не выше 3. Бонус артефакта указывается отдельно.')
    if not math.isfinite(p.get('ready', 0)) or p.get('ready', 0) < 0:
        raise ValueError('Неверное время готовности.')


def target_priority(target):
    if target['size']=='unique':return 0
    if target['x']<=0 or target['y']<=0:return 1
    return target['priority']+1


def candidates(points, target, settings, start, cap=160):
    point_kinds = {point['id']: point['kind'] for point in points}

    def single_crop_minimum(kind):
        return UNIQUE_CAVALRY_CROP if kind == 'horse' else UNIQUE_SINGLE_CROP

    gap = settings['gap']
    cats_needed = 60
    level = 10 if target['size'] == 'small' else 20
    eligible = [dict(p, hero=True) if p['kind'] in ('off','horse') else dict(p,hero=False) if p['kind']=='cata' else dict(p) for p in points if p.get('active', True)]
    for p in eligible:
        if p['kind'] in ('off','horse') and not p.get('treasury_configured'):
            p['treasury']=max([p.get('treasury',0)]+[h.get('treasury',0) for h in eligible if h['kind']=='treasury' and (h['x'],h['y'])==(p['x'],p['y']) and resources(h,hero=True) & resources(p,hero=True) == resources(p,hero=True)])
    # An offence registered with siege may also leave siege at home.
    # Variants share village and hero resources, so only one can be selected.
    variants=[]
    for p in eligible:
        if p['kind']=='off' and p.get('siege','cata')!='none' and p.get('tribe_id') in (1,2,3):
            variants.append(dict(p,id=str(p['id'])+':infantry',source_id=p['id'],
                                 speed=6 if p['tribe_id']==3 else 7,cats=0,siege='none'))
    eligible += variants
    cleaners = [p for p in eligible if p['kind'] in ('off', 'horse')]
    siege = [p for p in eligible if p['kind'] in ('off', 'cata') and p.get('siege','cata')=='cata' and ((p['kind']=='off' and p.get('quick')) or p['cats'] >= cats_needed)]
    holders = [p for p in eligible if p.get('hero') and p.get('treasury', 0) >= level]
    if not cleaners:
        return [], 'Нет свободного пробоя.', False
    if not siege:
        return [], f'Нет точки с {cats_needed} катапультами.', False
    if not holders:
        return [], f'Нет захватчика с пустой сокровищницей {level}.', False
    trimmed = any(len(role) > 24 for role in (cleaners, siege, holders))
    def nearby(role):
        return sorted(role, key=lambda p: (max(start, p.get('ready', 0)) + travel(p, target), str(p['id'])))[:24]
    cleaners, siege, holders = map(nearby, (cleaners, siege, holders))
    result = []
    times = {p['id']: travel(p, target) for p in eligible}

    def earliest(p):
        return max(start, p.get('ready', 0)) + times[p['id']]

    def wave(p, role, arrival, hero=None):
        return {'point': p.get('source_id',p['id']), 'speed':p['speed'], 'siege':p.get('siege','cata' if p['kind'] in ('off','cata') else 'none'), 'owner': p['owner'], 'nick': p['nick'],
                'x': p['x'], 'y': p['y'], 'role': role,
                'hero': p.get('hero', False) if hero is None else hero,
                'cats': cats_needed if role in ('combined', 'cata', 'all') else 0,
                'power': 0, 'crop':int(p.get('crop',0) or 0),
                'provisional': bool(p.get('quick') or p.get('arena_source') == 'unknown'),
                'depart': int(arrival - times[p['id']]), 'arrive': int(arrival),
                'travel': times[p['id']]}

    def add(used, waves, arrival, power):
        if target['size']=='unique':
            clears=[w for w in waves if w['role'] in ('clean','combined','all')]
            if len(clears)==1:
                if clears[0]['crop'] < single_crop_minimum(point_kinds[clears[0]['point']]):return
            elif len(clears)==2:
                if len({w['point'] for w in clears})!=2 or sum(w['crop'] for w in clears) < UNIQUE_PAIR_CROP:return
            else:return
        if target.get('deadline') and arrival > target['deadline']:
            return
        result.append({'target': target['id'], 'priority': target_priority(target),
                       'resources': sorted(used), 'waves': waves,
                       'arrival': int(arrival), 'power': power})

    for p in cleaners:
        if p in siege and p in holders:
            a = earliest(p)
            add(resources(p), [wave(p, 'all', a)], a, 0)
        if p in siege and p.get('treasury',0) < level:
            for h in holders:
                if h['kind']!='treasury':continue
                rp,rh=resources(p),resources(h)
                if rp & rh:continue
                a=max(earliest(p)+gap,earliest(h))
                add(rp|rh,[wave(p,'combined',a-gap),wave(h,'capture',a)],a,0)
        # A train starts with a fast clear, without catapults or rams.
        if p.get('siege', 'none' if p['kind']=='horse' else 'cata') != 'none' or p.get('cats',0) or p['speed'] < 6:
            continue
        for s in siege:
            if s['kind']!='cata':continue
            rp,rs=resources(p),resources(s)
            if rp & rs:continue
            used=rp|rs
            for h in holders:
                if h['kind']!='treasury':continue
                rh=resources(h)
                if used & rh:continue
                a=max(earliest(p)+2*gap,earliest(s)+gap,earliest(h))
                waves=[wave(p,'clean',a-2*gap),wave(s,'cata',a-gap),wave(h,'capture',a)]
                add(used|rh,waves,a,0)
    if target['size']=='unique':
        pairs=[]
        needs_partner = [
            point for point in cleaners
            if 0 < int(point.get('crop', 0) or 0) < single_crop_minimum(point['kind'])
        ]
        for first,second in combinations(needs_partner,2):
            if resources(first)&resources(second):continue
            if int(first.get('crop',0) or 0)+int(second.get('crop',0) or 0) < UNIQUE_PAIR_CROP:continue
            pairs.append((first,second))
        pairs.sort(key=lambda group:max(earliest(p) for p in group))
        if len(pairs)>48:trimmed=True
        def fast_clear(p):
            return p.get('siege','none' if p['kind']=='horse' else 'cata')=='none' and not p.get('cats',0) and p['speed']>=6
        def schedule(sequence):
            arrival=max(earliest(p)+(len(sequence)-1-i)*gap for i,(p,role) in enumerate(sequence))
            waves=[wave(p,role,arrival-(len(sequence)-1-i)*gap) for i,(p,role) in enumerate(sequence)]
            used=set()
            for p,role in sequence:
                r=resources(p)
                if used&r:return
                used|=r
            add(used,waves,arrival,0)
        for group in pairs[:48]:
            # One army can clear and demolish after the other army's clear.
            for last in group:
                first=group[1] if last is group[0] else group[0]
                if last not in siege or not fast_clear(first):continue
                if last in holders:
                    schedule([(first,'clean'),(last,'all')])
                elif last.get('treasury',0)<level:
                    for holder in holders:
                        if holder['kind']=='treasury':schedule([(first,'clean'),(last,'combined'),(holder,'capture')])
            # Two fast clears, followed by a catapult point and capture hero.
            if not all(fast_clear(p) for p in group):continue
            ordered=sorted(group,key=earliest)
            for cat in siege:
                if cat['kind']!='cata':continue
                for holder in holders:
                    if holder['kind']=='treasury':schedule([(ordered[0],'clean'),(ordered[1],'clean'),(cat,'cata'),(holder,'capture')])
    if not result and target['size']=='unique' and not any(int(p.get('crop',0) or 0) >= single_crop_minimum(p['kind']) for p in cleaners) and not pairs:
        return [], UNIQUE_CROP_HINT, trimmed
    if not result:
        return [], 'Конфликт героя/деревни либо невозможно уложиться в срок.', trimmed
    # One best route per exact resource set; a slower route has no benefit here.
    best = {}
    for c in result:
        k = tuple(c['resources'])
        if k not in best or (c['arrival'], c['power']) < (best[k]['arrival'], best[k]['power']):
            best[k] = c
    result = sorted(best.values(), key=lambda c: (c['arrival'], c['power'], c['resources']))
    truncated = len(result) > cap
    # Keep resource diversity, so slower participants are not eliminated wholesale.
    if truncated:
        chosen = result[:cap // 2]
        seen = set(r for c in chosen for r in c['resources'])
        for c in result[cap // 2:]:
            if set(c['resources']) - seen:
                chosen.append(c)
                seen.update(c['resources'])
                if len(chosen) == cap:
                    break
        if len(chosen) < cap:
            keys = {tuple(c['resources']) for c in chosen}
            chosen.extend(c for c in result if tuple(c['resources']) not in keys)
        result = sorted(chosen[:cap], key=lambda c: (c['arrival'], c['power']))
    return result, '', truncated or trimmed


def score(choices, start):
    counts, durations = [0]*5, [0]*5
    for c in choices:
        i = c['priority']
        counts[i] += 1
        durations[i] += c['arrival'] - start
    return tuple(value for n,duration in zip(counts,durations) for value in (-n,duration)) + (
        sum(len(c.get('waves', ())) for c in choices if c['priority'] == 0),
    )


def solve(points, targets, settings, start, seconds=4, width=64):
    """Lexicographic count by priority, then total capture time, then army power.

    A beam incumbent is always returned. Exhaustive search is attempted only for
    small target sets and reports optimality only when every branch was visited
    and no candidates were removed. No army can be reused within one plan.
    """
    capacities={}
    for point in points:
        if point['kind']=='cata' and point.get('active',True):
            pool=f"c:{point['x']}:{point['y']}"
            capacities[pool]=max(capacities.get(pool,0),int(point.get('cats',0))//60)
    def reserve(used, requested):
        result=set(used)
        for resource in sorted(requested):
            if resource.startswith('c:'):
                if 'v:'+resource[2:] in result:return None
                slot=0
                while f'{resource}:{slot}' in result:slot+=1
                if slot>=capacities.get(resource,0):return None
                result.add(f'{resource}:{slot}')
            else:
                if resource in result:return None
                if resource.startswith('v:') and any(r.startswith('c:'+resource[2:]+':') for r in result):return None
                result.add(resource)
        return frozenset(result)
    begin = time.monotonic()
    options, reasons, clipped = {}, {}, False
    for t in targets:
        choices, why, cut = candidates(points, t, settings, start)
        options[t['id']] = choices
        clipped |= cut
        if why:
            reasons[str(t['id'])] = why
    ordered = sorted(targets, key=lambda t: (target_priority(t), len(options[t['id']]), t['id']))
    # State: occupied resources and chosen candidates. Merge identical footprints.
    states = [(frozenset(), [])]
    for t in ordered:
        merged = {}
        for used, chosen in states:
            possibilities = [(used, chosen)]
            for c in options[t['id']]:
                r = reserve(used,c['resources'])
                if r is not None:
                    possibilities.append((r, chosen + [c]))
            for r, cs in possibilities:
                value = score(cs, start)
                if r not in merged or value < merged[r][0]:
                    merged[r] = (value, cs)
        ranked = sorted(merged.items(), key=lambda item: item[1][0])[:width]
        states = [(r, cs) for r, (_, cs) in ranked]
    incumbent = min((cs for _, cs in states), key=lambda cs: score(cs, start))
    optimal = False
    if len(ordered) <= 10:
        deadline = time.monotonic() + seconds
        complete = True

        def dfs(i, used, chosen):
            nonlocal incumbent, complete
            if time.monotonic() >= deadline:
                complete = False
                return
            if i == len(ordered):
                if score(chosen, start) < score(incumbent, start):
                    incumbent = list(chosen)
                return
            for c in options[ordered[i]['id']]:
                r = reserve(used,c['resources'])
                if r is not None:
                    dfs(i + 1, r, chosen + [c])
                if not complete:
                    return
            dfs(i + 1, used, chosen)

        dfs(0, set(), [])
        optimal = complete and not clipped
    selected = {c['target'] for c in incumbent}
    for t in targets:
        if t['id'] not in selected and str(t['id']) not in reasons:
            reasons[str(t['id'])] = 'Ресурсы назначены другим целям с учётом приоритетов.'
    return {'choices': sorted(incumbent, key=lambda c: (c['priority'], c['arrival'], c['target'])),
            'unassigned': reasons, 'optimal': optimal, 'candidate_limit': clipped,
            'elapsed': round(time.monotonic() - begin, 3), 'start': int(start)}
