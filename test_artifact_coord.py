import json
import tempfile
import unittest
from pathlib import Path

from artifact_planner import distance, travel, solve, candidates, validate_point, score
from artifact_coord_bot import Bot, OWNER, GROUP, TOPIC, ApiError, coords, parse_targets, parse_date, parse_points, date, coordinate_list, WorldData

NOW = 1806580800
SETTINGS = {'power': {'small': 100000, 'large': 200000, 'unique': 300000}, 'cats': 55, 'gap': 2, 'release': NOW}


def point(i, owner=None, kind='off', **kw):
    return dict({'id': i, 'owner': owner or i, 'nick': f'Player {i}', 'kind': kind,
                 'x': i, 'y': 0, 'arena': 0, 'speed': 3 if kind in ('off', 'cata') else 14,
                 'power': 500000 if kind in ('off', 'horse') else 0, 'crop':70000 if kind in ('off','horse') else 0,
                 'cats': 60 if kind in ('off', 'cata') else 0, 'hero': kind == 'treasury',
                 'treasury': 20 if kind == 'treasury' else 0, 'boots': 0,
                 'multiplier': 1, 'ready': 0, 'active': True}, **kw)


def target(i=1, **kw):
    return dict({'id': i, 'x': 10, 'y': 0, 'size': 'small', 'priority': 1, 'name': 'Test', 'deadline': 0}, **kw)


def write_world(root, villages=None):
    villages = villages or [(1,0,101,'Alpha'),(2,0,102,'Beta'),(74,17,101,'Alpha'),
                            (75,18,101,'Alpha'),(76,19,101,'Alpha'),(77,20,101,'Alpha'),
                            (78,21,101,'Alpha'),(80,22,101,'Alpha')]
    path=Path(root)/'data/snapshots/2026/11/map_2026-11-30.sql'
    path.parent.mkdir(parents=True,exist_ok=True)
    def quote(v):
        if isinstance(v,int): return str(v)
        return "'"+v.replace('\\','\\\\').replace("'","\\'")+"'"
    records=[]
    for i,(x,y,pid,nick) in enumerate(villages,1):
        village_id=(x+200)*401+y+201
        fields=[i,x,y,1,village_id,'Village '+str(village_id),pid,nick,8,'Сокол',100]
        records.append('('+','.join(map(quote,fields))+')')
    path.write_text('INSERT INTO `x_world` VALUES '+','.join(records)+';\n')
    return path


def write_offers(root, offers):
    path=Path(root)/'data/alliance_ops/offers.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(offers,ensure_ascii=False))
    return path


class WorldDataTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.path=write_world(self.root)
        self.offers=write_offers(self.root,{})
        self.world=WorldData(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_owner_names_with_quotes_commas_and_parentheses(self):
        write_world(self.root,[(10,-20,101,"O'Brien, (test) & hero")])
        p=self.world.resolve([(10,-20)])[0]
        self.assertEqual(p['nick'],"O'Brien, (test) & hero")
        self.assertEqual(p['player_id'],101)

    def test_sources_are_read_only(self):
        a,b=self.path.read_bytes(),self.offers.read_bytes()
        self.world.resolve([(74,17)])
        self.assertEqual((self.path.read_bytes(),self.offers.read_bytes()),(a,b))

    def test_missing_and_partial_source_fail_explicitly(self):
        self.path.write_text("INSERT INTO x_world VALUES (1,2")
        with self.assertRaises(ValueError):
            self.world.resolve([(74,17)])
        self.path.unlink()
        with self.assertRaises(ValueError):
            self.world.resolve([(74,17)])

    def test_invalid_operations_json_not_treated_as_zero_arena(self):
        self.offers.write_text('{')
        with self.assertRaises(ValueError):
            self.world.resolve([(74,17)])

    def test_stale_and_deleted_offer_not_used(self):
        write_offers(self.root,{
            '7':dict(telegram_id=7,player_id=999,x=74,y=17,arena=20),
            '8':dict(telegram_id=8,player_id=101,x=74,y=17,arena=20,deleted_at='yesterday'),
            '9':dict(telegram_id=9,player_id=101,village_id=999,x=74,y=17,arena=20)})
        p=self.world.resolve([(74,17)])[0]
        self.assertIsNone(p['ops_arena'])
        self.assertIsNone(p['ops_contact'])

    def test_zero_arena_is_known_and_contact_key_fallback(self):
        write_offers(self.root,{'7_3':dict(player_id=101,x=74,y=17,arena=0)})
        p=self.world.resolve([(74,17)])[0]
        self.assertEqual((p['ops_arena'],p['ops_contact']),(None,7))

    def test_conflicting_operations_arenas_not_chosen_arbitrarily(self):
        write_offers(self.root,{
            '7':dict(telegram_id=7,player_id=101,x=74,y=17,arena=10),
            '8':dict(telegram_id=8,player_id=101,x=74,y=17,arena=20)})
        self.assertIsNone(self.world.resolve([(74,17)])[0]['ops_arena'])


class TravelTests(unittest.TestCase):
    def test_coordinate_list(self):
        for text in ('74 17 75 -18', '74|17 75|-18', '(74|17), (75|-18)', '74 17\n75 -18'):
            self.assertEqual(coordinate_list(text), [(74,17),(75,-18)])
        self.assertEqual(coordinate_list('74 17 74 17'),[(74,17)])
        for text in ('74 17 75', '74|17 text', '201 0', ''):
            with self.assertRaises(ValueError):
                coordinate_list(text)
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


def train_points(ps):
    result=[]
    for p in ps:
        if p['kind'] in ('off','horse') and not p.get('treasury'):
            p=dict(p,siege='none',cats=0,speed=7)
        result.append(p)
    if not any(p['kind']=='cata' for p in result):
        for i,p in enumerate(list(result)):
            if p['kind'] in ('off','horse') and not p.get('treasury'):
                result.append(point(100+i,owner=900+i,kind='cata',x=100+i))
    return result

class PlannerTests(unittest.TestCase):
    def test_one_game_hero_across_two_telegram_profiles(self):
        ps=[point(1),point(2),point(3,kind='treasury',player_id=101),point(4,kind='treasury',player_id=101)]
        r=solve(train_points(ps),[target(),target(2)],SETTINGS,NOW,seconds=.1)
        self.assertEqual(len(r['choices']),1)

    def test_two_game_accounts_one_contact_can_use_two_heroes(self):
        ps=[point(1),point(2),point(3,owner=9,kind='treasury',player_id=101),point(4,owner=9,kind='treasury',player_id=102)]
        r=solve(train_points(ps),[target(),target(2)],SETTINGS,NOW,seconds=.1)
        self.assertEqual(len(r['choices']),2)
    def test_combined_and_capture(self):
        ps = [point(1), point(2, kind='treasury')]
        r = solve(train_points(ps), [target()], SETTINGS, NOW, seconds=.1)
        self.assertTrue(r['optimal'])
        waves = r['choices'][0]['waves']
        self.assertEqual([w['role'] for w in waves], ['clean', 'cata', 'capture'])
        self.assertEqual(waves[1]['arrive'] - waves[0]['arrive'], 2)
        self.assertTrue(all(w['depart'] >= NOW for w in waves))

    def test_three_waves(self):
        ps = [point(1, kind='horse'), point(2, kind='cata'), point(3, kind='treasury')]
        waves = solve(train_points(ps), [target()], SETTINGS, NOW, seconds=.1)['choices'][0]['waves']
        self.assertEqual([w['role'] for w in waves], ['clean', 'cata', 'capture'])
        self.assertEqual([waves[i+1]['arrive'] - waves[i]['arrive'] for i in range(2)], [2, 2])

    def test_all_in_one(self):
        ps = [point(1, hero=True, treasury=20)]
        r = solve(train_points(ps), [target()], SETTINGS, NOW, seconds=.1)
        self.assertEqual(r['choices'][0]['waves'][0]['role'], 'all')

    def test_same_hero_in_two_villages(self):
        ps = [point(1, owner=7), point(2, owner=8), point(3, owner=9, kind='treasury'), point(4, owner=9, kind='treasury')]
        r = solve(train_points(ps), [target(), target(2, x=11)], SETTINGS, NOW, seconds=.1)
        self.assertEqual(len(r['choices']), 1)

    def test_hero_in_cleaner_cannot_capture_elsewhere(self):
        ps = [point(1, owner=7, hero=True), point(2, owner=7, kind='treasury')]
        self.assertFalse(solve(train_points(ps), [target()], SETTINGS, NOW, seconds=.1)['choices'])

    def test_duplicate_roles_same_village(self):
        ps = [point(1), point(2, x=1, owner=1), point(3, kind='treasury'), point(4, kind='treasury')]
        r = solve(train_points(ps), [target(), target(2)], SETTINGS, NOW, seconds=.1)
        self.assertEqual(len(r['choices']), 1)

    def test_priority_beats_proximity(self):
        ps = [point(1), point(2, kind='treasury')]
        r = solve(train_points(ps), [target(1, x=2, priority=3), target(2, x=100, priority=1)], SETTINGS, NOW, seconds=.1)
        self.assertEqual(r['choices'][0]['target'], 2)

    def test_global_assignment_preserves_large_holder(self):
        ps = [point(1), point(2), point(3, kind='treasury', treasury=20), point(4, kind='treasury', treasury=10, x=-100)]
        r = solve(train_points(ps), [target(), target(2, size='large')], SETTINGS, NOW, seconds=.5)
        self.assertEqual(len(r['choices']), 2)
        small = next(c for c in r['choices'] if c['target'] == 1)
        self.assertEqual(small['waves'][-1]['point'], 4)

    def test_no_unknown_defence(self):
        settings=dict(SETTINGS);settings.pop('power')
        self.assertTrue(solve(train_points([point(1,power=0),point(2,kind='treasury')]),[target()],settings,NOW,seconds=.1)['choices'])

    def test_deadline_and_ready(self):
        ps = [point(1, ready=NOW + 10000), point(2, kind='treasury')]
        r = solve(train_points(ps), [target(deadline=NOW + 1000)], SETTINGS, NOW, seconds=.1)
        self.assertFalse(r['choices'])
        r = solve(train_points(ps), [target()], SETTINGS, NOW, seconds=.1)
        self.assertGreaterEqual(r['choices'][0]['waves'][0]['depart'], NOW+10000)

    def test_inactive_and_strength(self):
        self.assertFalse(solve(train_points([point(1, active=False), point(2, kind='treasury')]), [target()], SETTINGS, NOW, seconds=.1)['choices'])
        self.assertTrue(solve(train_points([point(1, power=99), point(2, kind='treasury')]), [target()], SETTINGS, NOW, seconds=.1)['choices'])

    def test_validation(self):
        validate_point(point(1))
        for p in [point(1, speed=4), point(1, x=201), point(1, kind='treasury', treasury=0)]:
            with self.assertRaises(ValueError):
                validate_point(p)


class LanguageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.calls=[]
        self.bot=Bot(Path(self.tmp.name)/'test.sqlite',lambda m,**kw:self.calls.append((m,kw)),clock=lambda:NOW,world=object());self.addCleanup(self.bot.db.close)
    def test_private_menus_buttons_help_and_errors_are_translated(self):
        import re
        for lang in ('en','ja'):
            self.bot.set_language(OWNER,lang)
            for method in (self.bot.menu,self.bot.help,self.bot.type_menu,self.bot.configure):
                method(OWNER)
                payload=self.calls[-1][1];self.assertFalse(re.search('[А-Яа-яЁё]',json.dumps(payload,ensure_ascii=False)),payload)
            self.bot.send(OWNER,'Можно удалить только свою бронь.')
            self.assertFalse(re.search('[А-Яа-яЁё]',self.calls[-1][1]['text']))
    def test_group_language_choice_persists_and_does_not_change_others(self):
        for uid,lang in ((1,'en'),(2,'ja')):
            self.bot.handle({'callback_query':{'id':'cb','data':'art:booklang:'+lang,'from':{'id':uid},'message':{'chat':{'id':GROUP,'type':'supergroup'},'message_thread_id':TOPIC}}})
            self.assertEqual(self.bot.get(f'language:{uid}'),lang)
            self.assertEqual(next(kw for m,kw in reversed(self.calls) if m=='sendMessage')['message_thread_id'],TOPIC)
        self.assertEqual(self.bot.get('language:1'),'en')
        self.bot.send(1,'Броней пока нет.');self.assertEqual(self.calls[-1][1]['text'],'No bookings yet.')
        self.bot.send(2,'Броней пока нет.');self.assertEqual(self.calls[-1][1]['text'],'予約はまだありません。')
    def test_all_catalog_strings_and_localized_inputs(self):
        import re
        from artifact_coord_bot import TRANSLATIONS,translate
        for text in TRANSLATIONS:
            for lang in ('en','ja'):
                self.assertFalse(re.search('[А-Яа-яЁё]',translate(text,lang)),(text,lang))
        self.assertEqual(parse_points('cavalry 74 17')[0]['kind'],'horse')
        self.assertEqual(parse_points('宝物庫＋英雄20 74 17')[0]['treasury'],20)
        self.assertEqual(parse_targets('25 38; 小; Test; 1')[0]['size'],'small')

class PinnedBookingMenuTests(unittest.TestCase):
    def test_menu_has_language_last_no_private_link_and_edits_same_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[]
            def api(method,**kw):
                calls.append((method,kw));return {'message_id':42} if method=='sendMessage' else True
            b=Bot(Path(tmp)/'test.sqlite',api)
            try:
                b.booking_menu(TOPIC,OWNER)
                send=next(kw for m,kw in calls if m=='sendMessage');rows=send['reply_markup']['inline_keyboard']
                self.assertEqual(rows[-1][0]['callback_data'],'art:booklanguage')
                self.assertTrue(any('url' in button for row in rows for button in row))
                self.assertEqual(b.get(f'booking_menu_pin:{TOPIC}'),42)
                self.assertTrue(any(m=='pinChatMessage' for m,kw in calls));calls.clear()
                b.booking_menu(TOPIC,OWNER);self.assertFalse(any(m=='sendMessage' for m,kw in calls))
                with b.db:b.db.execute('INSERT INTO bookings(x,y,owner,name,created) VALUES(1,2,?,?,0)',(OWNER,'@owner'))
                b.booking_menu(TOPIC,OWNER);edit=next(kw for m,kw in calls if m=='editMessageText');self.assertEqual(edit['message_id'],42);self.assertIn('1/2',edit['text'])
                calls.clear();b.booking_menu(TOPIC,OWNER,deleting=True);self.assertFalse(any(m=='pinChatMessage' for m,kw in calls))
            finally:b.db.close()

class BookingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.calls=[]
        self.bot=Bot(Path(self.tmp.name)/'test.sqlite',lambda m,**kw:self.calls.append((m,kw)),clock=lambda:NOW,world=object())
        self.addCleanup(self.bot.db.close)
    def message(self,uid,text,topic=TOPIC,group=GROUP):
        self.bot.handle({'message':{'chat':{'id':group,'type':'supergroup'},'message_thread_id':topic,'text':text,'from':{'id':uid,'first_name':'Player'}}})
    def click(self,uid,action,topic=TOPIC):
        self.bot.handle({'callback_query':{'id':'cb','data':'art:'+action,'from':{'id':uid,'first_name':'Player'},'message':{'chat':{'id':GROUP,'type':'supergroup'},'message_thread_id':topic}}})
    def test_group_start_and_multi_booking_without_world(self):
        self.message(1,'/start@art_coord_bot');self.click(1,'bookadd')
        self.message(1,'25 38');self.assertEqual(self.bot.db.execute('SELECT count(*) FROM bookings').fetchone()[0],0)
        self.message(1,'малый бабс');self.assertEqual(self.bot.db.execute('SELECT count(*) FROM bookings').fetchone()[0],1)
        self.assertEqual(self.bot.get('booking_artifact:25:38'),'малый бабс')
    def test_conflict_atomicity_and_ownership_delete(self):
        self.click(1,'bookadd');self.message(1,'25 38');self.message(1,'ЗАВ')
        self.click(2,'bookadd');self.message(2,'25 38');self.message(2,'леонид')
        self.assertEqual(self.bot.db.execute('SELECT count(*) FROM bookings').fetchone()[0],1)
        self.click(2,'bookdel:1');self.assertEqual(self.bot.db.execute('SELECT count(*) FROM bookings').fetchone()[0],1)
        self.click(1,'bookdel:1');self.assertEqual(self.bot.db.execute('SELECT count(*) FROM bookings').fetchone()[0],0)
    def test_invalid_cancel_other_topic_and_other_group(self):
        self.click(1,'bookadd');self.message(1,'201/0');self.message(1,'25/38',topic=10)
        self.assertEqual(self.bot.db.execute('SELECT count(*) FROM bookings').fetchone()[0],0)
        self.message(1,'/cancel');self.message(1,'25/38');self.message(1,'/book 25/38',group=-99)
        self.assertEqual(self.bot.db.execute('SELECT count(*) FROM bookings').fetchone()[0],0)
    def test_pagination_and_restart_preserve_bookings(self):
        for i in range(21):
            self.click(1,'bookadd');self.message(1,f'{i} 0');self.message(1,'ЗАВ')
        self.click(1,'booklist:2');self.assertIn('3/3',self.calls[-1][1]['text'])
        self.assertEqual(self.bot.db.execute('SELECT count(*) FROM bookings').fetchone()[0],21)

class BotTests(unittest.TestCase):
    def test_menu_has_types_and_no_nickname_setting(self):
        self.bot.menu(1)
        rows=self.calls[-1][1]['reply_markup']['inline_keyboard']
        data=[b['callback_data'] for row in rows for b in row]
        self.assertIn('art:choose:horse:0',data)
        self.assertIn('art:choose:cata:0',data)
        self.assertIn('art:choose:treasury:20',data)
        self.assertNotIn('art:nick',data)

    def test_multiple_kinds_and_multiple_villages_for_one_person(self):
        for kind,xy in [('horse','74 17'),('cata','75 18'),('treasury','77 20')]:
            self.bot.callback(1,'choose:'+kind+(':20' if kind=='treasury' else ':0'))
            self.bot.message(1,xy)
            self.assertEqual(self.bot.session(1)['mode'],'arena')
            self.bot.message(1,'16')
            if kind in ('horse','treasury'):self.bot.message(1,'14' if kind=='treasury' else '9')
            if kind=='horse':self.bot.message(1,'70000')
            if kind=='cata':self.bot.message(1,'60')
        self.assertEqual(len(self.bot.points()),3)
        self.assertTrue(all(p['arena']==16 for p in self.bot.points()))

    def test_arena_sync_and_automatic_contact(self):
        write_offers(self.root,{'7':dict(telegram_id=7,player_id=101,x=74,y=17,arena=12)})
        self.bot.callback(1,'choose:horse:0');self.bot.message(1,'74 17');self.bot.message(1,'16');self.bot.message(1,'9');self.bot.message(1,'70000')
        self.bot.sync_points();p=self.bot.points()[0]
        self.assertEqual((p['arena'],p['arena_source'],p['owner']),(16,'manual',7))

    def test_arena_not_copied_to_other_village(self):
        self.bot.callback(1,'choose:cata:0');self.bot.message(1,'75 18')
        for bad in ('-1','21','1.5'):
            with self.assertRaises(ValueError):self.bot.message(1,bad)
        self.assertFalse(self.bot.points());self.bot.message(1,'0');self.bot.message(1,'60')
        self.assertEqual(self.bot.points()[0]['arena'],0)

    def test_sync_invalidate_draft_before_publishing(self):
        self.fixture();self.bot.calculate(OWNER)
        write_offers(self.root,{'1':dict(telegram_id=1,player_id=101,x=1,y=0,arena=20)})
        self.bot.sync_points();self.assertEqual(self.bot.points()[0]['arena'],0)


    def test_changed_game_owner_disables_existing_point(self):
        self.bot.quick_register(1,'конка 74 17')
        write_world(self.root,[(74,17,999,'New owner')])
        self.bot.sync_points()
        self.assertFalse(self.bot.points()[0]['active'])
        with self.assertRaises(ValueError):
            self.bot.callback(1,'toggle:1')
        self.bot.quick_register(1,'конка 74 17')
        p=self.bot.points()[0]
        self.assertTrue(p['active'])
        self.assertEqual((p['nick'],p['player_id']),('New owner',999))

    def test_missing_village_is_disabled_and_does_not_block_others(self):
        self.bot.quick_register(1,'конка 74 17')
        self.bot.quick_register(2,'конка 75 18')
        write_world(self.root,[(74,17,101,'Alpha')])
        self.bot.sync_points()
        ps=self.bot.points()
        self.assertTrue(ps[0]['active'])
        self.assertFalse(ps[1]['active'])

    def test_unknown_village_keeps_registration_atomic(self):
        self.bot.callback(1,'choose:horse:0')
        with self.assertRaises(ValueError):
            self.bot.message(1,'74 17 199 199')
        self.assertEqual(self.bot.points(),[])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)/'source'
        write_world(self.root)
        write_offers(self.root,{})
        self.world=WorldData(self.root)
        self.calls = []
        self.blocked = set()
        def call(method, **kw):
            self.calls.append((method, kw))
            if method == 'getChatMember':
                return {'status': 'member'}
            if method == 'sendMessage' and kw['chat_id'] in self.blocked:
                raise ApiError(403)
            return {'message_id': len(self.calls)}
        self.bot = Bot(Path(self.tmp.name)/'test.sqlite', call, clock=lambda: NOW, world=self.world)
        with self.bot.db:
            self.bot.put('settings', SETTINGS)

    def tearDown(self):
        self.bot.db.close()
        self.tmp.cleanup()

    def fixture(self):
        with self.bot.db:
            for p in [point(1,hero=True,treasury=20), point(2, kind='treasury')]:
                self.bot.db.execute('INSERT INTO points(owner,data) VALUES(?,?)', (p['owner'], json.dumps(p)))
            self.bot.db.execute('INSERT INTO targets(data) VALUES(?)', (json.dumps(target()),))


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





    def test_correct_group_topic(self):
        self.bot.group_menu()
        kw = self.calls[-1][1]
        self.assertEqual((kw['chat_id'], kw['message_thread_id']), (GROUP, TOPIC))
        before = len(self.calls)
        self.bot.handle({'message': {'chat': {'id': GROUP, 'type': 'supergroup'}, 'message_thread_id': 9, 'text': '/art', 'from': {'id': 123}}})
        self.assertEqual(len(self.calls), before)
        self.assertEqual(next(kw for m,kw in reversed(self.calls) if m=='sendMessage')['message_thread_id'],TOPIC)

    def test_quick_registration_without_nick(self):
        self.bot.callback(1,'choose:horse:0')
        self.bot.message(1, '74 17', nickname='Player');self.bot.message(1,'0');self.bot.message(1,'9');self.bot.message(1,'70000')
        p = self.bot.points()[0]
        self.assertEqual((p['kind'],p['x'],p['y'],p['nick']), ('horse',74,17,'Alpha'))
        self.assertTrue(p['quick'])
        self.assertIsNone(self.bot.session(1))
        self.assertEqual(len([c for c in self.calls if c[0]=='sendMessage']),5)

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
        for key in ('power','cats','hero','treasury','arena'):
            self.assertEqual(before[key],after[key])
        self.assertEqual((after['nick'],after['player_id']),('Alpha',101))
        self.assertEqual(len(self.bot.points()),2)

    def test_add_and_legacy_buttons_offer_type_menu(self):
        self.bot.callback(1,'add')
        self.assertIsNone(self.bot.session(1))
        self.bot.callback(1,'input:old:0:1')
        self.bot.callback(1,'choose:horse:0')
        self.assertEqual(self.bot.session(1)['mode'],'coordinates')
        self.bot.message(1,'74 17');self.bot.message(1,'0');self.bot.message(1,'9');self.bot.message(1,'70000')
        self.assertEqual(len(self.bot.points()),1)

    def test_quick_edit_and_owner(self):
        self.bot.quick_register(1,'конка 74 17')
        self.bot.callback(OWNER,'edit:1')
        self.bot.callback(OWNER,'choose:cata:0:1')
        self.bot.message(OWNER,'75 18');self.bot.message(OWNER,'0');self.bot.message(OWNER,'60')
        self.assertEqual((self.bot.points()[0]['kind'],self.bot.points()[0]['owner']),('cata',1))
        with self.assertRaises(ValueError):
            self.bot.quick_register(2,'конка 76 19',edit=1)

    def test_quick_points_can_be_planned_as_provisional(self):
        self.bot.quick_register(1,'оффка с катапультами 1 0')
        self.bot.quick_register(1,'сокровищница + герой 20 1 0')
        with self.bot.db:
            self.bot.db.execute('INSERT INTO targets(data) VALUES(?)',(json.dumps(target()),))
            self.bot.put('settings',dict(SETTINGS,power={'small':0,'large':0,'unique':0}))
        self.bot.calculate(OWNER)
        r=self.bot.plan(1)['data']
        self.assertEqual(len(r['choices']),1)
        self.assertTrue(all(w['provisional'] for w in r['choices'][0]['waves']))
        self.assertTrue(any('План отправок' in c[1].get('text','') for c in self.calls))

    def test_optional_parameters(self):
        self.bot.quick_register(1,'конка 74 17')
        before=self.bot.points();self.bot.message(OWNER,'/params 1 20 13 300000 0')
        self.assertEqual(self.bot.points(),before)




if __name__ == '__main__':
    unittest.main()




class ManualOffenceTests(unittest.TestCase):
    setUp = BotTests.setUp
    def test_offence_without_siege_and_target_steps(self):
        self.bot.callback(1,'choose:off:0');self.bot.message(1,'74 17');self.bot.message(1,'16')
        self.assertFalse(self.bot.points());self.bot.callback(1,'offspeed:6:none');self.bot.callback(1,'offtreasury:0');self.bot.message(1,'70000')
        p=self.bot.points()[0];self.assertEqual((p['arena'],p['speed'],p['siege']),(16,6,'none'))
        self.bot.callback(OWNER,'import');self.bot.message(OWNER,'123 45');self.bot.message(OWNER,'леонид')
        self.assertFalse(self.bot.targets());self.bot.callback(OWNER,'targetsize:small')
        self.assertEqual(self.bot.targets()[0]['name'],'леонид')
    def test_non_siege_army_needs_separate_catapults(self):
        ps=[point(1,kind='off',speed=7,siege='none',power=0,cats=0),point(2,kind='treasury')]
        self.assertFalse(solve(ps,[target()],dict(cats=55,gap=2),NOW,seconds=.1)['choices'])
        ps.append(point(3,kind='cata'))
        result=solve(ps,[target()],dict(cats=55,gap=2),NOW,seconds=.1)
        self.assertTrue(result['choices']);self.assertEqual(result['choices'][0]['waves'][0]['role'],'clean')

class RecommendationTests(unittest.TestCase):
    setUp=BotTests.setUp
    fixture=BotTests.fixture
    def test_recommendations_have_no_assignments_and_can_recalculate(self):
        self.fixture();self.bot.calculate(OWNER)
        payload=self.calls[-1][1];self.assertIn('Рекомендация',payload['text'])
        self.assertIn('Alpha',payload['text']);self.assertIn('Отправка',payload['text'])
        self.assertNotIn('publish:',str(payload));self.assertNotIn('status:',str(payload))
        self.assertEqual(self.bot.db.execute('SELECT count(*) FROM tasks').fetchone()[0],0)
        self.assertEqual(self.bot.db.execute('SELECT count(*) FROM outbox').fetchone()[0],0)
        self.bot.mutable();self.bot.calculate(OWNER)
        self.assertEqual(self.bot.plan(2)['phase'],'draft')
    def test_old_buttons_cannot_create_or_update_tasks(self):
        self.fixture();self.bot.calculate(OWNER)
        for action in ('publish:1','status:1:sent','close:1','mine'):
            self.bot.callback(OWNER,action)
        self.assertEqual(self.bot.db.execute('SELECT count(*) FROM tasks').fetchone()[0],0)
        self.assertEqual(self.bot.plan(1)['phase'],'draft')
        for row in self.calls[-1][1]['reply_markup']['inline_keyboard']:
            for b in row:self.assertFalse(b.get('callback_data','').startswith(('art:mine','art:publish','art:status','art:close')))
    def test_migration_archives_tasks_and_disables_old_queue(self):
        self.fixture();self.bot.calculate(OWNER)
        with self.bot.db:
            self.bot.db.execute("UPDATE plans SET phase='published'")
            self.bot.db.execute("INSERT INTO tasks(plan,owner,target,data) VALUES(1,1,1,'{}')")
            self.bot.db.execute("INSERT INTO outbox(tag,chat,text,rows,due) VALUES('task:1',1,'old','[]',0)")
            self.bot.put('ui_version',3)
        self.bot.migrate_ui();self.assertEqual(self.bot.plan(1)['phase'],'archived')
        self.assertEqual(self.bot.db.execute('SELECT count(*) FROM tasks').fetchone()[0],1)
        self.assertEqual(self.bot.db.execute('SELECT delivered FROM outbox').fetchone()[0],-2)
        self.calls.clear();self.bot.tick()
        self.assertFalse(any(kw.get('text')=='old' for m,kw in self.calls))
        self.bot.mutable();self.bot.calculate(OWNER)

class ArtifactTopicTests(unittest.TestCase):
    def test_only_artifact_topic_accepts_commands_and_old_buttons(self):
        with tempfile.TemporaryDirectory() as root:
            calls=[];b=Bot(Path(root)/'test.sqlite',lambda m,**kw:calls.append((m,kw)),clock=lambda:NOW,world=object())
            for topic in (0,1,99):
                for command in ('/start','/start@art_coord_bot','/book 25 38'):
                    b.handle({'message':{'chat':{'id':GROUP,'type':'supergroup'},'message_thread_id':topic,'from':{'id':1},'text':command}})
                b.booking_menu(topic,1);b.booking_send(topic,'ignored')
                b.handle({'callback_query':{'id':'old','data':'art:bookadd','from':{'id':1},'message':{'chat':{'id':GROUP,'type':'supergroup'},'message_thread_id':topic}}})
            self.assertFalse(calls);self.assertEqual(b.db.execute('SELECT count(*) FROM booking_sessions').fetchone()[0],0);b.db.close()
    def test_start_sends_new_menu_pins_it_and_unpins_previous(self):
        with tempfile.TemporaryDirectory() as root:
            calls=[]
            def api(method,**kw):
                calls.append((method,kw))
                if method=='sendMessage':return {'message_id':sum(m=='sendMessage' for m,k in calls)+100}
            b=Bot(Path(root)/'test.sqlite',api,clock=lambda:NOW,world=object())
            msg={'chat':{'id':GROUP,'type':'supergroup'},'message_thread_id':TOPIC,'from':{'id':1},'text':'/start'}
            b.handle({'message':msg});first=b.get(f'booking_menu_pin:{TOPIC}')
            b.handle({'message':msg});second=b.get(f'booking_menu_pin:{TOPIC}')
            self.assertNotEqual(first,second)
            self.assertTrue(any(m=='unpinChatMessage' and k['message_id']==first for m,k in calls))
            self.assertTrue(any(m=='pinChatMessage' and k['message_id']==second for m,k in calls));b.db.close()
    def test_background_does_not_refresh_flood_menu(self):
        with tempfile.TemporaryDirectory() as root:
            b=Bot(Path(root)/'test.sqlite',lambda *a,**kw:None,clock=lambda:NOW,world=object())
            with b.db:
                b.put('booking_menu_pin:0',113690);b.put(f'booking_menu_pin:{TOPIC}',42);b.put('backup_at',NOW)
            from unittest.mock import patch
            with patch.object(b,'booking_menu') as menu:b.tick();menu.assert_called_once_with(TOPIC,OWNER)
            b.db.close()

class UniqueAndClearingHeroTests(unittest.TestCase):
    def test_unique_beats_nearer_priority_one_target(self):
        ps=[point(1),point(2,kind='treasury')]
        ts=[target(1,x=3,priority=1),target(2,x=100,size='unique',priority=3)]
        result=solve(train_points(ps),ts,SETTINGS,NOW,seconds=.1)
        self.assertEqual([c['target'] for c in result['choices']],[2])
    def test_clearing_hero_cannot_capture_from_another_village(self):
        ps=[point(1,player_id=101,hero=False),point(2,kind='treasury',player_id=101)]
        result=solve(train_points(ps),[target()],SETTINGS,NOW,seconds=.1)
        self.assertFalse(result['choices'])
        ps.append(point(3,kind='treasury',player_id=202))
        result=solve(train_points(ps),[target()],SETTINGS,NOW,seconds=.1)
        waves=result['choices'][0]['waves']
        self.assertTrue(waves[0]['hero']);self.assertEqual(waves[-1]['point'],3)
        self.assertIn('h:game:101',result['choices'][0]['resources'])
    def test_same_account_cannot_clear_two_targets(self):
        ps=[point(1,player_id=101),point(2,player_id=101),point(3,kind='treasury',player_id=202),point(4,kind='treasury',player_id=303)]
        result=solve(train_points(ps),[target(1),target(2,x=12)],SETTINGS,NOW,seconds=.1)
        self.assertEqual(len(result['choices']),1)
    def test_combined_clear_and_capture_uses_one_hero(self):
        ps=[point(1,hero=False,treasury=20,player_id=101)]
        result=solve(train_points(ps),[target()],SETTINGS,NOW,seconds=.1)
        waves=result['choices'][0]['waves'];self.assertEqual(len(waves),1)
        self.assertEqual(waves[0]['role'],'all');self.assertTrue(waves[0]['hero'])

class CaptureScenarioTests(unittest.TestCase):
    def test_solo_requires_catapults_hero_and_treasury_20_for_unique(self):
        for level,expected in ((0,False),(10,False),(20,True)):
            ps=[point(1,hero=False,treasury=level)]
            r=solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)
            self.assertEqual(bool(r['choices']),expected)
            if expected:
                w=r['choices'][0]['waves'];self.assertEqual(len(w),1);self.assertEqual(w[0]['role'],'all');self.assertTrue(w[0]['hero'])
    def test_only_fast_clear_catapult_point_and_separate_hero_train(self):
        for siege,speed,cats,expected in [('none',7,0,True),('ram',4,0,False),('cata',3,60,True)]:
            ps=[point(1,siege=siege,speed=speed,cats=cats),point(2,kind='cata'),point(3,kind='treasury')]
            r=solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)
            self.assertEqual(bool(r['choices']),expected)
            if expected:
                w=r['choices'][0]['waves']
                if siege=='cata':
                    self.assertEqual([x['role'] for x in w],['combined','capture']);continue
                self.assertEqual([x['role'] for x in w],['clean','cata','capture'])
                self.assertEqual([x['hero'] for x in w],[True,False,True]);self.assertEqual(w[0]['cats'],0)
                self.assertLess(w[0]['arrive'],w[1]['arrive']);self.assertLess(w[1]['arrive'],w[2]['arrive'])
        ps=[point(1,siege='none',speed=7,cats=0),point(2,kind='cata'),point(3,kind='treasury',treasury=10)]
        self.assertFalse(solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)['choices'])
    def test_treasury_registered_in_same_off_village_enables_solo(self):
        ps=[point(1,player_id=101),point(2,kind='treasury',x=1,owner=1,player_id=101)]
        r=solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)
        self.assertEqual([w['role'] for w in r['choices'][0]['waves']],['all'])

class CombinedCaptureScenarioTests(unittest.TestCase):
    def test_combined_clear_demolition_then_other_players_hero(self):
        ps=[point(1,player_id=101,treasury=10),point(2,kind='treasury',player_id=202)]
        r=solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)
        waves=r['choices'][0]['waves']
        self.assertEqual([w['role'] for w in waves],['combined','capture'])
        self.assertTrue(all(w['hero'] for w in waves));self.assertGreater(waves[0]['cats'],0)
        self.assertLess(waves[0]['arrive'],waves[1]['arrive'])
        ps[1]['player_id']=101
        self.assertFalse(solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)['choices'])
    def test_combined_capture_still_requires_20_for_unique(self):
        ps=[point(1),point(2,kind='treasury',treasury=10)]
        self.assertFalse(solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)['choices'])
        self.assertTrue(solve(ps,[target(size='small')],SETTINGS,NOW,seconds=.1)['choices'])
    def test_matching_treasury_in_off_village_uses_solo(self):
        ps=[point(1,treasury=20),point(2,kind='treasury')]
        options,_,_=candidates(ps,target(size='unique'),SETTINGS,NOW)
        self.assertTrue(options)
        self.assertTrue(all([w['role'] for w in c['waves']]==['all'] for c in options))

class TreasuryAndSectorTests(unittest.TestCase):
    setUp=BotTests.setUp
    def test_off_treasury_explicit_choice_and_edit(self):
        for level in (0,10,20):
            self.bot.callback(1,'choose:off:0');self.bot.message(1,'74 17');self.bot.message(1,'16')
            self.bot.callback(1,'offspeed:3:cata')
            self.assertEqual(self.bot.session(1)['mode'],'off_treasury')
            self.bot.callback(1,f'offtreasury:{level}');self.bot.message(1,'70000')
            p=self.bot.points()[0];self.assertEqual(p['treasury'],level);self.assertTrue(p['treasury_configured'])
    def test_explicit_no_treasury_overrides_other_registration(self):
        ps=[point(1,player_id=101,treasury_configured=True,treasury=0),point(2,kind='treasury',x=1,owner=1,player_id=101)]
        self.assertFalse(solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)['choices'])
    def test_outside_sector_beats_nearer_inside_priority_one(self):
        ps=[point(1,treasury=20)]
        result=solve(ps,[target(1,x=2,y=1,priority=1),target(2,x=-100,y=10,priority=3)],SETTINGS,NOW,seconds=.1)
        self.assertEqual([c['target'] for c in result['choices']],[2])
    def test_unique_stays_above_outside_sector(self):
        ps=[point(1,treasury=20)]
        result=solve(ps,[target(1,x=-2,y=1),target(2,x=100,y=100,size='unique')],SETTINGS,NOW,seconds=.1)
        self.assertEqual([c['target'] for c in result['choices']],[2])
    def test_earliest_unique_beats_more_low_priority_captures(self):
        from artifact_planner import score
        fast=dict(priority=0,arrival=NOW+100)
        slow=dict(priority=0,arrival=NOW+200)
        extra=dict(priority=1,arrival=NOW+300)
        self.assertLess(score([fast],NOW),score([slow,extra],NOW))


class ReusableParticipantSiegeTests(unittest.TestCase):
    def test_different_accounts_same_contact_can_use_different_heroes(self):
        ps=[point(1,owner=7,player_id=101,treasury=20),point(2,owner=7,player_id=202,treasury=20)]
        r=solve(ps,[target(1),target(2,x=12)],SETTINGS,NOW,seconds=.1)
        self.assertEqual(len(r['choices']),2)
    def test_participant_can_supply_catapults_in_addition_to_clearing_hero(self):
        ps=[point(1,owner=7,player_id=101,siege='none',speed=7,cats=0),point(2,owner=7,player_id=101,kind='cata'),point(3,owner=8,player_id=202,kind='treasury')]
        r=solve(ps,[target()],SETTINGS,NOW,seconds=.1)
        self.assertEqual([w['role'] for w in r['choices'][0]['waves']],['clean','cata','capture'])
    def test_one_hero_cannot_clear_two_targets(self):
        ps=[point(1,owner=7,player_id=101,treasury=20),point(2,owner=7,player_id=101,treasury=20)]
        r=solve(ps,[target(1),target(2,x=12)],SETTINGS,NOW,seconds=.1)
        self.assertEqual(len(r['choices']),1)
    def test_one_catapult_village_is_used_only_once(self):
        ps=[point(1,owner=7,player_id=101,siege='none',speed=7,cats=0),point(2,owner=8,player_id=202,siege='none',speed=7,cats=0),point(3,owner=7,player_id=101,kind='cata'),point(4,kind='treasury',player_id=303),point(5,kind='treasury',player_id=404)]
        r=solve(ps,[target(1),target(2,x=12)],SETTINGS,NOW,seconds=.1)
        self.assertEqual(len(r['choices']),1)
        ps.append(point(6,owner=7,player_id=101,kind='cata'))
        r=solve(ps,[target(1),target(2,x=12)],SETTINGS,NOW,seconds=.1)
        self.assertEqual(len(r['choices']),2)

class FastTrainVariantsTests(unittest.TestCase):
    def test_registered_catapult_offence_can_leave_siege_at_home(self):
        ps=[point(1,x=67,y=50,arena=18,tribe_id=1,player_id=101,treasury=20),point(2,x=-9,y=21,kind='cata',player_id=101),point(3,x=9,y=8,arena=8,kind='treasury',player_id=202)]
        t=target(x=-15,y=20,size='unique')
        settings=dict(SETTINGS,gap=1)
        r=solve(ps,[t],settings,NOW,seconds=.1)
        w=r['choices'][0]['waves']
        self.assertEqual([v['role'] for v in w],['clean','cata','capture'])
        self.assertEqual(w[0]['point'],1);self.assertEqual(w[0]['speed'],7)
        self.assertEqual(w[0]['siege'],'none');self.assertEqual(w[0]['cats'],0)
        self.assertEqual(w[1]['arrive'],w[0]['arrive']+1);self.assertEqual(w[2]['arrive'],w[1]['arrive']+1)
        self.assertGreater(w[1]['depart'],NOW)
        solo=travel(ps[0],t)
        self.assertLess(w[-1]['arrive']-NOW,solo)
        self.assertEqual(ps[0]['speed'],3);self.assertEqual(ps[0]['cats'],60)
    def test_variants_share_offence_and_hero_resources(self):
        ps=[point(1,tribe_id=3,player_id=101),point(2,kind='cata',player_id=202),point(3,kind='cata',player_id=303),point(4,kind='treasury',player_id=404),point(5,kind='treasury',player_id=505)]
        r=solve(ps,[target(1),target(2,x=12)],dict(SETTINGS,gap=1),NOW,seconds=.1)
        self.assertEqual(len(r['choices']),1)
        w=r['choices'][0]['waves'];self.assertEqual(w[0]['speed'],6)

class HeroAndHorseSpeedTests(unittest.TestCase):
    setUp=BotTests.setUp
    def test_new_hero_and_horse_speed_steps_and_persistence(self):
        for kind,xy,speed in [('horse','74 17','7.5'),('treasury','75 18','19')]:
            self.bot.callback(1,'choose:'+kind+(':20' if kind=='treasury' else ':0'))
            self.bot.message(1,xy);self.bot.message(1,'16')
            self.assertEqual(self.bot.session(1)['mode'],'point_speed')
            self.bot.message(1,speed)
            if kind=='horse':self.bot.message(1,'70000')
            self.assertEqual(self.bot.points()[-1]['speed'],float(speed))
            self.assertIn('Скорость',self.bot.point_text(self.bot.points()[-1]))
    def test_edit_speed_validation_and_authorization(self):
        self.bot.quick_register(1,'конка 74 17')
        with self.assertRaises(ValueError):self.bot.callback(2,'point_speed:1')
        self.bot.callback(1,'point_speed:1')
        for invalid in ('0','101','nan','inf','abc'):
            with self.assertRaises(ValueError):self.bot.message(1,invalid)
        self.bot.message(1,'12,5');p=self.bot.points()[0]
        self.assertEqual(p['speed'],12.5)
        t=target(x=100,y=100)
        self.assertLess(travel(p,t),travel(dict(p,speed=9),t))
        self.bot.sync_points();self.assertEqual(self.bot.points()[0]['speed'],12.5)

class RecommendationLayoutTests(unittest.TestCase):
    setUp=BotTests.setUp
    fixture=BotTests.fixture
    def test_plan_is_compact_and_contains_essential_departure_details(self):
        self.fixture();self.bot.calculate(OWNER)
        text=self.calls[-1][1]['text']
        for label in ('План отправок','Рекомендация','время сервера','Отправка','Приход','Alpha','1/0'):
            self.assertIn(label,text)
        for extra in ('Оптимум','глобальный','модели','Приоритет:','Сила пробоя','Показаны','П2'):
            self.assertNotIn(extra,text)
    def test_target_blocks_are_not_split_and_names_are_escaped(self):
        self.fixture();self.bot.calculate(OWNER);p=self.bot.plan(1)['data'];choice=p['choices'][0]
        p['choices']=[];p['targets']={};p['unassigned']={}
        for i in range(20):
            c=dict(choice,target=i);p['choices'].append(c)
            p['targets'][str(i)]=dict(target(),id=i,name='Чаша <test> '+str(i))
        with self.bot.db:self.bot.db.execute('UPDATE plans SET data=? WHERE id=1',(json.dumps(p),))
        self.calls.clear();self.bot.preview(OWNER,1)
        texts=[kw['text'] for m,kw in self.calls if m=='sendMessage']
        self.assertGreater(len(texts),1)
        self.assertTrue(all(len(text)<3500 for text in texts))
        self.assertEqual(sum(text.count('🎯 <b>') for text in texts),20)
        self.assertTrue(all('<test>' not in text for text in texts))
        self.assertTrue(all('Отправка' in text for text in texts))

class CatapultCapacityTests(unittest.TestCase):
    def forces(self,cats):
        ps=[point(i,siege='none',speed=7,cats=0,player_id=100+i) for i in (1,2,3)]
        ps += [point(10,kind='cata',cats=cats,player_id=210)]
        ps += [point(i,kind='treasury',player_id=300+i) for i in (20,21,22)]
        return ps
    def test_capacity_boundaries_and_total_spending(self):
        for cats,expected in ((0,0),(59,0),(60,1),(61,1),(119,1),(120,2),(121,2),(179,2),(180,3)):
            with self.subTest(cats=cats):
                r=solve(self.forces(cats),[target(i,x=30+i) for i in (1,2,3)],SETTINGS,NOW,seconds=.1)
                waves=[w for c in r['choices'] for w in c['waves'] if w['role']=='cata']
                self.assertEqual(len(waves),expected)
                self.assertTrue(all(w['cats']==60 for w in waves))
                self.assertLessEqual(sum(w['cats'] for w in waves),cats)
    def test_quick_flag_cannot_bypass_missing_catapults(self):
        ps=self.forces(59);ps[3]['quick']=True
        self.assertFalse(solve(ps,[target()],SETTINGS,NOW,seconds=.1)['choices'])
    def test_duplicate_village_entries_do_not_duplicate_inventory(self):
        ps=self.forces(120);ps.append(dict(ps[3],id=11))
        r=solve(ps,[target(i,x=30+i) for i in (1,2,3)],SETTINGS,NOW,seconds=.1)
        self.assertEqual(len(r['choices']),2)

class CatapultQuantityInputTests(unittest.TestCase):
    setUp=BotTests.setUp
    def test_quantity_wizard_and_direct_edit(self):
        self.bot.callback(1,'choose:cata:0');self.bot.message(1,'74 17');self.bot.message(1,'16')
        self.assertEqual(self.bot.session(1)['mode'],'cat_count')
        self.assertFalse(self.bot.points());self.bot.message(1,'120')
        p=self.bot.points()[0];self.assertEqual(p['cats'],120)
        self.assertIn('целей: 2',self.bot.point_text(p))
        with self.assertRaises(ValueError):self.bot.callback(2,'cat_count:1')
        self.bot.callback(1,'cat_count:1')
        for invalid in ('-1','60.5','abc','1000001'):
            with self.assertRaises(ValueError):self.bot.message(1,invalid)
        self.bot.message(1,'59');self.assertEqual(self.bot.points()[0]['cats'],59)
        self.assertIn('целей: 0',self.bot.point_text(self.bot.points()[0]))
        self.bot.sync_points();self.assertEqual(self.bot.points()[0]['cats'],59)

class UniqueCropThresholdTests(unittest.TestCase):
    def test_cavalry_can_clear_alone_at_40000_or_with_a_second_army(self):
        t = target(size='unique')
        catapults = point(3, kind='cata', cats=60)
        hero = point(4, kind='treasury')
        cavalry = point(1, kind='horse', speed=9, crop=39999)
        other_offence = point(2, speed=7, siege='none', cats=0, crop=51000)
        self.assertFalse(solve([cavalry, catapults, hero], [t], SETTINGS, NOW)['choices'])
        pair = solve([cavalry, other_offence, catapults, hero], [t], SETTINGS, NOW)
        self.assertEqual([w['role'] for w in pair['choices'][0]['waves']], ['clean', 'clean', 'cata', 'capture'])
        other_offence['crop'] = 50000
        self.assertFalse(solve([cavalry, other_offence, catapults, hero], [t], SETTINGS, NOW)['choices'])
        cavalry['crop'] = 40000
        result = solve([cavalry, catapults, hero], [t], SETTINGS, NOW)
        self.assertEqual([w['role'] for w in result['choices'][0]['waves']], ['clean', 'cata', 'capture'])
        self.assertFalse(solve([cavalry, catapults], [t], SETTINGS, NOW)['choices'])
        catapults.update(x=-60, arena=0)
        cavalry['id'], other_offence['id'] = 2, 1
        options, _, _ = candidates([cavalry, other_offence, catapults, hero], t, SETTINGS, NOW)
        self.assertTrue(options)
        self.assertTrue(all([w['role'] for w in option['waves']] == ['clean', 'cata', 'capture'] for option in options))

    def test_single_crop_boundary_and_missing_crop(self):
        for crop,expected in ((0,False),(59999,False),(60000,True),(80000,True)):
            with self.subTest(crop=crop):
                r=solve([point(1,treasury=20,crop=crop)],[target(size='unique')],SETTINGS,NOW,seconds=.1)
                self.assertEqual(bool(r['choices']),expected)
        p=point(1,treasury=20);p.pop('crop')
        self.assertFalse(solve([p],[target(size='unique')],SETTINGS,NOW,seconds=.1)['choices'])
    def test_two_fast_armies_crop_boundary_and_four_wave_train(self):
        for crop2,expected in ((39999,False),(40000,True),(50000,True)):
            ps=[point(1,crop=50000,siege='none',cats=0,speed=7,player_id=101),point(2,crop=crop2,siege='none',cats=0,speed=6,player_id=202),point(3,kind='cata'),point(4,kind='treasury')]
            r=solve(ps,[target(size='unique')],dict(SETTINGS,gap=1),NOW,seconds=.1)
            self.assertEqual(bool(r['choices']),expected)
            if expected:
                waves=r['choices'][0]['waves']
                self.assertEqual([w['role'] for w in waves],['clean','clean','cata','capture'])
                self.assertGreaterEqual(sum(w['crop'] for w in waves if w['role']=='clean'),90000)
                self.assertEqual([waves[i+1]['arrive']-waves[i]['arrive'] for i in range(3)],[1,1,1])
    def test_second_army_can_demolish_and_capture_or_use_separate_hero(self):
        for treasury,roles in ((20,['clean','all']),(0,['clean','combined','capture'])):
            ps=[point(1,crop=50000,siege='none',cats=0,speed=7,player_id=101),point(2,crop=40000,treasury=treasury,player_id=202),point(3,kind='treasury',player_id=303)]
            r=solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)
            self.assertEqual([w['role'] for w in r['choices'][0]['waves']],roles)
    def test_same_hero_or_two_variants_cannot_make_a_pair(self):
        ps=[point(1,crop=50000,siege='none',cats=0,speed=7,player_id=101),point(2,crop=50000,siege='none',cats=0,speed=7,player_id=101),point(3,kind='cata'),point(4,kind='treasury')]
        self.assertFalse(solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)['choices'])
        ps=[point(1,crop=50000,tribe_id=1,player_id=101),point(3,kind='cata'),point(4,kind='treasury')]
        self.assertFalse(solve(ps,[target(size='unique')],SETTINGS,NOW,seconds=.1)['choices'])
    def test_non_unique_does_not_require_unique_crop_threshold(self):
        for size in ('small','large'):
            self.assertTrue(solve([point(1,treasury=20,crop=10000)],[target(size=size)],SETTINGS,NOW,seconds=.1)['choices'])

class CropInputTests(unittest.TestCase):
    setUp=BotTests.setUp
    def test_crop_registration_edit_and_permissions(self):
        self.bot.callback(1,'choose:off:0');self.bot.message(1,'74 17');self.bot.message(1,'16')
        self.bot.callback(1,'offspeed:3:cata');self.bot.callback(1,'offtreasury:20')
        self.assertEqual(self.bot.session(1)['mode'],'crop_new');self.assertFalse(self.bot.points())
        self.bot.message(1,'60000');self.assertEqual(self.bot.points()[0]['crop'],60000)
        with self.assertRaises(ValueError):self.bot.callback(2,'crop_edit:1')
        self.bot.callback(1,'crop_edit:1')
        for text in ('-1','60000.5','text','1000000001'):
            with self.assertRaises(ValueError):self.bot.message(1,text)
        self.bot.message(1,'70000');self.bot.sync_points()
        self.assertEqual(self.bot.points()[0]['crop'],70000)
        self.assertIn('70000',self.bot.point_text(self.bot.points()[0]))

class CoordinatorAvailabilityTests(unittest.TestCase):
    setUp=BotTests.setUp
    fixture=BotTests.fixture
    def test_pause_all_roles_and_resume_without_changing_player_data(self):
        self.fixture()
        with self.bot.db:
            for p in [point(3,kind='cata',x=1,cats=120),point(4,kind='treasury',x=1)]:
                self.bot.db.execute('INSERT INTO points(owner,data) VALUES(?,?)',(p['owner'],json.dumps(p)))
        before=self.bot.points();self.bot.set_availability(OWNER,[(1,0)],True)
        affected=[p for p in self.bot.planning_points() if (p['x'],p['y'])==(1,0)]
        self.assertEqual(len(affected),3);self.assertTrue(all(not p['active'] for p in affected))
        self.assertEqual(self.bot.points(),before)
        self.bot.set_availability(OWNER,[(1,0)],False)
        self.assertTrue(all(p['active'] for p in self.bot.planning_points()))
    def test_exclusion_blocks_actual_calculation_and_invalidates_previous(self):
        self.fixture();self.bot.calculate(OWNER)
        self.assertTrue(self.bot.plan(1)['data']['choices'])
        self.bot.callback(OWNER,'pause_coord:1:0:1:0')
        self.assertEqual(self.bot.plan(1)['phase'],'superseded')
        self.bot.calculate(OWNER);self.assertFalse(self.bot.plan(2)['data']['choices'])
        self.bot.callback(OWNER,'pause_coord:1:0:0:0')
        self.bot.calculate(OWNER);self.assertTrue(self.bot.plan(3)['data']['choices'])
    def test_restart_sync_and_reregistration_do_not_restore_excluded_coordinates(self):
        self.fixture();self.bot.set_availability(OWNER,[(1,0)],True)
        self.bot.quick_register(1,'оффка с катапультами 1 0');self.bot.sync_points()
        self.assertFalse(next(p for p in self.bot.planning_points() if p['id']==1)['active'])
        reopened=Bot(self.bot.path,self.bot.call,clock=lambda:NOW,world=self.world)
        try:
            self.assertIn('1:0',reopened.excluded_coordinates())
            self.assertFalse(next(p for p in reopened.planning_points() if p['id']==1)['active'])
        finally:reopened.db.close()
    def test_permissions_atomic_input_and_idempotent_buttons(self):
        self.fixture()
        for action in ('availability','availability_input:1','pause_coord:1:0:1:0'):
            with self.assertRaises(ValueError):self.bot.callback(1,action)
        with self.assertRaises(ValueError):self.bot.set_availability(1,[(1,0)],True)
        with self.assertRaises(ValueError):self.bot.set_availability(OWNER,[(1,0),(199,199)],True)
        self.assertFalse(self.bot.excluded_coordinates())
        self.bot.callback(OWNER,'availability_input:1');self.bot.message(OWNER,'1 0\n2 0')
        self.assertEqual(set(self.bot.excluded_coordinates()),{'1:0','2:0'})
        revision=self.bot.get('revision');self.bot.set_availability(OWNER,[(1,0)],True)
        self.assertEqual(self.bot.get('revision'),revision)
        self.bot.callback(OWNER,'availability_input:0');self.bot.message(OWNER,'1 0\n2 0')
        self.assertFalse(self.bot.excluded_coordinates())
    def test_restore_keeps_players_own_disabled_status(self):
        self.fixture();p=self.bot.points()[0];p['active']=False
        with self.bot.db:self.bot.db.execute('UPDATE points SET data=? WHERE id=1',(json.dumps(p),))
        self.bot.set_availability(OWNER,[(1,0)],True);self.bot.set_availability(OWNER,[(1,0)],False)
        self.assertFalse(next(p for p in self.bot.planning_points() if p['id']==1)['active'])

class OffenceTreasuryCaptureTests(unittest.TestCase):
    setUp = BotTests.setUp

    def test_offence_treasury_only_captures_when_the_offence_clears(self):
        t = target(x=1, y=1, size='unique')
        offence = point(1, x=90, y=20, tribe_id=1, treasury=20, player_id=101)
        cleaner = point(2, x=4, y=1, siege='none', cats=0, speed=7, player_id=202)
        catapults = point(3, x=3, y=1, kind='cata', cats=60, player_id=303)
        solo = solve([offence], [t], SETTINGS, NOW)['choices'][0]
        self.assertEqual([wave['role'] for wave in solo['waves']], ['all'])
        self.assertEqual(solo['waves'][0]['point'], offence['id'])
        without_hero = solve([offence, cleaner, catapults], [t], SETTINGS, NOW)['choices'][0]
        self.assertEqual(without_hero['waves'][-1]['role'], 'all')
        hero = point(4, x=5, y=1, kind='treasury', treasury=20, player_id=404)
        train = solve([offence, cleaner, catapults, hero], [t], SETTINGS, NOW)['choices'][0]
        self.assertEqual([wave['role'] for wave in train['waves']], ['clean', 'cata', 'capture'])
        self.assertEqual(train['waves'][-1]['point'], hero['id'])
        self.assertLess(train['arrival'], solo['arrival'])

    def test_edit_offence_treasury_from_point_card(self):
        self.bot.quick_register(1, 'оффка с катапультами 74 17')
        with self.assertRaises(ValueError):
            self.bot.callback(2, 'off_treasury_edit:1:20')
        self.bot.callback(1, 'off_treasury_edit:1')
        before = self.bot.points()[0]
        self.bot.callback(1, 'off_treasury_edit:1:20')
        self.assertEqual(self.bot.points()[0], dict(before, treasury=20, treasury_configured=True))
