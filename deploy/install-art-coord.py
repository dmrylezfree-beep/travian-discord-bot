#!/usr/bin/python3
"""One-time registration in the existing code-only updater. No dependencies added.

Run with a full reviewed GitHub commit SHA. Does not read/restore game state,
modify other services, replace the updater, or export the bot token.
"""
import fcntl
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request

REPO = 'dmrylezfree-beep/travian-discord-bot'
SERVICE = 'travian-art-coord.service'
APP = pathlib.Path('/opt/travian-discord-bot')
STATE = pathlib.Path('/var/lib/travian-deploy')
TOKEN = pathlib.Path('/etc/travian-art-coord-token.env')
UNIT = pathlib.Path('/etc/systemd/system') / SERVICE
SOURCES = ['artifact_planner.py', 'artifact_coord_bot.py']
# Replaced with actual reviewed content hashes during packaging.
EXPECTED = {'artifact_planner.py': '254db5ec09dd7439eb2a026091a6f63d265bb4f3dbbf8e394ae9da135cd883f0', 'artifact_coord_bot.py': 'c148b9f125a0a3f6de1f7f4f55d1351612b1cb95cdf19478e187860e131cb359', 'test_artifact_coord.py': '8b673867f6eb0b4f90e07d9b3570bb48d11031707c5dca0c5f2a61e72d251485', 'deploy/systemd/travian-art-coord.service': 'd1ca7ec77bcc4ed6383ab80a127a17d3dc791a4fded0feec2680af75126eeffd'}


def atomic(path, raw, mode=0o600):
    fd, temp = tempfile.mkstemp(prefix='.art-coord-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def run(args, **kw):
    return subprocess.run(args, check=True, capture_output=True, timeout=kw.pop('timeout', 60), **kw)


def registration(config, installed, stage):
    """Validate complete updater metadata before changing any live file."""
    if not isinstance(config.get('files'), list) or not isinstance(config.get('tests'), list) or not isinstance(installed.get('hashes'), dict):
        raise RuntimeError('Unexpected updater configuration')
    if any(item.get('source') in SOURCES or item.get('target') in ['app:' + s for s in SOURCES] for item in config['files']):
        raise RuntimeError('Coordinator is already registered; use normal GitHub code updates')
    new_config = json.loads(json.dumps(config))
    new_installed = json.loads(json.dumps(installed))
    for source in SOURCES:
        new_config['files'].append({'source': source, 'target': 'app:' + source, 'services': [SERVICE]})
        new_installed['hashes']['app:' + source] = hashlib.sha256((stage/source).read_bytes()).hexdigest()
    if 'test_artifact_coord.py' not in new_config['tests']:
        new_config['tests'].append('test_artifact_coord.py')
    return new_config, new_installed


def preflight_token(stage):
    if not TOKEN.is_file() or TOKEN.is_symlink() or TOKEN.stat().st_uid != 0 or stat.S_IMODE(TOKEN.stat().st_mode) & 0o077:
        raise RuntimeError('Token file must belong to root with permissions 600')
    token = None
    for line in TOKEN.read_text().splitlines():
        if line.startswith('ART_COORD_TELEGRAM_TOKEN='):
            token = line.split('=', 1)[1].strip().strip('"')
    if not token or not re.fullmatch(r'\d+:[A-Za-z0-9_-]{20,}', token):
        raise RuntimeError('Malformed token file')
    spec = importlib.util.spec_from_file_location('artifact_coord_bot', stage/'artifact_coord_bot.py')
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(stage))
    spec.loader.exec_module(module)
    api = module.Telegram(token)
    me = api('getMe')
    if me.get('username', '').lower() != 'art_coord_bot':
        raise RuntimeError('Token belongs to another bot')
    if api('getWebhookInfo').get('url'):
        raise RuntimeError('Existing webhook: nothing changed')
    member = api('getChatMember', chat_id=module.GROUP, user_id=me['id'])
    if member.get('status') not in ('administrator', 'creator'):
        raise RuntimeError('Сначала назначьте @art_coord_bot администратором группы для проверки участников. Дополнительные права удаления сообщений и назначения администраторов не нужны.')


def install(stage):
    with (STATE/'update.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (STATE/'pending.json').exists():
            raise RuntimeError('Pending code update: retry after maintenance')
        raw_config = (STATE/'managed.json').read_bytes()
        raw_installed = (STATE/'installed.json').read_bytes()
        config, installed = registration(json.loads(raw_config), json.loads(raw_installed), stage)
        if UNIT.exists() or any((APP/s).exists() for s in SOURCES):
            raise RuntimeError('Coordinator files already exist; refusing overwrite')
        saved = pathlib.Path(tempfile.mkdtemp(prefix='art-coord-install-', dir=STATE))
        os.chmod(saved, 0o700)
        (saved/'managed.json').write_bytes(raw_config)
        (saved/'installed.json').write_bytes(raw_installed)
        created = []
        started = False
        try:
            for source in SOURCES:
                destination = APP/source
                atomic(destination, (stage/source).read_bytes(), 0o644)
                created.append(destination)
            atomic(UNIT, (stage/'deploy/systemd'/SERVICE).read_bytes(), 0o644)
            created.append(UNIT)
            run(['systemctl', 'daemon-reload'])
            run(['systemctl', 'start', SERVICE])
            started = True
            ready = False
            for _ in range(30):
                log = run(['journalctl', '-u', SERVICE, '--since', '-1 minute', '-n', '30', '--no-pager', '-o', 'cat']).stdout.decode()
                if 'Artefact coordinator ready.' in log:
                    ready = True
                    break
                time.sleep(1)
            if not ready:
                raise RuntimeError('New bot startup was not confirmed')
            initial = run(['systemctl', 'show', SERVICE, '-p', 'ActiveState', '-p', 'MainPID', '-p', 'NRestarts']).stdout
            if b'ActiveState=active' not in initial or b'MainPID=0\n' in initial:
                raise RuntimeError('New bot is not active')
            for _ in range(6):
                time.sleep(5)
                if run(['systemctl', 'show', SERVICE, '-p', 'ActiveState', '-p', 'MainPID', '-p', 'NRestarts']).stdout != initial:
                    raise RuntimeError('New bot restarted during observation')
            atomic(STATE/'installed.json', json.dumps(installed, indent=2).encode())
            atomic(STATE/'managed.json', json.dumps(config, indent=2).encode())
            run(['systemctl', 'enable', SERVICE])
        except BaseException:
            failures = []
            for args in (['systemctl', 'stop', SERVICE], ['systemctl', 'disable', SERVICE]):
                try:
                    run(args)
                except Exception:
                    failures.append('service cleanup')
            for path, raw in ((STATE/'managed.json', raw_config), (STATE/'installed.json', raw_installed)):
                try:
                    atomic(path, raw)
                except Exception:
                    failures.append('updater metadata restoration')
            for path in created:
                try:
                    path.unlink(missing_ok=True)
                except Exception:
                    failures.append('new file cleanup')
            try:
                run(['systemctl', 'daemon-reload'])
            except Exception:
                failures.append('daemon reload')
            print('Откат новой установки: ' + ('ошибки — ' + ', '.join(failures) if failures else 'выполнен') + '.', flush=True)
            print('Резервные копии настроек: ' + str(saved), flush=True)
            raise


def main():
    if os.geteuid() != 0:
        raise RuntimeError('Run under root or sudo')
    if len(sys.argv) != 2 or not re.fullmatch('[a-f0-9]{40}', sys.argv[1]):
        raise RuntimeError('Pass the reviewed full GitHub commit SHA')
    if not EXPECTED:
        raise RuntimeError('Unpackaged installer: content checksums missing')
    with tempfile.TemporaryDirectory(prefix='art-coord-stage-') as name:
        stage = pathlib.Path(name)
        for source, expected in EXPECTED.items():
            url = f'https://raw.githubusercontent.com/{REPO}/{sys.argv[1]}/{source}'
            with urllib.request.urlopen(url, timeout=30) as response:
                raw = response.read(2_000_000)
            if hashlib.sha256(raw).hexdigest() != expected:
                raise RuntimeError('Source checksum mismatch: ' + source)
            destination = stage/source
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(raw)
        result = run([sys.executable, '-m', 'unittest', '-v', 'test_artifact_coord'], cwd=stage,
                     env={'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(stage)})
        print(result.stderr.decode()[-1500:], flush=True)
        preflight_token(stage)
        install(stage)
    print('Готово: @art_coord_bot запущен, файлы подключены к обновлениям через GitHub.\n'
          'Откройте бота → /start. В теме артефактов отправьте /art@art_coord_bot.', flush=True)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('Установка отменена.', flush=True)
        sys.exit(1)
    except Exception as error:
        # urllib exceptions may contain a token-bearing URL: only show known safe RuntimeErrors.
        print('Установка не завершена: ' + (str(error) if type(error) is RuntimeError else type(error).__name__) + '. Токен скрыт.', flush=True)
        sys.exit(1)
