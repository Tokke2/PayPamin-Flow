"""Local diagnostic clipboard copies must be complete and never auto-uploaded."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from diagnostic_logs import diagnostic_log_text
from i18n import set_language
from test_database import load_headless_app


class DiagnosticLogTextTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        set_language('sv')
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(set_language, 'sv')

    def test_complete_three_logs_are_labelled_and_not_modified(self):
        content = dict(zip(('app.log','activity.log','errors.log'), ('Teknik åäö\nTraceback\n','Kundaktivitet\n','Olöst fel\n')))
        for name,text in content.items():
            (self.root/name).write_bytes(text.encode('utf-8'))
        archive = self.root/'arkiv'
        archive.mkdir()
        (archive/'private.log').write_text('Archived text must not be copied',encoding='utf-8')
        report = diagnostic_log_text(self.root,version='test-version',commit='test-commit')
        for name,text in content.items():
            self.assertIn(name,report)
            self.assertIn(text,report)
            self.assertEqual((self.root/name).read_text(encoding='utf-8'),text)
        self.assertIn('test-version',report)
        self.assertIn('test-commit',report)
        self.assertNotIn('Archived text must not be copied',report)
        self.assertIn('kunduppgifter',report)

    def test_missing_files_are_explicitly_marked_and_no_files_created(self):
        report=diagnostic_log_text(self.root,version='test')
        self.assertEqual(report.count('(Loggfilen har inte skapats ännu.)'),3)
        self.assertEqual(list(self.root.iterdir()),[])

    def test_windows_line_endings_are_copied_without_losing_log_text(self):
        content='First line\r\nSecond line åäö\r\n'
        (self.root/'app.log').write_bytes(content.encode('utf-8'))
        self.assertIn(content,diagnostic_log_text(self.root,version='test'))

    def test_large_log_is_not_truncated(self):
        content='BEGIN\n'+'diagnostic line å\n'*100_000+'END\n'
        (self.root/'app.log').write_bytes(content.encode('utf-8'))
        self.assertIn(content,diagnostic_log_text(self.root,version='test'))

    def test_invalid_utf8_has_an_explicit_notice_not_a_silent_loss(self):
        (self.root/'app.log').write_bytes(b'first\xfflast')
        report=diagnostic_log_text(self.root,version='test')
        self.assertIn('Ogiltiga UTF-8',report)
        self.assertIn('first\ufffdlast',report)

    def test_read_failure_is_not_reported_as_a_complete_copy(self):
        with patch.object(Path,'read_bytes',side_effect=PermissionError('unreadable')):
            with self.assertRaises(PermissionError):
                diagnostic_log_text(self.root,version='test')

    def test_english_report_translates_scope_and_privacy_warning(self):
        set_language('en')
        report=diagnostic_log_text(self.root,version='test')
        self.assertIn('Archived logs are not included',report)
        self.assertIn('customer information',report)
        self.assertIn('has not been created',report)


class CopyAllLogsTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory()
        self.root=Path(self.temporary.name)
        self.app=load_headless_app(self.root)
        self.app.LOG_DIR=self.root/'logs'
        self.app.LOG_DIR.mkdir()
        self.owner=SimpleNamespace(clipboard_clear=Mock(),clipboard_append=Mock())
        self.refresh=patch.object(self.app,'refresh_error_log').start()
        self.info=patch.object(self.app.messagebox,'showinfo',create=True).start()
        self.error=patch.object(self.app.messagebox,'showerror',create=True).start()
        self.activity=patch.object(self.app,'log_activity').start()
        self.addCleanup(patch.stopall)
        def cleanup():
            for handler in self.app.logger.handlers[:]:
                self.app.logger.removeHandler(handler)
                handler.close()
            self.temporary.cleanup()
        self.addCleanup(cleanup)

    def test_copies_all_logs_and_only_logs_character_count_not_their_content(self):
        for name in ('app.log','activity.log','errors.log'):
            (self.app.LOG_DIR/name).write_text('PRIVATE '+name,encoding='utf-8')
        self.assertTrue(self.app.ReminderApp.copy_all_logs(self.owner))
        self.refresh.assert_called_once_with(self.app.LOG_DIR)
        self.owner.clipboard_clear.assert_called_once()
        text=self.owner.clipboard_append.call_args.args[0]
        for name in ('app.log','activity.log','errors.log'):
            self.assertIn('PRIVATE '+name,text)
        self.assertNotIn('PRIVATE',str(self.activity.call_args))
        self.info.assert_called_once()
        self.error.assert_not_called()

    def test_read_failure_does_not_clear_the_clipboard(self):
        with patch.object(self.app,'diagnostic_log_text',side_effect=PermissionError('unreadable')):
            self.assertFalse(self.app.ReminderApp.copy_all_logs(self.owner))
        self.owner.clipboard_clear.assert_not_called()
        self.owner.clipboard_append.assert_not_called()
        self.info.assert_not_called()
        self.error.assert_called_once()
        self.activity.assert_not_called()

    def test_clipboard_failure_shows_error_instead_of_success(self):
        self.owner.clipboard_append.side_effect=RuntimeError('clipboard unavailable')
        self.assertFalse(self.app.ReminderApp.copy_all_logs(self.owner))
        self.error.assert_called_once()
        self.info.assert_not_called()
        self.activity.assert_not_called()

    def test_error_refresh_failure_does_not_copy_stale_error_text(self):
        self.refresh.side_effect=OSError('errors busy')
        self.assertFalse(self.app.ReminderApp.copy_all_logs(self.owner))
        self.owner.clipboard_clear.assert_not_called()
        self.error.assert_called_once()


if __name__=='__main__':
    unittest.main()
