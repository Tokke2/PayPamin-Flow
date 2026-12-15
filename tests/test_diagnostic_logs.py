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
        self.assertIn('Older ordinary log history and archived resolved errors are not included',report)
        self.assertIn('customer information',report)
        self.assertIn('has not been created',report)

    def test_only_today_records_are_copied_from_a_mixed_file_with_full_tracebacks(self):
        from datetime import date
        text=('2026-11-24 23:59:59,000 ERROR OLD_ORDINARY\nold trace\n'
              '2026-11-25 00:00:01,000 ERROR TODAY_ERROR\nTraceback\n  frame details\n'
              '2026-11-25 12:00:00,000 INFO TODAY_INFO\n'
              '2026-11-26 00:00:00,000 INFO FUTURE_RECORD\n')
        (self.root/'app.log').write_bytes(text.encode('utf-8'))
        report=diagnostic_log_text(self.root,version='test',today=date(2026,11,25))
        self.assertNotIn('OLD_ORDINARY',report)
        self.assertNotIn('old trace',report)
        self.assertNotIn('FUTURE_RECORD',report)
        self.assertIn('TODAY_ERROR\nTraceback\n  frame details\n',report)
        self.assertIn('TODAY_INFO',report)
        self.assertEqual((self.root/'app.log').read_bytes(),text.encode('utf-8'))

    def test_today_rotations_in_root_and_today_archive_are_included_but_resolved_archive_is_not(self):
        from datetime import date
        day=date(2026,11,25)
        archive=self.root/'arkiv'/day.isoformat()
        archive.mkdir(parents=True)
        for path,token in ((self.root/'app.log.1','ROOT_ROTATION'),(archive/'activity.log.2','ARCHIVED_TODAY_ROTATION'),(archive/'legacy-2-app.log.1','COLLISION_TODAY')):
            path.write_bytes(f'2026-11-25 08:00:00,000 INFO {token}\n'.encode('utf-8'))
        (archive/'app.log.3').write_bytes(b'2026-11-24 12:00:00,000 INFO OLD_IN_TODAY_FOLDER\n')
        resolved=self.root/'arkiv'/'resolved'/day.isoformat()
        resolved.mkdir(parents=True)
        (resolved/'errors.log').write_bytes(b'SECRET_RESOLVED_ARCHIVE')
        older=self.root/'arkiv'/'2026-11-24';older.mkdir()
        (older/'app.log').write_bytes(b'OLD_ARCHIVE')
        report=diagnostic_log_text(self.root,version='test',today=day)
        for token in ('ROOT_ROTATION','ARCHIVED_TODAY_ROTATION','COLLISION_TODAY'):
            self.assertIn(token,report)
        for token in ('OLD_IN_TODAY_FOLDER','SECRET_RESOLVED_ARCHIVE','OLD_ARCHIVE'):
            self.assertNotIn(token,report)

    def test_older_unresolved_errors_are_kept_even_when_ordinary_old_history_is_excluded(self):
        from datetime import date
        from error_log import refresh_error_log
        (self.root/'app.log').write_bytes(b'2026-11-24 10:00:00,000 ERROR STILL_UNRESOLVED\nfull old traceback\n2026-11-24 11:00:00,000 INFO OLD_SUCCESS\n')
        refresh_error_log(self.root)
        report=diagnostic_log_text(self.root,version='test',today=date(2026,11,25))
        self.assertIn('STILL_UNRESOLVED',report)
        self.assertIn('full old traceback',report)
        self.assertNotIn('OLD_SUCCESS',report)
        self.assertEqual(report.count('STILL_UNRESOLVED'),1)

    def test_resolved_older_error_is_not_in_the_copied_unresolved_section(self):
        from datetime import date
        from error_log import refresh_error_log,resolve_errors
        (self.root/'app.log').write_bytes(b'2026-11-24 10:00:00,000 ERROR OLD_RESOLVED_INCIDENT\n')
        refresh_error_log(self.root);resolve_errors(self.root);refresh_error_log(self.root)
        report=diagnostic_log_text(self.root,version='test',today=date(2026,11,25))
        self.assertNotIn('OLD_RESOLVED_INCIDENT',report)

    def test_legacy_unstamped_text_uses_local_file_date(self):
        import os
        from datetime import date,datetime
        path=self.root/'app.log'
        path.write_bytes(b'LEGACY_OLD_CONTENT')
        stamp=datetime(2026,11,24,12).timestamp()
        os.utime(path,(stamp,stamp))
        report=diagnostic_log_text(self.root,version='test',today=date(2026,11,25))
        self.assertNotIn('LEGACY_OLD_CONTENT',report)

    def test_offset_timestamps_are_filtered_by_the_local_calendar_day(self):
        from datetime import date,datetime,timezone
        local=datetime(2026,11,25,0,5).astimezone()
        stamp=local.astimezone(timezone.utc).isoformat()
        (self.root/'app.log').write_bytes(f'[{stamp}]\nLOCAL_TODAY_STARTUP\n'.encode('utf-8'))
        report=diagnostic_log_text(self.root,version='test',today=date(2026,11,25))
        self.assertIn('LOCAL_TODAY_STARTUP',report)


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
