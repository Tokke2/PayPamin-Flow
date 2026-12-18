"""Real Tk integration tests for the accessibility layer.

These tests intentionally use actual widgets.  They are skipped on headless
machines without Tk/display; the Linux CI job runs them under Xvfb.
"""
import os
import sys
import unittest

try:
    import tkinter as tk
    import tkinter.font as tkfont
    from tkinter import ttk
except Exception:  # pragma: no cover - exercised on minimal Python installs
    tk = None
    tkfont = None
    ttk = None

import accessibility
from accessibility import (
    AccessibleStyle,
    FOCUS,
    HIGH_CONTRAST_FIELD_BACKGROUND,
    HIGH_CONTRAST_FOCUS,
    HIGH_CONTRAST_TEXT,
    ResponsiveGrid,
    ScrollableForm,
    apply_widget_contrast,
    fit_window_to_screen,
    focus_first,
    monitor_work_area,
    move_focus,
    prepare_focus_tree,
    reveal_widget,
)


def _tk_display_available():
    if tk is None:
        return False
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        return False
    try:
        probe = tk.Tk()
        probe.withdraw()
        probe.destroy()
        return True
    except Exception:
        return False


TK_DISPLAY_AVAILABLE = _tk_display_available()


@unittest.skipUnless(TK_DISPLAY_AVAILABLE, "real Tk/display is not available")
class RealTkAccessibilityTests(unittest.TestCase):
    """Real widgets on one shared root.

    Tk is not designed for repeated interpreter creation in one process; on
    macOS that aborts the interpreter. One root for the class and one
    destroyed Toplevel per test keeps the suite stable on every platform.
    """

    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.geometry("1000x800")
        cls.root.deiconify()
        cls.root.lift()
        cls.root.update()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.root.destroy()
        except Exception:
            pass

    def setUp(self):
        self.root.focus_force()
        self.root.update()
        self._dialogs = []

    def tearDown(self):
        for dialog in self._dialogs:
            try:
                dialog.destroy()
            except Exception:
                pass
        self._dialogs.clear()
        try:
            self.root.geometry("1000x800+0+0")
            self.root.update()
        except Exception:
            pass

    def track(self, dialog):
        self._dialogs.append(dialog)
        return dialog

    def test_original_attachment_pages_can_be_previewed_selected_kept_and_cancelled(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock,patch
        import fitz
        from invoice_attachments import AttachmentDialog
        from i18n import set_language
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            source=Path(folder)/'original.pdf'
            with fitz.open() as doc:
                doc.new_page().insert_text((60,80),'Invoice 1001')
                doc.new_page().insert_text((60,80),'Attachment terms')
                doc.save(source)
            with fitz.open(source) as doc:
                window=self.track(tk.Toplevel(self.root));window.geometry('1000x700')
                dialog=AttachmentDialog(window,doc,{1},table_features=Mock())
                window.update();dialog.render()
                self.assertIsNotNone(dialog.photo)
                self.assertEqual(dialog.excluded,{1})
                self.assertFalse(dialog.remember.get())
                dialog.change_page(1);window.update()
                self.assertTrue(dialog.selected.get())
                dialog.attachment_button.invoke();window.update()
                self.assertEqual(dialog.excluded,set())
                dialog.attachment_button.invoke();window.update()
                dialog.remember.set(True)
                dialog.confirm()
                self.assertEqual(dialog.result,({1},True))
                self.assertIsNone(dialog.job);self.assertIsNone(dialog.photo)
                # All-pages removal must be rejected; cancelling must yield no plan.
                second=self.track(tk.Toplevel(self.root));second.geometry('1000x700')
                cancelled=AttachmentDialog(second,doc,{0,1})
                with patch.object(cancelled.messagebox,'showwarning') as warning:
                    cancelled.confirm();warning.assert_called_once()
                self.assertIsNone(cancelled.result)
                second.destroy();self.assertIsNone(cancelled.result)
            with fitz.open(source) as unchanged:self.assertEqual(len(unchanged),2)

    def test_ledger_receipt_requests_missing_invoice_copies_and_can_defer(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock,patch
        from test_database import load_headless_app
        with tempfile.TemporaryDirectory() as folder:
            app=load_headless_app(Path(folder));app.tk=tk;app.ttk=ttk;app.tkfont=tkfont
            try:
                app.init_db();app.set_language('sv')
                owner=self.track(tk.Toplevel(self.root))
                owner._new_toplevel=lambda title:self.track(tk.Toplevel(owner))
                owner._last_archived_ledger_pdfs=0
                owner._finalize_window_actions=Mock()
                owner.show_ledger_history=Mock()
                report=SimpleNamespace(list_date='2026-11-25',entries=[SimpleNamespace(invoice_no='1001')])
                result=SimpleNamespace(plan=None,imported=1,existing=0,marked_paid=0,payment_updates=0)
                missing=[dict(id=1,invoice_no='1001')]
                with patch.object(app,'ledger_invoice_copies_needed',return_value=missing), patch.object(app,'ledger_receipt_text',return_value='Reskontran är sparad.'), patch.object(app.ReminderApp,'import_ledger_copies',return_value=None) as pick:
                    win=app.ReminderApp.show_ledger_receipt(owner,'ledger.pdf',report,result,None)
                    win.update()
                    self.assertIn('Steg 2 av 2',win._copy_status.get())
                    self.assertIn('1001',win._copy_status.get())
                    for width in (900,650):
                        win.geometry(f'{width}x560');win.update()
                        self.assertTrue(win._copy_button.winfo_ismapped())
                        self.assertLess(win._copy_button.winfo_rootx()+win._copy_button.winfo_width(),win.winfo_rootx()+win.winfo_width()+2)
                    win._copy_button.invoke();win.update()
                    pick.assert_called_once_with(owner,invoice_ids=[1],parent=win)
                    self.assertIn('1001',win._copy_status.get())
                    self.assertEqual(win.grab_current(),win)
                    win.destroy()
            finally:
                for log in (app.logger,app.activity_logger):
                    for handler in log.handlers[:]:log.removeHandler(handler);handler.close()

    def test_raw_ppm_preview_is_accepted_by_native_tk_without_base64(self):
        pixels = b"P6\n2 1\n255\n" + bytes((255, 0, 0, 0, 255, 0))
        photo = tk.PhotoImage(master=self.root, data=pixels, format="PPM")
        self.assertEqual((photo.width(), photo.height()), (2, 1))
        self.assertEqual(photo.get(0, 0), (255, 0, 0))
        self.assertEqual(photo.get(1, 0), (0, 255, 0))

    def test_real_widgets_follow_visual_tab_order_and_show_focus(self):
        dialog = self.track(tk.Toplevel(self.root))
        frame = ttk.Frame(dialog)
        frame.pack(fill="both", expand=True)
        first = ttk.Entry(frame)
        second = ttk.Button(frame, text="Next")
        text = tk.Text(frame, height=3)
        # Creation order deliberately differs from visual order.
        second.grid(row=0, column=1, padx=8, pady=8)
        first.grid(row=0, column=0, padx=8, pady=8)
        text.grid(row=1, column=0, columnspan=2, padx=8, pady=8)
        dialog.update()

        order = prepare_focus_tree(dialog)
        self.assertEqual(order, [first, second, text])
        focus_first(dialog)
        self.assertIs(dialog.focus_get(), first)
        move_focus(first)
        self.assertIs(dialog.focus_get(), second)
        self.assertEqual(text.cget("highlightcolor"), FOCUS)
        self.assertEqual(int(text.cget("highlightthickness")), 2)

    def test_real_two_hundred_percent_form_fits_and_reveals_last_field(self):
        style = AccessibleStyle(ttk.Style(self.root), tkfont)
        style.apply(2.0)
        dialog = self.track(tk.Toplevel(self.root))
        dialog.title("200 % accessibility test")
        surface = ScrollableForm(dialog, tk, ttk, padding=12)
        entries = []
        for index in range(50):
            ttk.Label(surface.form, text=f"Field {index + 1}").grid(
                row=index, column=0, sticky="w", padx=(0, 10), pady=4,
            )
            entry = ttk.Entry(surface.form, width=32)
            entry.grid(row=index, column=1, sticky="ew", pady=4)
            entries.append(entry)
        surface.form.columnconfigure(1, weight=1)
        dialog.update()
        fit_window_to_screen(dialog, min_width=320, min_height=200)
        dialog.update()

        self.assertEqual(tuple(bool(value) for value in dialog.resizable()), (True, True))
        self.assertLessEqual(dialog.winfo_width(), dialog.winfo_screenwidth())
        self.assertLessEqual(dialog.winfo_height(), dialog.winfo_screenheight())
        order = prepare_focus_tree(dialog)
        self.assertNotIn(surface.canvas, order)
        before = surface.canvas.yview()
        entries[-1].focus_set()
        reveal_widget(entries[-1])
        dialog.update()
        after = surface.canvas.yview()
        self.assertNotEqual(before, after)
        self.assertGreater(after[1], before[1])

    def test_real_mouse_wheel_scrolls_the_form_but_not_foreign_widgets(self):
        dialog = self.track(tk.Toplevel(self.root))
        surface = ScrollableForm(dialog, tk, ttk, padding=8)
        for index in range(60):
            ttk.Label(surface.form, text=f"Row {index + 1}").grid(
                row=index, column=0, sticky="w", pady=2,
            )
        dialog.geometry("420x260+40+40")
        dialog.update()

        target = surface.form.winfo_children()[5]
        before = surface.canvas.yview()
        target.event_generate("<Button-5>", x=2, y=2)
        dialog.update()
        after_scroll = surface.canvas.yview()
        self.assertGreater(after_scroll[0], before[0])

        surface.canvas.yview_moveto(1.0)
        dialog.update()
        at_bottom = surface.canvas.yview()
        target.event_generate("<Button-5>", x=2, y=2)
        dialog.update()
        self.assertEqual(surface.canvas.yview(), at_bottom)

        other = ttk.Frame()
        self.assertIsNone(surface._on_mousewheel(type("Event", (), {"widget": other, "delta": -120, "num": None})()))

    def test_pdf_sidebar_overflow_keeps_last_field_reachable_and_actions_fixed(self):
        import ast
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import Mock
        dialog=self.track(tk.Toplevel(self.root))
        actions=ttk.Frame(dialog,height=40);actions.pack(fill='x')
        ttk.Button(actions,text='Link original').pack()
        body=ttk.Frame(dialog);body.pack(fill='both',expand=True)
        body.columnconfigure(0,weight=3);body.columnconfigure(1,weight=2)
        body.rowconfigure(0,weight=1)
        ttk.Frame(body,width=400).grid(row=0,column=0,sticky='nsew')
        source=Path(__file__).resolve().parents[1]/'paypamin_flow.py'
        tree=ast.parse(source.read_text(encoding='utf-8'))
        preview=next(node for node in ast.walk(tree) if isinstance(node,ast.FunctionDef) and node.name=='preview_invoice')
        def assignment(node,name):
            return isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id==name for t in node.targets)
        start=next(i for i,node in enumerate(preview.body) if assignment(node,'right_panel_w'))
        stop=next(i for i,node in enumerate(preview.body) if isinstance(node,ast.FunctionDef) and node.name=='load_selected_profile')
        table=next(i for i,node in enumerate(preview.body) if assignment(node,'field_table'))
        end=next(i for i,node in enumerate(preview.body) if assignment(node,'pending'))
        fields={'Invoice number':'invoice_no','Amount':'amount','Currency':'currency',
                'Invoice date':'invoice_date','Due date':'due_date','Terms':'payment_terms',
                'Customer name':'customer','Invoice text':'note','Supplier org.no':'org_number','Bankgiro':'bankgiro_number'}
        with TemporaryDirectory() as temporary:
            env=dict(tk=tk,ttk=ttk,ScrollableForm=ScrollableForm,win=dialog,body=body,
                     self=SimpleNamespace(_px=lambda n:n),preview_w=900,SVG_DIR=Path(temporary),
                     initial_profile=None,guess={key:'Long field value for wrapping' for key in fields.values()},
                     org_var=tk.StringVar(value='1234567890'),bg_var=tk.StringVar(value='12345678'),
                     fields=fields,result_labels={},status=tk.StringVar(value='Mark a field'),activate_field=Mock(),
                     _=lambda text,**values:text.format(**values))
            exec(compile(ast.Module(body=preview.body[start:stop]+preview.body[table:end],type_ignores=[]),'real_sidebar','exec'),env)
            dialog.geometry('900x360+20+20')
            dialog.update()
            surface=env['right_surface']
            self.assertGreater(surface.canvas.winfo_height(),1)
            self.assertLess(surface.canvas.yview()[1],1.0)
            top=actions.winfo_rooty()
            target=env['result_labels']['customer']
            before=surface.canvas.yview()[0]
            target.event_generate('<Button-5>',x=2,y=2)
            dialog.update()
            self.assertGreater(surface.canvas.yview()[0],before)
            surface.canvas.yview_moveto(1.0)
            dialog.update()
            final=env['result_labels']['bankgiro_number']
            self.assertLess(final.winfo_rooty(),surface.canvas.winfo_rooty()+surface.canvas.winfo_height())
            self.assertGreaterEqual(final.winfo_rooty(),surface.canvas.winfo_rooty())
            self.assertEqual(actions.winfo_rooty(),top)

    def test_complete_pdf_preview_constructs_renders_and_cancels_without_empty_window(self):
        import tempfile
        from pathlib import Path
        from types import MethodType, SimpleNamespace
        from unittest.mock import Mock, patch
        import fitz
        from test_database import load_headless_app
        observed=[]
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            app=load_headless_app(root)
            app.tk=tk;app.ttk=ttk;app.tkfont=tkfont
            app.DB_PATH=root/'preview.sqlite3';app.SVG_DIR=root/'svg';app.SVG_DIR.mkdir(exist_ok=True)
            app.init_db();app.set_language('sv')
            (app.SVG_DIR/'Selected.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding='utf-8')
            with app.connect() as db:
                db.execute('INSERT INTO vendor_logos(vendor,logo_file,org_number,bankgiro_number) VALUES(?,?,?,?)',
                           ('Chosen AB','Selected.svg','5561234567','1234567'))
            pdf=root/'invoice.pdf'
            with fitz.open() as document:
                document.new_page().insert_text((60,90),'Test Invoice')
                document.save(pdf)
            def new_window(title):
                window=self.track(tk.Toplevel(self.root));window.title(title)
                def inspect_and_cancel():
                    def descendants(widget):
                        for child in widget.winfo_children():
                            yield child
                            yield from descendants(child)
                    try:
                        widgets=list(descendants(window))
                        observed.append(any(isinstance(widget,tk.Canvas) and any(widget.type(item)=='image' for item in widget.find_all()) for widget in widgets))
                        observed.append(any(isinstance(widget,ttk.Label) and widget.cget('text')=='Avlästa värden' for widget in widgets))
                        logos=next(widget for widget in widgets if isinstance(widget,ttk.Combobox) and 'Selected.svg' in tuple(widget.cget('values')))
                        logos.set('Selected.svg')
                        logos.event_generate('<<ComboboxSelected>>')
                        window.update_idletasks()
                        observed.append(any(isinstance(widget,ttk.Combobox) and widget.get()=='Chosen AB' for widget in widgets))
                        observed.append(any(isinstance(widget,ttk.Entry) and widget.get()=='556123-4567' for widget in widgets))
                        observed.append(any(isinstance(widget,ttk.Entry) and widget.get()=='123-4567' for widget in widgets))
                        window.event_generate('<<CancelPreviewTest>>')
                    finally:
                        window.destroy()
                window.after(250,inspect_and_cancel)
                return window
            owner=SimpleNamespace(_new_toplevel=new_window,_px=lambda n:n,dismiss_row_context_menu=Mock())
            owner.close_invoice_preview=MethodType(app.ReminderApp.close_invoice_preview,owner)
            try:
                with patch.object(app,'monitor_work_area',return_value=(0,0,1000,700)), patch.object(app.messagebox,'showerror',create=True) as error:
                    app.ReminderApp.preview_invoice(owner,str(pdf),dict(invoice_no='TEST-1',customer='Test Customer'))
                error.assert_not_called()
                self.assertEqual(observed,[True,True,True,True,True])
            finally:
                for handler in app.logger.handlers[:]:
                    app.logger.removeHandler(handler);handler.close()

    def test_generic_logo_saves_from_real_dialog_with_supplier_field_left_blank(self):
        import tempfile
        from pathlib import Path
        from types import MethodType, SimpleNamespace
        from unittest.mock import Mock, patch
        import fitz
        from test_database import load_headless_app
        observed = []
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            app = load_headless_app(root)
            app.tk = tk; app.ttk = ttk; app.tkfont = tkfont
            app.DB_PATH = root / 'preview.sqlite3'
            app.SVG_DIR = root / 'svg'; app.SVG_DIR.mkdir(exist_ok=True)
            app.init_db(); app.set_language('sv')
            (app.SVG_DIR / 'logo.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding='utf-8')
            pdf = root / 'invoice.pdf'
            with fitz.open() as document:
                document.new_page().insert_text((60, 90), 'Test Invoice')
                document.save(pdf)
            def new_window(title):
                window = self.track(tk.Toplevel(self.root)); window.title(title)
                def choose_and_save():
                    def descendants(widget):
                        for child in widget.winfo_children():
                            yield child
                            yield from descendants(child)
                    try:
                        widgets = list(descendants(window))
                        logo = next(w for w in widgets if isinstance(w, ttk.Combobox) and 'logo.svg' in tuple(w.cget('values')))
                        template = next(w for w in widgets if isinstance(w, ttk.Combobox) and w is not logo)
                        logo.set('logo.svg'); logo.event_generate('<<ComboboxSelected>>')
                        observed.append(template.get())
                        next(w for w in widgets if isinstance(w, ttk.Button) and w.cget('text') == 'Spara mall och fortsätt').invoke()
                    finally:
                        if window.winfo_exists():
                            window.destroy()
                window.after(250, choose_and_save)
                return window
            owner = SimpleNamespace(_new_toplevel=new_window, _px=lambda n:n, dismiss_row_context_menu=Mock())
            owner.close_invoice_preview = MethodType(app.ReminderApp.close_invoice_preview, owner)
            try:
                with patch.object(app, 'monitor_work_area', return_value=(0, 0, 1000, 700)), patch.object(app, 'refresh_json_journal'), patch.object(app.messagebox, 'showerror', create=True) as error:
                    result = app.ReminderApp.preview_invoice(owner, str(pdf), dict(invoice_no='TEST-1', customer='Test Customer'))
                self.assertEqual(observed, [''])
                error.assert_not_called()
                self.assertEqual(result['logo_file'], 'logo.svg')
                self.assertEqual(result['template_vendor'], '@svg:logo.svg')
                with app.connect() as db:
                    row = db.execute('SELECT vendor,logo_file FROM vendor_logos').fetchone()
                    self.assertEqual(tuple(row), ('@svg:logo.svg', 'logo.svg'))
            finally:
                for handler in app.logger.handlers[:]:
                    app.logger.removeHandler(handler); handler.close()

    def test_company_manager_creates_separate_import_folder_without_switching_implicitly(self):
        import tempfile
        from pathlib import Path
        from types import MethodType, SimpleNamespace
        from unittest.mock import Mock, patch
        from test_database import load_headless_app
        with tempfile.TemporaryDirectory() as folder:
            app = load_headless_app(Path(folder))
            app.tk = tk; app.ttk = ttk; app.tkfont = tkfont
            app.set_language('sv')
            owner = SimpleNamespace(_new_toplevel=lambda title:self.track(tk.Toplevel(self.root)),
                                    start_company_switch=Mock(), company_label=Mock(), title=Mock())
            owner.active_company_name = MethodType(app.ReminderApp.active_company_name, owner)
            try:
                with patch.object(app.simpledialog, 'askstring', create=True, return_value='Example Second'), patch.object(app, 'open_path') as opened, patch.object(app.messagebox,'showinfo',create=True) as guide:
                    app.ReminderApp.company_profiles(owner)
                    window = owner._company_manager
                    window.update()
                    def descendants(widget):
                        for child in widget.winfo_children():
                            yield child
                            yield from descendants(child)
                    widgets = list(descendants(window))
                    def click(text):
                        next(w for w in widgets if isinstance(w,ttk.Button) and w.cget('text')==text).invoke()
                    click('Skapa företagsprofil…')
                    self.assertEqual(len(app.COMPANY_REGISTRY.profiles()), 2)
                    self.assertEqual(app.COMPANY_REGISTRY.current().id, 'default')
                    company = app.COMPANY_REGISTRY.profiles()[1]
                    path = app.COMPANY_REGISTRY.paths(company.id, app.APP_FOLDER).import_dir
                    guide.assert_called_once()
                    self.assertIn(str(path),guide.call_args.args[1])
                    self.assertTrue(path.is_dir())
                    self.assertNotEqual(path, app.IMPORT_DIR)
                    click('Öppna vald importmapp'); opened.assert_called_once_with(path)
                    entry=next(w for w in widgets if w.winfo_class()=='TEntry')
                    entry.delete(0,'end');entry.insert(0,'Example Renamed')
                    click('Spara företagsnamn')
                    self.assertEqual(app.COMPANY_REGISTRY.current(company.id).name,'Example Renamed')
                    self.assertEqual(app.COMPANY_REGISTRY.paths(company.id,app.APP_FOLDER).import_dir,path)
                    self.assertEqual(app.COMPANY_REGISTRY.current().id,'default')
                    owner.start_company_switch.assert_not_called()
                    entry.delete(0,'end')
                    with patch.object(app.messagebox,'showerror',create=True) as error:
                        click('Spara företagsnamn');error.assert_called_once()
                    self.assertEqual(app.COMPANY_REGISTRY.current(company.id).name,'Example Renamed')
                    from test_company_logo import SVG
                    source=Path(folder)/'company-logo.svg';source.write_bytes(SVG)
                    with patch.object(app.filedialog,'askopenfilename',create=True,return_value=str(source)):
                        click('Välj SVG-logotyp…')
                    own_svg=app.COMPANY_REGISTRY.paths(company.id,app.APP_FOLDER).svg_dir
                    self.assertIsNotNone(app.company_logo.configured_logo(own_svg))
                    self.assertIsNone(app.company_logo.configured_logo(app.SVG_DIR))
                    self.assertEqual(app.COMPANY_REGISTRY.current().id,'default')
                    click('Byt till valt företag')
                    owner.start_company_switch.assert_called_once_with(company.id, window)
                    combo=next(w for w in widgets if isinstance(w,ttk.Combobox))
                    combo.current(0);combo.event_generate('<<ComboboxSelected>>');window.update()
                    entry.delete(0,'end');entry.insert(0,'Example Active Renamed')
                    click('Spara företagsnamn')
                    self.assertEqual(app.COMPANY_REGISTRY.current().name,'Example Active Renamed')
                    owner.title.assert_called_with(f'{app.APP_NAME} · Example Active Renamed')
                    self.assertTrue(any(isinstance(w,ttk.Label) and w.cget('text')=='Aktivt företag: Example Active Renamed' for w in widgets))
                    combo.current(1);combo.event_generate('<<ComboboxSelected>>');window.update()
                    with patch.object(app.messagebox,'askyesno',create=True,return_value=True):
                        click('Ta bort företagslogotyp')
                    self.assertIsNone(app.company_logo.configured_logo(own_svg))
                    self.assertTrue(source.is_file())
            finally:
                if getattr(owner,'_company_manager',None) is not None:
                    owner._company_manager.destroy()
                for handler in app.logger.handlers[:]:
                    app.logger.removeHandler(handler); handler.close()

    def test_wrapping_action_rows_fit_without_cross_row_column_inflation(self):
        AccessibleStyle(ttk.Style(self.root),tkfont).apply(1.0)
        from accessibility import ResponsiveActions
        dialog = self.track(tk.Toplevel(self.root))
        dialog.geometry('480x300+10+10');dialog.lift()
        bar = ttk.Frame(dialog); bar.pack(fill='x', padx=12, pady=12)
        texts = ('Copy today’s logs and unresolved errors', 'Close', 'Save', 'Switch to selected company')
        buttons = [ttk.Button(bar,text=text) for text in texts]
        controller = ResponsiveActions(bar,buttons,ttk.Frame,gap=10,row_gap=8)
        dialog.update()
        for width in (480, 720, 480):
            dialog.geometry(f'{width}x300+10+10'); dialog.update()
            for button in buttons:
                self.assertGreater(button.winfo_height(), 1)
                hit=dialog.winfo_containing(button.winfo_rootx()+button.winfo_width()//2,
                                            button.winfo_rooty()+button.winfo_height()//2)
                self.assertEqual(hit,button,'A mapped button must not be covered by its row host')
                self.assertGreaterEqual(button.winfo_rootx(), bar.winfo_rootx())
                self.assertLessEqual(button.winfo_rootx()+button.winfo_width(), bar.winfo_rootx()+bar.winfo_width()+1)
            self.assertFalse(controller.reflow())

    def test_invoice_editor_keeps_save_cancel_visible_below_scroll_area(self):
        AccessibleStyle(ttk.Style(self.root),tkfont).apply(1.0)
        import tempfile
        from pathlib import Path
        from types import MethodType, SimpleNamespace
        from unittest.mock import Mock
        from test_database import load_headless_app
        observed=[]
        with tempfile.TemporaryDirectory() as folder:
            app=load_headless_app(Path(folder));app.tk=tk;app.ttk=ttk;app.tkfont=tkfont
            app.init_db();app.set_language('sv')
            def new_window(title):
                window=self.track(tk.Toplevel(self.root));window.geometry('640x430+10+10')
                def inspect_and_cancel():
                    try:
                        window.update()
                        def descendants(widget):
                            for child in widget.winfo_children():
                                yield child
                                yield from descendants(child)
                        buttons=[w for w in descendants(window) if isinstance(w,ttk.Button)]
                        save=next(w for w in buttons if w.cget('text')=='Spara')
                        cancel=next(w for w in buttons if w.cget('text')=='Avbryt')
                        surface=window._accessibility_scrollable_form
                        observed.append(save.master.master is window)
                        observed.append(surface.canvas.yview()[1]<1.0)
                        observed.append(save.winfo_rooty()+save.winfo_height()<=window.winfo_rooty()+window.winfo_height())
                        cancel.invoke()
                    finally:
                        if window.winfo_exists():window.destroy()
                window._inspect_editor=inspect_and_cancel
                return window
            def prepare(window):
                # Inspect only once the complete editor reaches its modal loop,
                # not after an arbitrary timer that can fire during construction.
                window.geometry('640x430+10+10')
                window.update()
                window.grab_set()
                window.after(100,window._inspect_editor)
            owner=SimpleNamespace(_new_toplevel=new_window,refresh=Mock(),_prepare_modal_toplevel=prepare)
            owner._dialog_form=MethodType(app.ReminderApp._dialog_form,owner)
            try:
                result=app.ReminderApp.invoice_dialog(owner,'Ny faktura')
                self.assertFalse(result)
                self.assertEqual(observed,[True,True,True])
                with app.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM invoices').fetchone()[0],0)
            finally:
                for handler in app.logger.handlers[:]:app.logger.removeHandler(handler);handler.close()

    def test_payment_template_editor_draws_ignores_saves_and_reopens_without_posting(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from i18n import _,set_language
        from payment_templates import TemplateStore
        from payment_template_ui import PaymentTemplateEditor
        from test_payment_templates import factory,example_document,rectangle
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'synthetic.pdf'
            with example_document() as doc:doc.save(path)
            store=TemplateStore(factory(Path(folder)/'company.sqlite'),seed_defaults=False)
            window=self.track(tk.Toplevel(self.root))
            window.geometry('1000x740+10+10')
            editor=PaymentTemplateEditor(window,store,_)
            window.update()
            with patch.object(editor.messagebox,'showerror') as error,patch.object(editor.messagebox,'askyesno',return_value=True):
                editor.load_pdf(path);window.update();editor.render()
                self.assertIsNotNone(editor.photo)
                rect=rectangle(editor.document[0],'INV-4242')
                def draw(box):
                    page=editor.document[editor.page]
                    width,height=page.rect.width*editor.scale,page.rect.height*editor.scale
                    editor.canvas.xview_moveto(0);editor.canvas.yview_moveto(0)
                    origin_x,origin_y=editor.canvas.canvasx(0),editor.canvas.canvasy(0)
                    editor.start_draw(SimpleNamespace(x=box[0]*width-origin_x,y=box[1]*height-origin_y))
                    editor.end_draw(SimpleNamespace(x=box[2]*width-origin_x,y=box[3]*height-origin_y))
                draw(rect)
                self.assertEqual(editor.results['reference'].get(),'INV-4242')
                self.assertEqual(len(editor.canvas.find_withtag('zone-area')),1)
                self.assertEqual(len(editor.canvas.find_withtag('zone-label')),1)
                self.assertEqual(len(editor.canvas.find_withtag('zone-caption')),1)
                editor.field.set(_('Ignorera område'));draw(rect)
                self.assertEqual(editor.results['reference'].get(),_('(ingen läsbar text)'))
                editor.undo_zone()
                self.assertEqual(editor.results['reference'].get(),'INV-4242')
                editor.change_page(1)
                editor.ignore_page.set(True);editor.toggle_ignore_page()
                self.assertEqual(editor.status.get(),_('Sidan ignoreras.'))
                editor.name.set('Example bank');editor.save()
                identity=editor.identity
                self.assertFalse(editor.dirty)
                self.assertEqual(store.load(identity)[1]['ignored_pages'],[1])
                old_document=editor.document
                editor.load_pdf(path)
                self.assertTrue(old_document.is_closed)
                editor.test_page()
                self.assertEqual(editor.results['reference'].get(),'INV-4242')
                editor.new_template()
                self.assertEqual(editor.layout['zones'],[])
                editor.templates.current(0);editor.load_template()
                self.assertEqual(editor.identity,identity)
                editor.test_page()
                self.assertEqual(editor.results['reference'].get(),'INV-4242')
                editor.change_zoom(0.25)
                self.assertTrue(editor.canvas.winfo_ismapped())
                error.assert_not_called()
                document=editor.document
                editor.close()
                self.assertTrue(document.is_closed)
                self.assertIsNone(editor.photo)
                self.assertIsNone(editor.render_job)

    def test_payment_zoom_keeps_cursor_point_and_marked_pdf_coordinates(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from i18n import _,set_language
        from payment_template_ui import PaymentTemplateEditor
        from payment_templates import TemplateStore
        from test_payment_import import bank_document
        from test_payment_templates import factory,rectangle
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'Transaktioner_zoom.pdf'
            with bank_document() as doc:doc.save(path)
            window=self.track(tk.Toplevel(self.root));window.geometry('1000x740+10+10')
            editor=PaymentTemplateEditor(window,TemplateStore(factory(Path(folder)/'company.sqlite'),seed_defaults=False),_)
            window.update()
            with patch.object(editor.messagebox,'showerror') as error,patch.object(editor.messagebox,'askyesno',return_value=True):
                editor.load_pdf(path);window.update();editor.fit_page()
                initial_scale=editor.scale
                editor.set_zoom(3.0)
                self.assertGreater(editor.scale,initial_scale)
                editor.canvas.xview_moveto(0.15);editor.canvas.yview_moveto(0.10)
                x,y=100,100
                point=(editor.canvas.canvasx(x)/editor.scale,editor.canvas.canvasy(y)/editor.scale)
                self.assertEqual(editor.zoom_wheel(SimpleNamespace(delta=120,x=x,y=y)),'break')
                self.assertEqual(editor.zoom,3.25)
                self.assertLess(abs(editor.canvas.canvasx(x)-point[0]*editor.scale),4)
                self.assertLess(abs(editor.canvas.canvasy(y)-point[1]*editor.scale),4)
                self.assertEqual(editor.zoom_wheel(SimpleNamespace(num=5,delta=0,x=x,y=y)),'break')
                self.assertEqual(editor.zoom,3.0)
                rect=rectangle(editor.document[0],'6585')
                page=editor.document[0]
                width,height=page.rect.width*editor.scale,page.rect.height*editor.scale
                editor.canvas.xview_moveto(max(0,(rect[0]*width-30)/editor.photo.width()))
                editor.canvas.yview_moveto(max(0,(rect[1]*height-30)/editor.photo.height()))
                origin=(editor.canvas.canvasx(0),editor.canvas.canvasy(0))
                editor.start_draw(SimpleNamespace(x=rect[0]*width-origin[0],y=rect[1]*height-origin[1]))
                editor.end_draw(SimpleNamespace(x=rect[2]*width-origin[0],y=rect[3]*height-origin[1]))
                self.assertEqual(editor.results['reference'].get(),'6585')
                saved=editor.layout['zones'][0]['rect'][:]
                for index,(actual,expected) in enumerate(zip(saved,rect)):
                    self.assertAlmostEqual(actual,expected,delta=2/(width if index%2==0 else height))
                editor.set_zoom(6.0)
                self.assertEqual(editor.zoom_percent.get(),'600 %')
                self.assertEqual(editor.layout['zones'][0]['rect'],saved)
                editor.zoom_percent.set('200 %');editor.zoom_choice.event_generate('<<ComboboxSelected>>')
                self.assertEqual(editor.zoom,2.0)
                editor.zoom_in_button.invoke();self.assertEqual(editor.zoom,2.25)
                editor.zoom_out_button.invoke();self.assertEqual(editor.zoom,2.0)
                self.assertTrue(window.bind('<Control-equal>'))
                editor.fit_button.invoke()
                self.assertEqual(editor.zoom,1.0)
                self.assertEqual(editor.zoom_percent.get(),'100 %')
                self.assertEqual(editor.results['reference'].get(),'6585')
                self.assertEqual(editor.layout['zones'][0]['rect'],saved)
                self.assertEqual(editor.store.list(),[])
                self.assertIn('0',editor.learning_status.get())
                error.assert_not_called()
                editor.close()

    def test_uncertain_payment_intake_uses_invoice_selection_and_learns_after_allocation(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace,MethodType
        from unittest.mock import Mock,patch
        from tkinter import messagebox as dialogs
        from test_database import load_headless_app
        from test_payment_import import bank_document,bank_layout
        from payment_templates import TemplateStore
        with tempfile.TemporaryDirectory() as folder:
            app=load_headless_app(Path(folder));app.tk=tk;app.ttk=ttk;app.tkfont=tkfont
            app.init_db();app.set_language('sv')
            with app.connect() as db:
                db.execute("INSERT INTO invoices(customer,invoice_no,due_date,amount,currency,paid,created) VALUES('Example Customer','6585','2026-11-01',1250,'SEK',0,'2026-11-01')")
            path=Path(folder)/'Transaktioner_mixed.pdf'
            with bank_document() as doc:doc.save(path)
            windows=[]
            def new_window(title):
                window=self.track(tk.Toplevel(self.root));windows.append(window)
                window.title(title);return window
            owner=SimpleNamespace(winfo_children=lambda:[],_new_toplevel=new_window,_px=lambda n:n,
                                  _prepare_modal_toplevel=Mock(),_single_instance=None,state=lambda:'normal',refresh=Mock())
            owner.payment_templates=Mock(side_effect=AssertionError('Normal intake must not open the zone editor'))
            def confirm(window):
                self.assertTrue(owner._payment_import_running)
                self.assertTrue(app.ReminderApp._company_switch_blocked(owner))
                dialog=window._payment_match_dialog
                self.assertEqual(dialog.day.get(),'2026-11-25')
                self.assertIsNotNone(dialog.expected)
                dialog.confirm()
                self.assertTrue(dialog.result['fully_paid'])
            owner.wait_window=Mock(side_effect=confirm)
            try:
                with patch.object(app,'monitor_work_area',return_value=(0,0,1100,800)),patch.object(dialogs,'askyesno',return_value=True),patch.object(dialogs,'showerror') as error,patch.object(app.messagebox,'showerror',create=True) as app_error:
                    app.ReminderApp.read_payment_pdfs(owner,paths=[path])
                    owner.wait_window.assert_called_once()
                    self.assertFalse(owner._payment_import_running)
                    error.assert_not_called();app_error.assert_not_called()
                    store=TemplateStore(app.connect)
                    with bank_document('7000','C27-19') as doc:
                        self.assertIsNotNone(store.match(doc))
                    for window in windows:
                        if window.winfo_exists():window.destroy()
                    owner.wait_window.reset_mock()
                    app.ReminderApp.read_payment_pdfs(owner,paths=[path])
                    owner.wait_window.assert_not_called()
                    count=len(windows)
                    app.ReminderApp.read_payment_pdfs(owner,paths=[path],automatic=True)
                    self.assertEqual(len(windows),count)
                    owner.payment_templates.assert_not_called()
                    owner.wait_window.assert_not_called()
                    with app.connect() as db:
                        self.assertEqual(db.execute('SELECT paid FROM invoices').fetchone()[0],1250)
            finally:
                for window in windows:
                    if window.winfo_exists():window.destroy()
                for handler in app.logger.handlers[:]:app.logger.removeHandler(handler);handler.close()

    def test_payment_match_dialog_selection_cancel_source_change_and_paid_confirmation(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock,patch
        from payment_matching import PaymentMatcher
        from payment_match_ui import PaymentMatchDialog
        from test_payment_matching import bank_row,match_factory,add_invoice,DIGEST
        from test_database import load_headless_app
        from i18n import _,set_language
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            app=load_headless_app(Path(folder));app.tk=tk;app.ttk=ttk
            connect=match_factory(Path(folder)/'match.sqlite')
            add_invoice(connect)
            matcher=PaymentMatcher(connect)
            window=self.track(tk.Toplevel(self.root));window.geometry('900x730')
            unchanged=Mock(return_value=True);opened=Mock()
            dialog=PaymentMatchDialog(window,matcher,bank_row(),DIGEST,Path(folder)/'Transaktioner_test.pdf','Example Active',_,
                table_features=app.enable_treeview_features,open_path=opened,source_unchanged=unchanged)
            window.update()
            self.assertIsNotNone(dialog.expected)
            self.assertIn('1250.00',dialog.details.get())
            self.assertEqual(dialog.day.get(),'2026-11-25')
            self.assertTrue(hasattr(dialog.tree,'_apply_column_order'))
            with connect() as db:self.assertEqual(db.execute('SELECT paid FROM invoices').fetchone()[0],0)
            with patch.object(dialog.messagebox,'askyesno',return_value=False):dialog.confirm()
            self.assertIsNone(dialog.result)
            unchanged.assert_not_called()
            unchanged.return_value=False
            with patch.object(dialog.messagebox,'askyesno',return_value=True),patch.object(dialog.messagebox,'showerror') as error:
                dialog.confirm();error.assert_called_once()
            with connect() as db:self.assertEqual(db.execute('SELECT paid FROM invoices').fetchone()[0],0)
            unchanged.return_value=True
            with patch.object(dialog.messagebox,'askyesno',return_value=True),patch.object(dialog.messagebox,'showerror') as error:
                dialog.confirm();error.assert_not_called()
            self.assertTrue(dialog.result['fully_paid'])
            with connect() as db:self.assertEqual(db.execute('SELECT paid,paid_marked_source FROM invoices').fetchone(),(1250,'bank'))
            for handler in app.logger.handlers[:]:app.logger.removeHandler(handler);handler.close()

    def test_payment_match_dialog_ambiguity_and_explicit_other_invoice(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock,patch
        from payment_matching import PaymentMatcher
        from payment_match_ui import PaymentMatchDialog
        from test_payment_matching import bank_row,match_factory,add_invoice,DIGEST
        from i18n import _,set_language
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite')
            add_invoice(connect);add_invoice(connect)
            other=add_invoice(connect,number='7000')
            matcher=PaymentMatcher(connect)
            window=self.track(tk.Toplevel(self.root))
            dialog=PaymentMatchDialog(window,matcher,bank_row(),DIGEST,'Transaktioner_test.pdf','Example Active',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            self.assertIsNone(dialog.expected)
            self.assertIn('disabled',dialog.confirm_button.state())
            dialog.search.set('7000');dialog.reload()
            self.assertEqual(dialog.expected['id'],other)
            with patch.object(dialog.messagebox,'askyesno',return_value=True) as confirm:
                dialog.confirm()
            self.assertIn('VARNING',confirm.call_args.args[1])
            with connect() as db:
                self.assertEqual(db.execute('SELECT paid FROM invoices WHERE id=?',(other,)).fetchone()[0],1250)
                self.assertEqual(db.execute("SELECT sum(paid) FROM invoices WHERE invoice_no='6585'").fetchone()[0],0)

    def test_unknown_payment_dialog_selects_invoice_without_zone_editor_and_requires_bank_values(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock,patch
        from payment_matching import PaymentMatcher
        from payment_match_ui import PaymentMatchDialog
        from test_payment_matching import match_factory,add_invoice,DIGEST
        from i18n import _,set_language
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect)
            matcher=PaymentMatcher(connect)
            row=dict(page=0,record=0,status='review',simple_review=True,values=dict(reference='',amount='',date=''))
            import fitz
            source=Path(folder)/'Transaktioner_test.pdf'
            with fitz.open() as pdf:
                pdf.new_page();pdf.save(source)
            window=self.track(tk.Toplevel(self.root))
            dialog=PaymentMatchDialog(window,matcher,row,DIGEST,source,'Example Active',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            self.assertIsNotNone(dialog.expected)
            self.assertEqual(dialog.amount.get(),'')
            self.assertEqual(dialog.day.get(),'')
            with patch.object(dialog.messagebox,'showerror') as error,patch.object(dialog.messagebox,'askyesno') as approve:
                dialog.confirm();error.assert_called_once();approve.assert_not_called()
            dialog.amount.set('100,00');dialog.day.set('2026-11-25')
            with patch.object(dialog.messagebox,'showerror') as error,patch.object(dialog.messagebox,'askyesno',return_value=True):
                dialog.confirm();error.assert_not_called()
            self.assertFalse(dialog.result['fully_paid'])
            self.assertEqual(dialog.result['remaining'],1150)
            self.assertEqual(dialog.approved_row['values']['reference'],'6585')
            with connect() as db:self.assertEqual(db.execute('SELECT paid FROM invoices').fetchone()[0],100)

    def test_inline_payment_regions_draw_read_and_keep_coordinates_at_zoom_without_training(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from test_payment_matching import match_factory,add_invoice,DIGEST
        from test_payment_suggestions import payment_doc
        from test_payment_templates import rectangle
        from i18n import _,set_language
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect)
            source=Path(folder)/'Transaktioner_test.pdf'
            with payment_doc(reference='6585') as doc:doc.save(source)
            row=dict(page=0,record=0,status='review',simple_review=True,values=dict(reference='',amount='',date=''))
            window=self.track(tk.Toplevel(self.root));window.geometry('950x760')
            dialog=PaymentMatchDialog(window,PaymentMatcher(connect),row,DIGEST,source,'Example Active',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            window.update()
            picker=dialog.region_picker
            self.assertIsNotNone(picker)
            picker.render()
            for field,text in (('reference','6585'),('amount','1250,00'),('date','2026-11-25')):
                picker.field.set(field)
                rect=rectangle(picker.document[0],text)
                page=picker.document[0]
                width,height=page.rect.width*picker.scale,page.rect.height*picker.scale
                picker.canvas.xview_moveto(0);picker.canvas.yview_moveto(0)
                ox,oy=picker.canvas.canvasx(0),picker.canvas.canvasy(0)
                picker.start_draw(SimpleNamespace(x=rect[0]*width-ox,y=rect[1]*height-oy))
                picker.end_draw(SimpleNamespace(x=rect[2]*width-ox,y=rect[3]*height-oy))
                self.assertEqual(picker.status.get(),_('Avläst i rutan: {value}',value=text),
                    f'field={field} scale={picker.scale} zones={picker.zones}')
            self.assertEqual(dialog.bank_reference,'6585')
            self.assertEqual(dialog.amount.get(),'1250,00')
            self.assertEqual(dialog.day.get(),'2026-11-25')
            zones=dialog.prepared_row()['reading_zones']
            self.assertEqual(len(zones),3)
            picker.set_zoom(2)
            self.assertEqual(dialog.prepared_row()['reading_zones'],zones)
            with connect() as db:
                self.assertEqual(db.execute('SELECT paid FROM invoices').fetchone()[0],0)
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='payment_template_examples'").fetchone())
            document=picker.document
            window.destroy()
            self.assertTrue(document.is_closed)
            self.assertIsNone(picker.job)

    def test_payment_modal_finalization_keeps_real_preview_at_work_area_height(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock,patch
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from test_payment_matching import match_factory,add_invoice,bank_row,DIGEST
        from test_payment_suggestions import payment_doc
        from test_database import load_headless_app
        from i18n import _
        with tempfile.TemporaryDirectory() as folder:
            app=load_headless_app(Path(folder))
            app.tk=tk;app.ttk=ttk;app.tkfont=tkfont
            window=None
            try:
                connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect)
                source=Path(folder)/'Transaktioner_test.pdf'
                with payment_doc(reference='6585') as doc:doc.save(source)
                window=self.track(tk.Toplevel(self.root))
                dialog=PaymentMatchDialog(window,PaymentMatcher(connect),bank_row(),DIGEST,source,'Example',_,
                    table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
                window._preview_preferred_width=1280
                owner=SimpleNamespace(_set_window_icon=Mock(),_finalize_window_actions=Mock())
                owner._finalize_toplevel=lambda w,_from_idle=False:app.ReminderApp._finalize_toplevel(owner,w,_from_idle=_from_idle)
                for area in ((0,0,1100,800),(0,0,940,650)):
                    with patch.object(app,'monitor_work_area',return_value=area),patch.object(app,'fit_window_to_screen') as generic:
                        app.ReminderApp._prepare_modal_toplevel(owner,window);window.update()
                        # Native Windows frame constraints may subtract a few
                        # client pixels on the CI desktop (e.g. 749 vs 752).
                        self.assertLessEqual(abs(window.winfo_height()-(area[3]-48)),8)
                        self.assertGreater(dialog.region_picker.canvas.winfo_height(),window.winfo_height()*.7)
                        owner._finalize_toplevel(window,_from_idle=True);window.update()
                        # Native Windows frame constraints may subtract a few
                        # client pixels on the CI desktop (e.g. 749 vs 752).
                        self.assertLessEqual(abs(window.winfo_height()-(area[3]-48)),8)
                        self.assertTrue(dialog.confirm_button.winfo_ismapped())
                        generic.assert_not_called()
                window.destroy()
            finally:
                if window is not None and window.winfo_exists():window.destroy()
                for log in (app.logger,app.activity_logger):
                    for handler in log.handlers[:]:log.removeHandler(handler);handler.close()

    def test_payment_preview_left_actions_right_stay_accessible_at_small_sizes(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from test_payment_matching import match_factory,add_invoice,bank_row,DIGEST
        from test_payment_suggestions import payment_doc
        from i18n import _
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect)
            source=Path(folder)/'Transaktioner_test.pdf'
            with payment_doc(reference='6585') as doc:doc.save(source)
            window=self.track(tk.Toplevel(self.root))
            dialog=PaymentMatchDialog(window,PaymentMatcher(connect),bank_row(),DIGEST,source,'Example',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            for width,height in ((1200,800),(940,650)):
                window.geometry(f'{width}x{height}+5+5');window.update()
                # Map first, then focus/raise. Aqua can ignore lift() on an
                # unmapped window and leave the shared root over the controls.
                window.focus_force();window.lift();window.update()
                canvas=dialog.region_picker.canvas
                self.assertLess(dialog.preview_panel.winfo_rootx(),dialog.controls_panel.winfo_rootx())
                self.assertGreater(canvas.winfo_width(),300)
                self.assertGreater(canvas.winfo_height(),height*.7)
                for button in (dialog.confirm_button,dialog.skip_button,dialog.ignore_button):
                    self.assertTrue(button.winfo_ismapped())
                    self.assertGreaterEqual(button.winfo_rootx(),dialog.controls_panel.winfo_rootx())
                    self.assertLessEqual(button.winfo_rooty()+button.winfo_height(),window.winfo_rooty()+height)
                    hit=window.winfo_containing(button.winfo_rootx()+button.winfo_width()//2,button.winfo_rooty()+button.winfo_height()//2)
                    self.assertEqual(hit,button)
                previous=canvas.winfo_height()
                dialog.surface.canvas.yview_moveto(0);window.update()
                dialog.surface.form.event_generate('<MouseWheel>',delta=-120);window.update()
                self.assertGreater(dialog.surface.canvas.yview()[0],0)
                dialog.surface.canvas.yview_moveto(1);window.update()
                self.assertEqual(canvas.winfo_height(),previous)
            window.destroy()

    def test_file_feature_marking_on_other_page_and_undo_preserve_payment_fields(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from test_payment_matching import match_factory,add_invoice,bank_row,DIGEST
        from test_payment_suggestions import payment_doc
        from test_payment_templates import rectangle
        from i18n import _
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect)
            source=Path(folder)/'Transaktioner_test.pdf'
            with payment_doc() as doc:
                doc.new_page().insert_text((40,60),'Statement document type');doc.save(source)
            window=self.track(tk.Toplevel(self.root));window.geometry('1100x750')
            dialog=PaymentMatchDialog(window,PaymentMatcher(connect),bank_row(),DIGEST,source,'Example',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            window.update();picker=dialog.region_picker
            before=dialog.draft_row()['values']
            picker.change_page(1);picker.field.set('file_ignore')
            page=picker.document[1];rect=rectangle(page,'Statement document type')
            width,height=page.rect.width*picker.scale,page.rect.height*picker.scale
            ox,oy=picker.canvas.canvasx(0),picker.canvas.canvasy(0)
            picker.start_draw(SimpleNamespace(x=rect[0]*width-ox,y=rect[1]*height-oy))
            picker.end_draw(SimpleNamespace(x=rect[2]*width-ox,y=rect[3]*height-oy))
            self.assertEqual(len(dialog.row['file_ignore_zones']),1)
            self.assertTrue(picker.ignore_similar.get())
            self.assertEqual(dialog.row['reading_zones'],[])
            self.assertEqual(dialog.draft_row()['values'],before)
            picker.undo_zone()
            self.assertEqual(dialog.row['file_ignore_zones'],[])
            self.assertFalse(picker.ignore_similar.get())
            self.assertEqual(dialog.draft_row()['values'],before)
            window.destroy()

    def test_whole_file_ignore_needs_no_invoice_and_text_rule_needs_marking(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock,patch
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from test_payment_matching import match_factory,DIGEST
        from test_payment_suggestions import payment_doc
        from test_payment_templates import rectangle
        from i18n import _
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite')
            source=Path(folder)/'Transaktioner_test.pdf'
            with payment_doc() as doc:
                zone=dict(page=0,record=0,field='file_ignore',rect=rectangle(doc[0],'Example payment'))
                doc.save(source)
            window=self.track(tk.Toplevel(self.root))
            row=dict(page=0,record=0,status='review',values=dict(reference='',amount='',date=''))
            unchanged=Mock(return_value=True)
            dialog=PaymentMatchDialog(window,PaymentMatcher(connect),row,DIGEST,source,'Example',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=unchanged)
            picker=dialog.region_picker
            picker.ignore_similar.set(True)
            with patch.object(dialog.messagebox,'showerror') as error,patch.object(dialog.messagebox,'askyesno') as question:
                dialog.confirm_ignore_file();error.assert_called_once();question.assert_not_called()
            dialog.region_changed('file_ignore','Example payment',[zone])
            self.assertEqual(dialog.row['reading_zones'],[])
            with patch.object(dialog.messagebox,'askyesno',return_value=False):dialog.confirm_ignore_file()
            self.assertIsNone(dialog.result)
            unchanged.return_value=False
            with patch.object(dialog.messagebox,'showerror') as error:
                dialog.confirm_ignore_file();error.assert_called_once()
            unchanged.return_value=True
            with patch.object(dialog.messagebox,'askyesno',return_value=True):dialog.confirm_ignore_file()
            self.assertTrue(dialog.result['ignored_file'])
            self.assertEqual(dialog.result['ignore_rule']['selections'][0]['text'],'example payment')
            with connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM bank_payment_allocations').fetchone()[0],0)

    def test_payment_left_in_right_out_ctrl_zoom_and_plain_wheel_blocked(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from test_payment_matching import match_factory,add_invoice,bank_row,DIGEST
        from test_payment_suggestions import payment_doc
        from i18n import _
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect)
            source=Path(folder)/'Transaktioner_test.pdf'
            with payment_doc(reference='6585') as doc:doc.save(source)
            window=self.track(tk.Toplevel(self.root));window.geometry('1100x750')
            dialog=PaymentMatchDialog(window,PaymentMatcher(connect),bank_row(),DIGEST,source,'Example',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            window.update();window.focus_force();window.update()
            picker=dialog.region_picker;picker.render();canvas=picker.canvas
            self.assertFalse(hasattr(picker,'mouse_zoom_button'))
            before=dialog.draft_row()['values']
            picker.set_zoom(3)
            # Plain wheel never scrolls the PDF or the side form. Ctrl works on hover.
            dialog.surface.canvas.focus_set();window.update()
            view=canvas.yview()
            canvas.event_generate('<MouseWheel>',delta=-120,x=100,y=100)
            self.assertEqual(canvas.yview(),view)
            canvas.event_generate('<Control-MouseWheel>',delta=120,x=100,y=100)
            self.assertEqual(picker.zoom,3.25)
            canvas.event_generate('<ButtonPress-3>',x=100,y=100);window.update()
            self.assertEqual(picker.zoom,3)
            self.assertTrue(picker.has_focus())
            canvas.event_generate('<ButtonPress-1>',x=100,y=100)
            canvas.event_generate('<ButtonRelease-1>',x=100,y=100)
            self.assertEqual(picker.zoom,3.25)
            canvas.xview_moveto(.2);canvas.yview_moveto(.2)
            y=canvas.yview()[0]
            canvas.event_generate('<Down>')
            self.assertGreater(canvas.yview()[0],y)
            x=canvas.xview()[0]
            canvas.event_generate('<Right>')
            self.assertGreater(canvas.xview()[0],x)
            y=canvas.yview()[0]
            canvas.event_generate('<MouseWheel>',delta=-120,x=100,y=100)
            self.assertEqual(canvas.yview()[0],y)
            self.assertEqual(picker.zoom,3.25)
            canvas.event_generate('<Control-MouseWheel>',delta=120,x=100,y=100)
            self.assertEqual(picker.zoom,3.5)
            self.assertEqual(picker.zones,[])
            self.assertEqual(dialog.draft_row()['values'],before)
            canvas.event_generate('<ButtonPress-1>',x=100,y=100)
            self.assertIsNotNone(picker.start)
            dialog.surface.canvas.focus_set();window.update()
            self.assertIsNone(picker.start);self.assertIsNone(picker.draft)
            view=canvas.yview()
            canvas.event_generate('<MouseWheel>',delta=-120,x=100,y=100)
            self.assertEqual(canvas.yview(),view)
            with connect() as db:self.assertEqual(db.execute('SELECT paid FROM invoices').fetchone()[0],0)
            window.destroy()

    def test_learned_payment_rows_and_optional_fields_are_visible_without_reentry_or_booking(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from payment_templates import TemplateStore
        from payment_import import import_payment_pdf
        from payment_suggestions import suggest_document,learn_confirmed_matches
        from test_payment_matching import match_factory,add_invoice,DIGEST
        from test_payment_suggestions import complete_payment_doc
        from i18n import _,set_language
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect)
            store=TemplateStore(connect,seed_defaults=False)
            first=Path(folder)/'Transaktioner_first.pdf'
            with complete_payment_doc() as doc:
                doc.save(first);approved=suggest_document(doc)
            self.assertTrue(learn_confirmed_matches(store,first,approved))
            source=Path(folder)/'Transaktioner_next.pdf'
            with complete_payment_doc(payer='Another longer payer AB',transaction_id='TX-NEXT') as doc:doc.save(source)
            row=import_payment_pdf(source,store,Mock(side_effect=AssertionError('Known fields must not be requested again')))[0]
            window=self.track(tk.Toplevel(self.root));window.geometry('1100x750')
            dialog=PaymentMatchDialog(window,PaymentMatcher(connect),row,DIGEST,source,'Example',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            window.update();dialog.region_picker.render()
            picker=dialog.region_picker
            self.assertEqual(len(picker.zones),7)
            self.assertIn('Inlärd läsning',dialog.learning_label.cget('text'))
            self.assertEqual(picker.field_list.values['payer'].get(),'Another longer payer AB')
            self.assertEqual(picker.field_list.values['transaction_id'].get(),'TX-NEXT')
            self.assertEqual(dialog.draft_row()['values']['payer'],'Another longer payer AB')
            self.assertEqual(len(picker.canvas.find_withtag('zone-area')),7)
            dialog.region_changed('payer','Confirmed payer',picker.zones)
            dialog.region_changed('recipient','New account',picker.zones)
            dialog.region_changed('transaction_id','TX-CORRECTED',picker.zones)
            self.assertIn('Confirmed payer',dialog.payer_label.cget('text'))
            self.assertEqual(dialog.draft_row()['values']['recipient'],'New account')
            self.assertEqual(dialog.draft_row()['values']['transaction_id'],'TX-CORRECTED')
            self.assertEqual(row['values']['transaction_id'],'TX-NEXT')
            with connect() as db:self.assertEqual(db.execute('SELECT paid FROM invoices').fetchone()[0],0)
            window.destroy()

    def test_invoice_style_field_rows_labelled_regions_redraw_and_remove_safely(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from region_fields import FIELD_COLORS
        from test_payment_matching import match_factory,add_invoice,bank_row,DIGEST
        from test_payment_suggestions import payment_doc
        from test_payment_templates import rectangle
        from i18n import _,set_language
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect)
            source=Path(folder)/'Transaktioner_test.pdf'
            with payment_doc(reference='6585') as doc:doc.save(source)
            window=self.track(tk.Toplevel(self.root));window.geometry('1100x750')
            dialog=PaymentMatchDialog(window,PaymentMatcher(connect),bank_row(),DIGEST,source,'Example',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            window.update();picker=dialog.region_picker;picker.render()
            def draw(field,text):
                picker.field_list.mark_buttons[field].invoke()
                rect=rectangle(picker.document[0],text)
                width,height=picker.document[0].rect.width*picker.scale,picker.document[0].rect.height*picker.scale
                picker.canvas.xview_moveto(0);picker.canvas.yview_moveto(0)
                ox,oy=picker.canvas.canvasx(0),picker.canvas.canvasy(0)
                picker.start_draw(SimpleNamespace(x=rect[0]*width-ox,y=rect[1]*height-oy))
                picker.end_draw(SimpleNamespace(x=rect[2]*width-ox,y=rect[3]*height-oy))
            draw('reference','6585');draw('amount','1250,00');draw('amount','1250,00')
            self.assertEqual(len(picker.zones),2)  # redraw replaces, never duplicates
            self.assertEqual(picker.field_list.values['amount'].get(),'1250,00')
            self.assertEqual(picker.field_list.mark_buttons['amount'].cget('text'),_('Ritar…'))
            captions=[picker.canvas.itemcget(item,'text') for item in picker.canvas.find_withtag('zone') if picker.canvas.type(item)=='text']
            self.assertIn(_('Inbetalt belopp'),captions)
            outlines=[picker.canvas.itemcget(item,'outline') for item in picker.canvas.find_withtag('zone') if picker.canvas.type(item)=='rectangle']
            self.assertIn(FIELD_COLORS['reference'],outlines);self.assertIn(FIELD_COLORS['amount'],outlines)
            picker.field_list.remove_buttons['amount'].invoke()
            self.assertEqual([z['field'] for z in picker.zones],['reference'])
            self.assertEqual(dialog.amount.get(),'1250,00')
            picker.clear_regions();self.assertEqual(dialog.row['reading_zones'],[])
            with connect() as db:
                self.assertEqual(db.execute('SELECT paid FROM invoices').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM bank_payment_allocations').fetchone()[0],0)
            window.destroy()

    def test_template_field_list_removal_preserves_other_payment_records(self):
        import tempfile
        from pathlib import Path
        from payment_template_ui import PaymentTemplateEditor
        from payment_templates import TemplateStore
        from test_payment_templates import factory,example_document,rectangle
        from i18n import _,set_language
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'Transaktioner_test.pdf'
            with example_document() as doc:doc.save(path)
            store=TemplateStore(factory(Path(folder)/'company.sqlite'),seed_defaults=False)
            window=self.track(tk.Toplevel(self.root));window.geometry('1100x750')
            editor=PaymentTemplateEditor(window,store,_);window.update();editor.load_pdf(path)
            rect=rectangle(editor.document[0],'INV-4242')
            editor.layout['zones']=[dict(page=0,record=0,field='reference',rect=rect),dict(page=0,record=1,field='reference',rect=rect)]
            editor.test_page();self.assertEqual(editor.field_list.values['reference'].get(),'INV-4242')
            editor.field_list.mark_buttons['reference'].invoke()
            self.assertEqual(editor.field.get(),_('OCR / fakturanummer'))
            editor.field_list.remove_buttons['reference'].invoke()
            self.assertEqual(len(editor.layout['zones']),1)
            self.assertEqual(editor.layout['zones'][0]['record'],1)
            editor.clear_regions();self.assertEqual(len(editor.layout['zones']),1)
            self.assertTrue(editor.dirty);self.assertEqual(store.list(),[])
            window.destroy()

    def test_original_bank_pdf_fit_page_zoom_navigation_and_preserved_drafts(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from test_payment_matching import match_factory,add_invoice,bank_row,DIGEST
        from test_payment_suggestions import payment_doc
        from i18n import _,set_language
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect)
            source=Path(folder)/'Transaktioner_test.pdf'
            with payment_doc(reference='6585') as doc:
                doc.new_page().insert_text((40,60),'Original second page')
                doc.save(source)
            window=self.track(tk.Toplevel(self.root));window.geometry('950x760')
            row=bank_row(payer='Example payer')
            dialog=PaymentMatchDialog(window,PaymentMatcher(connect),row,DIGEST,source,'Example',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            window.update();picker=dialog.region_picker;picker.render()
            self.assertEqual(picker.fit_mode,'page')
            page=picker.document[0]
            self.assertLessEqual(page.rect.width*picker.scale,picker.canvas.winfo_width())
            self.assertLessEqual(page.rect.height*picker.scale,picker.canvas.winfo_height())
            picker.set_zoom(2)
            zoomed=picker.scale
            picker.fit('page');self.assertLess(picker.scale,zoomed)
            picker.change_page(1);self.assertEqual(picker.page_index,1)
            self.assertEqual(picker.page_text.get(),_('Sida {page} av {pages}',page=2,pages=2))
            picker.change_page(100);self.assertEqual(picker.page_index,1)
            picker.change_page(-100);self.assertEqual(picker.page_index,0)
            before=dialog.draft_row()['values']
            for field in ('reference','amount','date'):dialog.region_changed(field,'',[])
            self.assertEqual(dialog.draft_row()['values'],before)
            dialog.amount.set('not money')
            self.assertEqual(dialog.draft_row()['status'],'review')
            self.assertEqual(dialog.draft_row()['values']['payer'],'Example payer')
            window.destroy()

    def test_paid_invoice_dialog_explicit_evidence_only_confirmation(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock,patch
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from test_payment_matching import match_factory,add_invoice,bank_row,DIGEST
        from test_payment_suggestions import payment_doc
        from i18n import _,set_language
        set_language('sv')
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect,paid=1250)
            source=Path(folder)/'Transaktioner_test.pdf'
            with payment_doc(reference='6585') as doc:doc.save(source)
            with connect() as db:before=db.execute('SELECT * FROM invoices').fetchone()
            window=self.track(tk.Toplevel(self.root))
            dialog=PaymentMatchDialog(window,PaymentMatcher(connect),bank_row(),DIGEST,source,'Example',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            self.assertEqual(dialog.confirm_button.cget('text'),_('Koppla underlag – redan betald'))
            with patch.object(dialog.messagebox,'askyesno',return_value=True) as question:
                dialog.confirm()
            self.assertIn('Betalt belopp ändras inte',question.call_args.args[1])
            self.assertIn('2026-11-25',question.call_args.args[1])
            self.assertIn(source.name,question.call_args.args[1])
            self.assertIn('6585',question.call_args.args[1])
            self.assertTrue(dialog.result['already_paid'])
            with connect() as db:self.assertEqual(db.execute('SELECT * FROM invoices').fetchone(),before)

    def test_skip_requires_marking_and_confirmation_without_booking(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock,patch
        from payment_match_ui import PaymentMatchDialog
        from payment_matching import PaymentMatcher
        from test_payment_matching import match_factory,add_invoice,bank_row,DIGEST
        from test_payment_suggestions import payment_doc
        from test_payment_templates import rectangle
        from i18n import _
        with tempfile.TemporaryDirectory() as folder:
            connect=match_factory(Path(folder)/'match.sqlite');add_invoice(connect)
            source=Path(folder)/'Transaktioner_test.pdf'
            with payment_doc(reference='6585') as doc:
                rect=rectangle(doc[0],'1250,00');doc.save(source)
            window=self.track(tk.Toplevel(self.root))
            dialog=PaymentMatchDialog(window,PaymentMatcher(connect),bank_row(),DIGEST,source,'Example',_,
                table_features=Mock(),open_path=Mock(),source_unchanged=lambda:True)
            with patch.object(dialog.messagebox,'showinfo') as info:
                dialog.confirm_skip();info.assert_called_once()
            zone=dict(page=0,record=0,field='skip',rect=rect)
            dialog.region_changed('skip','1250,00',[zone])
            self.assertIsNone(dialog.result)
            with patch.object(dialog.messagebox,'askyesno',return_value=False):dialog.confirm_skip()
            self.assertIsNone(dialog.result)
            with patch.object(dialog.messagebox,'askyesno',return_value=True):dialog.confirm_skip()
            self.assertTrue(dialog.result['skipped'])
            self.assertEqual(dialog.approved_row['status'],'skipped')
            with connect() as db:
                self.assertEqual(db.execute('SELECT paid FROM invoices').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM bank_payment_allocations').fetchone()[0],0)

    def test_main_layout_reserves_footer_and_real_ledger_scrollbars(self):
        AccessibleStyle(ttk.Style(self.root),tkfont).apply(1.0)
        import ast
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock,patch
        from test_database import load_headless_app
        with tempfile.TemporaryDirectory() as folder:
            app=load_headless_app(Path(folder));app.tk=tk;app.ttk=ttk;app.tkfont=tkfont
            app.init_db();app.set_language('sv')
            window=self.track(tk.Toplevel(self.root))
            source=Path(__file__).resolve().parents[1]/'paypamin_flow.py'
            tree=ast.parse(source.read_text(encoding='utf-8'))
            build=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name=='build')
            for node in ast.walk(build):
                if isinstance(node,ast.Attribute) and isinstance(node.value,ast.Name) and node.value.id=='self' and not hasattr(window,node.attr):
                    setattr(window,node.attr,Mock())
            window._brand_logo=None;window._header_icon=None
            window._update_install_running=False;window._update_check_running=False
            window.dpi_scale=1.0;window.ui_font_scale=1.0
            window._high_contrast=False;window._theme='light'
            window.current_filter_key='current';window.invoice_sort_column='due_date';window.invoice_sort_reverse=False
            window._px=lambda n:n
            window.active_company_name=lambda:'Example Company'
            window._update_button_idle_text=lambda:'Uppdatera appen'
            window._update_button_style=lambda:'TButton'
            window._defaults_summary_text=lambda:'Default reminder terms'
            company=app.COMPANY_REGISTRY.create('Example Second')
            window.start_company_switch=Mock(return_value=False)
            window.company_profiles=Mock()
            window.open_import_folder=Mock()
            window.scan_import_folder=Mock()
            window.configure_payment_folder=Mock()
            window.read_payment_pdfs=Mock()
            window.payment_ignored_files=Mock()
            try:
                with patch.object(app,'monitor_work_area',return_value=(0,0,1000,740)):
                    app.ReminderApp.build(window)
                window.update()
                self.assertEqual(str(window.company_selector.cget('state')),'readonly')
                self.assertIn('Example Second',window.company_selector.cget('values'))
                self.assertIn(str(app.IMPORT_DIR),window.company_import_label.cget('text'))
                window.company_selector.current(1)
                window.company_selector.event_generate('<<ComboboxSelected>>')
                window.update()
                window.start_company_switch.assert_called_once_with(company.id)
                self.assertEqual(window.company_selector.current(),0)
                for width,height in ((1100,800),(940,700)):
                    window.geometry(f'{width}x{height}+10+10');window.lift();window.update()
                    self.assertGreater(window.tree.winfo_height(),80)
                    for button in (window.open_company_import_button,window.scan_company_import_button,window.payment_folder_button,window.payment_scan_button):
                        self.assertTrue(button.winfo_ismapped())
                        hit=window.winfo_containing(button.winfo_rootx()+button.winfo_width()//2,
                                                    button.winfo_rooty()+button.winfo_height()//2)
                        self.assertEqual(hit,button,'Folder action must be visible and receive pointer clicks')
                        self.assertIn(button,prepare_focus_tree(window))
                        self.assertGreater(button.winfo_width(),1)
                        self.assertLessEqual(button.winfo_rootx()+button.winfo_width(),window.winfo_rootx()+window.winfo_width())
                        self.assertLessEqual(button.winfo_rooty()+button.winfo_height(),window.tree.winfo_rooty())
                    if width==1100:
                        window.open_company_import_button.invoke();window.open_import_folder.assert_called_once_with()
                        window.scan_company_import_button.invoke();window.scan_import_folder.assert_called_once_with()
                        window.payment_folder_button.invoke();window.configure_payment_folder.assert_called_once_with()
                        window.payment_scan_button.invoke();window.read_payment_pdfs.assert_called_once_with(folder=True)
                    menu_buttons=[w for w in window.winfo_children() for w in w.winfo_children() if isinstance(w,ttk.Menubutton)]
                    self.assertTrue(any(w.cget('text')=='Fler åtgärder' for w in menu_buttons))
                    more=next(w for w in menu_buttons if w.cget('text')=='Fler åtgärder')
                    self.assertIn(more,prepare_focus_tree(window))
                    menu=window.nametowidget(more.cget('menu'))
                    labels=[menu.entrycget(i,'label') for i in range(menu.index('end')+1)]
                    self.assertIn('Redigera P1',labels)
                    if width==1100:
                        menu.invoke(labels.index('Redigera P1'));window.edit_p1.assert_called_once()
                    self.assertEqual(window.tree.winfo_manager(),'grid')
                    bars=[w for w in window.tree.master.winfo_children() if isinstance(w,ttk.Scrollbar)]
                    self.assertEqual(len(bars),2)
                    self.assertTrue(all(w.winfo_ismapped() for w in bars))
                    self.assertLessEqual(window._footer.winfo_rooty()+window._footer.winfo_height(),window.winfo_rooty()+window.winfo_height())
            finally:
                window.destroy()
                for handler in app.logger.handlers[:]:app.logger.removeHandler(handler);handler.close()

    def test_real_work_area_is_a_usable_rectangle_inside_the_screen(self):
        screen_width, screen_height = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        left, top, width, height = monitor_work_area(self.root)
        self.assertGreaterEqual(width, 240)
        self.assertGreaterEqual(height, 200)
        self.assertLessEqual(width, screen_width + 2)
        self.assertLessEqual(height, screen_height + 2)
        self.assertGreaterEqual(left, 0)
        self.assertGreaterEqual(top, 0)

    def test_real_dialog_stays_inside_the_work_area_with_large_text(self):
        style = AccessibleStyle(ttk.Style(self.root), tkfont)
        style.apply(2.0)
        dialog = self.track(tk.Toplevel(self.root))
        surface = ScrollableForm(dialog, tk, ttk, padding=12)
        for index in range(40):
            ttk.Label(surface.form, text=f"Field {index + 1}").grid(
                row=index, column=0, sticky="w", pady=4,
            )
        dialog.update()
        fit_window_to_screen(dialog, min_width=320, min_height=200)
        dialog.update()
        left, top, width, height = monitor_work_area(dialog)
        self.assertLessEqual(dialog.winfo_y() + dialog.winfo_height(), top + height + 1)
        self.assertLessEqual(dialog.winfo_x() + dialog.winfo_width(), left + width + 1)

    def test_real_form_reflows_between_three_and_one_column_on_resize(self):
        dialog = self.track(tk.Toplevel(self.root))
        surface = ScrollableForm(dialog, tk, ttk, padding=8)
        form = surface.form
        grid = ResponsiveGrid(form)
        cells = []
        for index in range(6):
            frame = ttk.Frame(form)
            label = ttk.Label(frame, text=f"Field {index + 1}")
            label.grid(row=0, column=0, sticky="w")
            entry = ttk.Entry(frame, width=14)
            entry.grid(row=1, column=0, sticky="w")
            grid.add_cell(frame, label=label, entry=entry)
            cells.append(frame)
        dialog.geometry("960x420+40+40")
        dialog.update()
        grid.apply(940)
        dialog.update()

        self.assertEqual({cell.grid_info()["column"] for cell in cells}, {0, 1, 2})
        self.assertFalse(surface.horizontal.winfo_ismapped())

        dialog.geometry("420x420+40+40")
        dialog.update()
        grid.apply(390)
        dialog.update()

        self.assertEqual({cell.grid_info()["column"] for cell in cells}, {0})
        self.assertFalse(surface.horizontal.winfo_ismapped())
        for cell in cells:
            self.assertTrue(cell.winfo_ismapped())

    def test_real_fit_to_content_keeps_the_requested_size_inside_the_cap(self):
        dialog = self.track(tk.Toplevel(self.root))
        surface = ScrollableForm(dialog, tk, ttk, padding=8)
        for index in range(30):
            ttk.Label(surface.form, text=f"Row {index + 1}").grid(
                row=index, column=0, sticky="w", pady=2,
            )
        dialog.update()

        size = surface.fit_to_content(max_width=520, max_height=240)

        self.assertIsNotNone(size)
        self.assertLessEqual(size[0], 520)
        self.assertLessEqual(size[1], 240)
        self.assertLessEqual(int(surface.canvas.cget("width")), 520)
        self.assertLessEqual(int(surface.canvas.cget("height")), 240)

    def test_real_high_contrast_changes_ttk_and_classic_widgets(self):
        style = AccessibleStyle(ttk.Style(self.root), tkfont)
        style.apply(2.0, high_contrast=True)
        label = ttk.Label(self.root, text="High contrast")
        label.pack()
        text = tk.Text(self.root, height=3)
        text.pack()
        apply_widget_contrast(self.root, True)
        prepare_focus_tree(self.root, True)
        self.root.update()

        self.assertEqual(style.style.lookup("TLabel", "foreground").lower(), HIGH_CONTRAST_TEXT.lower())
        self.assertEqual(text.cget("background"), HIGH_CONTRAST_FIELD_BACKGROUND)
        self.assertEqual(text.cget("foreground"), HIGH_CONTRAST_TEXT)
        self.assertEqual(text.cget("highlightcolor"), HIGH_CONTRAST_FOCUS)

        style.apply(1.0, high_contrast=False)
        apply_widget_contrast(self.root, False)
        self.assertEqual(text.cget("background"), "#FFFFFF")
        self.assertEqual(text.cget("highlightcolor"), FOCUS)


    def test_real_dark_theme_paints_ttk_and_classic_widgets(self):
        """A dark theme must be a real paint, not only a palette dict.

        The clam theme refuses an unknown colour or an option a style does not
        support, so building the widgets on the real toolkit proves that every
        dark value can actually be drawn.
        """
        style = AccessibleStyle(ttk.Style(self.root), tkfont)
        style.apply(1.0, theme="dark")
        dialog = self.track(tk.Toplevel(self.root))
        dialog.configure(bg=style.palette["background"])
        frame = ttk.Frame(dialog)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Mörkt", style="Title.TLabel").pack(anchor="w")
        ttk.Label(frame, text="Underrubrik", style="Sub.TLabel").pack(anchor="w")
        ttk.Button(frame, text="Knapp").pack(anchor="w")
        ttk.Button(frame, text="Spara", style="Accent.TButton").pack(anchor="w")
        ttk.Button(frame, text="Ta bort vald", style="Danger.TButton").pack(anchor="w")
        ttk.Button(frame, text="Tyst", style="Quiet.TButton").pack(anchor="w")
        entry = ttk.Entry(frame)
        entry.pack(fill="x")
        tree = ttk.Treeview(frame, columns=("a",), show="headings")
        tree.heading("a", text="Kolumn")
        tree.pack(fill="both", expand=True)
        text = tk.Text(frame, height=2)
        text.pack(fill="x")
        apply_widget_contrast(dialog, False, "dark")
        dialog.update()

        self.assertEqual(style.style.lookup("TLabel", "foreground").lower(), accessibility.DARK_TEXT.lower())
        self.assertEqual(style.style.lookup("TFrame", "background").lower(), accessibility.DARK_BACKGROUND.lower())
        self.assertEqual(style.style.lookup("Treeview", "fieldbackground").lower(), accessibility.DARK_SURFACE.lower())
        self.assertEqual(style.style.lookup("Accent.TButton", "background").lower(), accessibility.DARK_ACCENT.lower())
        self.assertEqual(text.cget("background").lower(), accessibility.DARK_FIELD_BACKGROUND.lower())
        self.assertEqual(text.cget("foreground").lower(), accessibility.DARK_TEXT.lower())
        self.assertEqual(dialog.cget("background").lower(), accessibility.DARK_BACKGROUND.lower())

        # Leave the shared root in the light theme for the tests after this one.
        style.apply(1.0)
        apply_widget_contrast(self.root, False, "light")

    def test_the_real_clam_theme_never_keeps_its_own_greys(self):
        """Nothing may fall back to clam's warm grey, which looks dusty.

        clam answers a style it does not know with #dcdad5/#cfcdc8/#9e9a91 and
        maps the read-only combination field and the notebook tab itself. The
        checks below read the values the real toolkit will paint with, state
        included, so a map that overrides a configure call is caught here and
        not by the user.
        """
        style = AccessibleStyle(ttk.Style(self.root), tkfont)
        clam = {"#dcdad5", "#cfcdc8", "#9e9a91", "#eeebe7", "#bab5ab", "#e3dfd9"}
        for theme, surface, field, heading in (
            ("light", accessibility.SURFACE, accessibility.FIELD_BACKGROUND, accessibility.HEADING_BACKGROUND),
            ("dark", accessibility.DARK_SURFACE, accessibility.DARK_FIELD_BACKGROUND, accessibility.DARK_HEADING_BACKGROUND),
        ):
            with self.subTest(theme=theme):
                style.apply(1.0, theme=theme)
                self.root.update()
                for name, option in (
                    ("TButton", "background"), ("TButton", "bordercolor"),
                    ("TNotebook.Tab", "background"), ("TCombobox", "fieldbackground"),
                    ("TEntry", "fieldbackground"), ("Treeview", "fieldbackground"),
                    ("Treeview.Heading", "background"), ("TScrollbar", "background"),
                ):
                    value = str(style.style.lookup(name, option) or "").lower()
                    self.assertNotIn(value, clam, f"{name}.{option} = {value}")
                self.assertEqual(
                    str(style.style.lookup("TCombobox", "fieldbackground", ("readonly",))).lower(),
                    field.lower(),
                )
                self.assertEqual(
                    str(style.style.lookup("TNotebook.Tab", "background", ("selected",))).lower(),
                    surface.lower(),
                )
                self.assertEqual(
                    str(style.style.lookup("Treeview.Heading", "lightcolor")).lower(),
                    heading.lower(),
                )
                self.assertEqual(
                    str(style.style.lookup("Treeview.Heading", "darkcolor")).lower(),
                    heading.lower(),
                )
        style.apply(1.0)

    def test_the_support_dialogue_styles_exist_on_a_real_toolkit(self):
        """The card and channel styles must be usable, not just configured.

        A style name that is configured but never registered, or a colour that
        the theme refuses, raises TclError the moment the dialogue is built.
        This test builds the real widgets on the real clam theme.
        """
        style = AccessibleStyle(ttk.Style(self.root), tkfont)
        style.apply(1.0)
        self.root.update()
        dialog = self.track(tk.Toplevel(self.root))
        card = ttk.Frame(dialog, style="Card.TFrame", padding=(16, 14))
        card.pack(fill="x")
        label = ttk.Label(card, text="Kicker", style="CardKicker.TLabel")
        label.pack(anchor="w")
        ttk.Label(card, text="Heading", style="CardHeading.TLabel").pack(anchor="w")
        ttk.Label(card, text="Body", style="CardBody.TLabel").pack(anchor="w")
        ttk.Label(card, text="Sub", style="CardSub.TLabel").pack(anchor="w")
        buttons = [
            ttk.Button(card, text="Swish", style="Swish.TButton"),
            ttk.Button(card, text="PayPal", style="PayPal.TButton"),
            ttk.Button(card, text="Ko-fi", style="Kofi.TButton"),
        ]
        for button in buttons:
            button.pack(fill="x", pady=2)
        dialog.update()
        self.assertEqual(label.cget("style"), "CardKicker.TLabel")
        for button, colour in zip(buttons, ("#0B7A4B", "#0070BA", "#C0392B")):
            name = button.cget("style")
            self.assertTrue(name.endswith(".TButton"), name)
            self.assertEqual(str(style.style.lookup(name, "background")).lower(), colour.lower())
            self.assertEqual(str(style.style.lookup(name, "foreground")).lower(), "#ffffff")
        self.assertEqual(str(style.style.lookup("Card.TFrame", "background")).lower(), "#ffffff")


if __name__ == "__main__":
    unittest.main()
