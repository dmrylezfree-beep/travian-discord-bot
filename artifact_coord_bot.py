"""Telegram coordinator for manual Travian artefact sorties. Never controls the game."""
import fcntl
import html
import json
import math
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

from artifact_planner import KINDS, SIZES, UNIQUE_CROP_HINT, solve, validate_point

GROUP = -1002493230303
TOPIC = 24395
OWNER = 317595036
USERNAME = 'art_coord_bot'
SERVER_TZ = ZoneInfo('Europe/London')
ROLE = {'all': 'Пробой + снос + захват', 'combined': 'Пробой + снос',
        'clean': 'Пробой', 'cata': 'Снос сокровищницы', 'capture': 'Захват героем'}
STATUS = {'assigned': '⏳ Выдано', 'confirmed': '✅ Подтверждено', 'sent': '🚀 Отправлено',
          'done': '🏁 Выполнено', 'declined': '❌ Отказ', 'cancelled': 'Отменено'}



LANGUAGES = {'ru':'Русский','en':'English','ja':'日本語'}
TRANSLATIONS = {'\nВ пути ': {'en': '\nTravel time ', 'ja': '\n移動時間 '}, '\nВремя предварительное: состав и снаряжение не уточнены.': {'en': '\nPreliminary time: troops and equipment are not confirmed.', 'ja': '\n暫定時刻：部隊と装備は未確認です。'}, '\nДля скорости ограничен набор вариантов на цель.': {'en': '\nCandidate options per target were limited for speed.', 'ja': '\n計算速度のため、目標ごとの候補を制限しました。'}, '\nПока нет точек.': {'en': '\nNo registered villages yet.', 'ja': '\n登録村はまだありません。'}, '\nПоказаны сохранённые данные.': {'en': '\nShowing saved data.', 'ja': '\n保存済みデータを表示しています。'}, '\nПриоритет: быстрейший захват уникальных → целей вне +/+ → целей внутри +/+.\n': {'en': '\nPriority: number of targets 1 → 2 → 3, then total capture time, then clearing strength.\n', 'ja': '\n優先順：目標数1→2→3、合計占領時間、掃討戦力。\n'}, '\nСкорость ': {'en': '\nSpeed ', 'ja': '\n速度 '}, '\nСокровищница ': {'en': '\nTreasury ', 'ja': '\n宝物庫 '}, '\nТип: ОБЫЧНАЯ АТАКА. Герой: ': {'en': '\nType: NORMAL ATTACK. Hero: ', 'ja': '\n種類：通常攻撃。英雄：'}, '\n⚠️ Предварительный план: арены указаны игроками вручную. скорость конки 9, катапульт 3, героя 14. Сила пробоя и число катапульт не подтверждены. Координатор проверяет достаточность войск, игроки сверяют время пути в игре.\n': {'en': '\n⚠️ Preliminary plan: Tournament Squares come from the operations bot; missing values use level 0. Cavalry speed 9, catapults 3, hero 14. Clearing strength and catapult counts are unconfirmed. Coordinator checks troop sufficiency; players verify travel time in game.\n', 'ja': '\n⚠️ 暫定計画：競技場は作戦ボットから取得し、不明ならレベル0。騎兵速度9、投石機3、英雄14。掃討戦力と投石機数は未確認です。担当者は戦力を、各自はゲーム内の移動時間を確認してください。\n'}, '\n🏟 Арена: ': {'en': '\n🏟 Tournament Square: ', 'ja': '\n🏟 競技場：'}, ' + герой': {'en': ' + hero', 'ja': '＋英雄'}, ' · П': {'en': ' · P', 'ja': '・優先度'}, ' · Страница ': {'en': ' · Page ', 'ja': '・ページ '}, ' · до ': {'en': ' · up to ', 'ja': '・上限 '}, ' · задана ранее': {'en': ' · previously set', 'ja': '・設定済み'}, ' · захват ': {'en': ' · capture ', 'ja': '・占領 '}, ' · из опер-бота': {'en': ' · from operations bot', 'ja': '・作戦ボットから取得'}, ' · катапульт ': {'en': ' · catapults ', 'ja': '・投石機 '}, ' · план #': {'en': ' · plan #', 'ja': '・計画 #'}, ' · приоритет ': {'en': ' · priority ', 'ja': '・優先度 '}, ' · сила ': {'en': ' · strength ', 'ja': '・戦力 '}, ' выдан: ': {'en': ' issued: ', 'ja': ' 配布済み：'}, ' завершена координатором. Невыполненные задания в боте закрыты. Это не отменяет отправленные войска в игре.': {'en': ' closed by coordinator. Pending bot tasks are closed. Troops already sent in game are not cancelled.', 'ja': ' は担当者が終了しました。未完了タスクを終了しました。ゲーム内で出発済みの部隊は取り消されません。'}, ' заданий.\nПроверьте личные сообщения @': {'en': ' tasks.\nCheck private messages from @', 'ja': ' 件のタスク。\n@からの個人メッセージを確認：'}, ' и подтвердите задания.': {'en': ' and confirm your tasks.', 'ja': '、タスクを確認してください。'}, ' плана #': {'en': ' of plan #', 'ja': ' 計画 #'}, ' с.\nПоявление артефактов: ': {'en': ' sec.\nArtefact release: ', 'ja': ' 秒。\n秘宝出現：'}, ' удалена.': {'en': ' deleted.', 'ja': ' を削除しました。'}, ' целей, ': {'en': ' targets, ', 'ja': ' 目標、'}, ' → приход ': {'en': ' → arrival ', 'ja': ' → 到着 '}, ' ✏️ Изменить': {'en': ' ✏️ Edit', 'ja': ' ✏️ 編集'}, '%d.%m %H:%M:%S сервер': {'en': '%d.%m %H:%M:%S server', 'ja': '%d.%m %H:%M:%S サーバー時間'}, ')\n<b>Отправка: ': {'en': ')\n<b>Departure: ', 'ja': ')\n<b>出発：'}, ')\nИз (': {'en': ')\nFrom (', 'ja': ')\n出発地（'}, ')\nОтправка ': {'en': ')\nDeparture ', 'ja': ')\n出発 '}, ') не найдена в последнем снимке мира. Ничего не сохранено.': {'en': ') not found in the latest world snapshot. Nothing was saved.', 'ja': '）は最新のマップにありません。保存されませんでした。'}, ') разные арены в опер-боте. Исправьте дубли там.': {'en': ') has conflicting Tournament Squares in the operations bot. Fix duplicates there.', 'ja': '）の競技場が作戦ボット内で重複しています。修正してください。'}, ') — деревня натар/природы. Выберите деревню игрока.': {'en': ') is a Natar/nature village. Select a player village.', 'ja': '）はナタール／自然の村です。プレイヤーの村を選択してください。'}, ', большой ': {'en': ', large ', 'ja': '、大 '}, ', уникальный ': {'en': ', unique ', 'ja': '、特殊 '}, ', цель — ТОЛЬКО сокровищница; с сопровождением.\n': {'en': ', target TREASURY ONLY; with escort.\n', 'ja': '、攻撃対象は宝物庫のみ。護衛を付けてください。\n'}, '.\nКатапульт на снос: ': {'en': '.\nCatapults for demolition: ', 'ja': '。\n破壊用投石機：'}, '.\nПороги задаются по разведке/симулятору с запасом. Нулевой порог запрещает назначать пробой. Число катапульт — минимум, который должен дойти до стрельбы.\nПлан начинается не раньше появления артефактов и не раньше чем через 5 минут после расчёта.': {'en': '.\nSet thresholds using scouting/simulation with a safety margin. Zero disables clearing assignments. Catapult count is the minimum that must survive until firing.\nThe plan starts after artefact release and at least 5 minutes after calculation.\n', 'ja': '。\n偵察・シミュレーターを基に余裕を持って設定してください。0では掃討を割り当てません。投石機数は射撃時まで生存する必要数です。\n計画開始は秘宝出現後、かつ計算から5分後以降です。\n'}, '. Всего: ': {'en': '. Total: ', 'ja': '。合計：'}, '. Попросите открыть @art_coord_bot и нажать /start, затем «Мои задания».': {'en': '. Ask them to open @art_coord_bot, press /start, then My tasks.', 'ja': '。@art_coord_bot を開き、/start → マイタスクを選ぶよう伝えてください。'}, '. Проверьте последнее действие; секреты скрыты.': {'en': '. Check the latest action; secrets are hidden.', 'ja': '。直前の操作を確認してください。機密情報は非表示です。'}, '. Связанные волны НЕ отменены автоматически. Свяжитесь с исполнителями и согласуйте дальнейшие действия.': {'en': '. Related waves were NOT cancelled automatically. Coordinate next steps with the participants.', 'ja': '。関連する波状攻撃は自動取消されません。参加者と調整してください。'}, '/coordinator add ID или /coordinator remove ID. Участник узнает ID через /id.': {'en': '/coordinator add ID or /coordinator remove ID. Players can check their ID with /id.', 'ja': '/coordinator add ID または /coordinator remove ID。IDは /id で確認できます。'}, '/params ID АРЕНА СКОРОСТЬ СИЛА КАТАПУЛЬТЫ [ГЕРОЙ_0_1 САПОГИ_0_0.25_0.5_0.75]. Необязательно: уточняет точку без пошаговой анкеты.': {'en': '/params ID ARENA SPEED POWER CATAPULTS [HERO_0_1 BOOTS_0_0.25_0.5_0.75]. Optional shortcut to update a village.', 'ja': '/params ID 競技場 速度 戦力 投石機数 [英雄_0_1 靴_0_0.25_0.5_0.75]。村情報を直接更新できます。'}, ': координаты повторяются.': {'en': ': duplicate coordinates.', 'ja': '：座標が重複しています。'}, ': координаты; размер; название; приоритет 1–3; срок (необязательно).': {'en': ': coordinates; size; name; priority 1–3; deadline (optional).', 'ja': '：座標; サイズ; 名前; 優先度1–3; 期限（任意）。'}, ': неизвестный тип. Используйте конка, катоточка, оффка с катапультами или сокровищница + герой 10/20.': {'en': ': unknown type. Use cavalry, catapult, offence or treasury + hero 10/20.', 'ja': '：不明な種類です。cavalry、catapult、offence、treasury + hero 10/20 を使用してください。'}, ': нужен тип и две координаты, например «конка 74 17».': {'en': ': enter type and two coordinates, e.g. cavalry 74 17.', 'ja': '：種類と座標を入力してください。例：cavalry 74 17。'}, ': проверьте размер, название и приоритет 1–3.': {'en': ': check size, name and priority 1–3.', 'ja': '：サイズ、名前、優先度1–3を確認してください。'}, '; интервал приходов: ': {'en': '; arrival gap: ', 'ja': '；到着間隔：'}, '</a>, введите координаты артефактов, например:\n<code>25 38</code>\nФормат: X Y, два числа через пробел. Введите одну пару, затем название артефакта. Проверки деревни по карте нет. /cancel — отмена.': {'en': '</a>, enter artefact coordinates, for example:\n<code>25 38</code>\nFormat: X Y, two numbers separated by a space. Put each next pair on a new line. No map check. /cancel cancels input.', 'ja': '</a>さん、秘宝の座標を入力してください。例：\n<code>25 38</code>\n形式：X Y（半角スペース区切り）。次の座標は改行してください。マップ確認は行いません。/cancel で取消。'}, '</b>\nВведите координаты через пробел: <code>74 17</code>.\nНесколько деревень: <code>74 17 75 18</code> или <code>74|17 75|18</code>. Игрок определится автоматически, арена загрузится из опер-бота.': {'en': '</b>\nEnter coordinates separated by a space: <code>74 17</code>.\nMultiple villages: <code>74 17 75 18</code> or <code>74/17 75/18</code>. Owner is detected automatically; Tournament Square comes from the operations bot.', 'ja': '</b>\n座標をスペース区切りで入力：<code>74 17</code>。\n複数の村：<code>74 17 75 18</code> または <code>74/17 75/18</code>。所有者は自動判定し、競技場は作戦ボットから取得します。'}, '</b>\nПриход: ': {'en': '</b>\nArrival: ', 'ja': '</b>\n到着：'}, '</b>\nЦелей назначено: ': {'en': '</b>\nTargets assigned: ', 'ja': '</b>\n割当済み目標：'}, '<b>Артефакты</b>': {'en': '<b>Artefacts</b>\n', 'ja': '<b>秘宝</b>\n'}, '<b>Выберите тип точки</b>\nЗатем введите только координаты через пробел. Можно добавить несколько деревень выбранного типа; затем выбрать другой тип.': {'en': '<b>Select village type</b>\nThen enter coordinates separated by a space. You can add multiple villages of this type, then select another type.', 'ja': '<b>村の種類を選択</b>\n座標をスペース区切りで入力してください。同じ種類の村を複数登録後、別の種類を選べます。'}, '<b>Зарегистрированные точки</b>\nВсего: ': {'en': '<b>Registered villages</b>\nTotal: ', 'ja': '<b>登録済みの村</b>\n合計：'}, '<b>Как добавить точки</b>\n1. Выберите тип в меню: конка, катоточка, оффка с катапультами или сокровищница 10/20 + герой.\n2. Введите координаты: <code>74 17</code>. Несколько деревень одного типа: <code>74 17 75 18</code> или <code>74|17 75|18</code>.\n3. Для другого типа снова выберите кнопку. Все точки сохраняются.\n\nВладелец и игровой ник берутся из последнего снимка мира; вручную ник вводить не нужно. Арена синхронизируется с опер-ботом для ТОЙ ЖЕ деревни, в том числе перед расчётом и выдачей. Арена соседней деревни того же игрока не переносится. Если данных нет, это будет показано.\nПри наличии однозначной связи с игроком в опер-боте задания направляются этому Telegram-профилю; иначе их получает добавивший точку. Один герой учитывается на игровой аккаунт, даже если его деревни добавили разные участники.\nБез уточнения состава/снаряжения время предварительное: скорость конки 9, катапульт 3, героя 14. Силу пробоя и катапульты проверяет координатор. Перед отправкой сверяйте время пути в игре. Координатор может уточнить данные командой /params. Все часы — серверные Travian (Europe/London). /cancel отменяет текущий ввод.': {'en': "<b>How to register villages</b>\n1. Select cavalry, catapult, offence with catapults, or treasury 10/20 + hero.\n2. Enter coordinates: <code>74 17</code>. Multiple: <code>74 17 75 18</code>.\n3. Select another type to add more. All registrations are saved.\n\nOwner and game name come from the latest world snapshot. Tournament Square is taken from the operations bot for the SAME village, including before planning and publication. Another village's level is never substituted. Missing data is shown.\nTasks go to the linked operations-bot Telegram account when unambiguous; otherwise to the registrant. One hero is available per game account.\nWithout troop/equipment details, travel times are preliminary: cavalry speed 9, catapults 3, hero 14. Coordinator checks strength and catapults. Verify travel time in game. Coordinator can refine with /params. All times use Travian server time (Europe/London). /cancel cancels input.", 'ja': '<b>村の登録方法</b>\n1. 騎兵、投石機、投石機付き攻撃軍、または宝物庫10/20＋英雄を選択。\n2. 座標を入力：<code>74 17</code>。複数：<code>74 17 75 18</code>。\n3. 別の種類も登録できます。すべて保存されます。\n\n所有者とゲーム名は最新のマップから取得します。競技場は計画・配布前も含め、同じ村の作戦ボット登録から取得します。他の村のレベルは使いません。不明な値は表示されます。\n紐付けが明確なら作戦ボットのTelegramアカウントへ、そうでなければ登録者へタスクを送ります。英雄はゲームアカウントごとに1体として扱います。\n部隊・装備が未設定なら移動時間は暫定値です（騎兵9、投石機3、英雄14）。担当者は戦力と投石機数を確認し、各自はゲーム内の時間を確認してください。/params で詳細を修正できます。時刻はTravianサーバー時間（Europe/London）。/cancel で入力取消。'}, '<b>Настройки операции</b>\nПорог силы пробоя: малый ': {'en': '<b>Operation settings</b>\nClearing strength: small ', 'ja': '<b>作戦設定</b>\n掃討戦力：小 '}, '<b>Операция #': {'en': '<b>Operation #', 'ja': '<b>作戦 #'}, '<b>План #': {'en': '<b>Plan #', 'ja': '<b>計画 #'}, '<b>🏺 Бронь координат артефактов</b>': {'en': '<b>🏺 Artefact coordinate bookings</b>', 'ja': '<b>🏺 秘宝座標の予約</b>'}, '<b>🏺 Задание #': {'en': '<b>🏺 Task #', 'ja': '<b>🏺 タスク #'}, '<b>🏺 Координатор артефактов</b>\nВыберите тип, затем введите координаты. Игрок и деревня определяются по снимку мира, арену укажите вручную. Можно добавить несколько разных типов точек.\nВсе даты и времена — серверные (Europe/London).': {'en': '<b>🏺 Artefact coordinator</b>\nSelect a type, then enter coordinates. Owner comes from the world snapshot; Tournament Square from the operations bot by coordinates. Multiple village types can be added.\nAll times use server time (Europe/London).', 'ja': '<b>🏺 秘宝コーディネーター</b>\n種類を選び、座標を入力してください。所有者はマップ、競技場は同座標の作戦ボットから取得します。複数種類を登録できます。\n時刻はサーバー時間（Europe/London）です。'}, '<b>🏺 Координатор артефактов</b>\nЗарегистрируйте катоточки, оффки, конки и сокровищницы заранее. Регистрация и задания — в личных сообщениях бота. Время в планах — серверное.': {'en': "<b>🏺 Artefact coordinator</b>\nRegister cavalry, catapult, offence and treasury villages in advance. Registration and tasks are in the bot's private chat. All times use server time.", 'ja': '<b>🏺 秘宝コーディネーター</b>\n騎兵・投石機・攻撃軍・宝物庫の村を事前登録してください。登録とタスクは個人チャットで利用できます。時刻はサーバー時間です。'}, 'Активных заданий нет.': {'en': 'No active tasks.', 'ja': '有効なタスクはありません。'}, 'Артефакты пока не внесены.': {'en': 'No artefacts entered yet.', 'ja': '秘宝はまだ登録されていません。'}, 'Броней пока нет.': {'en': 'No bookings yet.', 'ja': '予約はまだありません。'}, 'Бронь координат: /book 25 38 -12 9': {'en': 'Book coordinates: /book 25 38 -12 9', 'ja': '座標を予約：/book 25 38 -12 9'}, 'В операции может быть не более 100 целей. Удалите лишние через /remove_target ID.': {'en': 'Maximum 100 targets per operation. Remove extras with /remove_target ID.', 'ja': '目標は作戦ごとに100件までです。/remove_target ID で削除してください。'}, 'В плане нет назначенных целей.': {'en': 'No targets assigned in this plan.', 'ja': 'この計画には目標が割り当てられていません。'}, 'Ваш Telegram ID: <code>': {'en': 'Your Telegram ID: <code>', 'ja': 'あなたのTelegram ID：<code>'}, 'Введите координаты от −200 до 200, например (74|17).': {'en': 'Enter coordinates from −200 to 200, e.g. (74/17).', 'ja': '−200〜200の座標を入力してください。例：(74/17)。'}, 'Введите объявленное время появления артефактов: ДД.ММ.ГГГГ ЧЧ:ММ:СС (серверное время).': {'en': 'Enter announced artefact release time: DD.MM.YYYY HH:MM:SS (server time).', 'ja': '秘宝の出現予定時刻を入力：DD.MM.YYYY HH:MM:SS（サーバー時間）。'}, 'Введите от 1 до 100 пар координат.': {'en': 'Enter 1 to 100 coordinate pairs.', 'ja': '座標を1〜100組入力してください。'}, 'Введите от 1 до 100 точек.': {'en': 'Enter 1 to 100 villages.', 'ja': '村を1〜100件入力してください。'}, 'Введите пять целых чисел через пробел: минимальная сила для малого, большого, уникального; минимум катапульт; интервал волн в секундах. Первые три значения задайте по разведке/симулятору. Катапульт обычно 55 или больше с запасом; интервал от 1 до 60 секунд.': {'en': 'Enter five integers separated by spaces: minimum clearing strength for small, large, unique; minimum catapults; wave gap in seconds. Use scouting/simulation for strength. Usually 55+ catapults with a margin; gap 1–60 seconds.', 'ja': '整数を5個、スペース区切りで入力：小・大・特殊の最低掃討戦力、最低投石機数、波の間隔（秒）。戦力は偵察・シミュレーターを基に設定。投石機は通常55以上、間隔は1〜60秒。'}, 'Введите только координаты: 74 17 или 74|17 75|18.': {'en': 'Enter coordinates only: 74 17 or 74/17 75/18.', 'ja': '座標のみ入力：74 17 または 74/17 75/18。'}, 'Ввод: X Y через пробел, например <code>25 38</code>. По одному артефакту за раз, затем название текстом.': {'en': 'Input: X Y separated by a space, e.g. <code>25 38</code>. Put additional pairs on new lines.', 'ja': '入力形式：X Y（スペース区切り）。例：<code>25 38</code>。複数の場合は改行してください。'}, 'Владелец деревни изменился. Добавьте точку заново для подтверждения её возможностей.': {'en': 'Village owner changed. Register it again to confirm its capabilities.', 'ja': '村の所有者が変わりました。再登録して性能を確認してください。'}, 'Время в боте теперь серверное Travian (Europe/London). Моменты отправки и прихода существующих заданий не изменены. Откройте «Мои задания» для обновлённого отображения.': {'en': 'The bot now uses Travian server time (Europe/London). Existing departure/arrival moments are unchanged. Open My tasks for updated display.', 'ja': 'ボットはTravianサーバー時間（Europe/London）を使用します。既存の出発・到着の瞬間は変更されません。マイタスクで確認してください。'}, 'Всего: ': {'en': 'Total: ', 'ja': '合計：'}, 'Вставьте от 1 до 100 целей.': {'en': 'Enter 1 to 100 targets.', 'ja': '目標を1〜100件入力してください。'}, 'Вставьте цели, по одной в строке:\n<code>(25|38); малый; обучение; 1\n(42|17); большой; диета; 2\n(12|9); уникальный; скорость; 1</code>\nПриоритет: 1 — главный, 2 — обычный, 3 — по возможности. Можно добавить пятое поле: крайнее время захвата ДД.ММ.ГГГГ ЧЧ:ММ:СС (серверное время). Совпавшие координаты обновляются; остальные цели сохраняются. Удаление: /remove_target ID.': {'en': 'Enter one target per line:\n<code>(25/38); small; training; 1\n(42/17); large; diet; 2\n(12/9); unique; speed; 1</code>\nPriority: 1 highest, 2 normal, 3 if possible. Optional fifth field: capture deadline DD.MM.YYYY HH:MM:SS (server time). Matching coordinates update existing targets; others are kept. Delete with /remove_target ID.', 'ja': '目標を1行ずつ入力：\n<code>(25/38); small; training; 1\n(42/17); large; diet; 2\n(12/9); unique; speed; 1</code>\n優先度：1最優先、2通常、3可能なら。5項目目に占領期限 DD.MM.YYYY HH:MM:SS（サーバー時間）を指定できます。同じ座標は更新し、他は保持します。削除：/remove_target ID。'}, 'Выберите тип кнопкой в меню.': {'en': 'Select a type using a menu button.', 'ja': 'メニューボタンで種類を選択してください。'}, 'Герой: 0 или 1.': {'en': 'Hero: 0 or 1.', 'ja': '英雄：0 または 1。'}, 'ДА': {'en': 'YES', 'ja': 'はい'}, 'Деревня (': {'en': 'Village (', 'ja': '村（'}, 'Деревня зарегистрирована с другим владельцем. Обратитесь к координатору.': {'en': 'Village is registered under another owner. Contact the coordinator.', 'ja': '別の所有者で登録されています。担当者に連絡してください。'}, 'Деревня не найдена среди деревень игроков в текущем снимке мира.': {'en': 'Village not found among player villages in the current snapshot.', 'ja': '現在のマップにプレイヤーの村が見つかりません。'}, 'Для изменения одной точки введите одну пару координат.': {'en': 'To edit one village, enter one coordinate pair.', 'ja': '1つの村を編集する場合、座標を1組入力してください。'}, 'Для каждой деревни нужны две координаты: 74 17. Для нескольких: 74 17 75 18.': {'en': 'Each village needs two coordinates: 74 17. Multiple: 74 17 75 18.', 'ja': '各村の座標を2つ入力：74 17。複数：74 17 75 18。'}, 'До первой отправки осталось меньше 45 секунд. Рассчитайте свежий план.': {'en': 'Less than 45 seconds until first departure. Calculate a fresh plan.', 'ja': '最初の出発まで45秒未満です。再計算してください。'}, 'Добавлено/обновлено целей: ': {'en': 'Targets added/updated: ', 'ja': '追加・更新した目標数：'}, 'Добавьте точку заново: сначала нужно подтвердить смену владельца.': {'en': 'Register this village again to confirm its new owner.', 'ja': '新しい所有者を確認するため、村を再登録してください。'}, 'Доступ только участникам нашей группы. Если вы уже в группе, попросите назначить бота администратором для проверки участия.': {'en': 'Only members of our group can use this bot. If you already joined, ask for the bot to be made an administrator to verify membership.', 'ja': 'このグループの参加者のみ利用できます。参加済みの場合は、参加確認のためボットを管理者に設定するよう依頼してください。'}, 'ЗАВЕРШИТЬ ': {'en': 'CLOSE ', 'ja': '終了 '}, 'Завершение архивирует план и отключает его напоминания. Войска в игре не отменяются. Сначала согласуйте завершение со всеми участниками. Для подтверждения введите:\n<code>ЗАВЕРШИТЬ ': {'en': 'Closing archives the plan and disables reminders. It does not cancel troops in game. Coordinate with all participants first. To confirm enter:\n<code>CLOSE ', 'ja': '終了すると計画を保存し、通知を停止します。ゲーム内の部隊は取り消されません。全参加者と調整後、確認のため入力：\n<code>終了 '}, 'Задайте время появления артефактов в настройках.': {'en': 'Set artefact release time in settings.', 'ja': '設定で秘宝の出現時刻を指定してください。'}, 'Зарегистрированная сила волны: ': {'en': 'Registered wave strength: ', 'ja': '登録された波の戦力：'}, 'Захват героем': {'en': 'Hero capture', 'ja': '英雄による取得'}, 'Игровой ник теперь определяется автоматически по координатам деревни.': {'en': 'Game name is now detected automatically from village coordinates.', 'ja': 'ゲーム名は村の座標から自動判定します。'}, 'Катапульт: ': {'en': 'Catapults: ', 'ja': '投石機：'}, 'Координаторов назначает владелец.': {'en': 'Only the owner can appoint coordinators.', 'ja': '担当者を任命できるのは所有者のみです。'}, 'Лучший найденный план; глобальный оптимум не доказан.': {'en': 'Best plan found; global optimality is not proven.', 'ja': '発見された最良の計画です。全体最適は未証明です。'}, 'Меню артефактов': {'en': 'Artefact menu', 'ja': '秘宝メニュー'}, 'Меню координатора артефактов': {'en': 'Artefact coordinator menu', 'ja': '秘宝担当メニュー'}, 'Меню размещено в теме артефактов.': {'en': 'Menu posted in the artefact topic.', 'ja': '秘宝トピックにメニューを投稿しました。'}, 'Можно удалить только свою бронь.': {'en': 'You can only delete your own booking.', 'ja': '自分の予約のみ削除できます。'}, 'Мой Telegram ID': {'en': 'My Telegram ID', 'ja': '自分のTelegram ID'}, 'НЕ ЗАДАНО': {'en': 'NOT SET', 'ja': '未設定'}, 'На сервере нет снимка map.sql: определить владельца деревни пока невозможно.': {'en': 'No map.sql snapshot on server; village owner cannot be determined yet.', 'ja': 'サーバーにmap.sqlがなく、村の所有者を判定できません。'}, 'Не распознан формат офферов опер-бота.': {'en': 'Unknown operations-bot registration format.', 'ja': '作戦ボットの登録形式を認識できません。'}, 'Не удалось уточнить точку: ': {'en': 'Could not update village: ', 'ja': '村を更新できませんでした：'}, 'Неверные столбцы снимка карты.': {'en': 'Invalid map snapshot columns.', 'ja': 'マップの列が不正です。'}, 'Нет доступа к данным арены опер-бота на VPS. Сообщите координатору.': {'en': 'Cannot access Tournament Square data from operations bot. Contact coordinator.', 'ja': '作戦ボットの競技場データにアクセスできません。担当者に連絡してください。'}, 'Нет доступа к снимку карты на VPS. Сообщите координатору.': {'en': 'Cannot access world snapshot on VPS. Contact coordinator.', 'ja': 'VPSのマップにアクセスできません。担当者に連絡してください。'}, 'Нет доступных для удаления броней.': {'en': 'No bookings available to delete.', 'ja': '削除できる予約はありません。'}, 'Нет текущего плана.': {'en': 'No current plan.', 'ja': '現在の計画はありません。'}, 'Ничего не добавлено. Уже заняты: ': {'en': 'Nothing added. Already booked: ', 'ja': '追加されませんでした。予約済み：'}, 'Введите одно целое число.': {'en': 'Exactly five integers are required.', 'ja': '整数を5個入力してください。'}, 'ОШИБКА ДОСТАВКИ': {'en': 'DELIVERY ERROR', 'ja': '配信エラー'}, 'Одна из деревень уже зарегистрирована другим участником. Ничего не сохранено.': {'en': 'A village is already registered by another participant. Nothing saved.', 'ja': '他の参加者が登録済みの村があります。保存されませんでした。'}, 'Опер-бот обновляет данные. Повторите ввод через несколько секунд.': {'en': 'Operations bot is updating data. Try again in a few seconds.', 'ja': '作戦ボットが更新中です。数秒後に再試行してください。'}, 'Операция #': {'en': 'Operation #', 'ja': '作戦 #'}, 'Операция завершена. План и статусы сохранены в архиве. Для следующей операции проверьте готовность точек и список целей.': {'en': 'Operation closed. Plan and statuses are archived. Check villages and targets before the next operation.', 'ja': '作戦を終了しました。計画と状態は保存済みです。次回の作戦前に村と目標を確認してください。'}, 'Операция уже завершена.': {'en': 'Operation already closed.', 'ja': '作戦は終了しています。'}, 'Оптимум доказан для заданной модели.': {'en': 'Optimality proven for this model.', 'ja': 'このモデルで最適性を確認しました。'}, 'Отменено': {'en': 'Cancelled', 'ja': '取消済み'}, 'Отменить ввод': {'en': 'Cancel input', 'ja': '入力を取消'}, 'Отправьте тип и координаты через пробел:\n<code>конка 74 17\nкатоточка 75 18\nоффка с катапультами 76 19\nсокровищница + герой 10 77 20\nсокровищница + герой 20 78 21</code>\nМожно несколько строк сразу. Координаты (74|17) тоже подходят. Без уровня сокровищницы будет записан уровень 10.': {'en': 'Send type and coordinates separated by spaces:\n<code>cavalry 74 17\ncatapult 75 18\noffence 76 19\ntreasury + hero 10 77 20\ntreasury + hero 20 78 21</code>\nMultiple lines and (74/17) are accepted. Default treasury level: 10.', 'ja': '種類と座標をスペース区切りで入力：\n<code>cavalry 74 17\ncatapult 75 18\noffence 76 19\ntreasury + hero 10 77 20\ntreasury + hero 20 78 21</code>\n複数行と (74/17) に対応。宝物庫の初期レベルは10です。'}, 'Ошибка обработки события ': {'en': 'Event processing error ', 'ja': 'イベント処理エラー '}, 'Параметры уточнены.\n': {'en': 'Parameters updated.\n', 'ja': 'パラメーターを更新しました。\n'}, 'Перед отправкой сверяйте время пути в игре. Если оно отличается — сообщите координатору.\n': {'en': 'Verify travel time in game before sending. If it differs, tell the coordinator.\n', 'ja': '出発前にゲーム内の移動時間を確認し、異なる場合は担当者に連絡してください。\n'}, 'План зафиксирован. Задания поставлены в очередь личной рассылки. Статус доставки — в «Текущая операция».': {'en': 'Plan locked. Tasks queued for private delivery. Check delivery in Current operation.', 'ja': '計画を確定しました。個人配信を待機中です。「現在の作戦」で配信状態を確認できます。'}, 'План не найден.': {'en': 'Plan not found.', 'ja': '計画がありません。'}, 'План уже выдан. Дождитесь завершения операции: выданные задания и точки зафиксированы.': {'en': 'Plan already issued. Wait for completion: assigned tasks and villages are locked.', 'ja': '計画は配布済みです。終了までタスクと村は固定されます。'}, 'План уже выдан: его времена зафиксированы. Арены синхронизируются перед расчётом следующей операции.': {'en': 'Plan already issued; times are fixed. Tournament Squares will sync before the next operation.', 'ja': '計画配布済みで時刻は固定されています。競技場は次の作戦の計算前に同期します。'}, 'План устарел. Рассчитайте заново.': {'en': 'Plan outdated. Calculate again.', 'ja': '計画が古くなっています。再計算してください。'}, 'Подтверждение не совпало. /cancel отменяет завершение.': {'en': 'Confirmation does not match. /cancel cancels closing.', 'ja': '確認が一致しません。/cancel で終了操作を取り消せます。'}, 'Пользователь не найден в группе.': {'en': 'User not found in the group.', 'ja': 'グループ内にユーザーが見つかりません。'}, 'При отказе согласуйте изменения с участниками вручную. Выданные волны автоматически не отменяются.': {'en': 'If declining, coordinate changes manually. Assigned waves are not cancelled automatically.', 'ja': '辞退時は参加者と調整してください。割当済みの波は自動取消されません。'}, 'Пример: /book 25 38 -12 9': {'en': 'Example: /book 25 38 -12 9', 'ja': '例：/book 25 38 -12 9'}, 'Пробой': {'en': 'Clear defenders', 'ja': '防衛掃討'}, 'Пробой + снос': {'en': 'Clear + demolish', 'ja': '掃討＋破壊'}, 'Пробой + снос + захват': {'en': 'Clear + demolish + capture', 'ja': '掃討＋破壊＋取得'}, 'Интервал приходов: 1–60 секунд.': {'en': 'Check thresholds; catapults 1–10000, gap 1–60 seconds.', 'ja': '閾値を確認：投石機1〜10000、間隔1〜60秒。'}, 'Проверьте пустую сокровищницу нужного уровня и выживание героя.\n': {'en': 'Check empty treasury of required level and hero survival.\n', 'ja': '必要レベルの空の宝物庫と英雄の生存を確認してください。\n'}, 'Синхронизация завершена. Обновлено точек: ': {'en': 'Sync complete. Villages updated: ', 'ja': '同期完了。更新した村：'}, 'Сначала внесите артефакты.': {'en': 'Enter artefacts first.', 'ja': '先に秘宝を登録してください。'}, 'Снимок карты ещё записывается или повреждён. Повторите позже.': {'en': 'World snapshot is being written or corrupted. Try later.', 'ja': 'マップは書き込み中か破損しています。後で再試行してください。'}, 'Снимок карты повреждён. Повторите позже.': {'en': 'World snapshot is corrupted. Try later.', 'ja': 'マップが破損しています。後で再試行してください。'}, 'Снимок карты пуст или не содержит таблицу x_world.': {'en': 'World snapshot is empty or lacks x_world.', 'ja': 'マップが空かx_worldがありません。'}, 'Снос сокровищницы': {'en': 'Demolish treasury', 'ja': '宝物庫破壊'}, 'Список координаторов обновлён.': {'en': 'Coordinator list updated.', 'ja': '担当者一覧を更新しました。'}, 'Статус уже изменился. Откройте «Мои задания».': {'en': 'Status changed already. Open My tasks.', 'ja': '状態は変更済みです。マイタスクを開いてください。'}, 'Строка ': {'en': 'Line ', 'ja': '行 '}, 'Считаю рекомендации выхода по всем целям.': {'en': 'Calculating assignments for all targets. No tasks are being sent yet.', 'ja': '全目標の割当を計算中です。タスクはまだ送信されません。'}, 'Точка не найдена.': {'en': 'Village not found.', 'ja': '村が見つかりません。'}, 'Точка недоступна.': {'en': 'Village unavailable.', 'ja': '村を利用できません。'}, 'У (': {'en': 'At (', 'ja': '座標（'}, 'Формат: ДД.ММ.ГГГГ ЧЧ:ММ:СС, серверное время Travian (Europe/London).': {'en': 'Format: DD.MM.YYYY HH:MM:SS, Travian server time (Europe/London).', 'ja': '形式：DD.MM.YYYY HH:MM:SS、Travianサーバー時間（Europe/London）。'}, 'Цель удалена. Остальные цели сохранены.': {'en': 'Target removed. Other targets kept.', 'ja': '目標を削除しました。他の目標は保持されます。'}, 'Эта бронь уже удалена.': {'en': 'Booking already deleted.', 'ja': '予約は削除済みです。'}, 'Эта операция уже завершена.': {'en': 'This operation is already closed.', 'ja': 'この作戦は終了しています。'}, 'Это не ваше задание.': {'en': 'This is not your task.', 'ja': 'あなたのタスクではありません。'}, 'Этот раздел доступен координатору.': {'en': 'Coordinators only.', 'ja': '担当者のみ利用できます。'}, 'активна': {'en': 'active', 'ja': '有効'}, 'большой': {'en': 'large', 'ja': '大'}, 'в очереди': {'en': 'queued', 'ja': '待機中'}, 'выключена': {'en': 'disabled', 'ja': '無効'}, 'доставлено': {'en': 'delivered', 'ja': '配信済み'}, 'катоточка': {'en': 'catapult', 'ja': '投石機拠点'}, 'конка': {'en': 'cavalry', 'ja': '騎兵拠点'}, 'малый': {'en': 'small', 'ja': '小'}, 'не найдена в опер-боте': {'en': 'not found in operations bot', 'ja': '作戦ボットに未登録'}, 'нет': {'en': 'no', 'ja': 'なし'}, 'оффка': {'en': 'offence', 'ja': '攻撃拠点'}, 'оффка с катапультами': {'en': 'offence with catapults', 'ja': '投石機付き攻撃軍'}, 'сокровищница': {'en': 'treasury', 'ja': '宝物庫'}, 'сокровищница + герой': {'en': 'treasury + hero', 'ja': '宝物庫＋英雄'}, 'сокровищница + герой 10': {'en': 'treasury + hero 10', 'ja': '宝物庫＋英雄10'}, 'сокровищница + герой 20': {'en': 'treasury + hero 20', 'ja': '宝物庫＋英雄20'}, 'сокровищница 10': {'en': 'treasury 10', 'ja': '宝物庫10'}, 'сокровищница 20': {'en': 'treasury 20', 'ja': '宝物庫20'}, 'уникальный': {'en': 'unique', 'ja': '特殊'}, '⏰ Напоминание. Время сервера Travian.\n': {'en': '⏰ Reminder. Travian server time.\n', 'ja': '⏰ 通知。Travianサーバー時間。\n'}, '⏰ Отправка через 5 минут или меньше.': {'en': '⏰ Departure in 5 minutes or less.', 'ja': '⏰ 出発まで5分以内です。'}, '⏳ Выдано': {'en': '⏳ Assigned', 'ja': '⏳ 割当済み'}, '⚔️ Оффка с катапультами': {'en': '⚔️ Offence with catapults', 'ja': '⚔️ 投石機付き攻撃軍'}, '⚙️ Настройки': {'en': '⚙️ Settings', 'ja': '⚙️ 設定'}, '⚠️ Время отправки прошло. Если вы не отправили войска, свяжитесь с координатором.': {'en': '⚠️ Departure time passed. If troops have not been sent, contact coordinator.', 'ja': '⚠️ 出発時刻を過ぎました。未出発なら担当者に連絡してください。'}, '⚠️ Время предварительное по типу и координатам. Сила пробоя и наличие нужных катапульт проверяются координатором.\n': {'en': '⚠️ Preliminary time by village type and coordinates. Coordinator must verify strength and catapults.\n', 'ja': '⚠️ 種類と座標に基づく暫定時刻です。担当者は戦力と投石機数を確認してください。\n'}, '⚠️ Не доставлено сообщение участнику Telegram ID ': {'en': '⚠️ Message not delivered to Telegram ID ', 'ja': '⚠️ Telegram ID への配信失敗：'}, '✅ Бронь ': {'en': '✅ Booking ', 'ja': '✅ 予約 '}, '✅ Выдать задания': {'en': '✅ Issue tasks', 'ja': '✅ タスクを配布'}, '✅ Забронировано: ': {'en': '✅ Booked: ', 'ja': '✅ 予約済み：'}, '✅ Подтверждаю': {'en': '✅ Confirm', 'ja': '✅ 確認'}, '✅ Подтверждено': {'en': '✅ Confirmed', 'ja': '✅ 確認済み'}, '✅ Сохранено:\n': {'en': '✅ Saved:\n', 'ja': '✅ 保存済み：\n'}, '✏️ Интервал приходов': {'en': '✏️ Thresholds and gaps', 'ja': '✏️ 閾値と間隔'}, '❌ Не могу': {'en': '❌ Cannot participate', 'ja': '❌ 参加不可'}, '❌ Отказ': {'en': '❌ Declined', 'ja': '❌ 辞退'}, '❌ Отказ от задания #': {'en': '❌ Task declined #', 'ja': '❌ 辞退されたタスク #'}, '➕ Добавить артефакт': {'en': '➕ Add/update list', 'ja': '➕ 一括追加・更新'}, '➕ Добавить другой тип': {'en': '➕ Add another type', 'ja': '➕ 別の種類を追加'}, '➕ Забронировать координаты': {'en': '➕ Book coordinates', 'ja': '➕ 座標を予約'}, '⬅️ Другой тип': {'en': '⬅️ Another type', 'ja': '⬅️ 別の種類'}, '🎯 Артефакты': {'en': '🎯 Artefacts', 'ja': '🎯 秘宝'}, '🎯 Катоточка': {'en': '🎯 Catapult village', 'ja': '🎯 投石機拠点'}, '🏁 Выполнено': {'en': '🏁 Completed', 'ja': '🏁 完了'}, '🏁 Завершить операцию': {'en': '🏁 Close operation', 'ja': '🏁 作戦を終了'}, '🏁 Приход проверен': {'en': '🏁 Arrival checked', 'ja': '🏁 到着確認済み'}, '🏠 Меню': {'en': '🏠 Menu', 'ja': '🏠 メニュー'}, '🏺 План #': {'en': '🏺 Plan #', 'ja': '🏺 計画 #'}, '🏺 Сокровищница 10 + герой': {'en': '🏺 Treasury 10 + hero', 'ja': '🏺 宝物庫10＋英雄'}, '🏺 Сокровищница 20 + герой': {'en': '🏺 Treasury 20 + hero', 'ja': '🏺 宝物庫20＋英雄'}, '🐎 Конка': {'en': '🐎 Cavalry', 'ja': '🐎 騎兵拠点'}, '👥 Все точки': {'en': '👥 All villages', 'ja': '👥 全登録村'}, '📅 Время появления': {'en': '📅 Release time', 'ja': '📅 出現時刻'}, '📊 Текущая операция': {'en': '📊 Current operation', 'ja': '📊 現在の作戦'}, '📋 Все брони': {'en': '📋 All bookings', 'ja': '📋 全予約'}, '📋 Мои задания': {'en': '📋 My tasks', 'ja': '📋 マイタスク'}, '📍 Мои точки': {'en': '📍 My villages', 'ja': '📍 登録した村'}, '📍 Регистрация и задания': {'en': '📍 Registration and tasks', 'ja': '📍 登録とタスク'}, '⚙️ Мои настройки': {'en': '📍 Registration and my tasks', 'ja': '📍 登録とマイタスク'}, '📖 Инструкция': {'en': '📖 Instructions', 'ja': '📖 使い方'}, '📣 Меню в тему': {'en': '📣 Post group menu', 'ja': '📣 グループにメニュー投稿'}, '🔄 Обновить': {'en': '🔄 Refresh', 'ja': '🔄 更新'}, '🔄 Синхронизировать арены': {'en': '🔄 Sync Tournament Squares', 'ja': '🔄 競技場を同期'}, '🗑 Удалить бронь': {'en': '🗑 Delete booking', 'ja': '🗑 予約を削除'}, '🚀 Отправлено': {'en': '🚀 Sent', 'ja': '🚀 出発済み'}, '🧮 Рассчитать': {'en': '🧮 Calculate', 'ja': '🧮 計算'}, 'Катоточка': {'en': 'Catapult village', 'ja': '投石機拠点'}, 'Оффка с катапультами': {'en': 'Offence with catapults', 'ja': '投石機付き攻撃軍'}, 'Конка': {'en': 'Cavalry village', 'ja': '騎兵拠点'}, 'Сокровищница': {'en': 'Treasury', 'ja': '宝物庫'}, 'Неизвестный тип точки.': {'en': 'Unknown village type.', 'ja': '村の種類が不明です。'}, 'Координаты должны быть целыми числами от −200 до 200.': {'en': 'Coordinates must be integers from −200 to 200.', 'ja': '座標は−200〜200の整数です。'}, 'Арена: 0–20. Базовая скорость: 1–100.': {'en': 'Tournament Square: 0–20. Base speed: 1–100.', 'ja': '競技場：0〜20。基本速度：1〜100。'}, 'Неверный бонус скорости.': {'en': 'Invalid speed bonus.', 'ja': '速度ボーナスが不正です。'}, 'Неверная сила армии или число катапульт.': {'en': 'Invalid army strength or catapult count.', 'ja': '戦力または投石機数が不正です。'}, 'Сокровищница: 0, 10 или 20.': {'en': 'Treasury: 0, 10 or 20.', 'ja': '宝物庫：0、10、20。'}, 'Для пробоя укажите силу атаки.': {'en': 'Enter attack strength for clearing.', 'ja': '掃討の攻撃力を入力してください。'}, 'У оффки с катапультами должны быть катапульты.': {'en': 'Offence with catapults requires catapults.', 'ja': '投石機付き攻撃軍には投石機が必要です。'}, 'Конка не должна содержать катапульты.': {'en': 'Cavalry village cannot include catapults.', 'ja': '騎兵拠点に投石機は含められません。'}, 'Укажите число катапульт.': {'en': 'Enter the catapult count.', 'ja': '投石機数を入力してください。'}, 'Для захватчика нужны герой и пустая сокровищница.': {'en': 'Capture requires a hero and an empty treasury.', 'ja': '取得には英雄と空の宝物庫が必要です。'}, 'Базовая скорость волны с катапультами на ×1 не выше 3. Бонус артефакта указывается отдельно.': {'en': 'Base catapult wave speed on x1 cannot exceed 3. Set artefact bonus separately.', 'ja': '等速ワールドの投石機の基本速度は3以下です。秘宝ボーナスは別途指定してください。'}, 'Неверное время готовности.': {'en': 'Invalid ready time.', 'ja': '準備完了時刻が不正です。'}, 'Не задан минимальный пробой для этого размера.': {'en': 'No minimum clearing strength for this size.', 'ja': 'このサイズの最低掃討戦力が未設定です。'}, 'Нет свободного пробоя нужной силы.': {'en': 'No available clearing army with sufficient strength.', 'ja': '必要な戦力の掃討軍がありません。'}, 'Нет точки с ': {'en': 'No village with ', 'ja': '村がありません：'}, ' катапультами.': {'en': ' catapults.', 'ja': ' 投石機。'}, 'Нет захватчика с пустой сокровищницей ': {'en': 'No capturer with an empty treasury level ', 'ja': '取得担当と空の宝物庫がありません。レベル：'}, 'Конфликт героя/деревни либо невозможно уложиться в срок.': {'en': 'Hero/village conflict or deadline cannot be met.', 'ja': '英雄・村が重複するか、期限に間に合いません。'}, 'Ресурсы назначены другим целям с учётом приоритетов.': {'en': 'Resources assigned to other targets according to priority.', 'ja': '優先度に従って他の目標に割り当てられました。'}}
TRANSLATIONS['🌐 Язык / Language / 言語']={'en':'🌐 Language','ja':'🌐 言語'}
TRANSLATIONS['сервер']={'en':'server','ja':'サーバー時間'}

TRANSLATIONS.update({'⚙️ Мои настройки': {'en': '⚙️ My settings', 'ja': '⚙️ 個人設定'}, 'арену укажите вручную.': {'en': 'enter Tournament Square manually.', 'ja': '競技場レベルを手動入力してください。'}, 'Добавляйте по одной деревне за раз; затем укажите арену.': {'en': 'Add one village at a time, then enter its Tournament Square level.', 'ja': '村を一つずつ登録し、競技場レベルを入力してください。'}, '✏️ Интервал приходов': {'en': '✏️ Catapults and interval', 'ja': '✏️ 投石機と間隔'}, 'Выберите тип точки, введите координаты одной деревни через пробел, затем арену (0–20). Для оффки выберите самый медленный юнит выхода. Арены задаются вручную в настройках точки. Для артефакта введите координаты, затем название текстом. Время сервера Europe/London. /cancel — отмена.': {'en': 'Choose a village type. Enter one X Y pair, then Tournament Square level (0–20). For an army, select its slowest unit. Levels are entered manually. For an artefact, enter coordinates followed by its name. Server time: Europe/London. /cancel cancels.', 'ja': '種類を選択し、村の座標X Yと競技場レベル（0–20）を入力してください。攻撃軍は最も遅い兵種を選択します。秘宝は座標の後に名前を入力します。サーバー時間：Europe/London。/cancelで中止。'}, 'Введите уровень арены этой деревни: целое число от 0 до 20.': {'en': 'Enter this village’s Tournament Square level: an integer from 0 to 20.', 'ja': 'この村の競技場レベルを0〜20の整数で入力してください。'}, 'Какой это артефакт? Введите название текстом, например: малый бабс, леонид, ЗАВ.': {'en': 'Which artefact is it? Enter its name as text (for example: small trainer, Leonidas, ZAV).', 'ja': 'どの秘宝ですか？名前をテキストで入力してください。'}, 'Катапульты · 3': {'en': 'Catapults · 3', 'ja': '投石機 · 3'}, 'Тараны · 4': {'en': 'Rams · 4', 'ja': '破城槌 · 4'}, 'Дубинщик / Империанец · 7': {'en': 'Clubswinger / Imperian · 7', 'ja': 'クラブスインガー／インペリアン · 7'}, 'Мечник · 6': {'en': 'Swordsman · 6', 'ja': 'ソードマン · 6'}, 'Выберите самый медленный юнит выхода. Если есть катапульты — скорость 3; тараны — 4. Без осадных выберите пехоту.': {'en': 'Select the slowest unit: catapults 3, rams 4, or infantry when there are no siege units.', 'ja': '最も遅い兵種を選択：投石機3、破城槌4、攻城兵器なしの場合は歩兵。'}, '➕ Добавить артефакт': {'en': '➕ Add artefact', 'ja': '➕ 秘宝を追加'}})

TRANSLATIONS.update({'⬅️ Меню': {'en': '⬅️ Menu', 'ja': '⬅️ メニュー'}, 'Выберите размер артефакта.': {'en': 'Choose the artefact size.', 'ja': '秘宝のサイズを選択してください。'}, 'Малый': {'en': 'Small', 'ja': '小'}, 'Большой': {'en': 'Large', 'ja': '大'}, 'Уникальный': {'en': 'Unique', 'ja': 'ユニーク'}, 'Введите одну пару координат через пробел: 74 17.': {'en': 'Enter one X Y pair, for example: 74 17.', 'ja': '座標を一組入力してください。例：74 17。'}, 'Введите одну пару координат через пробел.': {'en': 'Enter one X Y pair separated by a space.', 'ja': '座標を一組、スペース区切りで入力してください。'}, 'Арена: целое число от 0 до 20.': {'en': 'Tournament Square: an integer from 0 to 20.', 'ja': '競技場：0〜20の整数。'}, 'Введите название артефакта текстом (до 150 символов).': {'en': 'Enter the artefact name (up to 150 characters).', 'ja': '秘宝名を150文字以内で入力してください。'}, 'Введите название артефакта (до 150 символов).': {'en': 'Enter the artefact name (up to 150 characters).', 'ja': '秘宝名を150文字以内で入力してください。'}, 'Введите координаты одного артефакта через пробел: 25 38.': {'en': 'Enter one artefact coordinate pair: 25 38.', 'ja': '秘宝の座標を一組入力してください：25 38。'}, 'Эти координаты уже забронированы.': {'en': 'These coordinates are already reserved.', 'ja': 'この座標は予約済みです。'}, 'Введите одно целое число.': {'en': 'Enter exactly two integers.', 'ja': '整数を二つ入力してください。'}, 'Интервал приходов: 1–60 секунд.': {'en': 'Catapults: 1–10000; interval: 1–60 seconds.', 'ja': '投石機：1〜10000、間隔：1〜60秒。'}, 'Измените точку через «Мои точки».': {'en': 'Edit the village under My villages.', 'ja': '村一覧から村を編集してください。'}, 'Укажите арену вручную через изменение точки.': {'en': 'Edit the village to enter its Tournament Square level manually.', 'ja': '村を編集して競技場レベルを手動入力してください。'}, 'Сначала введите координаты и название артефакта.': {'en': 'Enter artefact coordinates and name first.', 'ja': '先に秘宝の座標と名前を入力してください。'}, 'Сначала введите координаты и арену.': {'en': 'Enter coordinates and Tournament Square level first.', 'ja': '先に座標と競技場レベルを入力してください。'}, 'Выберите скорость кнопкой.': {'en': 'Select speed using a button.', 'ja': 'ボタンで速度を選択してください。'}, 'Максимум 100 целей.': {'en': 'Maximum 100 targets.', 'ja': '目標は最大100件です。'}, 'Введите интервал между приходами: целое число от 1 до 60 секунд.': {'en': 'Enter two integers: minimum catapults and wave interval (1–60 seconds).', 'ja': '最小投石機数と波の間隔（1〜60秒）を整数で入力してください。'}, 'Введите координаты одного артефакта через пробел: 25 38. На следующем шаге укажите название.': {'en': 'Enter one artefact coordinate pair: 25 38. Enter its name in the next step.', 'ja': '秘宝の座標を一組入力してください：25 38。次に名前を入力します。'}, 'Введите координаты одной деревни через пробел: <code>74 17</code>. Затем укажите арену (0–20).': {'en': 'Enter one village coordinate pair: <code>74 17</code>. Then enter its Tournament Square level (0–20).', 'ja': '村の座標を一組入力してください：<code>74 17</code>。次に競技場レベル（0〜20）を入力します。'}, 'Ввод: X Y через пробел, например <code>25 38</code>. По одному артефакту за раз, затем название текстом.': {'en': 'Enter X Y, e.g. <code>25 38</code>. One artefact at a time, followed by its name.', 'ja': 'X Y形式で入力：<code>25 38</code>。秘宝を一つずつ、座標の後に名前を入力します。'}})
TRANSLATIONS.update({'<b>Выберите тип точки</b>\nЗатем введите только координаты через пробел. Добавляйте по одной деревне за раз; затем укажите арену.': {'en': 'Choose a village type. Enter one coordinate pair and then Tournament Square level.', 'ja': '村の種類を選択し、座標を一組と競技場レベルを入力してください。'}, 'Число катапульт — минимум, который должен дойти до стрельбы.\nПлан начинается не раньше появления артефактов и не раньше чем через 5 минут после расчёта.': {'en': 'Catapults: minimum surviving to fire. Plans start after artefact release and at least 5 minutes after calculation.', 'ja': '投石機は射撃時に必要な最小数です。出現後かつ計算から5分以降に開始します。'}})
TRANSLATIONS.update({'<b>Настройки операции</b>\nКатапульт на снос: ': {'en': '<b>Operation settings</b>\nCatapults for demolition: ', 'ja': '<b>作戦設定</b>\n破壊用投石機：'}})
TRANSLATIONS.update({'🧮 Рекомендовать выходы': {'en': '🧮 Recommend departures', 'ja': '🧮 出発を提案'}, '📊 Рекомендация': {'en': '📊 Recommendation', 'ja': '📊 提案'}, '🔄 Пересчитать': {'en': '🔄 Recalculate', 'ja': '🔄 再計算'}, 'Рекомендация #': {'en': 'Recommendation #', 'ja': '提案 #'}, 'Целей подобрано: ': {'en': 'Targets covered: ', 'ja': '対象目標：'}, 'Считаю рекомендации выхода по всем целям.': {'en': 'Calculating departure recommendations for all targets.', 'ja': '全目標の出発候補を計算しています。'}, 'Это рекомендация. Согласуйте выходы с участниками и проверьте время пути в игре.': {'en': 'This is a recommendation. Coordinate departures with players and verify travel times in game.', 'ja': 'これは提案です。参加者と出発を調整し、ゲーム内の移動時間を確認してください。'}, 'Механика заданий отключена. Бот показывает рекомендации без подтверждений и напоминаний.': {'en': 'Assignments are disabled. The bot provides recommendations without confirmations or reminders.', 'ja': '任務機能は無効です。確認や通知なしで提案を表示します。'}, 'Настройки и рекомендации — в личных сообщениях бота. Время — серверное.': {'en': 'Settings and recommendations are available in the bot’s private chat. Times use server time.', 'ja': '設定と提案はボットとの個人チャットで利用できます。時刻はサーバー時間です。'}})
TRANSLATIONS.update({'Приоритет: быстрейший захват уникальных → целей вне +/+ → целей внутри +/+.': {'en': 'Priority: unique artefacts, then targets 1 → 2 → 3, then total capture time.', 'ja': '優先順：ユニーク秘宝、目標1→2→3、合計占領時間。'}})
TRANSLATIONS.update({'Есть ли в этой оффке пустая сокровищница? Выберите уровень.': {'en': 'Does this offence village have an empty Treasury? Select its level.', 'ja': 'この攻撃村に空の宝物庫はありますか？レベルを選択してください。'}, 'Нет сокровищницы': {'en': 'No Treasury', 'ja': '宝物庫なし'}, 'Сокровищница 10': {'en': 'Treasury 10', 'ja': '宝物庫10'}, 'Сокровищница 20': {'en': 'Treasury 20', 'ja': '宝物庫20'}, 'не указана — измените точку': {'en': 'not specified — edit the village', 'ja': '未設定 — 村を編集してください'}, 'Приоритет: быстрейший захват уникальных → целей вне +/+ → целей внутри +/+.': {'en': 'Priority: fastest capture of uniques, then targets outside +/+, then targets inside +/+.', 'ja': '優先順：ユニークの最速占領、+/+外の目標、+/+内の目標。'}, 'Сначала укажите координаты, арену и состав выхода.': {'en': 'Enter coordinates, Tournament Square level and troops first.', 'ja': '先に座標、競技場、部隊を入力してください。'}})
TRANSLATIONS.update({' без катапульт и таранов': {'en': ' without catapults or rams', 'ja': '（投石機・破城槌なし）'}})
TRANSLATIONS.update({'Введите базовую скорость в клетках/час, без бонуса арены и сапог. Допустимо число от 1 до 100, например 14 или 7.5.': {'en': 'Enter base speed in fields/hour, excluding Tournament Square and boots bonuses. Enter 1–100, e.g. 14 or 7.5.', 'ja': '競技場と靴のボーナスを除く基本速度（マス/時）を1〜100で入力してください。例：14、7.5。'}, 'Скорость: число от 1 до 100.': {'en': 'Speed: a number from 1 to 100.', 'ja': '速度：1〜100の数値。'}, ' ⚡ Скорость': {'en': ' ⚡ Speed', 'ja': ' ⚡ 速度'}, '⚡ Скорость: ': {'en': '⚡ Speed: ', 'ja': '⚡ 速度：'}, ' кл/ч': {'en': ' fields/h', 'ja': ' マス/時'}})
TRANSLATIONS.update({'🏺 План отправок #': {'en': '🏺 Departure plan #', 'ja': '🏺 出発計画 #'}, 'Рекомендация · время сервера': {'en': 'Recommendation · server time', 'ja': '提案・サーバー時間'}, 'Целей: ': {'en': 'Targets: ', 'ja': '目標：'}, '🚀 Отправка → 🏁 Приход': {'en': '🚀 Departure → 🏁 Arrival', 'ja': '🚀 出発 → 🏁 到着'}, '⚔️ Пробой без осадных + герой': {'en': '⚔️ Clear without siege + hero', 'ja': '⚔️ 掃討（攻城兵器なし）＋英雄'}, '⚔️ Пробой и снос + герой': {'en': '⚔️ Clear and demolish + hero', 'ja': '⚔️ 掃討・破壊＋英雄'}, '⚔️ Пробой, снос и захват + герой': {'en': '⚔️ Clear, demolish and capture + hero', 'ja': '⚔️ 掃討・破壊・占領＋英雄'}, '💥 Снос сокровищницы': {'en': '💥 Demolish Treasury', 'ja': '💥 宝物庫を破壊'}, '🏺 Захват героем': {'en': '🏺 Capture with hero', 'ja': '🏺 英雄で占領'}})
TRANSLATIONS.update({'Введите количество доступных катапульт. Каждые 60 — одна цель: 59 → 0, 60–119 → 1, 120–179 → 2.': {'en': 'Enter available catapults. Every 60 covers one target: 59 → 0, 60–119 → 1, 120–179 → 2.', 'ja': '利用可能な投石機数を入力。60台ごとに目標1件：59→0、60〜119→1、120〜179→2。'}, 'Количество катапульт: целое число от 0 до 1000000.': {'en': 'Catapults: an integer from 0 to 1000000.', 'ja': '投石機数：0〜1000000の整数。'}, '💥 Катапульт: ': {'en': '💥 Catapults: ', 'ja': '💥 投石機：'}, ' · целей: ': {'en': ' · targets: ', 'ja': ' ・目標数：'}, ' 💥 Катапульты': {'en': ' 💥 Catapults', 'ja': ' 💥 投石機'}, ' катапульт': {'en': ' catapults', 'ja': ' 台の投石機'}, '✏️ Интервал приходов': {'en': '✏️ Arrival interval', 'ja': '✏️ 到着間隔'}, 'Введите интервал между приходами: целое число от 1 до 60 секунд.': {'en': 'Enter arrival interval: an integer from 1 to 60 seconds.', 'ja': '到着間隔を1〜60秒の整数で入力してください。'}, 'Введите одно целое число.': {'en': 'Enter one integer.', 'ja': '整数を一つ入力してください。'}, 'Интервал приходов: 1–60 секунд.': {'en': 'Arrival interval: 1–60 seconds.', 'ja': '到着間隔：1〜60秒。'}})
TRANSLATIONS.update({'Введите размер оффа по кропу целым числом, например 60000. Для уника: офф от 60000, конка от 40000 или два пробоя суммарно от 90000.': {'en': 'Enter offence crop upkeep as an integer, e.g. 60000. For a unique: offence from 60000, cavalry from 40000, or two clears totalling at least 90000.', 'ja': '攻撃軍の穀物消費量を整数で入力（例：60000）。ユニークは攻撃軍60000以上、騎兵40000以上、または掃討2軍合計90000以上。'}, 'Кроп оффа: целое число от 0 до 1000000000.': {'en': 'Army crop upkeep: an integer from 0 to 1000000000.', 'ja': '攻撃軍の穀物消費量：0〜1000000000の整数。'}, '🌾 Офф по кропу: ': {'en': '🌾 Army crop upkeep: ', 'ja': '🌾 攻撃軍の穀物消費量：'}, 'не указан': {'en': 'not specified', 'ja': '未設定'}, ' 🌾 Кроп оффа': {'en': ' 🌾 Army crop upkeep', 'ja': ' 🌾 攻撃軍の穀物消費量'}, ' кропа': {'en': ' crop upkeep', 'ja': ' 穀物消費量'}, 'Для уникального нужен офф от 60000 кропа или два оффа суммарно от 90000.': {'en': 'A unique requires one army of at least 60000 crop upkeep or two totalling at least 90000.', 'ja': 'ユニークは1軍70000以上、または2軍合計100000以上が必要です。'}})
TRANSLATIONS.update({'⏸ Доступность деревень': {'en': '⏸ Village availability', 'ja': '⏸ 村の利用可否'}, 'Выключение действует на все роли координат до ручного включения.': {'en': 'Pausing excludes all roles at these coordinates until manually enabled.', 'ja': '手動で再開するまで、この座標のすべての役割を除外します。'}, '▶️ Включить ': {'en': '▶️ Enable ', 'ja': '▶️ 有効化 '}, '⏸ Выключить ': {'en': '⏸ Pause ', 'ja': '⏸ 停止 '}, '⏸ По координатам': {'en': '⏸ Pause coordinates', 'ja': '⏸ 座標を停止'}, '▶️ По координатам': {'en': '▶️ Enable coordinates', 'ja': '▶️ 座標を再開'}, 'Введите координаты через пробел: 74 17. Несколько деревень — с новой строки. Выключаются или включаются все роли этих координат.': {'en': 'Enter coordinates separated by a space: 74 17. One village per line. All roles at those coordinates are paused or enabled.', 'ja': '座標をスペース区切りで入力：74 17。複数は1行1村。この座標の全役割を停止・再開します。'}, 'Указаны незарегистрированные координаты. Ничего не изменено.': {'en': 'Unregistered coordinates entered. Nothing changed.', 'ja': '未登録の座標です。変更されていません。'}, 'выключена координатором': {'en': 'paused by coordinator', 'ja': '担当者が停止'}, 'Выберите действие кнопкой.': {'en': 'Select an action using a button.', 'ja': 'ボタンで操作を選択してください。'}})
TRANSLATIONS.update({
    ' 🏺 Сокровищница': {'en': ' 🏺 Treasury', 'ja': ' 🏺 宝物庫'},
})
TRANSLATIONS[UNIQUE_CROP_HINT] = {
    'en': 'A unique requires an offence of at least 60000 crop upkeep, cavalry of at least 40000, or two clears totalling at least 90000.',
    'ja': 'ユニークは攻撃軍60000以上、騎兵40000以上、または掃討2軍合計90000以上が必要です。',
}
_TRANSLATION_RE = re.compile('|'.join(('(?<![А-Яа-яЁё])' if k[0].isalpha() else '')+re.escape(k)+('(?![А-Яа-яЁё])' if k[-1].isalpha() else '') for k in sorted(TRANSLATIONS,key=len,reverse=True)))

def translate(text, language):
    if language=='ru':return text
    return _TRANSLATION_RE.sub(lambda m:TRANSLATIONS[m.group(0)].get(language,m.group(0)),text)

def translated_rows(rows, language):
    return [[dict(b,text=translate(b['text'],language)) for b in row] for row in rows]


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
    for label,value in list(aliases.items()):
        for lang in ('en','ja'):
            if label in TRANSLATIONS:aliases[TRANSLATIONS[label][lang].casefold()]=value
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
            v['ops_arena'] = None
            owners = contacts.get(v['player_id'], set())
            v['ops_contact'] = next(iter(owners)) if len(owners) == 1 else None
            result.append(v)
        return result


def button(label, data):
    return {'text': label, 'callback_data': 'art:' + data}


def parse_targets(text):
    sizes = {'小':'small','大':'large','特殊':'unique','малый': 'small', 'большой': 'large', 'уникальный': 'unique', **{s: s for s in SIZES}}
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
        self.ui_language = "ru"
        self.migrate_ui()
        if self.get('crop_rules_version', 0) < 3:
            with self.db:
                self.db.execute("UPDATE plans SET phase='superseded' WHERE phase='draft'")
                self.put('crop_rules_version', 3)

    def migrate_ui(self):
        if self.get('ui_version', 1) >= 4:return
        backup = sqlite3.connect(self.path.parent / 'before-recommendations.sqlite')
        try:self.db.backup(backup)
        finally:backup.close()
        with self.db:
            self.db.execute("UPDATE plans SET phase='archived' WHERE phase='published'")
            self.db.execute("UPDATE outbox SET delivered=-2 WHERE delivered=0")
            for row in list(self.db.execute('SELECT uid,data FROM sessions')):
                if json.loads(row['data']).get('mode')=='close':
                    self.db.execute('DELETE FROM sessions WHERE uid=?',(row['uid'],))
            self.put('ui_version',4)

    def get(self, k, default=None):
        row = self.db.execute('SELECT v FROM meta WHERE k=?', (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, k, value):
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (k, json.dumps(value, ensure_ascii=False)))

    def record(self, uid, action):
        self.db.execute('INSERT INTO audit(actor,action,created) VALUES(?,?,?)', (uid, action, self.clock()))

    def settings(self):
        settings = dict(self.get('settings', {'cats': 55, 'gap': 1, 'release': 0}))
        settings.pop('power', None)
        settings['cats']=60
        return settings

    def send(self, chat, text, rows=None):
        language=self.get(f"language:{chat}","ru") if chat>0 else self.ui_language
        text=translate(text,language)
        if rows:rows=translated_rows(rows,language)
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
        # Recommendations do not reserve villages or lock settings.
        pass

    def changed(self):
        self.put('revision', self.get('revision', 0) + 1)
        self.db.execute("UPDATE plans SET phase='superseded' WHERE phase='draft'")

    def points(self):
        return [dict(json.loads(r['data']), id=r['id'], owner=r['owner']) for r in self.db.execute('SELECT * FROM points ORDER BY id')]

    def excluded_coordinates(self):
        return self.get('excluded_coordinates',{})

    def planning_points(self):
        excluded=self.excluded_coordinates()
        return [dict(p,active=False,coordinator_excluded=True) if f"{p['x']}:{p['y']}" in excluded else p for p in self.points()]

    def set_availability(self, uid, pairs, pause):
        self.require_admin(uid)
        known={(p['x'],p['y']) for p in self.points()}
        if any(pair not in known for pair in pairs):raise ValueError('Указаны незарегистрированные координаты. Ничего не изменено.')
        with self.db:
            excluded=self.excluded_coordinates();changed=False
            for x,y in pairs:
                key=f'{x}:{y}'
                if pause and key not in excluded:
                    excluded[key]=dict(by=uid,at=self.clock());changed=True
                elif not pause and key in excluded:
                    del excluded[key];changed=True
            if changed:
                self.put('excluded_coordinates',excluded);self.changed()
                self.record(uid,('exclude coordinates ' if pause else 'restore coordinates ')+str(pairs))

    def availability_menu(self, uid, page=0):
        self.require_admin(uid)
        grouped={}
        for point in self.points():grouped.setdefault((point['x'],point['y']),[]).append(point)
        items=sorted(grouped.items(),key=lambda item:(item[1][0]['nick'].casefold(),item[0]))
        excluded=self.excluded_coordinates();pages=max(1,(len(items)+7)//8);page=max(0,min(page,pages-1))
        lines=['<b>⏸ Доступность деревень</b>','Выключение действует на все роли координат до ручного включения.',f'{page+1}/{pages}'];rows=[]
        for (x,y),points in items[page*8:(page+1)*8]:
            paused=f'{x}:{y}' in excluded;icon='⏸' if paused else '🟢' if any(p.get('active',True) for p in points) else '⚪'
            lines.append(f'{icon} <code>{x}/{y}</code> · {esc(points[0]["nick"])}')
            label=('▶️ Включить ' if paused else '⏸ Выключить ')+f'{x}/{y}'
            rows.append([button(label,f'pause_coord:{x}:{y}:{0 if paused else 1}:{page}')])
        nav=[]
        if page:nav.append(button('⬅️',f'availability:{page-1}'))
        if page+1<pages:nav.append(button('➡️',f'availability:{page+1}'))
        if nav:rows.append(nav)
        rows += [[button('⏸ По координатам','availability_input:1'),button('▶️ По координатам','availability_input:0')],
                 [button('🔄 Пересчитать','plan'),button('⬅️ Меню','menu')]]
        self.send(uid,'\n'.join(lines),rows)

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
                  'Добавляйте по одной деревне за раз; затем укажите арену.', self.type_rows(edit))

    def menu(self, uid):
        rows = self.type_rows() + [[button('📍 Мои точки', 'points')],
                                 [button('📖 Инструкция', 'help')]]
        if self.admin(uid):
            rows += [[button('👥 Все точки', 'allpoints'), button('🎯 Артефакты', 'targets')],
                     [button('⚙️ Настройки', 'settings'), button('🧮 Рекомендовать выходы', 'plan')],
                     [button('📊 Рекомендация', 'operation'), button('📣 Меню в тему', 'group')],
                     [button('⏸ Доступность деревень','availability')]]
        rows.append([button('🌐 Язык / Language / 言語','language')])
        self.send(uid, '<b>🏺 Координатор артефактов</b>\n'
                  'Выберите тип, затем введите координаты. Игрок и деревня определяются по снимку мира, '
                  'арену укажите вручную. Можно добавить несколько разных типов точек.\n'
                  'Все даты и времена — серверные (Europe/London).', rows)

    def help(self, uid):
        self.send(uid, 'Выберите тип точки, введите координаты одной деревни через пробел, затем арену (0–20). Для оффки выберите самый медленный юнит выхода. Арены задаются вручную в настройках точки. Для артефакта введите координаты, затем название текстом. Время сервера Europe/London. /cancel — отмена.', [[button('⬅️ Меню','menu')]])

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
            if p['kind'] in ('horse','treasury'):
                rows.append([button(f'#{p["id"]} ⚡ Скорость',f'point_speed:{p["id"]}')])
            if p['kind'] == 'off':
                rows.append([button(f'#{p["id"]} 🏺 Сокровищница', f'off_treasury_edit:{p["id"]}')])
            if p['kind']=='cata':rows.append([button(f'#{p["id"]} 💥 Катапульты',f'cat_count:{p["id"]}')])
            if p['kind'] in ('off','horse'):rows.append([button(f'#{p["id"]} 🌾 Кроп оффа',f'crop_edit:{p["id"]}')])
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
        arena = str(p['arena'])
        excluded=f"{p['x']}:{p['y']}" in self.excluded_coordinates()
        status='выключена координатором' if excluded else 'активна' if p.get('active',True) else 'выключена'
        text = (f'<b>#{p["id"]} {esc(p["nick"])} · {KINDS[p["kind"]]}</b>\n'
                f'{esc(p.get("village", ""))} ({p["x"]}|{p["y"]}) · {status}\n'
                f'🏟 Арена: {arena}')
        if p['kind'] in ('horse','treasury'):
            text += f'\n⚡ Скорость: {p["speed"]} кл/ч'
        if p['kind'] in ('off','horse'):
            text += '\n🌾 Офф по кропу: '+(str(p['crop']) if 'crop' in p else 'не указан')
        if p['kind']=='cata':
            text += f'\n💥 Катапульт: {p.get("cats",0)} · целей: {int(p.get("cats",0))//60}'
        if p['kind']=='off':
            value=str(p.get('treasury',0)) if p.get('treasury_configured') else 'не указана — измените точку'
            if p.get('treasury_configured') and not p.get('treasury'):value='нет'
            text += '\nСокровищница: '+value
        if p['kind'] == 'treasury':
            text += f'\nСокровищница {p["treasury"]} + герой'
        if p.get('source_error'):
            text += '\n⚠️ ' + esc(p['source_error'])
        if p.get('quick'):
            text += '\nВремя предварительное: состав и снаряжение не уточнены.'
        else:
            text += f'\nСкорость {p["speed"]} · катапульт {p["cats"]}'
        return text

    def enrich_point(self, point, source):
        point = dict(point)
        if point['kind'] in ('off','horse'):point['hero']=True
        point.setdefault('registered_by', point['owner'])
        point.update({k: v for k, v in source.items() if not k.startswith('ops_')})
        if source['ops_contact']:
            point.update(owner=source['ops_contact'], contact_source='ops')
        else:
            point.setdefault('contact_source', 'registered')
        return point

    def sync_points(self):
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
        self.send(uid, f'<b>{label}</b>\nВведите координаты одной деревни через пробел: <code>74 17</code>. Затем укажите арену (0–20).', [[button('⬅️ Другой тип', 'add')]])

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
                    point.update({k: v for k, v in entry.items() if k != 'treasury' or entry['kind']=='treasury' or entry.get('treasury_configured')}, active=True)
                    point.pop('source_error', None)
                else:
                    point = dict(entry, owner=source['ops_contact'] or (old['owner'] if old else uid),
                                 nick=source['nick'], arena=0,
                                 speed={'horse': 9, 'cata': 3, 'off': 3, 'treasury': 14}[entry['kind']],
                                 power=0, cats=0, hero=entry['kind'] in ('treasury','off','horse'), boots=0,
                                 multiplier=1, ready=0, active=True, quick=True)
                point.update({k: entry[k] for k in ('arena', 'speed', 'siege', 'cats', 'cats_configured', 'crop') if k in entry})
                if 'arena' in entry: point['arena_source'] = 'manual'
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

    def request_crop(self, uid, entry, edit=None):
        self.session(uid,dict(mode='crop_new',entry=entry,edit=edit))
        self.send(uid,'Введите размер оффа по кропу целым числом, например 60000. Для уника: офф от 60000, конка от 40000 или два пробоя суммарно от 90000.')

    def can_edit(self, uid, point):
        return self.admin(uid) or uid in (point['owner'], point.get('registered_by'))

    def quick_register(self, uid, text, nickname=None, edit=None):
        # Compatibility for previously accepted complete type/coordinate messages.
        self.register_entries(uid, parse_points(text), edit)

    def configure(self, uid):
        self.require_admin(uid)
        s = self.settings()
        self.send(uid, '<b>Настройки операции</b>\n'
                  f'Катапульт на снос: {s["cats"]}; интервал приходов: {s["gap"]} с.\n'
                  f'Появление артефактов: {date(s["release"]) if s["release"] else "НЕ ЗАДАНО"}.\n'
                  'Число катапульт — минимум, который должен дойти до стрельбы.\n'
                  'План начинается не раньше появления артефактов и не раньше чем через 5 минут после расчёта.',
                  [[button('✏️ Интервал приходов', 'configure'), button('📅 Время появления', 'release')]])

    def target_list(self, uid):
        self.require_admin(uid)
        ts = self.targets()
        lines = ['<b>Артефакты</b>'] + [f'#{t["id"]} ({t["x"]}|{t["y"]}) · {SIZES[t["size"]]} · {esc(t["name"])} · приоритет {t["priority"]}' +
                                                      (f' · до {date(t["deadline"])}' if t.get('deadline') else '') for t in ts]
        self.send(uid, '\n'.join(lines) if ts else 'Артефакты пока не внесены.',
                  [[button('➕ Добавить артефакт', 'import')], [button('🧮 Рекомендовать выходы', 'plan')]])

    def calculate(self, uid):
        self.require_admin(uid)
        self.mutable()
        self.sync_points()
        s, targets = self.settings(), self.targets()
        if not targets:
            raise ValueError('Сначала внесите артефакты.')
        self.send(uid, 'Считаю рекомендации выхода по всем целям.')
        start = int(max(self.clock() + 300, s['release']))
        result = solve(self.planning_points(), targets, s, start)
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
        result=self.plan(ident)['data']
        def stamp(value):
            return datetime.fromtimestamp(value,SERVER_TZ).strftime('%d.%m %H:%M:%S')
        roles={'clean':'⚔️ Пробой без осадных + герой',
               'combined':'⚔️ Пробой и снос + герой',
               'all':'⚔️ Пробой, снос и захват + герой',
               'cata':'💥 Снос сокровищницы', 'capture':'🏺 Захват героем'}
        blocks=[]
        for choice in result['choices']:
            target=result['targets'][str(choice['target'])]
            lines=[f'🎯 <b>{esc(target["name"])}</b> · {SIZES[target["size"]]}',
                   f'<code>{target["x"]}/{target["y"]}</code> · 🏁 {stamp(choice["arrival"])}']
            for number,wave in enumerate(sorted(choice['waves'],key=lambda w:w['arrive']),1):
                lines += ['',f'{number}. <b>{esc(wave["nick"])}</b> · <code>{wave["x"]}/{wave["y"]}</code>',
                          roles[wave['role']]+(f' · {wave["cats"]} катапульт' if wave.get('cats') else '')+(f' · {wave["crop"]} кропа' if wave.get('crop') and wave['role'] in ('clean','combined','all') else ''),
                          f'🚀 {stamp(wave["depart"])} → 🏁 {stamp(wave["arrive"])}']
            blocks.append('\n'.join(lines))
        for key,reason in result['unassigned'].items():
            target=result['targets'][key]
            blocks.append(f'⚪ <b>{esc(target["name"])}</b> · <code>{target["x"]}/{target["y"]}</code>\n'+esc(reason))
        header=(f'<b>🏺 План отправок #{ident}</b>\n'
                f'Рекомендация · время сервера\n'
                f'Целей: {len(result["choices"])}/{len(result["targets"])}\n'
                '🚀 Отправка → 🏁 Приход')
        # Keep an entire target and its waves together on each message.
        pages=[];current=[];length=len(header)
        for block in blocks:
            if current and length+len(block)>3000:
                pages.append(current);current=[];length=len(header)
            current.append(block);length+=len(block)+20
        if current or not pages:pages.append(current)
        for index,page in enumerate(pages,1):
            suffix=f' · {index}/{len(pages)}' if len(pages)>1 else ''
            text=header.replace('</b>',suffix+'</b>',1)+'\n\n'+'\n\n━━━━━━━━━━━━\n\n'.join(page)
            self.send(uid,text,[[button('🔄 Пересчитать','plan')]] if index==len(pages) else None)

    def operation(self, uid):
        self.require_admin(uid)
        row=self.db.execute("SELECT id,revision FROM plans WHERE phase='draft' ORDER BY id DESC LIMIT 1").fetchone()
        if row and row['revision'] == self.get('revision', 0):
            choices = self.plan(row['id'])['data']['choices']
            if not any(wave['role'] == 'off_capture' for choice in choices for wave in choice['waves']):
                self.preview(uid, row['id'])
                return
        self.calculate(uid)

    def booking_send(self, topic, text, rows=None, force=False):
        if topic != TOPIC:return
        language=self.ui_language
        text=translate(text,language)
        if rows:rows=translated_rows(rows,language)
        payload=dict(chat_id=GROUP,text=text,parse_mode='HTML')
        if topic:payload['message_thread_id']=topic
        if force:payload['reply_markup']={'force_reply':True,'selective':True}
        elif rows:payload['reply_markup']={'inline_keyboard':rows}
        return self.call('sendMessage',**payload)

    def booking_menu(self, topic, uid, page=0, deleting=False, reopen=False):
        if topic != TOPIC:return
        records=list(self.db.execute('SELECT * FROM bookings ORDER BY id'))
        if deleting:records=[r for r in records if r['owner']==uid or self.admin(uid)]
        pages=max(1,(len(records)+9)//10);page=max(0,min(page,pages-1));rows=[]
        lines=['<b>🏺 Бронь координат артефактов</b>','Ввод: X Y через пробел, например <code>25 38</code>. По одному артефакту за раз, затем название текстом.',f'Всего: {len(records)} · Страница {page+1}/{pages}']
        for r in records[page*10:(page+1)*10]:
            owner_label=esc(r['name'])+' (Discord)' if str(r['owner']).startswith('discord:') else f'<a href="tg://user?id={r["owner"]}">{esc(r["name"])}</a>'
            lines.append(f'<code>{r["x"]}/{r["y"]}</code> — {esc(self.get("booking_artifact:"+str(r["x"])+":"+str(r["y"]),"") or "")} — {owner_label}')
            if deleting:rows.append([button(f'🗑 {r["x"]}/{r["y"]}',f'bookdel:{r["id"]}')])
        if not records:lines.append('Броней пока нет.' if not deleting else 'Нет доступных для удаления броней.')
        action='bookremove' if deleting else 'booklist'
        nav=[]
        if page:nav.append(button('⬅️',f'{action}:{page-1}'))
        if page+1<pages:nav.append(button('➡️',f'{action}:{page+1}'))
        if nav:rows.append(nav)
        rows.extend([[button('➕ Забронировать координаты','bookadd')],
                     [button('📋 Все брони','booklist:0'),button('🗑 Удалить бронь','bookremove:0')],
                     [{'text':'⚙️ Мои настройки','url':f'https://t.me/{USERNAME}?start=settings'}],
                     [button('🌐 Язык / Language / 言語','booklanguage')]])
        if not deleting and page==0:self.booking_pinned_menu(topic,'\n'.join(lines),rows,reopen=reopen)
        else:self.booking_send(topic,'\n'.join(lines),rows)

    def booking_pinned_menu(self, topic, text, rows, reopen=False):
        if topic != TOPIC:return
        key=f'booking_menu_pin:{topic}'
        message_id=None if reopen else self.get(key)
        content={'text':translate(text,self.ui_language),'rows':translated_rows(rows,self.ui_language)}
        if message_id and self.get(key+':content')==content:
            try:self.call('pinChatMessage',chat_id=GROUP,message_id=message_id,disable_notification=True)
            except ApiError as error:
                if error.code!=400:raise
                message_id=None
            else:return
        if message_id:
            try:
                self.call('editMessageText',chat_id=GROUP,message_id=message_id,
                          text=translate(text,self.ui_language),parse_mode='HTML',
                          reply_markup={'inline_keyboard':translated_rows(rows,self.ui_language)})
            except ApiError as error:
                if error.code!=400:raise
            else:
                self.call('pinChatMessage',chat_id=GROUP,message_id=message_id,disable_notification=True)
                with self.db:self.put(key+':content',content)
                return
        result=self.booking_send(topic,text,rows)
        if not isinstance(result,dict) or not result.get('message_id'):return
        message_id=result['message_id']
        try:self.call('pinChatMessage',chat_id=GROUP,message_id=message_id,disable_notification=True)
        except ApiError as error:
            logging.warning('Could not pin booking menu (code %s). Check bot pin permissions.',error.code)
            return
        previous=self.get(key)
        with self.db:
            self.put(key,message_id);self.put(key+':content',content)
        if previous and previous!=message_id:
            try:self.call('unpinChatMessage',chat_id=GROUP,message_id=previous)
            except ApiError:pass

    def booking_handle(self, uid, sender, msg, cb=None):
        topic=msg.get('message_thread_id',0)
        if topic != TOPIC:return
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
                if bits[0]=='booklanguage':
                    self.language_menu(uid,topic);return
                if bits[0]=='booklang':
                    self.set_language(uid,bits[1])
                    labels={'ru':'✅ Язык выбран: Русский','en':'✅ Language selected: English','ja':'✅ 言語を日本語に設定しました'}
                    rows=[[button('➕ Забронировать координаты','bookadd')],
                          [button('📋 Все брони','booklist:0'),button('🗑 Удалить бронь','bookremove:0')],
                          [button('🌐 Язык / Language / 言語','booklanguage')]]
                    if msg.get('message_id'):
                        self.call('editMessageText',chat_id=GROUP,message_id=msg['message_id'],
                                  text=labels[bits[1]],parse_mode='HTML',
                                  reply_markup={'inline_keyboard':translated_rows(rows,bits[1])})
                    else:self.booking_send(topic,labels[bits[1]],rows)
                    self.booking_menu(topic,uid);return
                if bits[0] in ('booklist','bookremove'):
                    self.booking_menu(topic,uid,int(bits[1]) if len(bits)>1 else 0,bits[0]=='bookremove');return
                if action=='bookadd':
                    with self.db:self.put(f'booking_pending:{uid}:{topic}',None)
                    with self.db:self.db.execute('INSERT OR REPLACE INTO booking_sessions VALUES(?,?,?)',(uid,topic,self.clock()))
                    self.booking_send(topic,f'<a href="tg://user?id={uid}">{esc(display_name)}</a>, введите координаты артефактов, например:\n<code>25 38</code>\nФормат: X Y, два числа через пробел. Введите одну пару, затем название артефакта. Проверки деревни по карте нет. /cancel — отмена.',force=True);return
                if bits[0]=='bookdel':
                    row=self.db.execute('SELECT * FROM bookings WHERE id=?',(int(bits[1]),)).fetchone()
                    if not row:raise ValueError('Эта бронь уже удалена.')
                    if row['owner']!=uid and not self.admin(uid):raise ValueError('Можно удалить только свою бронь.')
                    with self.db:
                        self.db.execute('DELETE FROM bookings WHERE id=?',(row['id'],));self.record(uid,f'booking delete {row["x"]}/{row["y"]}')
                    self.booking_send(topic,f'✅ Бронь {row["x"]}/{row["y"]} удалена.');self.booking_menu(topic,uid);return
                return
            if command and command[0] in ('/start','/art','/cancel'):
                with self.db:self.put(f'booking_pending:{uid}:{topic}',None)
                with self.db:self.db.execute('DELETE FROM booking_sessions WHERE uid=?',(uid,))
                self.booking_menu(topic,uid,reopen=command[0] in ('/start','/art'));return
            if command and command[0]=='/book':
                if len(parts)<2:raise ValueError('Пример: /book 25 38 -12 9')
                text=parts[1]
            pending_key=f'booking_pending:{uid}:{topic}'
            pending=self.get(pending_key)
            if pending and not command:
                if not text or len(text)>150:raise ValueError('Введите название артефакта (до 150 символов).')
                pairs=[tuple(pending)];artifact_name=text
            else:
                pairs=coordinate_list(text)
                if len(pairs)!=1:raise ValueError('Введите координаты одного артефакта через пробел: 25 38.')
                with self.db:
                    self.put(pending_key,list(pairs[0]))
                    self.db.execute('INSERT OR REPLACE INTO booking_sessions VALUES(?,?,?)',(uid,topic,self.clock()))
                self.booking_send(topic,'Какой это артефакт? Введите название текстом, например: малый бабс, леонид, ЗАВ.');return
            name=display_name[:80]
            with self.db:
                existing={(r['x'],r['y']):r for r in self.db.execute('SELECT * FROM bookings')}
                conflicts=[existing[p] for p in pairs if p in existing and existing[p]['owner']!=uid]
                if conflicts:raise ValueError('Ничего не добавлено. Уже заняты: '+', '.join(f'{r["x"]}/{r["y"]} — {r["name"]}' for r in conflicts[:10]))
                for x,y in pairs:
                    if (x,y) in existing:raise ValueError('Эти координаты уже забронированы.')
                    self.db.execute('INSERT INTO bookings(x,y,owner,name,created) VALUES(?,?,?,?,?)',(x,y,uid,name,self.clock()))
                    self.put(f'booking_artifact:{x}:{y}',artifact_name)
                self.put(pending_key,None)
                self.db.execute('DELETE FROM booking_sessions WHERE uid=?',(uid,));self.record(uid,'booking add '+str(pairs))
            self.booking_send(topic,'✅ Забронировано: '+', '.join(f'{x}/{y}' for x,y in pairs));self.booking_menu(topic,uid)
        except ValueError as error:self.booking_send(topic,esc(error))

    def set_language(self, uid, language):
        if language not in LANGUAGES:raise ValueError('Invalid language')
        with self.db:self.put(f'language:{uid}',language)
        self.ui_language=language

    def language_menu(self, uid, topic=None):
        prefix='booklang' if topic is not None else 'lang'
        rows=[[button(label,f'{prefix}:{code}')] for code,label in LANGUAGES.items()]
        if topic is not None:self.booking_send(topic,'🌐 Русский / English / 日本語',rows)
        else:self.send(uid,'🌐 Русский / English / 日本語',rows)

    def group_menu(self):
        self.send(GROUP, '<b>🏺 Координатор артефактов</b>\n'
                  'Зарегистрируйте катоточки, оффки, конки и сокровищницы заранее. '
                  'Настройки и рекомендации — в личных сообщениях бота. Время — серверное.',
                  [[{'text': '⚙️ Мои настройки', 'url': f'https://t.me/{USERNAME}?start=register'}]])

    def handle(self, update):
        cb = update.get('callback_query')
        msg = cb.get('message') if cb else update.get('message')
        sender = cb.get('from', {}) if cb else (msg or {}).get('from', {})
        uid = sender.get('id')
        if not msg or not uid or sender.get('is_bot'):
            return
        self.ui_language=self.get(f'language:{uid}','ru')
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
        if action in ('publish','status','close','mine'):
            self.send(uid,'Механика заданий отключена. Бот показывает рекомендации без подтверждений и напоминаний.');self.menu(uid);return
        if action=='language':
            self.language_menu(uid);return
        if action=='lang':
            self.set_language(uid,parts[1]);self.menu(uid);return
        if action=='availability':
            self.require_admin(uid);self.clear_session(uid);self.availability_menu(uid,int(parts[1]) if len(parts)>1 else 0);return
        if action=='pause_coord':
            self.require_admin(uid)
            if parts[3] not in ('0','1'):raise ValueError('Выберите действие кнопкой.')
            self.set_availability(uid,[(int(parts[1]),int(parts[2]))],parts[3]=='1')
            self.clear_session(uid);self.availability_menu(uid,int(parts[4]));return
        if action=='availability_input':
            self.require_admin(uid)
            if parts[1] not in ('0','1'):raise ValueError('Выберите действие кнопкой.')
            self.session(uid,dict(mode='availability_input',pause=parts[1]=='1'))
            self.send(uid,'Введите координаты через пробел: 74 17. Несколько деревень — с новой строки. Выключаются или включаются все роли этих координат.');return
        if action in ('menu', 'help', 'points', 'allpoints', 'targets', 'settings', 'plan', 'operation'):
            self.clear_session(uid)
            {'menu': self.menu, 'help': self.help, 'points': lambda u: self.point_list(u, page=int(parts[1]) if len(parts)>1 else 0), 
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
            self.send(uid, 'Укажите арену вручную через изменение точки.');return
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
        elif action == 'off_treasury_edit':
            point = next((p for p in self.points() if p['id'] == int(parts[1])), None)
            if not point or point['kind'] != 'off' or not self.can_edit(uid, point):
                raise ValueError('Точка недоступна.')
            if len(parts) == 2:
                labels = {'0': 'Нет сокровищницы', '10': 'Сокровищница 10', '20': 'Сокровищница 20'}
                rows = [[button(label, f'off_treasury_edit:{point["id"]}:{level}')]
                        for level, label in labels.items()]
                self.send(uid, 'Есть ли в этой оффке пустая сокровищница? Выберите уровень.', rows)
                return
            if parts[2] not in ('0', '10', '20'):
                raise ValueError('Сокровищница: 0, 10 или 20.')
            self.mutable()
            point.update(treasury=int(parts[2]), treasury_configured=True)
            with self.db:
                self.db.execute('UPDATE points SET data=? WHERE id=?', (json.dumps(point), point['id']))
                self.changed()
            self.send(uid, self.point_text(point))
        elif action=='crop_edit':
            self.mutable()
            point=next((p for p in self.points() if p['id']==int(parts[1])),None)
            if not point or point['kind'] not in ('off','horse') or not self.can_edit(uid,point):raise ValueError('Точка недоступна.')
            self.session(uid,dict(mode='crop_edit',point=point['id']))
            self.send(uid,'Введите размер оффа по кропу целым числом, например 60000. Для уника: офф от 60000, конка от 40000 или два пробоя суммарно от 90000.')
        elif action=='cat_count':
            self.mutable()
            point=next((p for p in self.points() if p['id']==int(parts[1])),None)
            if not point or point['kind']!='cata' or not self.can_edit(uid,point):raise ValueError('Точка недоступна.')
            self.session(uid,dict(mode='cats_edit',point=point['id']))
            self.send(uid,'Введите количество доступных катапульт. Каждые 60 — одна цель: 59 → 0, 60–119 → 1, 120–179 → 2.')
        elif action=='point_speed':
            self.mutable()
            point=next((p for p in self.points() if p['id']==int(parts[1])),None)
            if not point or point['kind'] not in ('horse','treasury') or not self.can_edit(uid,point):raise ValueError('Точка недоступна.')
            self.session(uid,dict(mode='speed_edit',point=point['id']))
            self.send(uid,'Введите базовую скорость в клетках/час, без бонуса арены и сапог. Допустимо число от 1 до 100, например 14 или 7.5.')
        elif action == 'targetsize':
            self.require_admin(uid);self.mutable();session=self.session(uid)
            if not session or session.get('mode')!='target_size' or parts[1] not in SIZES:raise ValueError('Сначала введите координаты и название артефакта.')
            t=dict(x=session['x'],y=session['y'],name=session['name'],size=parts[1],priority=2,deadline=0)
            with self.db:
                old=next((p for p in self.targets() if (p['x'],p['y'])==(t['x'],t['y'])),None)
                if old:self.db.execute('UPDATE targets SET data=? WHERE id=?',(json.dumps(t),old['id']))
                else:
                    if len(self.targets())>=100:raise ValueError('Максимум 100 целей.')
                    self.db.execute('INSERT INTO targets(data) VALUES(?)',(json.dumps(t),))
                self.changed()
            self.clear_session(uid);self.target_list(uid)
        elif action == 'offspeed':
            session=self.session(uid)
            if not session or session.get('mode')!='off_speed':raise ValueError('Сначала введите координаты и арену.')
            speed=int(parts[1]);siege=parts[2]
            if (speed,siege) not in ((3,'cata'),(4,'ram'),(7,'none'),(6,'none')):raise ValueError('Выберите скорость кнопкой.')
            session.update(mode='off_treasury',speed=speed,siege=siege);self.session(uid,session)
            self.send(uid,'Есть ли в этой оффке пустая сокровищница? Выберите уровень.',[[button('Нет сокровищницы','offtreasury:0')],[button('Сокровищница 10','offtreasury:10'),button('Сокровищница 20','offtreasury:20')]])
        elif action=='offtreasury':
            session=self.session(uid)
            if not session or session.get('mode')!='off_treasury' or parts[1] not in ('0','10','20'):raise ValueError('Сначала укажите координаты, арену и состав выхода.')
            self.request_crop(uid,dict(kind='off',treasury=int(parts[1]),treasury_configured=True,x=session['x'],y=session['y'],arena=session['arena'],speed=session['speed'],siege=session['siege']),session.get('edit'))
        elif action == 'import':
            self.require_admin(uid);self.mutable();self.session(uid,{'mode':'target_coords'})
            self.send(uid,'Введите координаты одного артефакта через пробел: 25 38. На следующем шаге укажите название.')
        elif action in ('configure', 'release'):
            self.require_admin(uid)
            self.mutable()
            self.session(uid, {'mode': action})
            prompts = {
                'configure': 'Введите интервал между приходами: целое число от 1 до 60 секунд.',
                'release': 'Введите объявленное время появления артефактов: ДД.ММ.ГГГГ ЧЧ:ММ:СС (серверное время).',
                'import': 'Вставьте цели, по одной в строке:\n<code>(25|38); малый; обучение; 1\n(42|17); большой; диета; 2\n(12|9); уникальный; скорость; 1</code>\n'
                          'Приоритет: 1 — главный, 2 — обычный, 3 — по возможности. '
                          'Можно добавить пятое поле: крайнее время захвата ДД.ММ.ГГГГ ЧЧ:ММ:СС (серверное время). '
                          'Совпавшие координаты обновляются; остальные цели сохраняются. Удаление: /remove_target ID.'}
            self.send(uid, prompts[action])
        elif action == 'group':
            self.require_admin(uid)
            self.group_menu()
            self.send(uid, 'Меню размещено в теме артефактов.')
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
            self.send(uid, 'Измените точку через «Мои точки».');return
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
        if mode=='availability_input':
            self.require_admin(uid)
            self.set_availability(uid,coordinate_list(text),s['pause'])
            self.clear_session(uid);self.availability_menu(uid);return
        if mode == 'coordinates':
            pairs = coordinate_list(text)
            if len(pairs) != 1: raise ValueError('Введите одну пару координат через пробел: 74 17.')
            s.update(mode='arena', x=pairs[0][0], y=pairs[0][1])
            self.session(uid,s)
            self.send(uid,'Введите уровень арены этой деревни: целое число от 0 до 20.')
            return
        if mode == 'arena':
            if not text.isdigit() or not 0 <= int(text) <= 20: raise ValueError('Арена: целое число от 0 до 20.')
            s.update(arena=int(text))
            if s['kind']=='off':
                s['mode']='off_speed';self.session(uid,s)
                self.send(uid,'Выберите самый медленный юнит выхода. Если есть катапульты — скорость 3; тараны — 4. Без осадных выберите пехоту.', [[button('Катапульты · 3','offspeed:3:cata')],[button('Тараны · 4','offspeed:4:ram')],[button('Дубинщик / Империанец · 7','offspeed:7:none')],[button('Мечник · 6','offspeed:6:none')]])
                return
            if s['kind'] in ('horse','treasury'):
                s['mode']='point_speed';self.session(uid,s)
                self.send(uid,'Введите базовую скорость в клетках/час, без бонуса арены и сапог. Допустимо число от 1 до 100, например 14 или 7.5.')
                return
            if s['kind']=='cata':
                s['mode']='cat_count';self.session(uid,s)
                self.send(uid,'Введите количество доступных катапульт. Каждые 60 — одна цель: 59 → 0, 60–119 → 1, 120–179 → 2.')
                return
            self.register_entries(uid,[dict(kind=s['kind'],treasury=s['treasury'],x=s['x'],y=s['y'],arena=s['arena'])],s.get('edit'))
            return
        if mode in ('crop_new','crop_edit'):
            if not text.isdigit() or not 0<=int(text)<=1000000000:raise ValueError('Кроп оффа: целое число от 0 до 1000000000.')
            self.mutable();crop=int(text)
            if mode=='crop_new':
                entry=dict(s['entry'],crop=crop);self.register_entries(uid,[entry],s.get('edit'))
            else:
                point=next((p for p in self.points() if p['id']==s['point']),None)
                if not point or point['kind'] not in ('off','horse') or not self.can_edit(uid,point):raise ValueError('Точка недоступна.')
                point['crop']=crop
                with self.db:
                    self.db.execute('UPDATE points SET data=? WHERE id=?',(json.dumps(point),point['id']));self.changed()
                self.clear_session(uid);self.send(uid,self.point_text(point))
            return
        if mode in ('cat_count','cats_edit'):
            if not text.isdigit() or not 0<=int(text)<=1000000:raise ValueError('Количество катапульт: целое число от 0 до 1000000.')
            self.mutable();cats=int(text)
            if mode=='cat_count':
                self.register_entries(uid,[dict(kind='cata',treasury=0,x=s['x'],y=s['y'],arena=s['arena'],cats=cats,cats_configured=True)],s.get('edit'))
            else:
                point=next((p for p in self.points() if p['id']==s['point']),None)
                if not point or point['kind']!='cata' or not self.can_edit(uid,point):raise ValueError('Точка недоступна.')
                point.update(cats=cats,cats_configured=True)
                with self.db:
                    self.db.execute('UPDATE points SET data=? WHERE id=?',(json.dumps(point),point['id']));self.changed()
                self.clear_session(uid);self.send(uid,self.point_text(point))
            return
        if mode in ('point_speed','speed_edit'):
            try:speed=float(text.strip().replace(',','.'))
            except ValueError:raise ValueError('Скорость: число от 1 до 100.') from None
            if not math.isfinite(speed) or not 1<=speed<=100:raise ValueError('Скорость: число от 1 до 100.')
            self.mutable()
            if mode=='point_speed':
                entry=dict(kind=s['kind'],treasury=s['treasury'],x=s['x'],y=s['y'],arena=s['arena'],speed=speed)
                if s['kind']=='horse':self.request_crop(uid,entry,s.get('edit'))
                else:self.register_entries(uid,[entry],s.get('edit'))
            else:
                point=next((p for p in self.points() if p['id']==s['point']),None)
                if not point or point['kind'] not in ('horse','treasury') or not self.can_edit(uid,point):raise ValueError('Точка недоступна.')
                point['speed']=speed
                with self.db:
                    self.db.execute('UPDATE points SET data=? WHERE id=?',(json.dumps(point),point['id']))
                    self.changed()
                self.clear_session(uid);self.send(uid,self.point_text(point))
            return
        if mode == 'target_coords':
            pairs=coordinate_list(text)
            if len(pairs)!=1: raise ValueError('Введите одну пару координат через пробел.')
            s.update(mode='target_name',x=pairs[0][0],y=pairs[0][1]);self.session(uid,s)
            self.send(uid,'Какой это артефакт? Введите название текстом, например: малый бабс, леонид, ЗАВ.')
            return
        if mode == 'target_name':
            self.require_admin(uid);self.mutable()
            if not text.strip() or len(text)>150 or text.startswith('/'): raise ValueError('Введите название артефакта текстом (до 150 символов).')
            s.update(mode='target_size',name=text.strip());self.session(uid,s)
            self.send(uid,'Выберите размер артефакта.', [[button('Малый','targetsize:small'),button('Большой','targetsize:large'),button('Уникальный','targetsize:unique')]])
            return
        if mode in ('nick', 'quick', 'point'):
            self.clear_session(uid)
            self.type_menu(uid)
            return
        self.require_admin(uid)
        self.mutable()
        if mode == 'configure':
            try:
                gap = int(text); cats = 60
            except ValueError:
                raise ValueError('Введите одно целое число.') from None
            if not 1 <= gap <= 60:
                raise ValueError('Интервал приходов: 1–60 секунд.')
            settings = self.settings()
            settings.pop("power", None)
            settings.update(cats=cats, gap=gap)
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
        bookings=[tuple(r) for r in self.db.execute('SELECT id,x,y,owner,name FROM bookings ORDER BY id')]
        if self.get('bookings_sync_signature')!=bookings:
            # JSON stores tuples as lists; use the same representation on both sides.
            signature=json.loads(json.dumps(bookings))
            if self.get('bookings_sync_signature')!=signature:
                for row in list(self.db.execute("SELECT k FROM meta WHERE k LIKE 'booking_menu_pin:%'")):
                    suffix=row['k'].split(':',1)[1]
                    if suffix==str(TOPIC):self.booking_menu(TOPIC,OWNER)
                with self.db:self.put('bookings_sync_signature',signature)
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


def discord_bookings_cli():
    """Local authenticated Gateway helper. No network, no Telegram polling."""
    import sys
    payload=json.load(sys.stdin)
    root=Path(os.environ.get('ART_COORD_DATA_DIR','/var/lib/travian-art-coord'))
    db=sqlite3.connect(root/'coordinator.sqlite',timeout=5)
    db.row_factory=sqlite3.Row
    try:
        actor='discord:'+str(payload.get('user',''))
        if not re.fullmatch(r'discord:\d{5,25}',actor):raise ValueError('Invalid Discord identity')
        action=payload.get('action','list')
        with db:
            db.execute('BEGIN IMMEDIATE')
            if action=='reserve':
                pairs=coordinate_list(payload.get('coordinates',''))
                existing={(r['x'],r['y']):r for r in db.execute('SELECT * FROM bookings')}
                conflicts=[existing[p] for p in pairs if p in existing and existing[p]['owner']!=actor]
                if conflicts:
                    print(json.dumps({'ok':False,'conflicts':[{'x':r['x'],'y':r['y'],'name':r['name']} for r in conflicts[:10]]}));return
                name='@'+str(payload.get('username') or payload['user'])[:70]
                for x,y in pairs:db.execute('INSERT OR IGNORE INTO bookings(x,y,owner,name,created) VALUES(?,?,?,?,?)',(x,y,actor,name,time.time()))
            elif action=='delete':
                row=db.execute('SELECT * FROM bookings WHERE id=?',(int(payload['id']),)).fetchone()
                if row and row['owner']!=actor and not payload.get('admin'):raise ValueError('Not your booking')
                db.execute('DELETE FROM bookings WHERE id=?',(int(payload['id']),))
            elif action=='language':
                if payload.get('language') not in LANGUAGES:raise ValueError('Invalid language')
                db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',(f'language:{actor}',json.dumps(payload['language'])))
            elif action!='list':raise ValueError('Invalid action')
            rows=[dict(r) for r in db.execute('SELECT id,x,y,owner,name FROM bookings ORDER BY id')]
            row=db.execute('SELECT v FROM meta WHERE k=?',(f'language:{actor}',)).fetchone()
            language=json.loads(row[0]) if row else 'en'
        print(json.dumps({'ok':True,'rows':rows,'language':language},ensure_ascii=False))
    except (ValueError,sqlite3.IntegrityError) as error:
        print(json.dumps({'ok':False,'error':str(error)},ensure_ascii=False))
    finally:db.close()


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
    import sys
    if '--discord-bookings-json' in sys.argv:
        discord_bookings_cli()
        raise SystemExit(0)
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        logging.error('Coordinator stopped: %s', type(error).__name__)
        raise SystemExit(1)




