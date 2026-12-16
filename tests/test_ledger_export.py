"""Tests for exporting the customer ledger (reskontra) with reminder counts and dates."""
from __future__ import annotations

import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fitz

import ledger_export
from i18n import set_language
from test_database import load_headless_app


def read_csv_rows(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.reader(handle, delimiter=";"))


class LedgerExportUnitTests(unittest.TestCase):
    def tearDown(self):
        set_language("sv")

    def test_reminder_count_and_latest_reminder_date_handle_zero_one_and_two_reminders(self):
        unreminded = {"sent_count": 0, "p1_date": "", "p2_date": "", "p1_sent_date": "", "p2_sent_date": ""}
        self.assertEqual(ledger_export.reminder_count_for(unreminded), 0)
        self.assertEqual(ledger_export.latest_reminder_date_for(unreminded), "")

        one = {"sent_count": 1, "p1_date": "2026-11-05", "p1_sent_date": "2026-11-06 09:15:00", "p2_date": ""}
        self.assertEqual(ledger_export.reminder_count_for(one), 1)
        self.assertEqual(ledger_export.latest_reminder_date_for(one), "2026-11-06")

        two = {
            "sent_count": 2,
            "p1_date": "2026-11-05",
            "p1_sent_date": "2026-11-05 10:00:00",
            "p2_date": "2026-11-16",
            "p2_sent_date": "",
        }
        self.assertEqual(ledger_export.reminder_count_for(two), 2)
        self.assertEqual(ledger_export.latest_reminder_date_for(two), "2026-11-16")

    def test_suggested_names_reflect_scope_date_and_format(self):
        day = date(2026, 11, 25)
        self.assertEqual(ledger_export.suggested_name(day, "all", ".csv"), "reskontra-2026-11-25.csv")
        self.assertEqual(ledger_export.suggested_name(day, "open", ".pdf"), "reskontra-oppen-2026-11-25.pdf")
        self.assertEqual(ledger_export.suggested_name(day, "reminded", ".csv"), "reskontra-paminnelser-2026-11-25.csv")

    def test_days_overdue_use_calendar_days_and_only_open_balances(self):
        day = date(2026, 11, 25)
        for due, amount, paid, expected in (
            ('2026-11-20',100,0,5), ('2026-11-20',100,50,5),
            ('2026-11-25',100,0,0), ('2026-11-26',100,0,0),
            ('2026-11-20',100,100,''), ('bad',100,0,''), ('',100,0,''),
        ):
            with self.subTest(due=due,paid=paid):
                self.assertEqual(ledger_export.overdue_days_for(
                    dict(due_date=due,amount=amount,paid=paid),day),expected)
        self.assertEqual(ledger_export.cell('overdue_days',''),'')
        self.assertEqual(ledger_export.cell('overdue_days',0),'0')

    def test_pdf_headers_and_cells_fit_landscape_page_across_multiple_pages(self):
        for language, sent_label, age_label in (('sv','P1 skickad','Dagar förfallen'),
                                                ('en','P1 sent','Days overdue')):
            set_language(language)
            record = dict(invoice_no='PRINT-1',customer='Test & Company',due_date='2026-11-20',
                          amount=100,paid=0,balance=100,currency='SEK',reminder_count=2,
                          p1_date='2026-11-21',p1_sent_date='2026-11-23T12:00:00',
                          p2_date='2026-11-24',p2_sent_date='',payment_status='Open')
            with tempfile.TemporaryDirectory() as tmp:
                path=Path(tmp)/'print.pdf'
                ledger_export.write_pdf(path,[dict(record,invoice_no=f'PRINT-{i}') for i in range(90)],
                                        export_date=date(2026,11,25))
                with fitz.open(path) as pdf:
                    self.assertGreater(len(pdf),1)
                    for page in pdf:
                        self.assertGreater(page.rect.width,page.rect.height)
                        text=' '.join(page.get_text().split())
                        self.assertIn(sent_label,text)
                        self.assertIn(age_label,text)
                        for word in page.get_text('words'):
                            self.assertGreaterEqual(word[0],20)
                            self.assertLessEqual(word[2],page.rect.width-20)
                text=' '.join(text.split())
                self.assertIn('2026-11-23',text)

    def test_overdue_pdf_rows_are_red_and_bold_in_every_cell(self):
        rows = []
        cases = (
            ('OVERDUE', '2026-11-20', 0, True),
            ('PARTIAL', '2026-11-20', 50, True),
            ('PAID', '2026-11-20', 100, False),
            ('TODAY', '2026-11-25', 0, False),
            ('FUTURE', '2026-11-26', 0, False),
            ('INVALID', 'bad', 0, False),
        )
        for name, due, paid, _red in cases:
            rows.append(dict(invoice_no=name,customer=name,amount=100,paid=paid,
                             balance=100-paid,currency='SEK',due_date=due,
                             overdue_days=999, p1_sent_date='2026-11-21',p2_sent_date='2026-11-22'))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'red.pdf'
            ledger_export.write_pdf(path,rows,export_date=date(2026,11,25))
            with fitz.open(path) as pdf:
                page=pdf[0]
                self.assertNotIn('999',page.get_text())
                spans=[span for block in page.get_text('dict')['blocks'] if 'lines' in block
                       for line in block['lines'] for span in line['spans']]
                for name, due, paid, red in cases:
                    label=next(span for span in spans if span['text']==name)
                    row_spans=[span for span in spans if abs(span['bbox'][1]-label['bbox'][1])<1]
                    self.assertGreaterEqual(len(row_spans),8)
                    for span in row_spans:
                        self.assertEqual('Bold' in span['font'],red,span)
                        self.assertEqual(span['color']==0x991B1B,red,span)
                    backgrounds=[draw for draw in page.get_drawings()
                                 if draw.get('fill') and draw['rect'].contains(fitz.Point(label['bbox'][0],label['bbox'][1]))]
                    if red:
                        self.assertTrue(any(all(abs(a-b)<0.005 for a,b in zip(draw['fill'],(251/255,228/255,228/255))) for draw in backgrounds))

    def test_red_bold_rows_survive_pdf_page_breaks_and_english(self):
        set_language('en')
        row=dict(customer='Overdue Customer',amount=100,paid=0,balance=100,currency='SEK',due_date='2026-11-20')
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'pages.pdf'
            ledger_export.write_pdf(path,[dict(row,invoice_no=f'RED-{i}') for i in range(100)],export_date=date(2026,11,25))
            with fitz.open(path) as pdf:
                self.assertGreater(len(pdf),1)
                for page in pdf:
                    self.assertIn('P1 sent',' '.join(page.get_text().split()))
                    spans=[span for block in page.get_text('dict')['blocks'] if 'lines' in block
                           for line in block['lines'] for span in line['spans'] if span['text'].startswith('RED-')]
                    self.assertTrue(spans)
                    self.assertTrue(all('Bold' in span['font'] and span['color']==0x991B1B for span in spans))

    def test_failed_pdf_render_preserves_old_report_and_cleans_temp(self):
        from reportlab.platypus import SimpleDocTemplate
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/'report.pdf'
            target.write_bytes(b'previous report')
            def fail(document,*args,**kwargs):
                Path(document.filename).write_bytes(b'partial PDF')
                raise ValueError('render failed')
            with patch.object(SimpleDocTemplate,'build',new=fail):
                with self.assertRaisesRegex(ValueError,'render failed'):
                    ledger_export.write_pdf(target,[dict(invoice_no='1',amount=100,paid=0)])
            self.assertEqual(target.read_bytes(),b'previous report')
            self.assertEqual(list(Path(tmp).glob('.paypamin-ledger-*')),[])

    def test_failed_csv_write_preserves_old_report_and_cleans_temp(self):
        def lines(*args,**kwargs):
            yield ['header']
            raise OSError('disk error')
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/'report.csv'
            target.write_bytes(b'previous CSV')
            with patch.object(ledger_export,'rows_for',side_effect=lines):
                with self.assertRaises(OSError):
                    ledger_export.write_csv(target,[{}])
            self.assertEqual(target.read_bytes(),b'previous CSV')
            self.assertEqual(list(Path(tmp).glob('.paypamin-ledger-*')),[])

    def test_failed_atomic_replace_keeps_report_and_releases_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/'report.csv'
            target.write_bytes(b'previous CSV')
            with patch.object(ledger_export.os,'replace',side_effect=PermissionError('file in use')):
                with self.assertRaises(PermissionError):
                    ledger_export.write_csv(target,[dict(invoice_no='2')])
            self.assertEqual(target.read_bytes(),b'previous CSV')
            self.assertEqual(list(Path(tmp).glob('.paypamin-ledger-*')),[])

    def test_symlink_export_target_is_rejected_without_touching_referenced_file(self):
        import os
        if os.name == 'nt':
            self.skipTest('Creating symlinks requires Windows developer mode or privileges')
        with tempfile.TemporaryDirectory() as tmp:
            original=Path(tmp)/'original.csv'
            original.write_bytes(b'keep this file')
            target=Path(tmp)/'report.csv'
            target.symlink_to(original)
            with self.assertRaises(OSError):
                ledger_export.write_csv(target,[dict(invoice_no='2')])
            self.assertTrue(target.is_symlink())
            self.assertEqual(original.read_bytes(),b'keep this file')
            self.assertEqual(list(Path(tmp).glob('.paypamin-ledger-*')),[])

    def test_report_fsync_uses_a_writable_descriptor_on_all_platforms(self):
        import os
        real_fsync=os.fsync
        def require_writable(descriptor):
            # A zero-byte write checks descriptor access without changing bytes.
            os.write(descriptor,b'')
            real_fsync(descriptor)
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in ('.pdf','.csv'):
                with self.subTest(suffix=suffix), patch.object(ledger_export.os,'fsync',side_effect=require_writable) as sync:
                    target=Path(tmp)/('report'+suffix)
                    self.assertEqual(ledger_export.write(target,[dict(invoice_no='2')]),1)
                    sync.assert_called_once()
                    self.assertGreater(target.stat().st_size,0)

    def test_complete_export_replaces_previous_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/'report.csv'
            target.write_bytes(b'previous CSV')
            self.assertEqual(ledger_export.write_csv(target,[dict(invoice_no='2')]),1)
            self.assertNotEqual(target.read_bytes(),b'previous CSV')
            self.assertEqual(list(Path(tmp).glob('.paypamin-ledger-*')),[])


class LedgerExportCommandTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temporary.name)
        self.app = load_headless_app(self.workspace)
        self.app.DB_PATH = self.workspace / "ledger-export.sqlite3"
        self.app.EXPORT_DIR = self.workspace / "export"
        self.app.init_db()

        def cleanup():
            set_language("sv")
            for handler in self.app.logger.handlers[:]:
                self.app.logger.removeHandler(handler)
                handler.close()
            self.temporary.cleanup()

        self.addCleanup(cleanup)
        self.owner = SimpleNamespace(
            current_filter_key="current",
            invoice_search_var=SimpleNamespace(get=lambda: ""),
            invoice_sort_column="due_date",
            invoice_sort_reverse=False,
        )
        self.owner.ledger_export_records = lambda scope="all": self.app.ReminderApp.ledger_export_records(self.owner, scope)

        self._seed_invoices()

    def _seed_invoices(self):
        # 1) Unpaid invoice with 2 reminders (P1 + P2)
        self.assertIsNone(self.app.save_invoice_record({
            "customer": "Nordisk Transport AB",
            "invoice_no": "7001",
            "invoice_date": "2026-10-01",
            "due_date": "2026-10-31",
            "template_vendor": "",
            "amount": 2500.0,
            "currency": "SEK",
            "paid": 500.0,
            "email": "ekonomi@nordisk.test",
            "source": "",
            "source_hash": "h-7001",
            "note": "Frakt oktober",
            "reviewed": 1,
        }))
        # 2) Paid invoice with 1 reminder (P1) and payment date
        self.assertIsNone(self.app.save_invoice_record({
            "customer": "Svensk Glas & Metall AB",
            "invoice_no": "7002",
            "invoice_date": "2026-10-05",
            "due_date": "2026-11-04",
            "template_vendor": "",
            "amount": 1800.0,
            "currency": "SEK",
            "paid": 1800.0,
            "email": "",
            "source": "",
            "source_hash": "h-7002",
            "note": "Glasreparation",
            "reviewed": 1,
        }))
        # 3) Unpaid invoice with 0 reminders
        self.assertIsNone(self.app.save_invoice_record({
            "customer": "Kund Utan Påminnelse AB",
            "invoice_no": "7003",
            "invoice_date": "2026-11-10",
            "due_date": "2026-12-10",
            "template_vendor": "",
            "amount": 950.0,
            "currency": "SEK",
            "paid": 0.0,
            "email": "",
            "source": "",
            "source_hash": "h-7003",
            "note": "",
            "reviewed": 1,
        }))
        with self.app.connect() as db:
            db.execute(
                """UPDATE invoices
                   SET p1_date='2026-11-05', p1_sent_date='2026-11-05 11:20:00',
                       p2_date='2026-11-16', p2_sent_date='2026-11-17 08:30:00',
                       sent_count=2, ledger_last_seen='2026-11-25'
                   WHERE invoice_no='7001'"""
            )
            db.execute(
                """UPDATE invoices
                   SET p1_date='2026-11-08', p1_sent_date='2026-11-08 14:00:00',
                       sent_count=1, paid_marked_at='2026-11-20T15:00:00',
                       paid_marked_source='ledger', ledger_last_seen='2026-11-15'
                   WHERE invoice_no='7002'"""
            )

    def test_csv_export_includes_all_ledger_invoices_reminder_counts_and_dates(self):
        target = self.workspace / "export" / "reskontra-hela.csv"
        with (
            patch.object(self.app, "log_activity", create=True),
            patch.object(self.app.messagebox, "showinfo", create=True) as info,
        ):
            result = self.app.ReminderApp.export_ledger(self.owner, scope="all", target_path=target)

        self.assertEqual(result, target)
        rows = read_csv_rows(target)
        headers = rows[0]
        self.assertIn("Antal påminnelser", headers)
        self.assertIn("P1-datum", headers)
        self.assertIn("P2-datum", headers)
        self.assertIn("Senaste påminnelsedatum", headers)
        self.assertIn("Betaldatum", headers)
        self.assertIn("Reskontradatum", headers)

        idx = {name: i for i, name in enumerate(headers)}
        by_no = {row[idx["Fakturanr"]]: row for row in rows[1:]}
        self.assertEqual(set(by_no), {"7001", "7002", "7003"})

        self.assertEqual(by_no["7001"][idx["Antal påminnelser"]], "2")
        self.assertEqual(by_no["7001"][idx["P1-datum"]], "2026-11-05")
        self.assertEqual(by_no["7001"][idx["P2-datum"]], "2026-11-16")
        self.assertEqual(by_no["7001"][idx["Senaste påminnelsedatum"]], "2026-11-17")
        self.assertEqual(by_no["7001"][idx["Betalstatus"]], "Delbetald")
        self.assertEqual(by_no["7001"][idx["Saldo"]], "2000,00")

        self.assertEqual(by_no["7002"][idx["Antal påminnelser"]], "1")
        self.assertEqual(by_no["7002"][idx["Betaldatum"]], "2026-11-20")
        self.assertEqual(by_no["7002"][idx["Betalstatus"]], "Betald")

        self.assertEqual(by_no["7003"][idx["Antal påminnelser"]], "0")
        self.assertEqual(by_no["7003"][idx["Senaste påminnelsedatum"]], "")
        self.assertEqual(by_no["7003"][idx["Betalstatus"]], "Obetald")

        summary_msg = info.call_args.args[1]
        self.assertIn("Påminda fakturor: 2", summary_msg)
        self.assertIn("Totalt antal påminnelser: 3", summary_msg)

    def test_open_and_reminded_scopes_filter_correctly(self):
        open_csv = self.workspace / "open.csv"
        reminded_csv = self.workspace / "reminded.csv"
        with (
            patch.object(self.app, "log_activity", create=True),
            patch.object(self.app.messagebox, "showinfo", create=True),
        ):
            self.app.ReminderApp.export_ledger(self.owner, scope="open", target_path=open_csv)
            self.app.ReminderApp.export_ledger(self.owner, scope="reminded", target_path=reminded_csv)

        open_nos = [row[0] for row in read_csv_rows(open_csv)[1:]]
        reminded_nos = [row[0] for row in read_csv_rows(reminded_csv)[1:]]
        self.assertEqual(open_nos, ["7001", "7003"])
        self.assertEqual(reminded_nos, ["7001", "7002"])

    def test_printable_export_uses_active_company_logo_not_another_profile(self):
        import company_logo
        from test_company_logo import SVG
        source=self.workspace/'logo.svg';source.write_bytes(SVG)
        company_logo.set_logo(self.app.SVG_DIR,source)
        self.app.COMPANY_REGISTRY.rename(self.app.CURRENT_COMPANY.id,'Example Active')
        other=self.app.COMPANY_REGISTRY.create('Example Other')
        source.write_bytes(SVG.replace(b'#ff00ff',b'#00ffff'))
        company_logo.set_logo(self.app.COMPANY_REGISTRY.paths(other.id,self.app.APP_FOLDER).svg_dir,source)
        target=self.workspace/'branded.pdf'
        with patch.object(self.app,'open_path'),patch.object(self.app.messagebox,'showinfo',create=True):
            result=self.app.ReminderApp.export_ledger(self.owner,scope='all',target_path=target,print_report=True)
        self.assertEqual(result,target)
        with fitz.open(target) as pdf:
            self.assertIn('Example Active',pdf[0].get_text())
            self.assertNotIn('Example Other',pdf[0].get_text())
            fills=[drawing.get('fill') for drawing in pdf[0].get_drawings()]
            self.assertIn((1.0,0.0,1.0),fills)
            self.assertNotIn((0.0,1.0,1.0),fills)

    def test_pdf_export_writes_readable_landscape_ledger_report_with_reminders_and_dates(self):
        pdf_target = self.workspace / "export" / "reskontra.pdf"
        with (
            patch.object(self.app, "open_path") as opened,
            patch.object(self.app, "log_activity", create=True),
            patch.object(self.app.messagebox, "showinfo", create=True),
        ):
            result = self.app.ReminderApp.export_ledger(self.owner, scope="all", target_path=pdf_target)

        self.assertEqual(result, pdf_target)
        self.assertTrue(pdf_target.is_file())
        with fitz.open(pdf_target) as doc:
            text = "\n".join(page.get_text() for page in doc)
        self.assertIn("Kundreskontra", text)
        self.assertIn("Totalt antal påminnelser: 3", text)
        self.assertIn("7001", text)
        self.assertIn("2026-11-17", text)
        self.assertNotIn("2026-11-16", text)
        self.assertIn("Fakturabelopp", text)
        self.assertIn("Kvar att betala", ' '.join(text.split()))
        opened.assert_called_once_with(pdf_target)
        self.assertIn("7002", text)
        self.assertIn("2026-11-08", text)

    def test_english_ui_translates_ledger_export_headers_and_statuses(self):
        set_language("en")
        target = self.workspace / "ledger-en.csv"
        ask = Mock(return_value=str(target))
        with (
            patch.object(self.app, "filedialog", SimpleNamespace(asksaveasfilename=ask)),
            patch.object(self.app, "log_activity", create=True),
            patch.object(self.app.messagebox, "showinfo", create=True),
        ):
            self.app.ReminderApp.export_ledger(self.owner, scope="all")
        rows = read_csv_rows(target)
        self.assertIn("Reminder count", rows[0])
        self.assertIn("Latest reminder date", rows[0])
        self.assertIn("Payment date", rows[0])

    def test_standard_export_defaults_to_pdf_and_opens_after_creation(self):
        target=self.workspace/'default.pdf'
        ask=Mock(return_value=str(target))
        def check_saved(path):
            self.assertTrue(path.is_file())
            with fitz.open(path) as pdf:
                self.assertGreater(len(pdf),0)
        with patch.object(self.app,'filedialog',SimpleNamespace(asksaveasfilename=ask)), \
             patch.object(self.app,'open_path',side_effect=check_saved) as opened, \
             patch.object(self.app.messagebox,'showinfo',create=True):
            self.assertEqual(self.app.ReminderApp.export_ledger(self.owner,scope='all'),target)
        self.assertEqual(ask.call_args.kwargs['defaultextension'],'.pdf')
        self.assertTrue(ask.call_args.kwargs['initialfile'].endswith('.pdf'))
        self.assertEqual(ask.call_args.kwargs['filetypes'][0][1],'*.pdf')
        opened.assert_called_once_with(target)

    def test_print_command_defaults_to_pdf_and_opens_saved_report(self):
        target=self.workspace/'print.pdf'
        ask=Mock(return_value=str(target))
        with patch.object(self.app,'filedialog',SimpleNamespace(asksaveasfilename=ask)), \
             patch.object(self.app,'open_path') as opened, \
             patch.object(self.app.messagebox,'showinfo',create=True):
            result=self.app.ReminderApp.export_ledger(self.owner,scope='open',print_report=True)
        self.assertEqual(result,target)
        opened.assert_called_once_with(target)
        self.assertEqual(ask.call_args.kwargs['defaultextension'],'.pdf')
        with fitz.open(target) as pdf:
            text=' '.join(page.get_text() for page in pdf)
        self.assertIn('P1 skickad',' '.join(text.split()))
        self.assertIn('2026-11-17',text)  # P2 sent, not P2 creation date.

    def test_created_or_drafted_reminder_never_invents_a_sent_date(self):
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET p1_sent_date='',p1_draft_date='2026-11-06',p2_sent_date='' WHERE invoice_no='7001'")
        records=self.owner.ledger_export_records('all')
        row=next(item for item in records if item['invoice_no']=='7001')
        self.assertEqual(row['p1_sent_date'],'')
        self.assertEqual(row['p2_sent_date'],'')
        self.assertEqual(row['p1_date'],'2026-11-05')
        self.assertEqual(row['overdue_days'],max(0,(date.today()-date(2026,10,31)).days))
        paid=next(item for item in records if item['invoice_no']=='7002')
        self.assertEqual(paid['overdue_days'],'')
        csv_path=self.workspace/'age.csv'
        ledger_export.write_csv(csv_path,records,columns=[(k,self.app._(v)) for k,v in ledger_export.COLUMNS])
        data=read_csv_rows(csv_path)
        age=data[0].index('Dagar förfallen')
        self.assertEqual(data[2][age],'')

    def test_render_error_is_reported_and_no_viewer_is_opened(self):
        target=self.workspace/'failed.pdf'
        with patch.object(self.app.ledger_export,'write',side_effect=ValueError('render failed')), \
             patch.object(self.app,'open_path') as opened, \
             patch.object(self.app.messagebox,'showerror',create=True) as error:
            self.assertIsNone(self.app.ReminderApp.export_ledger(self.owner,scope='all',target_path=target))
        opened.assert_not_called()
        error.assert_called_once()

    def test_open_failure_preserves_printable_pdf_and_reports_problem(self):
        target=self.workspace/'saved.pdf'
        with patch.object(self.app,'open_path',side_effect=OSError('viewer missing')), \
             patch.object(self.app.messagebox,'showinfo',create=True), \
             patch.object(self.app.messagebox,'showwarning',create=True) as warning:
            result=self.app.ReminderApp.export_ledger(self.owner,scope='all',target_path=target,print_report=True)
        self.assertEqual(result,target)
        self.assertTrue(target.is_file())
        warning.assert_called_once()

    def test_print_cancel_never_opens_viewer_or_changes_invoices(self):
        with self.app.connect() as db:
            before=[tuple(row) for row in db.execute('SELECT * FROM invoices ORDER BY id')]
        with patch.object(self.app,'filedialog',SimpleNamespace(asksaveasfilename=lambda **kw:'')), \
             patch.object(self.app,'open_path') as opened:
            self.assertIsNone(self.app.ReminderApp.export_ledger(self.owner,scope='all',print_report=True))
        opened.assert_not_called()
        with self.app.connect() as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT * FROM invoices ORDER BY id')],before)


if __name__ == "__main__":
    unittest.main()
