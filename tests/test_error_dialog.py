"""Drive the actual error-manager callbacks with real ActiveErrorItem data."""
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from error_log import refresh_error_log
from test_database import load_headless_app


class ErrorDialogTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = load_headless_app(Path(self.temporary.name))
        self.addCleanup(self.cleanup)
        self.app.LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.app.LOG_PATH.write_text('2026-11-25 12:00:00,000 ERROR Real dialog failure\n', encoding='utf-8')
        self.rows = {}
        self.selection = []
        self.tree = Mock()
        self.tree.get_children.side_effect = lambda: tuple(self.rows)
        self.tree.insert.side_effect = lambda _parent, _position, iid, values: self.rows.update({iid: values})
        self.tree.delete.side_effect = lambda iid: self.rows.pop(iid)
        self.tree.selection.side_effect = lambda: tuple(self.selection)
        self.tree.selection_set.side_effect = lambda iid: self.selection.__setitem__(slice(None), [iid])
        self.detail = Mock()
        self.buttons = {}
        self.window = Mock()
        self.fake = SimpleNamespace(
            _new_toplevel=Mock(return_value=self.window), _error_manager_window=None,
            _px=lambda value: value, _high_contrast=False, _theme='light', open_log=Mock(), copy_all_logs=Mock(),
        )
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name in ('Frame', 'Label', 'Scrollbar'):
            stack.enter_context(patch.object(self.app.ttk, name, create=True))
        stack.enter_context(patch.object(self.app.ttk, 'Treeview', return_value=self.tree, create=True))
        stack.enter_context(patch.object(self.app.ttk, 'Button', side_effect=self.button, create=True))
        self.summary = Mock()
        stack.enter_context(patch.object(self.app.tk, 'StringVar', return_value=self.summary, create=True))
        stack.enter_context(patch.object(self.app.tk, 'Text', return_value=self.detail, create=True))
        for name in ('enable_treeview_features', 'apply_widget_contrast', '_refresh_and_archive_logs'):
            stack.enter_context(patch.object(self.app, name))
        stack.enter_context(patch.object(self.app, 'monitor_work_area', return_value=(0, 0, 800, 600)))
        stack.enter_context(patch.object(self.app, 'dialog_available_width', return_value=752))
        self.fit = stack.enter_context(patch.object(self.app, 'fit_window_to_screen'))
        stack.enter_context(patch.object(self.app.messagebox, 'showinfo', create=True))
        stack.enter_context(patch.object(self.app.messagebox, 'askyesno', return_value=True, create=True))

    def cleanup(self):
        for handler in self.app.logger.handlers[:]:
            self.app.logger.removeHandler(handler)
            handler.close()
        self.temporary.cleanup()

    def button(self, _parent, **options):
        self.buttons[options['text']] = options['command']
        return Mock()

    def open(self):
        result = self.app.ReminderApp.manage_error_log(self.fake)
        self.assertIs(result, self.window)

    def test_real_error_model_populates_table_and_detail(self):
        self.open()
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(len(self.rows['err-0']), 3)
        self.detail.insert.assert_called_with('1.0', '2026-11-25 12:00:00,000 ERROR Real dialog failure')
        self.assertIn('inte bort enbart', self.summary.set.call_args.args[0])

    def test_selected_resolution_uses_real_fingerprint(self):
        self.open()
        self.buttons['Markera valda som åtgärdade']()
        self.assertEqual(refresh_error_log(self.app.LOG_DIR).error_count, 0)
        self.window.destroy.assert_called_once()
        self.assertIsNone(self.fake._last_error_log_sig)

    def test_small_screen_has_bounded_minimum_and_horizontal_scroll(self):
        self.open()
        self.window.minsize.assert_called_once_with(540, 380)
        self.fit.assert_called_once_with(self.window)
        self.assertIn('xscrollcommand', self.tree.configure.call_args.kwargs)

    def test_resolve_all_preserves_technical_source(self):
        self.open()
        original = self.app.LOG_PATH.read_bytes()
        self.buttons['Markera alla som åtgärdade']()
        self.assertEqual(refresh_error_log(self.app.LOG_DIR).error_count, 0)
        # Logging the action may append, but the original technical records stay.
        self.assertTrue(self.app.LOG_PATH.read_bytes().startswith(original))
