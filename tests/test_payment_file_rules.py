"""Whole-file decisions are explicit, exact, reversible and company-local."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import fitz
from payment_file_rules import FileRuleStore,make_rule,matches
from payment_register import PaymentRegister
from payment_matching import PaymentMatcher
from test_payment_matching import match_factory,DIGEST
from test_payment_suggestions import payment_doc
from test_payment_templates import rectangle


class FileRuleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.connect=match_factory(self.root/'company.sqlite');PaymentMatcher(self.connect)
        self.store=FileRuleStore(self.connect)
        self.path=self.root/'Transaktioner_test.pdf'
        with payment_doc() as doc:
            self.zones=[dict(page=0,field='file_ignore',rect=rectangle(doc[0],'Example payment'))]
            self.rule=make_rule(doc,self.zones);doc.save(self.path)

    def test_exact_file_choice_survives_restart_and_rename_not_changed_content(self):
        self.store.ignore(DIGEST,self.path.name)
        self.assertTrue(FileRuleStore(self.connect).ignored(DIGEST))
        self.assertFalse(self.store.ignored('b'*64))
        self.assertEqual(self.store.entries(),[('file',DIGEST,self.path.name)])
        self.assertIsNone(self.store.match_file(self.path))

    def test_no_rules_never_opens_a_pdf(self):
        with patch('fitz.open',side_effect=AssertionError('must not parse')):
            self.assertIsNone(self.store.match_file(self.path))

    def test_rule_requires_all_text_regions_geometry_and_page_count(self):
        with fitz.open(self.path) as doc:
            self.assertTrue(matches(doc,self.rule))
            doc.new_page();self.assertFalse(matches(doc,self.rule))
        with payment_doc(reference='7000',amount='150,00 SEK') as doc:
            self.assertTrue(matches(doc,self.rule))  # only explicitly marked features
            doc[0].set_rotation(90);self.assertFalse(matches(doc,self.rule))
        with payment_doc() as doc:
            doc[0].insert_text((350,300),'Another feature')
            zones=self.zones+[dict(page=0,rect=rectangle(doc[0],'Another feature'))]
            rule=make_rule(doc,zones)
            self.assertTrue(matches(doc,rule))
        with fitz.open(self.path) as doc:self.assertFalse(matches(doc,rule))

    def test_rule_does_not_match_empty_changed_or_missing_text(self):
        with fitz.open() as doc:
            doc.new_page(width=600,height=800)
            self.assertFalse(matches(doc,self.rule))
        with payment_doc() as doc:
            doc[0].add_redact_annot(fitz.Rect(180,20,400,50));doc[0].apply_redactions()
            self.assertFalse(matches(doc,self.rule))

    def test_blank_short_numeric_and_wrong_page_selections_cannot_train(self):
        with fitz.open(self.path) as doc:
            for zones in ([],[dict(page=0,rect=[.8,.8,.9,.9])],
                          [dict(page=0,rect=rectangle(doc[0],'1250,00'))],
                          [dict(page=1,rect=[.1,.1,.2,.2])],self.zones*9):
                with self.subTest(zones=zones):
                    with self.assertRaises(ValueError):make_rule(doc,zones)
        self.assertEqual(self.store.entries(),[])

    def test_marker_on_another_page_is_supported(self):
        with payment_doc() as doc:
            page=doc.new_page();page.insert_text((40,60),'Statement document type')
            zone=dict(page=1,rect=rectangle(page,'Statement document type'))
            rule=make_rule(doc,[zone])
            self.assertTrue(matches(doc,rule))

    def test_rule_and_files_are_reversible_without_removing_history(self):
        identity=self.store.ignore(DIGEST,self.path.name,rule=self.rule)
        self.assertEqual(FileRuleStore(self.connect).match_file(self.path),identity)
        self.store.ignore('b'*64,'second.pdf',rule_id=identity)
        self.store.restore('file',DIGEST)
        self.assertFalse(self.store.ignored(DIGEST))
        self.assertFalse(self.store.ignored('b'*64))
        self.assertIsNone(self.store.match_file(self.path))
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM payment_ignored_files').fetchone()[0],2)
        self.store.ignore(DIGEST,self.path.name,rule=self.rule)
        self.store.restore('rule',identity)
        self.assertFalse(self.store.ignored(DIGEST))

    def test_company_isolation_and_json_database_includes_exclusions(self):
        identity=self.store.ignore(DIGEST,self.path.name,rule=self.rule)
        other=FileRuleStore(match_factory(self.root/'other.sqlite'))
        self.assertFalse(other.ignored(DIGEST));self.assertIsNone(other.match_file(self.path))
        path=self.root/'payment-register.json';PaymentRegister(self.connect,path).sync()
        saved=json.loads(path.read_text())
        self.assertEqual(saved['file_rules'][0]['payload'],self.rule)
        self.assertEqual(saved['ignored_files'][0]['rule_id'],identity)
        self.assertEqual(saved['links'],[])
