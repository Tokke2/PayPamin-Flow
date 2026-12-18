"""Separate legal sender companies, not merely separate import folder labels."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from company_profiles import (CompanyRegistry, CompanyProfileError, DEFAULT_ID,
                              PROFILE_ENV, switch_company)
from test_database import load_headless_app
import update_installer


class CompanyRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.registry = CompanyRegistry(self.root / 'app')

    def test_first_company_preserves_legacy_paths_and_does_not_migrate_data(self):
        code = self.root / 'code'
        self.registry.root.mkdir()
        legacy = self.registry.root / 'paminnelseapp.sqlite3'
        legacy.write_bytes(b'existing data')
        paths = self.registry.paths(DEFAULT_ID, code)
        self.assertEqual(paths.database, legacy)
        self.assertEqual(paths.import_dir, code / 'import')
        self.assertEqual(self.registry.paths(DEFAULT_ID, code, frozen=True).data, self.registry.root)
        self.assertEqual(legacy.read_bytes(), b'existing data')
        self.assertFalse(self.registry.path.exists())

    def test_new_companies_have_distinct_paths_and_creation_does_not_activate(self):
        first = self.registry.create('Example Alpha')
        second = self.registry.create('Example Beta')
        one = self.registry.paths(first.id, self.root / 'code')
        two = self.registry.paths(second.id, self.root / 'code')
        self.assertNotEqual(one.database, two.database)
        self.assertNotEqual(one.import_dir, two.import_dir)
        self.assertNotEqual(one.svg_dir, two.svg_dir)
        self.assertEqual(self.registry.current().id, DEFAULT_ID)
        self.assertFalse(one.database.exists())
        self.registry.activate(second.id)
        self.assertEqual(CompanyRegistry(self.registry.root).current().id, second.id)

    def test_rename_keeps_id_paths_and_selection(self):
        company = self.registry.create('Example Alpha')
        before = self.registry.paths(company.id, self.root)
        self.registry.activate(company.id)
        self.registry.rename(company.id, 'Example Renamed')
        self.assertEqual(self.registry.current().name, 'Example Renamed')
        self.assertEqual(self.registry.paths(company.id, self.root), before)

    def test_rejects_empty_duplicate_control_and_oversized_names(self):
        self.registry.create('Example AB')
        for name in ('', ' ', 'example ab', 'EXAMPLE AB', 'X\nY', 'x' * 101, 'X\u202eY'):
            with self.subTest(name=name), self.assertRaises(CompanyProfileError):
                self.registry.create(name)
        self.assertEqual(len(self.registry.profiles()), 2)

    def test_bad_registry_and_unknown_profile_fail_closed(self):
        self.registry.root.mkdir()
        for data in ('bad json', '[]', '{"format": 2, "profiles": []}', '{"format":1,"active":"unknown","profiles":[]}'):
            self.registry.path.write_text(data, encoding='utf-8')
            with self.subTest(data=data), self.assertRaises(CompanyProfileError):
                self.registry.current()
        self.registry.path.unlink()
        for identity in ('../other', 'unknown', ''):
            with self.subTest(identity=identity), self.assertRaises(CompanyProfileError):
                self.registry.current(identity)

    def test_unsafe_and_duplicate_ids_are_rejected(self):
        self.registry.root.mkdir()
        for identity in ('../other', 'default', 'a' * 31):
            self.registry.path.write_text(json.dumps({'format': 1, 'active': 'default', 'profiles': [
                {'id': 'default', 'name': 'First'}, {'id': identity, 'name': 'Second'}]}))
            with self.subTest(identity=identity), self.assertRaises(CompanyProfileError):
                self.registry.read()

    def test_failed_atomic_replace_preserves_registry_and_active_company(self):
        company = self.registry.create('Example Alpha')
        before = self.registry.path.read_bytes()
        with patch('company_profiles.os.replace', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                self.registry.activate(company.id)
        self.assertEqual(self.registry.path.read_bytes(), before)
        self.assertEqual(list(self.registry.root.glob('.company-profiles-*')), [])

    def test_symlinked_company_directory_cannot_point_into_other_company(self):
        company = self.registry.create('Example Alpha')
        root = self.registry.root / 'companies'
        root.mkdir()
        other = self.root / 'other'; other.mkdir()
        try:
            (root / company.id).symlink_to(other, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f'Symlink permission unavailable: {exc}')
        with self.assertRaises(CompanyProfileError):
            self.registry.paths(company.id, self.root)


class CompanyImportGuidanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app=load_headless_app(Path(self.temp.name))
        def close_logs():
            for handler in self.app.logger.handlers[:]:
                self.app.logger.removeHandler(handler);handler.close()
        self.addCleanup(close_logs)

    def test_open_import_folder_creates_active_nested_folder_only(self):
        target=Path(self.temp.name)/'company'/'nested'/'import'
        owner=SimpleNamespace()
        with patch.object(self.app,'IMPORT_DIR',target),patch.object(self.app,'open_path') as opened:
            self.app.ReminderApp.open_import_folder(owner)
        self.assertTrue(target.is_dir())
        opened.assert_called_once_with(target)

    def test_open_folder_failure_is_reported_to_the_user(self):
        with patch.object(self.app,'open_path',side_effect=PermissionError('locked')),patch.object(self.app.messagebox,'showerror',create=True) as error:
            self.app.ReminderApp.open_import_folder(SimpleNamespace())
        error.assert_called_once()
        self.assertIn('locked',error.call_args.args[1])

    def test_guide_names_company_folder_and_pdf_export_without_copying(self):
        text=self.app.company_import_instructions('Example Alpha',Path('/example/import'))
        for expected in ('Example Alpha',str(Path('/example/import')),'PDF','ekonomiprogram','Inställningar','reskontra','fakturakopior','betalstatus'):
            self.assertIn(expected,text)

    def test_active_company_scans_after_manager_closed(self):
        manager=Mock()
        owner=SimpleNamespace(scan_import_folder=Mock(),start_company_switch=Mock())
        self.app.ReminderApp.scan_company_import(owner,self.app.CURRENT_COMPANY.id,manager)
        manager.destroy.assert_called_once()
        owner.scan_import_folder.assert_called_once_with()
        owner.start_company_switch.assert_not_called()

    def test_other_company_requires_confirmed_switch_and_never_scans_old_database(self):
        manager=Mock()
        owner=SimpleNamespace(scan_import_folder=Mock(),start_company_switch=Mock())
        for answer in (False,True):
            with patch.object(self.app.messagebox,'askyesno',create=True,return_value=answer):
                self.app.ReminderApp.scan_company_import(owner,'other',manager)
        owner.scan_import_folder.assert_not_called()
        owner.start_company_switch.assert_called_once_with('other',manager)
        manager.destroy.assert_not_called()


class HeaderCompanySelectorTests(unittest.TestCase):
    setUp = CompanyImportGuidanceTests.setUp
    class Combo:
        def __init__(self):self.index=0;self.options={}
        def configure(self,**options):self.options.update(options)
        def current(self,index=None):
            if index is not None:self.index=index
            return self.index

    def owner(self):
        return SimpleNamespace(company_selector=self.Combo(),company_import_label=Mock(),start_company_switch=Mock(return_value=False))

    def test_refresh_lists_new_and_renamed_companies_without_activating_them(self):
        owner=self.owner()
        company=self.app.COMPANY_REGISTRY.create('Example Second')
        self.app.ReminderApp._refresh_company_selector(owner)
        self.assertIn('Example Second',owner.company_selector.options['values'])
        self.app.COMPANY_REGISTRY.rename(company.id,'Example Renamed')
        self.app.ReminderApp._refresh_company_selector(owner)
        self.assertIn('Example Renamed',owner.company_selector.options['values'])
        self.assertNotIn('Example Second',owner.company_selector.options['values'])
        self.assertEqual(owner._header_company_profiles[owner.company_selector.current()].id,self.app.CURRENT_COMPANY.id)
        owner.company_import_label.configure.assert_called_with(text=self.app._('Importmapp: {path}',path=self.app.IMPORT_DIR))

    def test_selection_uses_id_and_restores_active_name_before_safe_switch(self):
        owner=self.owner()
        company=self.app.COMPANY_REGISTRY.create('Example Second')
        self.app.ReminderApp._refresh_company_selector(owner)
        before=self.app.IMPORT_DIR
        for started in (False,True):
            owner.company_selector.current(1)
            def switch(identity):
                self.assertEqual(identity,company.id)
                self.assertEqual(owner._header_company_profiles[owner.company_selector.current()].id,self.app.CURRENT_COMPANY.id)
                return started
            owner.start_company_switch.side_effect=switch
            self.app.ReminderApp._select_header_company(owner)
        self.assertEqual(owner.start_company_switch.call_count,2)
        self.assertEqual(self.app.IMPORT_DIR,before)
        self.assertEqual(self.app.COMPANY_REGISTRY.current().id,self.app.CURRENT_COMPANY.id)

    def test_current_or_invalid_selection_does_not_restart(self):
        owner=self.owner()
        self.app.ReminderApp._refresh_company_selector(owner)
        for index in (0,-1,100):
            owner.company_selector.current(index)
            self.app.ReminderApp._select_header_company(owner)
        owner.start_company_switch.assert_not_called()


class CompanyDataIsolationTests(unittest.TestCase):
    def test_real_databases_settings_invoices_journals_and_monitors_remain_separate(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            registry = CompanyRegistry(workspace / '.paminnelseapp')
            company = registry.create('Example Second')
            apps = []
            try:
                for identity in (DEFAULT_ID, company.id):
                    with patch.dict(os.environ, {PROFILE_ENV: identity}):
                        app = load_headless_app(workspace)
                    apps.append(app); app.init_db()
                legacy, second = apps
                legacy.set_setting('sender_name', 'Example First')
                legacy.set_setting('payment_details', 'First payment details')
                legacy.set_setting('language', 'en')
                legacy.SVG_DIR.joinpath('logo.svg').write_text('first')
                legacy.IMPORT_DIR.joinpath('only-first.pdf').write_bytes(b'first invoice')
                with legacy.connect() as db:
                    db.execute('INSERT INTO invoices(customer,invoice_no,due_date,amount,paid,p1_snapshot,created) VALUES(?,?,?,?,?,?,?)',
                               ('First Customer', '1001', '2026-10-01', 500, 100, 'immutable first snapshot', '2026-01-01'))
                self.assertEqual(second.setting('sender_name'), '')
                self.assertEqual(second.setting('payment_details'), '')
                self.assertEqual(second.setting('language'), 'sv')
                self.assertFalse((second.SVG_DIR / 'logo.svg').exists())
                self.assertEqual(list(second.IMPORT_DIR.iterdir()), [])
                second.set_setting('sender_name', 'Example Second')
                with second.connect() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM invoices').fetchone()[0], 0)
                    db.execute('INSERT INTO invoices(customer,invoice_no,due_date,created) VALUES(?,?,?,?)',
                               ('Second Customer', '1001', '2026-10-01', '2026-01-01'))
                with legacy.connect() as db:
                    row = db.execute('SELECT customer,paid,p1_snapshot FROM invoices').fetchone()
                    self.assertEqual(tuple(row), ('First Customer', 100, 'immutable first snapshot'))
                self.assertEqual(legacy.setting('sender_name'), 'Example First')
                self.assertNotEqual(legacy.JOURNAL_PATH, second.JOURNAL_PATH)
                self.assertNotEqual(legacy.JOURNAL_BACKUP_DIR, second.JOURNAL_BACKUP_DIR)
                self.assertNotEqual(legacy.ReminderApp.backup_paths(Mock()).safety_dir,
                                    second.ReminderApp.backup_paths(Mock()).safety_dir)
                self.assertEqual(legacy.LOG_DIR, second.LOG_DIR)  # Three app-wide logs, not per-company copies.
                self.assertEqual(legacy.APP_DIR, second.APP_DIR)  # One global instance lock/update owner.
                self.assertNotEqual(legacy.ImportFolderMonitor(legacy.IMPORT_DIR).folder,
                                    second.ImportFolderMonitor(second.IMPORT_DIR).folder)
            finally:
                for app in apps:
                    for handler in app.logger.handlers[:]:
                        app.logger.removeHandler(handler); handler.close()

    def test_switch_guard_blocks_editors_and_jobs_but_not_manager_itself(self):
        with tempfile.TemporaryDirectory() as folder:
            app = load_headless_app(Path(folder))
            try:
                manager = SimpleNamespace(winfo_class=lambda:'Toplevel')
                fake = SimpleNamespace(winfo_children=lambda:[manager])
                self.assertFalse(app.ReminderApp._company_switch_blocked(fake, manager))
                self.assertTrue(app.ReminderApp._company_switch_blocked(fake))
                for flag in ('_import_scan_running', '_update_install_running', '_update_check_running', '_python_addon_install_running'):
                    setattr(fake, flag, True)
                    self.assertTrue(app.ReminderApp._company_switch_blocked(fake, manager), flag)
                    setattr(fake, flag, False)
            finally:
                for handler in app.logger.handlers[:]:
                    app.logger.removeHandler(handler); handler.close()


class CompanySwitchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.registry = CompanyRegistry(self.root)
        self.company = self.registry.create('Example Second')
        self.installed = Mock()
        self.process = Mock()
        self.patches = [patch.object(update_installer, name) for name in (
            'prepare_runtime_restart', 'restart_updated_app', 'wait_for_update_restart', 'stop_updated_app', 'cleanup_update')]
        self.prepare, self.restart, self.wait, self.stop, self.cleanup = [p.start() for p in self.patches]
        for p in self.patches:self.addCleanup(p.stop)
        self.prepare.return_value = self.installed
        self.restart.return_value = self.process

    def test_selection_persists_only_after_confirmed_ui_and_explicit_child_environment(self):
        self.wait.side_effect = lambda *_: self.assertEqual(self.registry.current().id, DEFAULT_ID)
        switch_company(self.registry, self.company.id, self.root, self.root / 'app.log')
        self.restart.assert_called_once_with(self.installed, environment_overrides={PROFILE_ENV: self.company.id})
        self.wait.assert_called_once_with(self.installed, self.process)
        self.assertEqual(self.registry.current().id, self.company.id)
        self.stop.assert_not_called(); self.cleanup.assert_called_once()

    def test_failed_start_keeps_old_selection_and_stops_child(self):
        self.wait.side_effect = RuntimeError('UI never ready')
        with self.assertRaises(RuntimeError):
            switch_company(self.registry, self.company.id, self.root, self.root / 'app.log')
        self.assertEqual(self.registry.current().id, DEFAULT_ID)
        self.stop.assert_called_once_with(self.process); self.cleanup.assert_called_once()

    def test_failed_metadata_write_stops_new_child_and_preserves_old_selection(self):
        with patch.object(self.registry, 'activate', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                switch_company(self.registry, self.company.id, self.root, self.root / 'app.log')
        self.assertEqual(self.registry.current().id, DEFAULT_ID)
        self.stop.assert_called_once_with(self.process)

    def test_unknown_profile_never_starts_a_child(self):
        with self.assertRaises(CompanyProfileError):
            switch_company(self.registry, '../unknown', self.root, self.root / 'app.log')
        self.prepare.assert_not_called(); self.restart.assert_not_called()


class LiveCompanyHandoffTests(unittest.TestCase):
    def test_live_child_receives_profile_without_mutating_parent_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            registry = CompanyRegistry(root / 'data')
            company = registry.create('Example Second')
            selected = root / 'selected.json'
            source = Path(__file__).resolve().parents[1]
            script = root / 'paypamin_flow_launcher.py'
            script.write_text(
                'import os,json,sys,time\nfrom pathlib import Path\n'
                f'sys.path.insert(0, {str(source)!r})\n'
                'from company_profiles import CompanyRegistry, PROFILE_ENV\n'
                f'registry=CompanyRegistry({str(registry.root)!r})\n'
                'company=registry.current(os.environ[PROFILE_ENV])\n'
                f'paths=registry.paths(company.id, {str(root)!r})\n'
                f'Path({str(selected)!r}).write_text(json.dumps(dict(id=company.id,database=str(paths.database))))\n'
                f'Path(os.environ[{update_installer.UPDATE_READY_FILE_ENV!r}]).write_text(json.dumps(dict(token=os.environ[{update_installer.UPDATE_READY_TOKEN_ENV!r}],pid=os.getpid())))\n'
                'time.sleep(30)\n', encoding='utf-8')
            processes = []
            original = update_installer.restart_updated_app
            def start(*args, **kwargs):
                process = original(*args, **kwargs)
                processes.append(process)
                return process
            environment_before = os.environ.get(PROFILE_ENV)
            try:
                with patch.object(update_installer, 'restart_updated_app', side_effect=start):
                    switch_company(registry, company.id, root, root / 'app.log')
                self.assertIsNone(processes[0].poll())
                self.assertEqual(registry.current().id, company.id)
                self.assertEqual(json.loads(selected.read_text()), {
                    'id': company.id, 'database': str(registry.paths(company.id, root).database)})
                self.assertEqual(os.environ.get(PROFILE_ENV), environment_before)
            finally:
                for process in processes:
                    update_installer.stop_updated_app(process)
