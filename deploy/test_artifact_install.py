import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('install_art_coord', Path(__file__).with_name('install-art-coord.py'))
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.stage, self.app, self.state = [self.root/n for n in ('stage','app','state')]
        for p in (self.stage, self.app, self.state, self.stage/'deploy/systemd'):
            p.mkdir(parents=True, exist_ok=True)
        self.unit = self.root/'new.service'
        self.config = {'files': [{'source':'existing.py','target':'app:existing.py','services':['existing.service']}], 'tests':['test_existing.py']}
        self.installed = {'commit':'a'*40, 'hashes':{'app:existing.py':'old-hash'}}
        for name,value in [('managed.json',self.config),('installed.json',self.installed)]:
            (self.state/name).write_text(json.dumps(value))
        for name in installer.SOURCES:
            (self.stage/name).write_text('# test fixture\n')
        (self.stage/'deploy/systemd'/installer.SERVICE).write_text('[Unit]\nDescription=Test\n')
        (self.app/'existing.py').write_text('existing code')

    def tearDown(self):
        self.tmp.cleanup()

    def test_registration_is_additive(self):
        a,b = installer.registration(self.config,self.installed,self.stage)
        self.assertEqual(len(a['files']),3)
        self.assertEqual(a['files'][0],self.config['files'][0])
        self.assertEqual(len(self.config['files']),1)
        self.assertEqual(b['commit'],self.installed['commit'])
        self.assertEqual(b['hashes']['app:existing.py'],'old-hash')
        with self.assertRaises(RuntimeError):
            installer.registration(a,b,self.stage)

    def test_failed_start_rolls_back(self):
        calls=[]
        def run(args,**kw):
            calls.append(args)
            if args[:2]==['systemctl','start']:
                raise subprocess.CalledProcessError(1,args)
            return subprocess.CompletedProcess(args,0,b'',b'')
        with patch.multiple(installer,APP=self.app,STATE=self.state,UNIT=self.unit), patch.object(installer,'run',run):
            with self.assertRaises(subprocess.CalledProcessError):
                installer.install(self.stage)
        self.assertFalse(self.unit.exists())
        self.assertFalse(any((self.app/n).exists() for n in installer.SOURCES))
        self.assertEqual(json.loads((self.state/'managed.json').read_text()),self.config)
        self.assertEqual(json.loads((self.state/'installed.json').read_text()),self.installed)
        self.assertEqual((self.app/'existing.py').read_text(),'existing code')
        self.assertFalse(any('existing.service' in args for args in calls))

    def test_success_only_starts_new_service(self):
        calls=[]
        def run(args,**kw):
            calls.append(args)
            stdout = b'Artefact coordinator ready.\n' if args[0]=='journalctl' else b'ActiveState=active\nMainPID=123\nNRestarts=0\n'
            return subprocess.CompletedProcess(args,0,stdout,b'')
        with patch.multiple(installer,APP=self.app,STATE=self.state,UNIT=self.unit), patch.object(installer,'run',run), patch.object(installer.time,'sleep'):
            installer.install(self.stage)
        self.assertTrue(self.unit.exists())
        self.assertEqual(len(json.loads((self.state/'managed.json').read_text())['files']),3)
        self.assertFalse(any('existing.service' in args for args in calls))

    def test_pending_deployment_refused(self):
        (self.state/'pending.json').write_text('{}')
        with patch.multiple(installer,APP=self.app,STATE=self.state,UNIT=self.unit):
            with self.assertRaises(RuntimeError):
                installer.install(self.stage)
        self.assertFalse(self.unit.exists())

if __name__=='__main__':
    unittest.main()
