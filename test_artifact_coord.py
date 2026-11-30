import json
import tempfile
import unittest
from pathlib import Path

from artifact_planner import distance, travel, solve, candidates, validate_point, score
from artifact_coord_bot import Bot, OWNER, GROUP, TOPIC, ApiError, coords, parse_targets, parse_date, parse_points, date

NOW = 1806580800
SETTINGS = {'power': {'small': 100000, 'large': 200000, 'unique': 300000}, 'cats': 55, 'gap': 2, 'release': NOW}


def point(i, owner=None, kind='off', **kw):
    return dict({'id': i, 'owner': owner or i, 'nick': f'Player {i}', 'kind': kind,
                 'x': i, 'y': 0, 'arena': 0, 'speed': 3 if kind in ('off', 'cata') else 14,
                 'power': 500000 if kind in ('off', 'horse') else 0,
                 'cats': 60 if kind in ('off', 'cata') else 0, 'hero': kind == 'treasury',
                 'treasury': 20 if kind == 'treasury' else 0, 'boots': 0,
                 'multiplier': 1, 'ready': 0, 'active': True}, **kw)


def target(i=1, **kw):
    return dict({'id': i, 'x': 10, 'y': 0, 'size': 'small', 'priority': 1, 'name': 'Test', 'deadline': 0}, **kw)


class TravelTests(unittest.TestCase):
    def test_wrap(self):
        self.assertEqual(distance({'x': 200, 'y': 200}, {'x': -200, 'y': -200}), 2**.5)

    def test_twenty_fields(self):
        p = point(1, x=0, arena=20, speed=3, hero=True, boots=.75)
        self.assertEqual(travel(p, target(x=20)), 24000)
        self.assertEqual(travel(p, target(x=40)), round(3600 * (20/3 + 20/3/5.75)))
        p['multiplier'] = 2
        self.assertEqual(travel(p, target(x=20)), 12000)

    def test_boots_without_hero(self):
        a = point(1, hero=False, boots=.75)
        b = dict(a, boots=0)
        self.assertEqual(travel(a, target(x=50)), travel(b, target(x=50)))

    def test_coords_unicode(self):
        self.assertEqual(coords('\u202d(20|−34)\u202c'), (20, -34))
        with self.assertRaises(ValueError):
            coords('201|0')

    def test_server_time(self):
        self.assertEqual(parse_date('30.11.2026 15:00:00') - parse_date('30.11.2026 14:00:00'), 3600)
        from datetime import datetime, timezone
        winter = int(datetime(2026,1,1,12,tzinfo=timezone.utc).timestamp())
        self.assertEqual(parse_date('01.01.2026 12:00:00'), winter)
        self.assertIn('12:00:00 сервер', date(winter))
        self.assertEqual(parse_date('01.07.2026 12:00:00'), int(datetime(2026,7,1,11,tzinfo=timezone.utc).timestamp()))


class PlannerTests(unittest.TestCase):
    def test_combined_and_capture(self):
        ps = [point(1), point(2, kind='treasury')]
        r = solve(ps, [target()], SETTINGS, NOW, seconds=.1)
        self.assertTrue(r['optimal'])
        waves = r['choices'][0]['waves']
        self.assertEqual([w['role'] for w in waves], ['combined', 'capture'])
        self.assertEqual(waves[1]['arrive'] - waves[0]['arrive'], 2)
        self.assertTrue(all(w['depart'] >= NOW for w in waves))

    def test_three_waves(self):
        ps = [point(1, kind='horse'), point(2, kind='cata'), point(3, kind='treasury')]
        waves = solve(ps, [target()], SETTINGS, NOW, seconds=.1)['choices'][0]['waves']
        self.assertEqual([w['role'] for w in waves], ['clean', 'cata', 'capture'])
        self.assertEqual([waves[i+1]['arrive'] - waves[i]['arrive'] for i in range(2)], [2, 2])

    def test_all_in_one(self):
        ps = [point(1, hero=True, treasury=20)]
        r = solve(ps, [target()], SETTINGS, NOW, seconds=.1)
        self.assertEqual(r['choices'][0]['waves'][0]['role'], 'all')

    def test_same_hero_in_two_villages(self):
        ps = [point(1, owner=7), point(2, owner=8), point(3, owner=9, kind='treasury'), point(4, owner=9, kind='treasury')]
        r = solve(ps, [target(), target(2, x=11)], SETTINGS, NOW, seconds=.1)
        self.assertEqual(len(r['choices']), 1)

    def test_hero_in_cleaner_cannot_capture_elsewhere(self):
        ps = [point(1, owner=7, hero=True), point(2, owner=7, kind='treasury')]
        self.assertFalse(solve(ps, [target()], SETTINGS, NOW, seconds=.1)['choices'])

    def test_duplicate_roles_same_village(self):
        ps = [point(1), point(2, x=1, owner=1), point(3, kind='treasury'), point(4, kind='treasury')]
        r = solve(ps, [target(), target(2)], SETTINGS, NOW, seconds=.1)
        self.assertEqual(len(r['choices']), 1)

    def test_priority_beats_proximity(self):
        ps = [point(1), point(2, kind='treasury')]
        r = solve(ps, [target(1, x=2, priority=3), target(2, x=100, priority=1)], SETTINGS, NOW, seconds=.1)
        self.assertEqual(r['choices'][0]['target'], 2)

    def test_global_assignment_preserves_large_holder(self):
        ps = [point(1), point(2), point(3, kind='treasury', treasury=20), point(4, kind='treasury', treasury=10, x=-100)]
        r = solve(ps, [target(), target(2, size='large')], SETTINGS, NOW, seconds=.5)
        self.assertEqual(len(r['choices']), 2)
        small = next(c for c in r['choices'] if c['target'] == 1)
        self.assertEqual(small['waves'][-1]['point'], 4)

    def test_no_unknown_defence(self):
        settings = dict(SETTINGS, power={'small': 0, 'large': 0, 'unique': 0})
        r = solve([point(1), point(2, kind='treasury')], [target()], settings, NOW, seconds=.1)
        self.assertFalse(r['choices'])
        self.assertIn('порог', r['unassigned']['1'].lower().replace('минимальный пробой', 'порог'))

    def test_deadline_and_ready(self):
        ps = [point(1, ready=NOW + 10000), point(2, kind='treasury')]
        r = solve(ps, [target(deadline=NOW + 1000)], SETTINGS, NOW, seconds=.1)
        self.assertFalse(r['choices'])
        r = solve(ps, [target()], SETTINGS, NOW, seconds=.1)
        self.assertGreaterEqual(r['choices'][0]['waves'][0]['depart'], NOW+10000)

    def test_inactive_and_strength(self):
        self.assertFalse(solve([point(1, active=False), point(2, kind='treasury')], [target()], SETTINGS, NOW, seconds=.1)['choices'])
        self.assertFalse(solve([point(1, power=99), point(2, kind='treasury')], [target()], SETTINGS, NOW, seconds=.1)['choices'])

    def test_validation(self):
        validate_point(point(1))
        for p in [point(1, speed=4), point(1, x=201), point(1, kind='treasury', treasury=0)]:
            with self.assertRaises(ValueError):
                validate_point(p)


class BotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.calls = []
        self.blocked = set()
        def call(method, **kw):
            self.calls.append((method, kw))
            if method == 'getChatMember':
                return {'status': 'member'}
            if method == 'sendMessage' and kw['chat_id'] in self.blocked:
                raise ApiError(403)
            return {'message_id': len(self.calls)}
        self.bot = Bot(Path(self.tmp.name)/'test.sqlite', call, clock=lambda: NOW)
        with self.bot.db:
            self.bot.put('settings', SETTINGS)

    def tearDown(self):
        self.bot.db.close()
        self.tmp.cleanup()

    def fixture(self):
        with self.bot.db:
            for p in [point(1), point(2, kind='treasury')]:
                self.bot.db.execute('INSERT INTO points(owner,data) VALUES(?,?)', (p['owner'], json.dumps(p)))
            self.bot.db.execute('INSERT INTO targets(data) VALUES(?)', (json.dumps(target()),))

    def publish(self):
        self.fixture()
        self.bot.calculate(OWNER)
        self.bot.publish(OWNER, 1)

    def test_import_atomic_validation(self):
        self.bot.session(OWNER, {'mode': 'import'})
        with self.assertRaises(ValueError):
            self.bot.message(OWNER, '(1|2); малый; speed; 1\nbroken')
        self.assertEqual(self.bot.targets(), [])
        self.bot.message(OWNER, '(1|2); малый; speed; 1')
        self.assertEqual(len(self.bot.targets()), 1)

    def test_permissions(self):
        for fn in (self.bot.calculate, self.bot.configure, self.bot.target_list):
            with self.assertRaises(ValueError):
                fn(123)

    def test_stale_plan(self):
        self.fixture()
        self.bot.calculate(OWNER)
        with self.bot.db:
            self.bot.changed()
        with self.assertRaises(ValueError):
            self.bot.publish(OWNER, 1)

    def test_publish_and_restart(self):
        self.publish()
        self.assertEqual(self.bot.db.execute('SELECT count(*) FROM tasks').fetchone()[0], 2)
        with self.assertRaises(ValueError):
            self.bot.publish(OWNER, 1)
        with self.assertRaises(ValueError):
            self.bot.mutable()
        reopened = Bot(Path(self.tmp.name)/'test.sqlite', self.bot.call, clock=lambda: NOW)
        self.assertEqual(reopened.plan(1)['phase'], 'published')
        self.assertEqual(reopened.db.execute('SELECT count(*) FROM outbox').fetchone()[0], 3)
        reopened.db.close()

    def test_task_authorization_and_order(self):
        self.publish()
        with self.assertRaises(ValueError):
            self.bot.status(123, 1, 'sent')
        with self.assertRaises(ValueError):
            self.bot.status(1, 1, 'sent')
        self.bot.status(1, 1, 'confirmed')
        self.bot.status(1, 1, 'sent')
        with self.assertRaises(ValueError):
            self.bot.status(1, 1, 'declined')
        self.bot.status(1, 1, 'done')

    def test_delivery_failure_is_visible(self):
        self.publish()
        self.blocked.add(1)
        self.bot.tick()
        row = self.bot.db.execute("SELECT delivered FROM outbox WHERE tag='task:1'").fetchone()
        self.assertEqual(row[0], -1)
        self.assertTrue(self.bot.db.execute("SELECT 1 FROM outbox WHERE tag LIKE 'delivery-failed:%'").fetchone())

    def test_correct_group_topic(self):
        self.bot.group_menu()
        kw = self.calls[-1][1]
        self.assertEqual((kw['chat_id'], kw['message_thread_id']), (GROUP, TOPIC))
        before = len(self.calls)
        self.bot.handle({'message': {'chat': {'id': GROUP, 'type': 'supergroup'}, 'message_thread_id': 9, 'text': '/art', 'from': {'id': 123}}})
        self.assertEqual(len(self.calls), before)

    def test_quick_registration_without_nick(self):
        self.bot.message(1, 'конка 74 17', nickname='Player')
        p = self.bot.points()[0]
        self.assertEqual((p['kind'],p['x'],p['y'],p['nick']), ('horse',74,17,'Player'))
        self.assertTrue(p['quick'])
        self.assertIsNone(self.bot.session(1))
        self.assertEqual(len([c for c in self.calls if c[0]=='sendMessage']),1)

    def test_quick_batch_and_levels(self):
        self.bot.quick_register(1, 'конка 74 17\nкатоточка 75 18\nоффка с катапультами 76 19\nсокровищница + герой 10 77 20\nсокровищница + герой 20 (78|21)')
        ps=self.bot.points()
        self.assertEqual(len(ps),5)
        self.assertEqual([p['treasury'] for p in ps[-2:]],[10,20])
        self.assertTrue(all(p['hero'] for p in ps[-2:]))
        self.bot.quick_register(1, 'сокровищница + герой 80 22')
        self.assertEqual(self.bot.points()[-1]['treasury'],10)

    def test_invalid_quick_batch_is_atomic(self):
        with self.assertRaises(ValueError):
            self.bot.quick_register(1, 'конка 74 17\nкатоточка 201 18')
        self.assertEqual(self.bot.points(),[])
        self.bot.quick_register(2, 'конка 74 17')
        with self.assertRaises(ValueError):
            self.bot.quick_register(1, 'конка 75 18\nконка 74 17')
        self.assertEqual(len(self.bot.points()),1)

    def test_quick_reregister_preserves_existing_parameters(self):
        self.fixture()
        with self.bot.db:
            p=self.bot.points()[0]
            p.update(treasury=20,hero=True)
            self.bot.db.execute('UPDATE points SET data=? WHERE id=1',(json.dumps(p),))
        before=self.bot.points()[0]
        self.bot.quick_register(1,'оффка с катапультами 1 0')
        after=self.bot.points()[0]
        self.assertEqual(before,after)
        self.assertEqual(len(self.bot.points()),2)

    def test_add_and_legacy_buttons_use_one_message(self):
        self.bot.callback(1,'add')
        self.assertEqual(self.bot.session(1)['mode'],'quick')
        self.bot.callback(1,'input:old:0:1')
        self.assertEqual(self.bot.session(1)['mode'],'quick')
        self.bot.message(1,'конка 74 17')
        self.assertEqual(len(self.bot.points()),1)

    def test_quick_edit_and_owner(self):
        self.bot.quick_register(1,'конка 74 17')
        self.bot.callback(OWNER,'edit:1')
        self.bot.message(OWNER,'катоточка 75 18')
        self.assertEqual((self.bot.points()[0]['kind'],self.bot.points()[0]['owner']),('cata',1))
        with self.assertRaises(ValueError):
            self.bot.quick_register(2,'конка 76 19',edit=1)

    def test_quick_points_can_be_planned_as_provisional(self):
        self.bot.quick_register(1,'оффка с катапультами 1 0')
        self.bot.quick_register(2,'сокровищница + герой 20 2 0')
        with self.bot.db:
            self.bot.db.execute('INSERT INTO targets(data) VALUES(?)',(json.dumps(target()),))
            self.bot.put('settings',dict(SETTINGS,power={'small':0,'large':0,'unique':0}))
        self.bot.calculate(OWNER)
        r=self.bot.plan(1)['data']
        self.assertEqual(len(r['choices']),1)
        self.assertTrue(all(w['provisional'] for w in r['choices'][0]['waves']))
        self.assertTrue(any('Предварительный' in c[1].get('text','') for c in self.calls))

    def test_optional_parameters(self):
        self.bot.quick_register(1,'конка 74 17')
        self.bot.message(OWNER,'/params 1 20 13 300000 0')
        p=self.bot.points()[0]
        self.assertEqual((p['arena'],p['speed'],p['power']),(20,13,300000))
        self.assertFalse(p['quick'])
        with self.assertRaises(ValueError):
            self.bot.message(1,'/params 1 20 13 300000 0')

    def test_timezone_migration_keeps_absolute_times(self):
        self.publish()
        before=json.loads(self.bot.db.execute('SELECT data FROM tasks WHERE id=1').fetchone()[0])
        with self.bot.db:
            self.bot.put('ui_version',1)
            self.bot.db.execute("UPDATE outbox SET text='старое МСК' WHERE tag='task:1'")
        self.bot.migrate_ui()
        after=json.loads(self.bot.db.execute('SELECT data FROM tasks WHERE id=1').fetchone()[0])
        self.assertEqual(before,after)
        body=self.bot.db.execute("SELECT text FROM outbox WHERE tag='task:1'").fetchone()[0]
        self.assertIn('сервер',body)
        self.assertNotIn('МСК',body)

    def test_close_cancels_pending_delivery(self):
        self.publish()
        self.bot.callback(OWNER, 'close:1')
        self.bot.message(OWNER, 'ЗАВЕРШИТЬ 1')
        self.assertEqual(self.bot.plan(1)['phase'], 'closed')
        self.assertEqual(self.bot.db.execute("SELECT delivered FROM outbox WHERE tag='task:1'").fetchone()[0], -2)
        with self.assertRaises(ValueError):
            self.bot.status(1, 1, 'confirmed')


if __name__ == '__main__':
    unittest.main()
