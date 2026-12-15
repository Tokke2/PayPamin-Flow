"""Supplier-name recognition does not require matching logo typography."""
import ast
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fitz

import logo_matching
from supplier_matching import match_logo_names, supplier_profiles_with_logos
from test_database import load_headless_app


class LogoNameTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        logo_matching._HEADER_TEXT_CACHE.clear()
        self.svg = self.root / 'Exempel Glas.svg'
        self.svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><text font-family="Helvetica" font-weight="normal">Exempel Glas</text></svg>', encoding='utf-8')
        self.profiles = supplier_profiles_with_logos([], self.root)

    def pdf(self, header='Exempel Glas', footer='Unrelated Supplier AB'):
        path = self.root / 'original.pdf'
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((30, 50), header, fontname='hebi', fontsize=24)
            page.insert_text((30, 780), footer)
            doc.save(path)
        return path

    def test_name_in_bold_italic_pdf_matches_plain_svg_filename(self):
        path = self.pdf()
        with patch.object(logo_matching, '_ocr_supplier_header') as ocr:
            matched = logo_matching.match_pdf_logo_name(path, (0,), self.profiles)
        self.assertEqual(matched.vendor, self.svg.stem)
        self.assertEqual(matched.method, 'logo_name')
        ocr.assert_not_called()

    def test_local_svg_is_a_suggestion_without_mutating_saved_profiles(self):
        saved = [dict(vendor='Existing AB', logo_file='existing.svg')]
        result = supplier_profiles_with_logos(saved, self.root)
        self.assertEqual(len(result), 2)
        self.assertEqual(saved, [dict(vendor='Existing AB', logo_file='existing.svg')])

    def test_saved_empty_or_alternative_logo_choices_are_not_replaced(self):
        for selected in ('', 'other.svg'):
            profiles = [dict(vendor=self.svg.stem, logo_file=selected)]
            result = supplier_profiles_with_logos(profiles, self.root)
            self.assertEqual(result, profiles)

    def test_ocr_accents_are_normalized_but_words_must_match(self):
        profiles = [dict(vendor='Rävens Glasmästeri', logo_file='Rävens Glasmästeri.svg')]
        self.assertEqual(match_logo_names('Ravens Glasmasteri', profiles).vendor, 'Rävens Glasmästeri')
        self.assertIsNone(match_logo_names('Andra Glasmasteri', profiles))
        self.assertIsNone(match_logo_names('Ravens Glasmasteriet', profiles))

    def test_same_alias_or_accent_collision_is_not_guessed(self):
        profiles = [dict(vendor='One AB', aliases=['Rävens Glas']), dict(vendor='Two AB', aliases=['Ravens Glas'])]
        result = match_logo_names('Ravens Glas', profiles)
        self.assertEqual(result.vendor, '')
        self.assertEqual(result.method, 'ambiguous_logo_name')

    def test_footer_name_is_not_mistaken_for_header_supplier(self):
        path = self.pdf(header='Faktura', footer=self.svg.stem)
        with patch.object(logo_matching, '_ocr_supplier_header', return_value='Faktura'):
            self.assertIsNone(logo_matching.match_pdf_logo_name(path, (0,), self.profiles))

    def test_outlined_logo_uses_ocr_and_successful_header_text_is_cached(self):
        path = self.pdf(header='Faktura')
        with patch.object(logo_matching, '_ocr_supplier_header', return_value='Exempel Glas') as ocr:
            first = logo_matching.match_pdf_logo_name(path, (0,), self.profiles)
            second = logo_matching.match_pdf_logo_name(path, (0,), self.profiles)
        self.assertEqual(first.vendor, self.svg.stem)
        self.assertEqual(first.method, 'logo_name_ocr')
        self.assertEqual(first, second)
        ocr.assert_called_once()

    def test_missing_ocr_does_not_report_a_match(self):
        path = self.pdf(header='Faktura')
        with patch.object(logo_matching, '_ocr_supplier_header', return_value=''):
            self.assertIsNone(logo_matching.match_pdf_logo_name(path, (0,), self.profiles))
        self.assertEqual(logo_matching._HEADER_TEXT_CACHE, {})

    def test_correct_section_page_is_used(self):
        path = self.root / 'batch.pdf'
        with fitz.open() as doc:
            doc.new_page().insert_text((30, 50), 'Other company')
            doc.new_page().insert_text((30, 50), 'Exempel Glas')
            doc.save(path)
        with patch.object(logo_matching, '_ocr_supplier_header', return_value=''):
            self.assertIsNone(logo_matching.match_pdf_logo_name(path, (0,), self.profiles))
            self.assertEqual(logo_matching.match_pdf_logo_name(path, (1,), self.profiles).vendor, self.svg.stem)

    def test_preview_name_match_selects_logo_without_visual_comparison(self):
        source = Path(__file__).resolve().parents[1] / 'paypamin_flow.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        callback = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'match_visual_supplier')
        from supplier_matching import match_supplier
        from supplier_matching import SupplierMatch
        env = dict(match_supplier=match_supplier, preview_text='No readable name', supplier_profiles=self.profiles,
                   match_pdf_logo_name=Mock(return_value=SupplierMatch(self.svg.stem,'logo_name_ocr',200)),
                   match_pdf_logo=Mock(), path='original.pdf', available_pages=[0], SVG_DIR=self.root,
                   vendor_var=Mock(), load_selected_profile=Mock(), status=Mock(), logger=Mock(),
                   messagebox=Mock(), win=Mock(), _=lambda text, **values: text.format(**values))
        exec(compile(ast.Module(body=[callback],type_ignores=[]),'preview_name_match','exec'),env)
        env['match_visual_supplier']()
        env['vendor_var'].set.assert_called_once_with(self.svg.stem)
        env['load_selected_profile'].assert_called_once()
        env['match_pdf_logo'].assert_not_called()
        self.assertIn('Bildlikhet krävs inte', env['status'].set.call_args.args[0])

    def test_real_app_detects_unsaved_svg_by_header_name(self):
        app = load_headless_app(self.root)
        app.DB_PATH = self.root/'test.sqlite3'
        app.SVG_DIR = self.root
        app.init_db()
        def cleanup_app():
            for handler in app.logger.handlers[:]:
                app.logger.removeHandler(handler)
                handler.close()
        self.addCleanup(cleanup_app)
        path = self.pdf()
        with patch.object(app,'match_pdf_logo') as visual:
            supplier = app.ReminderApp.guess_supplier(SimpleNamespace(), 'Invoice', path=str(path), page_indexes=(0,))
        self.assertEqual(supplier, self.svg.stem)
        visual.assert_not_called()
        with app.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vendor_logos').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
