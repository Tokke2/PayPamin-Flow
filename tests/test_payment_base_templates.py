"""Built-in evidence and conservative review, using synthetic PDFs only."""
import copy
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app_info import PYTHON_PACKAGE_REQUIRED_FILES
from payment_base_templates import BUNDLE_ID, TEMPLATES
from payment_import import document_signature, import_payment_pdf, read_document
from payment_templates import TemplateStore, validate_layout
from test_payment_import import bank_document, bank_layout
from test_payment_templates import factory


class BaseTemplateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.connect=factory(Path(self.temp.name)/'company.sqlite')
        self.doc=bank_document();self.addCleanup(self.doc.close)
        self.layout=bank_layout()
        self.base={'id':'base-test-v1','name':'Grundmall – Example bank',
                   'layout':self.layout,'signature':document_signature(self.doc,self.layout)}

    def defaults(self, entries=None):
        return patch('payment_base_templates.TEMPLATES',entries or (self.base,))

    def test_shipped_bundle_contains_thirteen_safe_layouts_without_payment_values(self):
        self.assertIn('payment_base_templates.py',PYTHON_PACKAGE_REQUIRED_FILES)
        self.assertEqual(len(TEMPLATES),13)
        self.assertEqual(len({t['id'] for t in TEMPLATES}),13)
        for template in TEMPLATES:
            self.assertEqual(set(template),{'id','name','layout','signature'})
            self.assertTrue(re.fullmatch('[0-9a-f]{64}',template['signature']))
            layout=validate_layout(template['layout'])
            self.assertEqual({z['field'] for z in layout['zones']},{'reference','amount','date'})
        store=TemplateStore(self.connect)
        self.assertEqual(len(store.list()),13)
        for identity,name in store.list():self.assertEqual(store.example_count(identity),1)
        self.assertEqual(TemplateStore(self.connect).list(),store.list())

    def test_defaults_are_independent_company_copies_and_preserve_edits_deletions(self):
        with self.defaults():
            one=TemplateStore(self.connect)
            two=TemplateStore(factory(Path(self.temp.name)/'other.sqlite'))
            identity=self.base['id']
            one.save(identity,'My renamed base',self.layout)
            self.assertEqual(TemplateStore(self.connect).load(identity)[0],'My renamed base')
            self.assertEqual(two.load(identity)[0],self.base['name'])
            one.delete(identity)
            self.assertEqual(TemplateStore(self.connect).list(),[])
            self.assertEqual(len(two.list()),1)
            with self.connect() as db:
                self.assertEqual(db.execute('SELECT id FROM payment_template_bundles').fetchall(),[(BUNDLE_ID,)])

    def test_existing_same_name_never_receives_unrelated_learning_or_overwrite(self):
        store=TemplateStore(self.connect,seed_defaults=False)
        existing=store.save(None,self.base['name'],self.layout)
        with self.defaults():
            store=TemplateStore(self.connect)
            self.assertEqual(store.list(),[(existing,self.base['name'])])
            self.assertEqual(store.example_count(existing),0)
            self.assertIsNone(store.match(self.doc))
            store.delete(existing)
            self.assertEqual(TemplateStore(self.connect).list(),[])

    def test_authorized_base_reuses_only_valid_unique_readings_and_never_self_trains(self):
        with self.defaults():
            store=TemplateStore(self.connect)
        revision=store.recognition_key()
        with bank_document(reference='7800',amount='3000,00',payment_date='2027-02-28') as doc:
            rows=store.match(doc)[1]
            self.assertEqual(rows[0]['values']['reference'],'7800')
            self.assertEqual(rows[0]['values']['date'],'2027-02-28')
            self.assertEqual(rows[1]['status'],'ignored')
        for changes in ({'reference':'7800 584'}, {'reference':'ABC7800'}, {'amount':''},
                        {'payment_date':''}, {'payment_date':'2026-02-30'},
                        {'heading':'Unconfirmed layout'}):
            with self.subTest(changes=changes),bank_document(**changes) as doc:
                self.assertIsNone(store.match(doc))
        self.assertEqual(store.example_count(self.base['id']),1)
        self.assertEqual(store.recognition_key(),revision)

    def test_uncertain_base_opens_review_and_cancel_is_not_a_training_signal(self):
        with self.defaults():store=TemplateStore(self.connect)
        path=Path(self.temp.name)/'Transaktioner_test.pdf'
        with bank_document(reference='7800 584') as doc:doc.save(path)
        before=path.read_bytes();revision=store.recognition_key()
        review=Mock(return_value=None)
        self.assertIsNone(import_payment_pdf(path,store,review))
        review.assert_called_once_with(path)
        self.assertEqual(store.recognition_key(),revision)
        self.assertEqual(path.read_bytes(),before)
        # A uniquely recognized base needs no confirmation dialog.
        path.unlink();self.doc.save(path)
        review.reset_mock()
        reused=import_payment_pdf(path,store,review)
        self.assertEqual([{key:row[key] for key in ('page','record','values','status')} for row in reused],read_document(self.doc,self.layout))
        self.assertTrue(all(row['learned_reading'] and row['reading_zones'] for row in reused))
        review.assert_not_called()

    def test_overlapping_confirmed_bases_still_require_review(self):
        other=dict(self.base,id='base-test-two',name='Another approved base')
        with self.defaults((self.base,other)):store=TemplateStore(self.connect)
        self.assertIsNone(store.match(self.doc))

    def test_editing_base_layout_invalidates_seed_evidence_after_restart(self):
        with self.defaults():
            store=TemplateStore(self.connect)
            changed=copy.deepcopy(self.layout)
            changed['zones'][0]['rect'][0]-=.001
            store.save(self.base['id'],self.base['name'],changed)
            reopened=TemplateStore(self.connect)
            self.assertEqual(reopened.example_count(self.base['id']),0)
            self.assertIsNone(reopened.match(self.doc))
            reopened.learn(self.base['id'],self.doc)
            self.assertIsNotNone(reopened.match(self.doc))

    def test_seed_only_adds_rules_never_invoice_payments_or_settings(self):
        with self.connect() as db:
            db.execute('CREATE TABLE invoices(id INTEGER PRIMARY KEY,paid INTEGER)')
            db.execute('INSERT INTO invoices VALUES(1,0)')
            db.execute('CREATE TABLE settings(key TEXT,value TEXT)')
            db.execute("INSERT INTO settings VALUES('sender','Example own company')")
        TemplateStore(self.connect)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT * FROM invoices').fetchall(),[(1,0)])
            self.assertEqual(db.execute('SELECT * FROM settings').fetchall(),[('sender','Example own company')])
