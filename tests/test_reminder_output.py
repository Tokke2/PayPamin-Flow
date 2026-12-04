import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from invoice_parser import clean_reminder_subject, extract_reminder_subject, parse_invoice_text
from test_database import load_headless_app


class ReminderSubjectTests(unittest.TestCase):
    def test_two_description_lines_only_not_document_header(self):
        text = ('Exempelbolaget AB\nFakturanummer: 9001\nBeskrivning\n'
                'Avbetalning 3 pa Hummer H2 Limousine\nmed reg. ABC123 enligt avtal.\n'
                'Tredje produktraden\nEO Enligt Ovan Tot\nBetalning sker till Exempelbolaget AB.\n')
        self.assertEqual(extract_reminder_subject(text),
                         'Avbetalning 3 pa Hummer H2 Limousine med reg. ABC123 enligt avtal.')
        # Normal import still preserves more lines; only reminder subject is limited.
        self.assertIn('Tredje produktraden', parse_invoice_text(text)['note'])

    def test_flattened_legacy_footer_is_cut_without_completing_truncated_words(self):
        text = 'Avbetalning 3 pa Hummer H2 Limousine med reg. ABC123 enligt avtal. EO Enligt Ovan Tot Betalning sker till Exempelbolaget AB. Swish 123'
        self.assertEqual(clean_reminder_subject(text),
                         'Avbetalning 3 pa Hummer H2 Limousine med reg. ABC123 enligt avtal.')

    def test_explicit_description_stops_at_payment_instructions(self):
        self.assertEqual(extract_reminder_subject('Avser: Reparation motor\nSwish 123\nAnge fakturanumret'), 'Reparation motor')
        self.assertEqual(clean_reminder_subject('Betalning sker till Exempelbolaget AB. Swish 123'), '')
        self.assertEqual(extract_reminder_subject('Faktura 123\nBankgiro 1234'), '')

    def test_numeric_columns_are_not_description_rows(self):
        text = 'Beskrivning\nArtikel Antal Enhet Pris\nA123 1 st Service 500,00\n1\nst\nExtra arbete\nTredje raden'
        self.assertEqual(extract_reminder_subject(text), 'Service Extra arbete')


class RevealFileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temporary.name)
        self.app = load_headless_app(self.workspace)
        self.addCleanup(self.cleanup)
        self.path = self.workspace / "reminder with ' quote.pdf"
        self.path.write_bytes(b'PDF')

    def cleanup(self):
        for handler in self.app.logger.handlers[:]:
            self.app.logger.removeHandler(handler)
            handler.close()
        self.temporary.cleanup()

    def test_windows_reveals_and_selects_without_shell(self):
        with patch.object(self.app.sys, 'platform', 'win32'), patch.object(self.app.subprocess, 'Popen') as launch:
            self.assertTrue(self.app.reveal_file(self.path))
        self.assertEqual(launch.call_args.args[0], ['explorer.exe', '/select,', str(self.path.resolve())])
        self.assertIn('creationflags', launch.call_args.kwargs)
        self.assertNotIn('shell', launch.call_args.kwargs)

    def test_macos_reveal_uses_finder(self):
        with patch.object(self.app.sys, 'platform', 'darwin'), patch.object(self.app.subprocess, 'Popen') as launch:
            self.assertTrue(self.app.reveal_file(self.path))
        self.assertEqual(launch.call_args.args[0], ['open', '-R', str(self.path.resolve())])

    def test_linux_file_manager_selection_uses_escaped_uri(self):
        with patch.object(self.app.sys, 'platform', 'linux'), patch('shutil.which', return_value='/usr/bin/gdbus'), patch.object(
            self.app.subprocess, 'run',
        ) as call, patch.object(self.app, 'open_path') as fallback:
            self.assertTrue(self.app.reveal_file(self.path))
        self.assertIn("['" + self.path.resolve().as_uri() + "']", call.call_args.args[0])
        self.assertEqual(call.call_args.kwargs['timeout'], 3)
        fallback.assert_not_called()

    def test_linux_unsupported_selection_still_opens_parent(self):
        with patch.object(self.app.sys, 'platform', 'linux'), patch('shutil.which', return_value='/usr/bin/gdbus'), patch.object(
            self.app.subprocess, 'run', side_effect=subprocess.TimeoutExpired('gdbus', 3),
        ), patch.object(self.app, 'open_path') as fallback:
            self.assertFalse(self.app.reveal_file(self.path))
        fallback.assert_called_once_with(self.path.resolve().parent)

    def test_missing_output_is_not_revealed(self):
        self.path.unlink()
        with patch.object(self.app.subprocess, 'Popen') as launch:
            with self.assertRaises(FileNotFoundError):
                self.app.reveal_file(self.path)
        launch.assert_not_called()

    def test_subject_matches_the_correct_invoice_in_a_bundle(self):
        from invoice_parser import InvoiceSection
        row = {'id': 1, 'invoice_no': 'B-2', 'source': str(self.path), 'source_hash': '', 'note': 'Fallback'}
        candidates = [
            (InvoiceSection((0,), 'Avser: Wrong customer description'), {'invoice_no': 'A-1'}, 'a'),
            (InvoiceSection((1,), 'Avser: Correct first line\nCorrect second line\nNever the third'), {'invoice_no': 'B-2'}, 'b'),
        ]
        with patch.object(self.app, 'read_invoice_candidates', return_value=candidates):
            self.assertEqual(self.app.reminder_subject_for_row(row), 'Correct first line Correct second line')

    def test_viewer_failure_does_not_undo_saved_or_revealed_pdf(self):
        self.app.EXPORT_DIR = self.workspace
        self.app.init_db()
        row = {'id': 1, 'invoice_no': '123', 'customer': 'Test', 'amount': 1000, 'paid': 0, 'currency': 'SEK'}
        owner = SimpleNamespace(write_pdf=Mock(side_effect=lambda path, *_args: Path(path).write_bytes(b'valid PDF')))
        with patch.object(self.app, 'reveal_file') as reveal, patch.object(
            self.app, 'open_path', side_effect=OSError('No PDF viewer'),
        ), patch.object(self.app.messagebox, 'showwarning', create=True) as warning:
            result = self.app.ReminderApp.write_letter(owner, row, 'P1', 60.0, reminder_date=date(2026, 11, 25))
        reveal.assert_called_once_with(result)
        self.assertEqual(result.read_bytes(), b'valid PDF')
        warning.assert_called_once()

    def test_saved_output_is_revealed_then_opened_independently(self):
        self.app.EXPORT_DIR = self.workspace
        self.app.init_db()
        row = {'id': 1, 'invoice_no': '123', 'customer': 'Test', 'amount': 1000, 'paid': 0, 'currency': 'SEK'}
        owner = SimpleNamespace(write_pdf=Mock(side_effect=lambda path, *_args: Path(path).write_bytes(b'valid PDF')))
        events = []
        def reveal(path):
            self.assertEqual(Path(path).read_bytes(), b'valid PDF')
            events.append(('reveal', Path(path)))
            raise OSError('No file manager')
        with patch.object(self.app, 'reveal_file', side_effect=reveal), patch.object(
            self.app, 'open_path', side_effect=lambda path: events.append(('open', Path(path))),
        ), patch.object(self.app.messagebox, 'showwarning', create=True) as warning:
            result = self.app.ReminderApp.write_letter(owner, row, 'P1', 60.0,
                                                       reminder_date=date(2026, 11, 25))
        self.assertEqual([event[0] for event in events], ['reveal', 'open'])
        self.assertTrue(result.is_file())
        self.assertEqual(events[0][1], result)
        warning.assert_called_once()
