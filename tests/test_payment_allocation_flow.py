"""Headless app flow: a recognized PDF still needs explicit allocation."""
import copy
from contextlib import ExitStack
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from payment_import import import_payment_pdf as read_real_payment_pdf
from payment_matching import PaymentMatcher,invoice_state
from payment_templates import TemplateStore
from payment_watch import ReadHistory
from test_database import load_headless_app
from test_payment_matching import bank_row


class PaymentAllocationFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.app=load_headless_app(self.root);self.app.init_db()
        self.addCleanup(self.cleanup)
        self.row=bank_row()
        self.path=self.root/'Transaktioner_example.pdf';self.path.write_bytes(b'synthetic intake mock')
        with self.app.connect() as db:
            db.execute("INSERT INTO invoices(customer,invoice_no,due_date,amount,currency,paid,created) VALUES('Example Customer','6585','2026-11-01',1250,'SEK',0,'2026-11-01')")
        self.owner=SimpleNamespace(winfo_children=lambda:[],_single_instance=None,_new_toplevel=Mock(return_value=Mock()),
                                   _prepare_modal_toplevel=Mock(),state=lambda:'normal',refresh=Mock())
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        for name in ('Frame','Label','Button'):
            self.stack.enter_context(patch.object(self.app.ttk,name,create=True))
        self.stack.enter_context(patch.object(self.app,'ScrollableForm'))
        self.error=self.stack.enter_context(patch.object(self.app.messagebox,'showerror',create=True))
        self.read=self.stack.enter_context(patch('payment_import.import_payment_pdf',return_value=[self.row]))
        self.dialog=self.stack.enter_context(patch.object(self.app.ReminderApp,'review_payment_match',return_value=None))

    def cleanup(self):
        for handler in self.app.logger.handlers[:]:self.app.logger.removeHandler(handler);handler.close()
        self.temp.cleanup()

    def scan(self,automatic=False):
        self.app.ReminderApp.read_payment_pdfs(self.owner,paths=[self.path],automatic=automatic)
        self.assertFalse(self.owner._payment_import_running)
        self.error.assert_not_called()

    def paid(self):
        with self.app.connect() as db:return db.execute('SELECT paid FROM invoices').fetchone()[0]

    def test_ignore_whole_file_stops_remaining_records_and_rescans_until_restored(self):
        from payment_file_rules import FileRuleStore
        other=copy.deepcopy(self.row);other['record']=1
        self.read.return_value=[self.row,other]
        self.dialog.return_value=dict(ignored_file=True,ignore_rule=None)
        self.scan();self.assertEqual(self.paid(),0)
        self.assertEqual(self.dialog.call_count,1)
        self.read.reset_mock();self.scan();self.scan(automatic=True)
        self.read.assert_not_called();self.assertEqual(self.dialog.call_count,1)
        FileRuleStore(self.app.connect).restore('file',self.app.file_sha256(self.path))
        self.dialog.return_value=None
        self.scan();self.assertEqual(self.dialog.call_count,3)
        self.assertEqual(self.paid(),0)

    def test_matching_file_rule_ignores_before_extracting_payments(self):
        from payment_file_rules import FileRuleStore,make_rule
        from test_payment_suggestions import payment_doc
        from test_payment_templates import rectangle
        self.path.unlink()
        with payment_doc() as doc:
            rule=make_rule(doc,[dict(page=0,rect=rectangle(doc[0],'Example payment'))])
            doc.save(self.path)
        FileRuleStore(self.app.connect).ignore('b'*64,'another.pdf',rule=rule)
        self.read.reset_mock();self.scan()
        self.read.assert_not_called();self.dialog.assert_not_called()
        self.assertEqual(self.paid(),0)
        self.assertTrue(FileRuleStore(self.app.connect).ignored(self.app.file_sha256(self.path)))

    def test_ignoring_remainder_does_not_undo_an_earlier_confirmed_payment(self):
        other=copy.deepcopy(self.row);other['record']=1;other['values']['reference']='7000'
        self.read.return_value=[self.row,other]
        def review(owner,matcher,path,row,digest):
            if row['record']==0:return matcher.apply(row,digest,invoice_state(matcher.candidates(row)[0]))
            return dict(ignored_file=True)
        self.dialog.side_effect=review
        self.scan();self.assertEqual(self.paid(),1250)
        self.scan();self.assertEqual(self.paid(),1250)
        self.assertEqual(self.dialog.call_count,2)

    def test_resume_uses_saved_bank_fields_without_rereading_pdf(self):
        def later(owner,matcher,path,row,digest):
            row['values'].update(payer='Example payer',amount='1250,00',date='2026-11-25')
            row['reading_zones']=[dict(page=0,record=0,field='amount',rect=[.1,.1,.3,.3])]
            return None
        self.dialog.side_effect=later
        self.scan();self.read.reset_mock()
        self.scan()
        self.read.assert_not_called()
        row=self.dialog.call_args.args[3]
        self.assertEqual(row['values']['payer'],'Example payer')
        self.assertEqual(row['values']['date'],'2026-11-25')
        self.assertEqual(len(row['reading_zones']),1)
        self.assertTrue((Path(self.app.DB_PATH).parent/'payment-register.json').is_file())

    def test_already_paid_link_is_complete_without_rebooking_or_reread(self):
        with self.app.connect() as db:db.execute('UPDATE invoices SET paid=amount')
        def approve(owner,matcher,path,row,digest):
            return matcher.apply(row,digest,invoice_state(matcher.candidates(row)[0]),link_already_paid=True)
        self.dialog.side_effect=approve
        self.scan();self.assertEqual(self.paid(),1250)
        self.read.reset_mock();self.scan()
        self.read.assert_not_called();self.assertEqual(self.dialog.call_count,1)
        self.assertEqual(self.paid(),1250)
        import json
        saved=json.loads((Path(self.app.DB_PATH).parent/'payment-register.json').read_text(encoding='utf-8'))
        self.assertEqual(len(saved['links']),1)
        self.assertEqual(saved['links'][0]['payment_date'],'2026-11-25')
        self.assertEqual(saved['links'][0]['previous_paid'],saved['links'][0]['new_paid'])
        self.assertEqual(len(saved['documents']),1)

    def test_confirmed_skip_persists_and_never_allocates(self):
        def skip(owner,matcher,path,row,digest):
            row['status']='skipped'
            row['reading_zones']=[dict(page=0,record=0,field='skip',rect=[.1,.1,.3,.3])]
            return dict(skipped=True)
        self.dialog.side_effect=skip
        self.scan();self.assertEqual(self.paid(),0)
        self.read.reset_mock();self.scan(automatic=True)
        self.read.assert_not_called();self.assertEqual(self.dialog.call_count,1)
        self.assertEqual(self.paid(),0)

    def test_recognized_layout_never_pays_without_invoice_confirmation_and_cancel_retries(self):
        self.scan();self.assertEqual(self.paid(),0)
        self.dialog.assert_called_once()
        self.scan(automatic=True)
        self.assertEqual(self.dialog.call_count,2)
        self.assertEqual(self.paid(),0)

    def test_confirmed_payment_skips_duplicate_on_manual_and_automatic_rescan(self):
        def approve(owner,matcher,path,row,digest):
            expected=invoice_state(matcher.candidates(row)[0])
            return matcher.apply(row,digest,expected)
        self.dialog.side_effect=approve
        self.scan();self.assertEqual(self.paid(),1250)
        self.scan();self.assertEqual(self.dialog.call_count,1)
        self.read.reset_mock()
        self.scan(automatic=True)
        self.read.assert_not_called()
        self.assertEqual(self.paid(),1250)

    def test_full_bank_payment_uses_existing_paid_status_and_safe_undo(self):
        def approve(owner,matcher,path,row,digest):
            return matcher.apply(row,digest,invoice_state(matcher.candidates(row)[0]))
        self.dialog.side_effect=approve
        self.scan()
        with self.app.connect() as db:
            saved=db.execute('SELECT * FROM invoices').fetchone()
        self.assertEqual(self.app.next_stage(saved),'Avslutad')
        self.owner.selected=lambda:saved
        with patch.object(self.app.messagebox,'askyesno',create=True,return_value=True):
            self.assertTrue(self.app.ReminderApp.undo_invoice_paid(self.owner))
        self.assertEqual(self.paid(),0)
        # Undo never erases bank evidence or permits silent rebooking on rescan.
        self.scan()
        self.assertEqual(self.dialog.call_count,1)
        self.assertEqual(self.paid(),0)

    def test_unknown_layout_goes_to_invoice_selection_and_learns_only_after_link(self):
        from test_payment_suggestions import payment_doc
        self.path.unlink()
        with payment_doc() as doc:doc.save(self.path)
        self.read.side_effect=lambda path,store,review:review(path)
        self.owner.payment_templates=Mock(side_effect=AssertionError('Zone editor is not normal intake'))
        self.scan()
        self.assertEqual(self.paid(),0)
        self.assertEqual(len(TemplateStore(self.app.connect).list()),13)
        def approve(owner,matcher,path,row,digest):
            row['values']['reference']='6585';row['status']='fortnox'
            return matcher.apply(row,digest,invoice_state(matcher.candidates(row)[0]))
        self.dialog.side_effect=approve
        self.scan()
        self.assertEqual(self.paid(),1250)
        self.assertEqual(len(TemplateStore(self.app.connect).list()),14)
        self.owner.payment_templates.assert_not_called()
        import fitz
        with fitz.open(self.path) as doc:self.assertIsNotNone(TemplateStore(self.app.connect).match(doc))

    def test_match_teaches_all_rows_and_next_document_reuses_them_but_still_requires_approval(self):
        import json
        from test_payment_suggestions import complete_payment_doc
        self.path.unlink()
        with complete_payment_doc() as doc:doc.save(self.path)
        self.read.side_effect=read_real_payment_pdf
        seen=[]
        def approve(owner,matcher,path,row,digest):
            seen.append(copy.deepcopy(row))
            return matcher.apply(row,digest,invoice_state(matcher.candidates(row)[0]))
        self.dialog.side_effect=approve
        self.scan()
        self.assertEqual(self.paid(),1250)
        with self.app.connect() as db:
            db.execute("INSERT INTO invoices(customer,invoice_no,due_date,amount,currency,paid,created) VALUES('Other customer','7000','2026-12-01',2500,'SEK',0,'2026-11-25')")
        self.path=self.root/'Transaktioner_next.pdf'
        with complete_payment_doc(reference='7000',amount='2500,00 SEK',day='2026-11-26',payer='A longer new customer AB',transaction_id='TX-SECOND') as doc:doc.save(self.path)
        self.scan()
        self.assertEqual(self.dialog.call_count,2)
        self.assertTrue(seen[1]['learned_reading'])
        self.assertEqual(seen[1]['values']['payer'],'A longer new customer AB')
        self.assertEqual(len(seen[1]['reading_zones']),7)
        saved=json.loads((Path(self.app.DB_PATH).parent/'payment-register.json').read_text(encoding='utf-8'))
        payloads=[item['payload'][0] for item in saved['documents']]
        self.assertTrue(any(row['values'].get('transaction_id')=='TX-SECOND' for row in payloads))
        self.assertEqual(len(saved['links']),2)
        self.read.reset_mock();self.scan();self.read.assert_not_called()
        self.assertEqual(self.dialog.call_count,2)

    def test_old_read_only_cache_cannot_hide_unallocated_payments(self):
        digest=self.app.file_sha256(self.path)
        store=TemplateStore(self.app.connect)
        ReadHistory(self.app.connect).mark_read(digest,store.recognition_key())
        self.scan(automatic=True)
        self.dialog.assert_called_once()
        self.assertEqual(self.paid(),0)

    def test_foreign_payment_is_ignored_but_numeric_payment_still_requires_approval(self):
        foreign=copy.deepcopy(self.row);foreign['record']=1;foreign['status']='ignored';foreign['values']['reference']='C26-100'
        self.read.return_value=[foreign,self.row]
        self.scan()
        self.dialog.assert_called_once()
        self.assertEqual(self.dialog.call_args.args[3]['values']['reference'],'6585')
        self.assertEqual(self.paid(),0)

    def test_changed_source_after_read_prevents_allocation_dialog(self):
        def change(*args):
            self.path.write_bytes(b'changed during read')
            return [self.row]
        self.read.side_effect=change
        self.scan()
        self.dialog.assert_not_called()
        self.assertEqual(self.paid(),0)
