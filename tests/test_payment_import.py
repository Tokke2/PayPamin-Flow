"""Synthetic multi-payment PDFs: foreign references never drop mixed files."""
import copy
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import fitz

from payment_import import reference_kind, read_document, import_payment_pdf
from payment_templates import TemplateStore, preview_page
from test_payment_templates import factory


def bank_document(reference='6585',second='IF26-123',amount='1250,00',heading='Example bank statement',payment_date='2026-11-25'):
    doc=fitz.open()
    page=doc.new_page(width=600,height=800)
    page.insert_text((40,40),heading)
    for y,ref,value in ((100,reference,amount),(260,second,'250,00')):
        page.insert_text((30,y),'Reference:')
        page.insert_text((180,y),ref)
        page.insert_text((30,y+40),'Amount:')
        page.insert_text((180,y+40),value)
        page.insert_text((30,y+75),'Date:')
        page.insert_text((180,y+75),payment_date)
    return doc


def bank_layout():
    zones=[]
    for record,y in ((0,100),(1,260)):
        for field,baseline in (('reference',y),('amount',y+40),('date',y+75)):
            zones.append({'page':0,'record':record,'field':field,
                          'rect':[170/600,(baseline-18)/800,400/600,(baseline+5)/800]})
    return {'format':1,'ignored_pages':[],'zones':zones}


class PaymentImportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.connect=factory(Path(self.temp.name)/'company.sqlite')
        self.store=TemplateStore(self.connect,seed_defaults=False)
        self.doc=bank_document();self.addCleanup(self.doc.close)
        self.layout=bank_layout()
        self.identity=self.store.save(None,'Example bank',self.layout)
        self.path=Path(self.temp.name)/'Transaktioner_IF26_filename_does_not_exclude_the_file.pdf'
        self.doc.save(self.path)

    def test_nonmatching_filename_is_ignored_before_parsing_or_review(self):
        review=Mock()
        with patch('fitz.open') as opened:
            self.assertEqual(import_payment_pdf(Path(self.temp.name)/'Other.pdf',self.store,review),[])
        opened.assert_not_called();review.assert_not_called()

    def test_reference_rules_all_years_and_ascii_numeric_fortnox(self):
        for text in ('C26','IF26','C25-120','IF27/123','C99100','if00123',' c26 '):
            with self.subTest(text=text):self.assertEqual(reference_kind(text),'ignored')
        for text in ('6585','0006585',' 7800 '):
            self.assertEqual(reference_kind(text),'fortnox')
        for text in ('','ABC6585','6585 C26','C26 IF26','XIF26','IF','C2','6585\n6586','６５８５'):
            with self.subTest(text=text):self.assertEqual(reference_kind(text),'review')

    def test_mixed_same_page_returns_both_and_ignores_only_foreign_record(self):
        rows=read_document(self.doc,self.layout)
        self.assertEqual([row['status'] for row in rows],['fortnox','ignored'])
        self.assertEqual(rows[0]['values']['reference'],'6585')
        self.assertEqual(rows[1]['values']['reference'],'IF26-123')
        self.assertEqual(preview_page(self.doc,self.layout,0)['reference'],'6585')

    def test_unsaved_or_saved_but_unconfirmed_template_always_opens_review(self):
        review=Mock(return_value=None)
        self.assertIsNone(import_payment_pdf(self.path,self.store,review))
        review.assert_called_once_with(self.path)
        self.assertIsNone(self.store.match(self.doc))

    def test_only_human_confirmation_learns_and_reuses_changed_values(self):
        self.store.learn(self.identity,self.doc)
        with bank_document('7800','C27-456','800,50') as doc:
            result=self.store.match(doc)
        self.assertIsNotNone(result)
        self.assertEqual(result[0],self.identity)
        self.assertEqual([r['values']['reference'] for r in result[1]],['7800','C27-456'])
        self.assertEqual([r['status'] for r in result[1]],['fortnox','ignored'])
        review=Mock()
        self.assertEqual(len(import_payment_pdf(self.path,self.store,review)),2)
        review.assert_not_called()

    def test_reused_reading_exposes_saved_field_rows_without_reopening_the_editor(self):
        self.store.learn(self.identity,self.doc)
        review=Mock(side_effect=AssertionError('Known layout must reuse confirmed field locations'))
        rows=import_payment_pdf(self.path,self.store,review)
        self.assertTrue(all(row['learned_reading'] for row in rows))
        self.assertEqual(len(rows[0]['reading_zones']),3)
        self.assertEqual({z['field'] for z in rows[0]['reading_zones']},{'reference','amount','date'})
        self.assertTrue(all(z.get('record',0)==1 for z in rows[1]['reading_zones']))
        rows[0]['reading_zones'][0]['rect'][0]=0
        self.assertNotEqual(self.store.load(self.identity)[1]['zones'][0]['rect'][0],0)
        review.assert_not_called()

    def test_unknown_reference_or_missing_amount_forces_review_despite_known_layout(self):
        self.store.learn(self.identity,self.doc)
        for kwargs in ({'reference':'ABC-12'},{'amount':''},{'amount':'not-an-amount'},{'amount':'-100,00'},{'amount':'0,00'},{'payment_date':''},{'payment_date':'2026-02-30'},{'payment_date':'25/11/2026'}):
            with self.subTest(kwargs=kwargs),bank_document(**kwargs) as doc:
                self.assertIsNone(self.store.match(doc))
                with self.assertRaises(ValueError):self.store.learn(self.identity,doc)

    def test_changed_labels_or_page_geometry_or_count_never_auto_match(self):
        self.store.learn(self.identity,self.doc)
        with bank_document(heading='Different source system') as doc:
            self.assertIsNone(self.store.match(doc))
        with bank_document() as doc:
            doc[0].set_rotation(90)
            self.assertIsNone(self.store.match(doc))
        with bank_document() as doc:
            doc.new_page()
            self.assertIsNone(self.store.match(doc))

    def test_ambiguous_two_confirmed_templates_force_review(self):
        self.store.learn(self.identity,self.doc)
        other=self.store.save(None,'Another bank',self.layout)
        self.store.learn(other,self.doc)
        self.assertIsNone(self.store.match(self.doc))
        self.store.delete(other)
        self.assertEqual(self.store.match(self.doc)[0],self.identity)

    def test_template_changes_invalidate_learning_but_name_only_changes_do_not(self):
        self.store.learn(self.identity,self.doc)
        self.store.save(self.identity,'Renamed',self.layout)
        self.assertIsNotNone(self.store.match(self.doc))
        changed=copy.deepcopy(self.layout)
        changed['zones'][0]['rect'][0]-=0.001
        self.store.save(self.identity,'Renamed',changed)
        self.assertIsNone(self.store.match(self.doc))

    def test_learning_is_company_local_and_bounded(self):
        self.store.learn(self.identity,self.doc)
        other=TemplateStore(factory(Path(self.temp.name)/'other.sqlite'),seed_defaults=False)
        other.save(None,'Example bank',self.layout)
        self.assertIsNone(other.match(self.doc))
        for n in range(55):
            with bank_document(heading=f'Example static variant {n}') as doc:
                self.store.learn(self.identity,doc)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM payment_template_examples').fetchone()[0],50)
        self.store.delete(self.identity)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM payment_template_examples').fetchone()[0],0)

    def test_cancelled_review_is_not_learned_or_dropped_as_foreign_file(self):
        review=Mock(return_value=None)
        self.assertIsNone(import_payment_pdf(self.path,self.store,review))
        self.assertIsNone(self.store.match(self.doc))
        self.assertTrue(self.path.exists())

    def test_review_return_values_alone_do_not_train(self):
        rows=read_document(self.doc,self.layout)
        review=Mock(return_value=rows)
        self.assertEqual(import_payment_pdf(self.path,self.store,review),rows)
        self.assertIsNone(self.store.match(self.doc))

    def test_all_page_dynamic_box_without_static_evidence_cannot_learn(self):
        layout={'format':1,'ignored_pages':[],'zones':[
            {'page':0,'field':'reference','rect':[0,0,1,1]}]}
        identity=self.store.save(None,'Unsafe',layout)
        with self.assertRaises(ValueError):self.store.learn(identity,self.doc)

    def test_learning_status_counts_only_distinct_confirmed_variants(self):
        self.assertEqual(self.store.example_count(self.identity),0)
        self.store.match(self.doc)
        self.assertEqual(self.store.example_count(self.identity),0)
        self.store.learn(self.identity,self.doc)
        self.store.learn(self.identity,self.doc)
        self.assertEqual(self.store.example_count(self.identity),1)
        with bank_document(heading='Another confirmed header') as doc:
            self.store.learn(self.identity,doc)
            self.assertEqual(self.store.match(doc)[0],self.identity)
        self.assertEqual(self.store.example_count(self.identity),2)
        self.assertEqual(self.store.match(self.doc)[0],self.identity)

    def test_no_invoice_writes_or_source_file_changes(self):
        with self.connect() as db:
            db.execute('CREATE TABLE invoices(id INTEGER PRIMARY KEY,paid INTEGER)')
            db.execute('INSERT INTO invoices VALUES(1,0)')
        before=self.path.read_bytes()
        self.store.learn(self.identity,self.doc)
        import_payment_pdf(self.path,self.store,Mock())
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT * FROM invoices').fetchall(),[(1,0)])
        self.assertEqual(self.path.read_bytes(),before)
