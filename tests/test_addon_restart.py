"""Regression coverage for the existing-instance add-on restart handoff."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import update_installer
from test_database import load_headless_app


class RuntimeRestartPlanTests(unittest.TestCase):
    def test_runtime_restart_does_not_install_or_change_package_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'paypamin_flow_launcher.py').write_text('# launcher\n')
            with patch.object(update_installer.update_state, 'record_installed_package') as record:
                installed = update_installer.prepare_runtime_restart(root, root / 'app.log')
                try:
                    self.assertEqual(installed.replacements, [])
                    self.assertIsNone(installed.previous_state)
                    self.assertEqual(installed.plan.target_path, root.resolve())
                    self.assertTrue(installed.plan.work_dir.is_dir())
                    record.assert_not_called()
                finally:
                    update_installer.cleanup_update(installed)
                self.assertFalse(installed.plan.work_dir.exists())
                self.assertTrue((root / 'paypamin_flow_launcher.py').exists())

    def test_missing_launcher_does_not_allocate_staging(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            update_installer.tempfile, 'mkdtemp',
        ) as create:
            with self.assertRaises(update_installer.UpdateInstallError):
                update_installer.prepare_runtime_restart(Path(directory), Path(directory) / 'app.log')
            create.assert_not_called()


class AddonRestartTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = load_headless_app(Path(self.temporary.name))
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for handler in self.app.logger.handlers[:]:
            self.app.logger.removeHandler(handler)
            handler.close()
        self.temporary.cleanup()

    def fake(self):
        return SimpleNamespace(
            _addon_restart_started=False, _update_install_running=False,
            after=Mock(), winfo_children=Mock(return_value=[]),
            _restart_after_addon_update=Mock(), _new_toplevel=Mock(),
            _dialog_form=Mock(), _set_update_install_busy=Mock(),
            destroy=Mock(), tray=Mock(),
        )

    def test_open_editor_defers_without_preparing_restart(self):
        fake = self.fake()
        fake.winfo_children.return_value = [SimpleNamespace(winfo_class=lambda: 'Toplevel')]
        with patch.object(self.app, 'ui_is_alive', return_value=True), patch.object(
            self.app, 'prepare_runtime_restart',
        ) as prepare:
            self.app.ReminderApp._restart_after_addon_update(fake)
        prepare.assert_not_called()
        fake.after.assert_called_once_with(1000, fake._restart_after_addon_update)
        fake.destroy.assert_not_called()

    def test_active_import_defers_restart(self):
        fake = self.fake()
        fake._import_scan_running = True
        with patch.object(self.app, 'ui_is_alive', return_value=True):
            self.app.ReminderApp._restart_after_addon_update(fake)
        fake.after.assert_called_once_with(1000, fake._restart_after_addon_update)
        fake._new_toplevel.assert_not_called()

    def test_preparation_failure_keeps_current_app(self):
        fake = self.fake()
        with patch.object(self.app, 'ui_is_alive', return_value=True), patch.object(
            self.app, 'prepare_runtime_restart', side_effect=RuntimeError('synthetic failure'),
        ), patch.object(self.app.messagebox, 'showerror', create=True) as error:
            self.app.ReminderApp._restart_after_addon_update(fake)
        error.assert_called_once()
        fake.destroy.assert_not_called()
        self.assertFalse(fake._addon_restart_started)
        self.assertFalse(fake._update_install_running)

    def _run_handoff(self, failure=False):
        fake = self.fake()
        installed = object()
        process = object()
        events = []
        class ImmediateThread:
            def __init__(self, target, daemon):
                self.target = target
            def start(self):
                self.target()
        fake.destroy.side_effect = lambda: events.append('destroy')
        def wait(*args):
            events.append('ready' if not failure else 'failed')
            if failure:
                raise RuntimeError('child did not become ready')
        with patch.object(self.app, 'ui_is_alive', return_value=True), patch.object(
            self.app, 'prepare_runtime_restart', return_value=installed,
        ), patch.object(self.app, 'restart_updated_app', return_value=process) as restart, patch.object(
            self.app, 'wait_for_update_restart', side_effect=wait,
        ) as ready, patch.object(self.app, 'cleanup_update') as cleanup, patch.object(
            self.app.threading, 'Thread', ImmediateThread,
        ), patch.object(self.app.ttk, 'Label', create=True), patch.object(
            self.app.messagebox, 'showerror', create=True,
        ) as error:
            self.app.ReminderApp._restart_after_addon_update(fake)
            fake.destroy.assert_not_called()
            fake.after.call_args.args[1]()
        restart.assert_called_once_with(installed)
        ready.assert_called_once_with(installed, process)
        cleanup.assert_called_once_with(installed)
        return fake, events, error

    def test_only_confirmed_child_readiness_closes_parent(self):
        fake, events, error = self._run_handoff()
        self.assertEqual(events, ['ready', 'destroy'])
        self.assertTrue(fake._quitting)
        fake.tray.stop.assert_called_once()
        error.assert_not_called()

    def test_failed_child_keeps_parent_and_releases_busy_state(self):
        fake, events, error = self._run_handoff(failure=True)
        self.assertEqual(events, ['failed'])
        fake.destroy.assert_not_called()
        self.assertFalse(fake._addon_restart_started)
        self.assertFalse(fake._update_install_running)
        fake._set_update_install_busy.assert_called_with(False)
        error.assert_called_once()
