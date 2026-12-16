"""Missing original-PDF customer names must enter the learnable zone workflow."""
import ast
import tempfile
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

import fitz

from test_database import load_headless_app


class CustomerLearningTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.app = load_headless_app(self.root)
        self.app.DB_PATH = self.root / 'customers.sqlite3'
        self.app.IMPORT_DIR = self.root / 'import'
        self.app.IMPORT_DIR.mkdir(exist_ok=True)
        self.app.init_db()
        self.app.set_language('sv')

        def cleanup():
            self.app.set_language('sv')
            for handler in self.app.logger.handlers[:]:
                self.app.logger.removeHandler(handler)
                handler.close()
            self.temporary.cleanup()
        self.addCleanup(cleanup)

    def invoice(self, number='TEST-1001'):
        record = dict(customer='Reskontrans felaktiga namn', invoice_no=number,
                      invoice_date='2026-10-01', due_date='2026-10-31',
                      amount=2000, paid=500, currency='SEK', email='', source='',
                      source_hash='', note='Reskontra', reviewed=1, template_vendor='')
        self.assertIsNone(self.app.save_invoice_record(record))
        with self.app.connect() as db:
            db.execute("""UPDATE invoices SET ledger_first_seen='2026-10-01',
                       ledger_last_seen='2026-10-02', p1_date='2026-11-01',
                       p1_snapshot='historic snapshot', sent_count=1 WHERE invoice_no=?""", (number,))
        return self.saved(number)

    def saved(self, number='TEST-1001'):
        with self.app.connect() as db:
            return dict(db.execute('SELECT * FROM invoices WHERE invoice_no=?', (number,)).fetchone())

    def pdf(self, filename='original.pdf', customer='Exempel, Kund', pages=1):
        path = self.app.IMPORT_DIR / filename
        doc = fitz.open()
        try:
            for index in range(pages):
                page = doc.new_page(width=600, height=800)
                page.insert_text((320, 220), customer)
                page.insert_text((40, 40), f"Faktura TEST-{1001+index}")
            doc.save(path)
        finally:
            doc.close()
        return path

    def candidate(self, number='TEST-1001', indexes=(0,)):
        return (SimpleNamespace(text='Exempelleverantor\nFaktura', page_indexes=indexes),
                dict(invoice_no=number, customer='', amount=2000, currency='SEK'), 'hash-' + number)

    def owner(self, preview=None, real_zones=False):
        owner = SimpleNamespace(_import_scan_running=False, refresh=Mock(),
                                guess_supplier=Mock(return_value='Exempelleverantor'),
                                preview_invoice=Mock(return_value=preview), add_invoice=Mock())
        if real_zones:
            owner.parse_zone_value = MethodType(self.app.ReminderApp.parse_zone_value, owner)
            owner.apply_saved_zones = MethodType(self.app.ReminderApp.apply_saved_zones, owner)
        else:
            owner.apply_saved_zones = Mock(side_effect=lambda path, vendor, guess, **kw: guess)
        return owner

    def scan(self, owner, path, candidates):
        with patch.object(self.app, 'read_invoice_candidates', return_value=candidates), \
             patch.object(self.app, 'show_due_reminder_dialog'), \
             patch.object(self.app, 'export_reminder_journal'), \
             patch.object(self.app.messagebox, 'showinfo', create=True) as info:
            self.app.ReminderApp.scan_import_folder(owner, automatic=True, paths=[path])
        return info

    def save_template(self, customer='Exempel, Kund', pending=True, vendor='Exempelleverantor', logo='', profiles=(), suggest=True, save=True):
        """Run the real preview save callback against the real temporary database."""
        source = Path(__file__).resolve().parents[1] / 'paypamin_flow.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        preview = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'preview_invoice')
        callback = next(node for node in preview.body if isinstance(node, ast.FunctionDef) and node.name == 'save_and_finish')
        def variable(value):
            result = SimpleNamespace(value=value)
            result.get = lambda: result.value
            result.set = lambda text: setattr(result, 'value', text)
            return result
        env = dict(vars(self.app))
        env.update(required_customer=True, pending={'customer': dict(page_index=0, x0=.50, y0=.24, x1=.95, y1=.30)} if pending else {},
                   guess=dict(customer=customer), preview_logo_var=variable(logo), logo_files=[logo] if logo else [],
                   supplier_profiles=profiles, status=variable(''), load_selected_profile=Mock(),
                   vendor_var=variable(vendor), original_vendor='',
                   preview_text='Exempelleverantor\nFaktura', org_var=variable(''), bg_var=variable(''),
                   initial_org='', initial_bg='', win=Mock(), close_preview=Mock(),
                   customer_review={'confirmed': False}, refresh_json_journal=Mock(),
                   messagebox=SimpleNamespace(showwarning=Mock(), showerror=Mock()))
        exec(compile(ast.Module(body=[callback], type_ignores=[]), 'customer_preview_save', 'exec'), env)
        suggestion = next(node for node in preview.body if isinstance(node, ast.FunctionDef) and node.name == 'suggest_selected_logo')
        exec(compile(ast.Module(body=[suggestion], type_ignores=[]), 'customer_logo_select', 'exec'), env)
        if logo and suggest:
            env['suggest_selected_logo']()
        env['save_and_finish'](save)
        return env

    def test_manual_svg_selection_shows_name_before_saving_without_visual_matching(self):
        env = self.save_template(vendor='', logo='Exempel Glas.svg')
        self.assertEqual(env['vendor_var'].get(), 'Exempel Glas')
        self.assertIn('Exempel Glas', env['status'].get())
        self.assertEqual(env['guess']['logo_file'], 'Exempel Glas.svg')
        env['load_selected_profile'].assert_called_once()
        env['close_preview'].assert_called_once()
        with self.app.connect() as db:
            row = db.execute('SELECT vendor,logo_file FROM vendor_logos').fetchone()
            self.assertEqual(tuple(row), ('exempel glas', 'Exempel Glas.svg'))

    def test_manual_svg_selection_preserves_explicit_supplier(self):
        env = self.save_template(vendor='Chosen AB', logo='Different.svg')
        self.assertEqual(env['guess']['template_vendor'], 'Chosen AB')
        env['load_selected_profile'].assert_not_called()
        env['close_preview'].assert_called_once()

    def test_shared_logo_with_no_name_saves_separate_template_without_changing_suppliers(self):
        profiles = [{'vendor': name, 'logo_file': 'Exempel.svg'} for name in ('One AB', 'Two AB')]
        with self.app.connect() as db:
            for profile in profiles:
                db.execute('INSERT INTO vendor_logos(vendor,logo_file) VALUES(?,?)', (profile['vendor'], profile['logo_file']))
        env = self.save_template(vendor='', logo='Exempel.svg', profiles=profiles)
        env['messagebox'].showerror.assert_not_called()
        env['close_preview'].assert_called_once()
        self.assertEqual(env['vendor_var'].get(), '')
        self.assertEqual(env['guess']['template_vendor'], '@svg:exempel.svg')
        with self.app.connect() as db:
            rows = db.execute('SELECT vendor,logo_file FROM vendor_logos ORDER BY vendor').fetchall()
            self.assertEqual([tuple(row) for row in rows], [('@svg:exempel.svg', 'Exempel.svg'), ('One AB', 'Exempel.svg'), ('Two AB', 'Exempel.svg')])

    def test_blank_supplier_saves_logo_and_customer_zones_even_without_selection_callback(self):
        env = self.save_template(vendor='', logo='Exempel.svg', suggest=False)
        self.assertEqual(env['vendor_var'].get(), '')
        self.assertEqual(env['guess']['logo_file'], 'Exempel.svg')
        env['messagebox'].showerror.assert_not_called()
        env['close_preview'].assert_called_once()
        with self.app.connect() as db:
            self.assertEqual(db.execute('SELECT vendor FROM pdf_zones').fetchone()[0], '@svg:exempel.svg')
            self.assertEqual(db.execute('SELECT count(*) FROM pdf_zone_samples').fetchone()[0], 1)

    def test_generic_logo_needs_neither_supplier_name_nor_ocr(self):
        env = self.save_template(vendor='   ', logo='logo.svg')
        env['messagebox'].showerror.assert_not_called()
        env['close_preview'].assert_called_once()
        self.assertEqual(env['guess']['template_vendor'], '@svg:logo.svg')

    def test_blank_supplier_can_attach_logo_without_saving_template(self):
        env = self.save_template(vendor='', logo='logo.svg', save=False)
        env['close_preview'].assert_called_once()
        self.assertEqual(env['guess']['logo_file'], 'logo.svg')
        with self.app.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vendor_logos').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM pdf_zones').fetchone()[0], 0)

    def test_missing_original_name_opens_required_customer_preview_and_preserves_history(self):
        before = self.invoice()
        path = self.pdf()
        candidate = self.candidate(indexes=(0,))
        owner = self.owner(dict(candidate[1], customer='Exempel, Kund'))
        self.scan(owner, path, [candidate])
        owner.preview_invoice.assert_called_once()
        self.assertTrue(owner.preview_invoice.call_args.kwargs['required_customer'])
        self.assertEqual(owner.preview_invoice.call_args.kwargs['page_indexes'], (0,))
        after = self.saved()
        self.assertEqual(after['customer'], 'Exempel, Kund')
        for key in ('paid', 'amount', 'currency', 'p1_date', 'p1_snapshot', 'sent_count'):
            self.assertEqual(after[key], before[key], key)

    def test_cancel_required_review_leaves_entire_invoice_unchanged(self):
        before = self.invoice()
        path = self.pdf()
        owner = self.owner(None)
        self.scan(owner, path, [self.candidate()])
        self.assertEqual(self.saved(), before)
        self.assertTrue(path.is_file())
        owner.add_invoice.assert_not_called()
        self.assertFalse(owner._import_scan_running)

    def test_cancel_in_batch_retains_original_pdf_and_does_not_extract_unconfirmed_section(self):
        self.invoice()
        self.invoice('TEST-1002')
        path = self.pdf(pages=2)
        owner = self.owner(None)
        with patch.object(self.app, '_extract_or_replace_import_section') as extract:
            self.scan(owner, path, [self.candidate(), self.candidate('TEST-1002', (1,))])
        extract.assert_not_called()
        self.assertTrue(path.is_file())
        self.assertEqual(owner.preview_invoice.call_count, 2)
        self.assertEqual(self.saved()['customer'], 'Reskontrans felaktiga namn')

    def test_template_save_requires_marked_customer_before_any_learning(self):
        env = self.save_template(pending=False)
        env['messagebox'].showwarning.assert_called_once()
        env['close_preview'].assert_not_called()
        self.assertFalse(env['customer_review']['confirmed'])
        with self.app.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM pdf_zones').fetchone()[0], 0)

    def test_real_saved_template_reads_each_new_pdf_name_not_the_previous_name(self):
        env = self.save_template()
        env['close_preview'].assert_called_once()
        self.assertTrue(env['customer_review']['confirmed'])
        with self.app.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM pdf_zones WHERE field='customer'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM pdf_zone_samples WHERE field='customer'").fetchone()[0], 1)
        owner = self.owner(real_zones=True)
        for number, name in (('TEST-1001', 'Exempel, Kund'), ('TEST-1002', 'Annan, Person')):
            with self.subTest(number=number):
                self.invoice(number)
                path = self.pdf(filename=number + '.pdf', customer=name)
                self.scan(owner, path, [self.candidate(number)])
                self.assertEqual(self.saved(number)['customer'], name)
        owner.preview_invoice.assert_not_called()

    def test_first_marked_template_is_reused_by_next_invoice_in_same_scan(self):
        self.invoice()
        self.invoice('TEST-1002')
        path = self.pdf(pages=2)
        owner = self.owner(real_zones=True)
        def mark_name(*args, **kwargs):
            self.save_template()
            return dict(args[1], customer='Exempel, Kund')
        owner.preview_invoice.side_effect = mark_name
        self.scan(owner, path, [self.candidate(), self.candidate('TEST-1002', (1,))])
        owner.preview_invoice.assert_called_once()
        self.assertEqual(self.saved()['customer'], 'Exempel, Kund')
        self.assertEqual(self.saved('TEST-1002')['customer'], 'Exempel, Kund')

    def test_invalid_learned_customer_zone_requests_new_marking(self):
        self.save_template()
        self.invoice()
        path = self.pdf(customer='')
        owner = self.owner(None, real_zones=True)
        with patch.dict('sys.modules', {'pytesseract': None}):
            self.scan(owner, path, [self.candidate()])
        owner.preview_invoice.assert_called_once()
        self.assertTrue(owner.preview_invoice.call_args.kwargs['required_customer'])
        self.assertEqual(self.saved()['customer'], 'Reskontrans felaktiga namn')

    def test_manual_multi_invoice_import_also_requests_missing_customer(self):
        self.invoice()
        self.invoice('TEST-1002')
        path = self.pdf(pages=2)
        owner = self.owner(None)
        with patch.object(self.app.filedialog, 'askopenfilename', create=True, return_value=str(path)), \
             patch.object(self.app, 'read_invoice_candidates', return_value=[self.candidate(), self.candidate('TEST-1002', (1,))]), \
             patch.object(self.app.messagebox, 'showinfo', create=True):
            self.app.ReminderApp.import_invoice(owner)
        self.assertEqual(owner.preview_invoice.call_count, 2)
        self.assertEqual(self.saved()['source'], '')

    def test_new_invoice_preview_cannot_return_an_empty_customer_as_confirmed(self):
        owner = self.owner({'customer': ''})
        self.assertIsNone(self.app.preview_invoice_for_import(owner, 'unused.pdf', {'customer': ''}))
        self.assertTrue(owner.preview_invoice.call_args.kwargs['required_customer'])

    def test_missing_pdf_preview_fails_closed_for_required_customer(self):
        owner = SimpleNamespace(dismiss_row_context_menu=Mock())
        with patch.object(self.app.messagebox,'showerror',create=True) as error:
            self.assertIsNone(self.app.ReminderApp.preview_invoice(owner, str(self.root/'missing.pdf'), {}, required_customer=True))
        error.assert_called_once()

    def test_preview_construction_failure_closes_partial_window_and_pdf(self):
        resources={}
        owner=SimpleNamespace()
        document=Mock(is_closed=False)
        window=Mock()
        window.winfo_exists.return_value=True
        @self.app.guarded_invoice_preview
        def fail_before_event_loop(current):
            resources.update(current._invoice_preview_resources)
            current._invoice_preview_resources.update(document=document,window=window)
            raise RuntimeError('synthetic sidebar construction error')
        with patch.object(self.app.messagebox,'showerror',create=True) as error:
            self.assertIsNone(fail_before_event_loop(owner))
        document.close.assert_called_once()
        window.grab_release.assert_called_once()
        window.destroy.assert_called_once()
        error.assert_called_once()
        self.assertIsNone(owner._invoice_preview_resources)

    def test_preview_link_target_uses_invoice_number_not_customer_name(self):
        first = self.invoice()
        self.invoice('TEST-1002')
        target = self.app.preview_invoice_ledger_target(dict(invoice_no='TEST-1002', customer=first['customer']))
        self.assertEqual(target['invoice_no'], 'TEST-1002')
        self.assertIsNone(self.app.preview_invoice_ledger_target(dict(invoice_no='UNKNOWN', customer=first['customer'])))
        self.assertIsNone(self.app.preview_invoice_ledger_target(dict(invoice_no='', customer=first['customer'])))

    def top_actions(self, guess):
        """Build the actual top-action code with display-independent widgets."""
        source = Path(__file__).resolve().parents[1] / 'paypamin_flow.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        preview = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'preview_invoice')
        def assigns(node, name):
            return isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
        start = next(i for i, node in enumerate(preview.body) if assigns(node, 'link_target'))
        end = next(i for i, node in enumerate(preview.body) if assigns(node, 'top'))
        body = next(i for i, node in enumerate(preview.body) if assigns(node, 'body'))
        self.assertLess(start, end)
        self.assertLess(end, body)  # Pack actions before the expanding content.
        buttons = []
        def button(parent, **options):
            widget = Mock()
            buttons.append((parent, options, widget))
            return widget
        class Variable:
            value = ''
            def set(self, value): self.value = value
            def get(self): return self.value
        env = dict(vars(self.app))
        env.update(guess=guess, win=Mock(), preview_w=780,
                   ttk=SimpleNamespace(Frame=Mock(), Button=button, Label=Mock()),
                   tk=SimpleNamespace(StringVar=Variable), finish=Mock(), cancel_preview=Mock())
        exec(compile(ast.Module(body=preview.body[start:end], type_ignores=[]), 'preview_top_actions', 'exec'), env)
        return env, buttons

    def test_link_and_template_action_is_in_top_bar_and_shows_name_replacement(self):
        self.invoice()
        env, buttons = self.top_actions(dict(invoice_no='TEST-1001', customer='Originalets Testkund'))
        self.assertEqual(buttons[0][1]['text'], 'Koppla original → reskontra och spara mall')
        self.assertEqual(buttons[0][1]['style'], 'Accent.TButton')
        self.assertIs(buttons[0][0], env['actions'])
        env['actions'].pack.assert_called_once_with(fill='x')
        buttons[0][1]['command']()
        env['finish'].assert_called_once_with(True)
        self.assertIn('Reskontrans felaktiga namn', env['link_summary'].get())
        self.assertIn('Originalets Testkund', env['link_summary'].get())
        env['guess']['customer'] = 'Ny markerad Testkund'
        env['update_link_summary']()
        self.assertIn('Ny markerad Testkund', env['link_summary'].get())
        buttons[2][1]['command']()
        env['cancel_preview'].assert_called_once()

    def test_top_actions_wrap_without_losing_buttons_on_narrow_dialog(self):
        env, buttons = self.top_actions(dict(invoice_no='NEW-1',customer='Testkund'))
        for parent, options, widget in buttons:
            widget.winfo_reqwidth.return_value=200
        env['arrange_actions'](SimpleNamespace(width=500))
        self.assertEqual(buttons[0][2].grid.call_args.kwargs['columnspan'],2)
        self.assertEqual(buttons[1][2].grid.call_args.kwargs['row'],1)
        self.assertEqual(buttons[2][2].grid.call_args.kwargs['row'],1)
        env['arrange_actions'](SimpleNamespace(width=1000))
        self.assertEqual(buttons[0][2].grid.call_args.kwargs['columnspan'],1)
        self.assertEqual(buttons[1][2].grid.call_args.kwargs['row'],0)
        self.assertEqual(buttons[2][2].grid.call_args.kwargs['row'],0)

    def test_new_invoice_top_action_does_not_claim_to_replace_a_ledger_row(self):
        env, buttons = self.top_actions(dict(invoice_no='NEW-1', customer='Ny Testkund'))
        self.assertEqual(buttons[0][1]['text'], 'Spara mall och fortsätt')
        self.assertIsNone(env['link_target'])

    def test_cancel_callback_never_confirms_or_saves_partial_preview_values(self):
        source = Path(__file__).resolve().parents[1] / 'paypamin_flow.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        preview = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'preview_invoice')
        callback = next(node for node in preview.body if isinstance(node, ast.FunctionDef) and node.name == 'cancel_preview')
        env = dict(customer_review={'confirmed':False}, close_preview=Mock())
        exec(compile(ast.Module(body=[callback], type_ignores=[]), 'preview_cancel', 'exec'), env)
        env['cancel_preview']()
        self.assertTrue(env['customer_review']['cancelled'])
        self.assertFalse(env['customer_review']['confirmed'])
        env['close_preview'].assert_called_once()


if __name__ == '__main__':
    unittest.main()
