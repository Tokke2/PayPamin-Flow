"""Clock-only scheduling and prefix-only folder reads; no real bank files."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from payment_watch import (payment_pdfs, is_payment_filename, due_slot,
                           latest_slot, next_scan_delay_ms, ReadHistory)
from test_payment_templates import factory
from test_database import load_headless_app


class PaymentWatchTests(unittest.TestCase):
    def test_prefix_extension_and_top_level_regular_files_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            valid=['Transaktioner_2026.pdf','transaktioner (1).PDF','TRANSAKTIONER.pdf']
            for name in valid+['Faktura.pdf','XTransaktioner.pdf','Transaktioner.txt']:
                (root/name).write_bytes(b'not parsed by listing')
            child=root/'sub';child.mkdir();(child/'Transaktioner_nested.pdf').write_bytes(b'')
            (root/'Transaktioner_directory.pdf').mkdir()
            self.assertEqual(set(payment_pdfs(root)),{root/name for name in valid})
            self.assertFalse(is_payment_filename('Faktura.pdf'))
            with self.assertRaises(OSError):payment_pdfs(root/'missing')

    def test_symlinked_files_and_folders_are_not_scanned(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);folder=root/'files';folder.mkdir()
            target=root/'real.pdf';target.write_bytes(b'')
            try:
                (folder/'Transaktioner_link.pdf').symlink_to(target)
                (root/'linked').symlink_to(folder,target_is_directory=True)
            except OSError as exc:self.skipTest(f'Symlink permission unavailable: {exc}')
            self.assertEqual(payment_pdfs(folder),[])
            with self.assertRaises(OSError):payment_pdfs(root/'linked')

    def test_two_daily_slots_and_one_catchup_for_missed_days(self):
        self.assertEqual(latest_slot(datetime(2026,11,25,7,59)),'2026-11-24T20:00')
        self.assertEqual(latest_slot(datetime(2026,11,25,8)),'2026-11-25T08:00')
        self.assertEqual(latest_slot(datetime(2026,11,25,19,59)),'2026-11-25T08:00')
        self.assertEqual(latest_slot(datetime(2026,11,25,20)),'2026-11-25T20:00')
        self.assertIsNone(due_slot('2026-11-25T08:00',datetime(2026,11,25,10)))
        self.assertEqual(due_slot('2026-11-20T08:00',datetime(2026,11,25,21)),'2026-11-25T20:00')
        self.assertIsNone(due_slot('2026-11-25T20:00',datetime(2026,11,25,10)))

    def test_next_delay_honours_local_clock_and_dst(self):
        self.assertEqual(next_scan_delay_ms(datetime(2026,11,25,7,59)),60_000)
        self.assertEqual(next_scan_delay_ms(datetime(2026,11,25,8)),12*3600_000)
        try:zone=ZoneInfo('Europe/Stockholm')
        except ZoneInfoNotFoundError:self.skipTest('System timezone database unavailable')
        self.assertEqual(next_scan_delay_ms(datetime(2026,3,28,20,tzinfo=zone)),11*3600_000)
        self.assertEqual(next_scan_delay_ms(datetime(2026,10,24,20,tzinfo=zone)),13*3600_000)

    def test_read_cache_is_content_and_revision_based_and_company_local(self):
        with tempfile.TemporaryDirectory() as temp:
            one=ReadHistory(factory(Path(temp)/'one.sqlite'))
            two=ReadHistory(factory(Path(temp)/'two.sqlite'))
            self.assertFalse(one.seen('digest','rules'))
            one.mark_read('digest','rules');one.mark_read('digest','rules')
            self.assertTrue(one.seen('digest','rules'))
            self.assertFalse(one.seen('digest','changed-rules'))
            self.assertFalse(two.seen('digest','rules'))


class PaymentWatchAppTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.app=load_headless_app(self.root);self.app.init_db()
        self.addCleanup(self.close_logs)
        self.owner=SimpleNamespace(winfo_children=Mock(return_value=[]),after=Mock(),
                                   read_payment_pdfs=Mock(),_python_addons_ready=True,_run_scheduled_payment_scan=Mock())
        self.folder=self.root/'payments';self.folder.mkdir()
        self.app.set_setting('payment_import_dir',str(self.folder))
        self.app.set_setting('payment_watch_enabled','1')
        self.app.set_setting('payment_last_auto_slot','2026-11-24T20:00')

    def close_logs(self):
        for handler in self.app.logger.handlers[:]:self.app.logger.removeHandler(handler);handler.close()

    def run_at(self,hour):
        with patch('payment_watch.datetime',wraps=datetime) as clock:
            clock.now.return_value=datetime(2026,11,25,hour)
            self.app.ReminderApp._run_scheduled_payment_scan(self.owner)

    def test_only_two_scans_even_with_repeated_clock_checks(self):
        self.run_at(8);self.run_at(9);self.run_at(19)
        self.owner.read_payment_pdfs.assert_called_once_with(folder=True,automatic=True)
        self.run_at(20);self.run_at(23)
        self.assertEqual(self.owner.read_payment_pdfs.call_count,2)
        self.assertEqual(self.app.setting('payment_last_auto_slot'),'2026-11-25T20:00')
        self.assertTrue(all(call.args[0]<=15*60_000 for call in self.owner.after.call_args_list))

    def test_busy_or_handoff_or_disabled_does_not_consume_a_slot(self):
        self.owner._payment_import_running=True;self.run_at(8)
        self.owner._payment_import_running=False
        self.owner._single_instance=SimpleNamespace(owned=False);self.run_at(8)
        self.owner._single_instance=None
        self.app.set_setting('payment_watch_enabled','0');self.run_at(8)
        self.owner.read_payment_pdfs.assert_not_called()
        self.assertEqual(self.app.setting('payment_last_auto_slot'),'2026-11-24T20:00')
        self.app.set_setting('payment_watch_enabled','1');self.run_at(9)
        self.owner.read_payment_pdfs.assert_called_once()

    def test_failed_attempt_does_not_loop_and_remains_retryable_manually(self):
        self.owner.read_payment_pdfs.side_effect=OSError('offline')
        self.run_at(8);self.run_at(9)
        self.owner.read_payment_pdfs.assert_called_once()
        self.assertEqual(self.app.setting('payment_last_auto_slot'),'2026-11-25T08:00')
        self.assertEqual(self.owner.after.call_count,2)

    def test_configuration_is_explicit_and_saved_folder_scan_does_not_reprompt(self):
        with patch.object(self.app.filedialog,'askdirectory',create=True,return_value=str(self.folder)) as choose,patch.object(self.app.messagebox,'showinfo',create=True),patch.object(self.app.messagebox,'showerror',create=True) as error:
            self.assertTrue(self.app.ReminderApp.configure_payment_folder(self.owner))
            self.assertEqual(self.app.setting('payment_import_dir'),str(self.folder.resolve()))
            self.assertEqual(self.app.setting('payment_watch_enabled'),'1')
            self.assertTrue(self.app.setting('payment_last_auto_slot'))
            choose.reset_mock()
            (self.folder/'Other.pdf').write_bytes(b'not a PDF')
            with patch('payment_import.import_payment_pdf') as read:
                self.app.ReminderApp.read_payment_pdfs(self.owner,folder=True)
                read.assert_not_called()
            choose.assert_not_called();error.assert_not_called()
            self.app.ReminderApp.disable_payment_watch(self.owner)
            self.assertEqual(self.app.setting('payment_watch_enabled'),'0')
            self.assertEqual(self.app.setting('payment_import_dir'),str(self.folder.resolve()))

    def test_cancel_or_invoice_folder_choice_preserves_configuration(self):
        old=self.app.setting('payment_import_dir')
        with patch.object(self.app.filedialog,'askdirectory',create=True,return_value=''),patch.object(self.app.messagebox,'showerror',create=True):
            self.assertFalse(self.app.ReminderApp.configure_payment_folder(self.owner))
        self.app.IMPORT_DIR.mkdir(parents=True,exist_ok=True)
        with patch.object(self.app.filedialog,'askdirectory',create=True,return_value=str(self.app.IMPORT_DIR)),patch.object(self.app.messagebox,'showerror',create=True) as error:
            self.assertFalse(self.app.ReminderApp.configure_payment_folder(self.owner))
            error.assert_called_once()
        self.assertEqual(self.app.setting('payment_import_dir'),old)
