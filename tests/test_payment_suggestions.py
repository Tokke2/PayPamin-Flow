"""Invoice-led learning from synthetic bank text, never from uncertain guesses."""
import copy
from pathlib import Path
import tempfile
import unittest

import fitz

from payment_suggestions import suggest_document,learn_confirmed_matches,suggest_pdf
from payment_templates import TemplateStore
from test_payment_templates import factory
from test_payment_import import bank_document


def payment_doc(reference='6585 584',amount='1250,00 SEK',day='2026-11-25'):
    doc=fitz.open();page=doc.new_page(width=600,height=800)
    for y,label,value in ((40,'Bank','Example payment'),(100,'Referens',reference),(140,'Belopp',amount),(180,'Datum',day)):
        page.insert_text((30,y),label);page.insert_text((190,y),value)
    return doc


def complete_payment_doc(reference='6585',amount='1250,00 SEK',day='2026-11-25',payer='A AB',recipient='Account A',transaction_id='TX-1',currency='SEK'):
    doc=payment_doc(reference,amount,day)
    for y,label,value in ((220,'Betalare',payer),(260,'Mottagare',recipient),(300,'Transaktions-ID',transaction_id),(340,'Valuta',currency)):
        doc[0].insert_text((30,y),label);doc[0].insert_text((190,y),value)
    return doc


class PaymentSuggestionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=TemplateStore(factory(Path(self.temp.name)/'company.sqlite'),seed_defaults=False)
        self.path=Path(self.temp.name)/'Transaktioner_test.pdf'

    def test_confirmed_all_fields_reuse_changed_names_longer_numbers_and_bank_ids(self):
        with complete_payment_doc() as doc:
            doc.save(self.path);rows=suggest_document(doc)
        self.assertEqual(rows[0]['values']['payer'],'A AB')
        self.assertEqual(rows[0]['values']['transaction_id'],'TX-1')
        self.assertTrue(learn_confirmed_matches(self.store,self.path,rows))
        restarted=TemplateStore(self.store.connect,seed_defaults=False)
        with complete_payment_doc(reference='123456789',amount='1234567,89 SEK',day='2027-01-20',payer='A much longer customer name AB',recipient='Another account',transaction_id='TX-123456789') as doc:
            match=restarted.match(doc)
        self.assertIsNotNone(match)
        values=match[1][0]['values']
        self.assertEqual(values,dict(reference='123456789',amount='1234567,89 SEK',date='2027-01-20',payer='A much longer customer name AB',recipient='Another account',transaction_id='TX-123456789',currency='SEK'))
        self.assertEqual(len(restarted.load(match[0])[1]['zones']),7)

    def test_right_aligned_values_growing_left_are_read_in_full(self):
        def aligned(reference,amount):
            doc=fitz.open();page=doc.new_page(width=600,height=800)
            page.insert_text((30,40),'Example payment heading')
            for y,label,value in ((100,'Referens',reference),(140,'Belopp',amount),(180,'Datum','2026-11-25')):
                page.insert_text((30,y),label)
                page.insert_text((400-fitz.get_text_length(value,fontsize=11),y),value)
            return doc
        with aligned('6585','1250,00 SEK') as doc:
            doc.save(self.path);rows=suggest_document(doc)
        self.assertTrue(learn_confirmed_matches(self.store,self.path,rows))
        with aligned('123456789','1234567,89 SEK') as doc:
            match=self.store.match(doc)
        self.assertIsNotNone(match)
        self.assertEqual(match[1][0]['values']['reference'],'123456789')
        self.assertEqual(match[1][0]['values']['amount'],'1234567,89 SEK')

    def test_marked_optional_unlabelled_fields_are_learned_and_verified_too(self):
        from test_payment_templates import rectangle
        values=dict(reference='6585',amount='1250,00',date='2026-11-25',payer='Marked payer',recipient='Account A',transaction_id='TX-1',currency='SEK')
        with fitz.open() as doc:
            page=doc.new_page(width=600,height=800)
            page.insert_text((30,40),'Example bank static heading')
            for index,text in enumerate(values.values()):page.insert_text((190,100+index*40),text)
            row=dict(page=0,record=0,status='fortnox',simple_review=True,values=values)
            row['reading_zones']=[dict(page=0,record=0,field=field,rect=rectangle(page,text)) for field,text in values.items()]
            doc.save(self.path)
        self.assertTrue(learn_confirmed_matches(self.store,self.path,[row]))
        with fitz.open(self.path) as doc:self.assertEqual(self.store.match(doc)[1][0]['values'],values)
        row['values']=dict(values,payer='Not on the bank document')
        self.assertFalse(learn_confirmed_matches(self.store,self.path,[row]))

    def test_optional_typed_values_without_evidence_or_ambiguous_locations_do_not_train(self):
        with complete_payment_doc() as doc:
            doc[0].insert_text((30,380),'Betalare')
            doc[0].insert_text((190,380),'A AB')
            doc.save(self.path);rows=suggest_document(doc)
        rows[0]['values']['payer']='A AB'
        self.assertFalse(learn_confirmed_matches(self.store,self.path,rows))
        rows[0]['values']['payer']='Not on this page'
        self.assertFalse(learn_confirmed_matches(self.store,self.path,rows))
        self.assertEqual(self.store.list(),[])

    def test_currency_can_be_learned_from_amount_unit_and_kr_is_sek(self):
        from payment_matching import payment_values
        with payment_doc(reference='6585',amount='1250,00 kr') as doc:
            doc.save(self.path);rows=suggest_document(doc)
        rows[0]['values']['currency']='kr'
        self.assertEqual(payment_values(rows[0])['currency'],'SEK')
        self.assertTrue(learn_confirmed_matches(self.store,self.path,rows))
        with payment_doc(reference='7800',amount='3000,00 kr') as doc:
            row=self.store.match(doc)[1][0]
            self.assertEqual(row['values']['currency'],'kr')
            self.assertEqual(payment_values(row)['currency'],'SEK')

    def test_unique_labelled_payer_is_preserved_without_user_reentry(self):
        with payment_doc() as doc:
            doc[0].insert_text((30,220),'Betalare:')
            doc[0].insert_text((190,220),'Example payer')
            self.assertEqual(suggest_document(doc)[0]['values']['payer'],'Example payer')

    def test_confirmed_skip_learns_exact_row_not_arbitrary_changed_content(self):
        from test_payment_templates import rectangle
        with payment_doc() as doc:
            doc.save(self.path)
            rows=suggest_document(doc)
            rows[0]['status']='skipped'
            rows[0]['reading_zones']=[dict(page=0,record=0,field='skip',rect=rectangle(doc[0],'1250,00'))]
        self.assertTrue(learn_confirmed_matches(self.store,self.path,rows))
        with fitz.open(self.path) as doc:
            match=self.store.match(doc)
            self.assertEqual(match[1][0]['status'],'skipped')
        with payment_doc(amount='2500,00 SEK') as changed:
            self.assertIsNone(self.store.match(changed))

    def test_empty_or_wrong_page_skip_cannot_train(self):
        with payment_doc() as doc:
            doc.save(self.path);rows=suggest_document(doc)
        rows[0]['status']='skipped'
        for zone in (dict(page=0,record=0,field='skip',rect=[.8,.8,.9,.9]),dict(page=1,record=0,field='skip',rect=[.1,.1,.9,.9])):
            rows[0]['reading_zones']=[zone]
            self.assertFalse(learn_confirmed_matches(self.store,self.path,rows))
        self.assertEqual(self.store.list(),[])

    def test_ambiguous_reference_is_only_draft_with_bank_amount_and_date(self):
        with payment_doc() as doc:
            rows=suggest_document(doc)
            self.assertEqual(rows[0]['status'],'review')
            self.assertEqual(rows[0]['values'],dict(reference='6585 584',amount='1250,00 SEK',date='2026-11-25'))
            self.assertIsNone(self.store.match(doc))
        self.assertEqual(self.store.list(),[])

    def test_confirmed_invoice_locates_number_and_learns_without_marking_zones(self):
        with payment_doc() as doc:
            doc.save(self.path)
            rows=suggest_document(doc)
        rows[0]['values']['reference']='6585';rows[0]['status']='fortnox'
        self.assertTrue(learn_confirmed_matches(self.store,self.path,rows))
        identity=self.store.list()[0][0]
        self.assertEqual(self.store.example_count(identity),1)
        self.assertTrue(learn_confirmed_matches(self.store,self.path,rows))
        self.assertEqual(len(self.store.list()),1)
        with payment_doc(reference='7800 584',amount='3000,00 SEK',day='2027-01-15') as doc:
            match=self.store.match(doc)
            self.assertIsNotNone(match)
            self.assertEqual(match[1][0]['values']['reference'],'7800')
            self.assertEqual(match[1][0]['values']['amount'],'3000,00 SEK')
            self.assertEqual(match[1][0]['values']['date'],'2027-01-15')

    def test_foreign_system_is_ignored_per_record_even_when_pdf_is_mixed(self):
        with bank_document() as doc:
            rows=suggest_document(doc)
            self.assertEqual([r['status'] for r in rows],['fortnox','ignored'])
            self.assertEqual(rows[0]['values']['reference'],'6585')
            self.assertEqual(rows[1]['values']['reference'],'IF26-123')
            doc.save(self.path)
        self.assertTrue(learn_confirmed_matches(self.store,self.path,rows))
        with bank_document('7800','C27-19') as doc:
            match=self.store.match(doc)
            self.assertIsNotNone(match)
            self.assertEqual([r['status'] for r in match[1]],['fortnox','ignored'])

    def test_missing_and_image_fields_are_blank_not_taken_from_filename_or_invoice(self):
        with fitz.open() as doc:
            doc.new_page()
            rows=suggest_document(doc)
        self.assertEqual(rows[0]['status'],'review')
        self.assertEqual(rows[0]['values'],dict(reference='',amount='',date=''))
        self.assertEqual(self.store.list(),[])

    def test_manual_corrections_without_pdf_evidence_do_not_train(self):
        with payment_doc() as doc:
            doc.save(self.path);rows=suggest_document(doc)
        rows[0]['status']='fortnox';rows[0]['values']['reference']='6585'
        for field,value in (('reference','9999'),('amount','100,00'),('date','2027-01-01')):
            approved=copy.deepcopy(rows);approved[0]['values'][field]=value
            self.assertFalse(learn_confirmed_matches(self.store,self.path,approved))
        self.assertEqual(self.store.list(),[])

    def test_ambiguous_invoice_number_occurrences_do_not_train(self):
        with payment_doc(reference='6585 6585') as doc:
            doc.save(self.path);rows=suggest_document(doc)
        rows[0]['status']='fortnox';rows[0]['values']['reference']='6585'
        self.assertFalse(learn_confirmed_matches(self.store,self.path,rows))
        self.assertEqual(self.store.list(),[])

    def test_partial_document_approval_cannot_learn_a_template_that_skips_other_records(self):
        with bank_document() as doc:
            doc.save(self.path);rows=suggest_document(doc)
        self.assertFalse(learn_confirmed_matches(self.store,self.path,rows[:1]))
        self.assertEqual(self.store.list(),[])

    def test_rotated_page_requires_manual_review_and_never_trains(self):
        with payment_doc() as doc:
            doc[0].set_rotation(90);doc.save(self.path)
        rows=suggest_pdf(self.path)
        rows[0]['values']=dict(reference='6585',amount='1250,00',date='2026-11-25');rows[0]['status']='fortnox'
        self.assertFalse(learn_confirmed_matches(self.store,self.path,rows))
        self.assertEqual(self.store.list(),[])

    def test_date_with_time_reads_date_only(self):
        with payment_doc(reference='6585',day='2026-11-25 14:28') as doc:
            rows=suggest_document(doc);doc.save(self.path)
        self.assertEqual(rows[0]['values']['date'],'2026-11-25')
        self.assertTrue(learn_confirmed_matches(self.store,self.path,rows))

    def test_manual_other_invoice_override_never_retrains_wrong_reference(self):
        with payment_doc(reference='6585') as doc:
            doc.save(self.path);rows=suggest_document(doc)
        rows[0]['manual_invoice_override']=True
        self.assertFalse(learn_confirmed_matches(self.store,self.path,rows))
        self.assertEqual(self.store.list(),[])

    def test_explicit_rectangles_learn_unlabelled_duplicate_reference_location(self):
        from test_payment_templates import rectangle
        with fitz.open() as doc:
            page=doc.new_page(width=600,height=800)
            page.insert_text((30,40),'Example bank static heading')
            for y,text in ((100,'6585'),(140,'1250,00'),(180,'2026-11-25'),(240,'Customer 6585')):page.insert_text((190,y),text)
            row=dict(page=0,record=0,status='fortnox',simple_review=True,
                     values=dict(reference='6585',amount='1250,00',date='2026-11-25'))
            row['reading_zones']=[dict(page=0,record=0,field=field,rect=rectangle(page,text))
                for field,text in (('reference','6585'),('amount','1250,00'),('date','2026-11-25'))]
            doc.save(self.path)
        self.assertEqual(self.store.list(),[])  # drawing alone is never training
        self.assertTrue(learn_confirmed_matches(self.store,self.path,[row]))
        with fitz.open(self.path) as doc:
            self.assertEqual(self.store.match(doc)[1][0]['values']['reference'],'6585')

    def test_wrong_or_empty_marked_reference_never_becomes_learning(self):
        from test_payment_templates import rectangle
        with payment_doc(reference='6585') as doc:
            doc.save(self.path);rows=suggest_document(doc)
            # The selected invoice number is 6585, but the marked box is amount.
            rows[0]['reading_zones']=[dict(page=0,record=0,field='reference',rect=rectangle(doc[0],'1250,00'))]
        self.assertFalse(learn_confirmed_matches(self.store,self.path,rows))
        self.assertEqual(self.store.list(),[])

    def test_marked_zone_cannot_train_another_page_or_record(self):
        with payment_doc(reference='6585') as doc:
            doc.save(self.path);rows=suggest_document(doc)
        rows[0]['reading_zones']=[dict(page=1,record=0,field='reference',rect=[.1,.1,.2,.2])]
        self.assertFalse(learn_confirmed_matches(self.store,self.path,rows))
        self.assertEqual(self.store.list(),[])
