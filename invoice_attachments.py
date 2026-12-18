"""Explicit attachment-page review; originals are never changed.

Learning is company-local and recognizes identical page content, not a page
number or a broad word such as 'attachment'. Suggestions always need approval.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import tempfile

from accessibility import preview_raster_scale, ResponsiveActions
from i18n import _

logger = logging.getLogger(__name__)


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def page_signature(page):
    """Text AND bounded rendered content, including images and annotations."""
    import fitz
    scale = preview_raster_scale(page.rect.width, page.rect.height, 600, 800)
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    digest = hashlib.sha256()
    digest.update(json.dumps([page.rect.width, page.rect.height, page.rotation]).encode())
    digest.update(page.get_text().encode('utf-8'))
    digest.update(pix.samples)
    return digest.hexdigest()


class AttachmentStore:
    def __init__(self, connect):
        self.connect = connect
        with connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS invoice_attachment_pages (
                signature TEXT PRIMARY KEY, confirmed TEXT NOT NULL)''')

    def suggestions(self, signatures):
        with self.connect() as db:
            known = {row[0] for row in db.execute('SELECT signature FROM invoice_attachment_pages')}
        return {index for index, signature in enumerate(signatures) if signature in known}

    def remember(self, signatures, excluded):
        """Also forget a suggestion explicitly kept by the user on this review."""
        selected = {signatures[index] for index in excluded}
        # Identical pages kept elsewhere in this document are ambiguous; do not
        # learn to remove them next time.
        kept = {signature for index, signature in enumerate(signatures) if index not in excluded}
        with self.connect() as db:
            for signature in set(signatures):
                db.execute('DELETE FROM invoice_attachment_pages WHERE signature=?', (signature,))
            db.executemany('INSERT INTO invoice_attachment_pages VALUES(?,?)',
                           [(signature, datetime.now(timezone.utc).isoformat()) for signature in selected - kept])


@dataclass
class AttachmentImport:
    path: Path
    original: Path
    original_digest: str
    excluded: tuple = ()
    signatures: tuple = ()
    remember_choice: bool = False
    store: object = None
    created: bool = False
    accepted: bool = False

    def accept(self):
        # Mark ownership first: a learning failure must never delete the PDF
        # already linked by the successful invoice transaction.
        self.accepted = True
        if self.remember_choice:
            self.store.remember(self.signatures, set(self.excluded))

    def discard(self):
        if self.created and not self.accepted:
            self.path.unlink(missing_ok=True)


def prepare_copy(path, directory, signatures, excluded, expected_digest, *, store=None, remember=False):
    """Validate selection and changed-source guard before making a private copy."""
    import fitz
    path = Path(path)
    excluded = set(excluded)
    if file_digest(path) != expected_digest:
        raise ValueError(_('Originalfilen har ändrats. Öppna fakturan igen innan du fortsätter.'))
    with fitz.open(path) as source:
        if source.needs_pass or not source.is_pdf or not len(source):
            raise ValueError(_('Välj en olåst PDF med minst en sida.'))
        if len(signatures) != len(source) or any(type(i) is not int or not 0 <= i < len(source) for i in excluded):
            raise ValueError(_('Ogiltigt sidurval. Öppna fakturan igen.'))
        kept = [index for index in range(len(source)) if index not in excluded]
        if not kept:
            raise ValueError(_('Minst en fakturasida måste behållas.'))
        result = AttachmentImport(path, path, expected_digest, tuple(sorted(excluded)), tuple(signatures), remember, store)
        if not excluded:
            return result
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix='faktura-', suffix='.pdf', dir=directory, delete=False) as temporary:
            destination = Path(temporary.name)
        try:
            with fitz.open() as clean:
                for index in kept:
                    clean.insert_pdf(source, from_page=index, to_page=index)
                clean.save(destination, garbage=4, deflate=True)
            # Detect changes while the source document was being copied as well.
            if file_digest(path) != expected_digest:
                raise ValueError(_('Originalfilen har ändrats. Öppna fakturan igen innan du fortsätter.'))
        except Exception:
            destination.unlink(missing_ok=True)
            raise
        result.path, result.created = destination, True
        return result


class AttachmentDialog:
    """Read-only full-document preview and explicit attachment-page toggles."""
    def __init__(self, window, document, suggestions, table_features=None):
        import tkinter as tk
        from tkinter import ttk, messagebox
        self.window, self.document, self.tk = window, document, tk
        self.result = None
        self.page = 0
        self.excluded = set(suggestions)
        self.photo = None
        self.job = None
        self.selected = tk.BooleanVar(master=window)
        self.remember = tk.BooleanVar(master=window, value=False)
        footer = ttk.Frame(window, padding=10)
        footer.pack(side='bottom', fill='x')
        self.continue_button = ttk.Button(footer, text=_('Fortsätt med fakturasidorna'), command=self.confirm, style='Accent.TButton')
        cancel = ttk.Button(footer, text=_('Avbryt importen'), command=window.destroy)
        ResponsiveActions(footer, (self.continue_button, cancel), ttk.Frame)
        ttk.Label(window, text=_('Markera bilagesidor som inte ska följa med den importerade fakturakopian. Källfilen ändras aldrig. Inlärda förslag måste bekräftas varje gång.'), wraplength=850, justify='left').pack(fill='x', padx=12, pady=8)
        panes = ttk.Panedwindow(window, orient='horizontal')
        panes.pack(fill='both', expand=True, padx=10, pady=5)
        left = ttk.Frame(panes); right = ttk.Frame(panes, width=320)
        panes.add(left, weight=3); panes.add(right, weight=1)
        nav = ttk.Frame(left); nav.pack(fill='x')
        ttk.Button(nav, text='◀', command=lambda: self.change_page(-1)).pack(side='left')
        self.caption = tk.StringVar(master=window)
        ttk.Label(nav, textvariable=self.caption).pack(side='left', padx=8)
        ttk.Button(nav, text='▶', command=lambda: self.change_page(1)).pack(side='left')
        self.canvas = tk.Canvas(left, width=580, height=550, background='#e2e8f0', highlightthickness=0)
        self.canvas.pack(fill='both', expand=True)
        self.canvas.bind('<Configure>', self.queue_render)
        ttk.Label(right, text=_('Sidor i originalfilen'), style='Heading.TLabel').pack(anchor='w', pady=6)
        holder = ttk.Frame(right); holder.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(holder, columns=('page', 'state'), show='headings', selectmode='browse', height=8)
        self.tree.heading('page', text=_('Sida')); self.tree.heading('state', text=_('Åtgärd'))
        self.tree.column('page', width=60, minwidth=45); self.tree.column('state', width=200, minwidth=100)
        self.tree.pack(side='left', fill='both', expand=True)
        scroll = ttk.Scrollbar(holder, orient='vertical', command=self.tree.yview); scroll.pack(side='right', fill='y')
        self.tree.configure(yscrollcommand=scroll.set)
        if table_features is not None:
            table_features(self.tree, ('page', 'state'), dict(page=_('Sida'), state=_('Åtgärd')), initial_sort='page')
        self.tree.bind('<<TreeviewSelect>>', self.select_page)
        self.attachment_button = ttk.Checkbutton(right, text=_('Ta bort sidan ur importerad kopia'), variable=self.selected, command=self.toggle)
        self.attachment_button.pack(anchor='w', pady=8)
        ttk.Checkbutton(right, text=_('Kom ihåg bilagesidorna'), variable=self.remember).pack(anchor='w', pady=6)
        ttk.Label(right, text=_('Inlärningen gäller bara detta företag. Appen känner igen identiskt sidinnehåll, inte sidnummer. Ändrade eller okända sidor måste väljas manuellt. Avmarkera ett förslag och välj Kom ihåg för att glömma det.'), wraplength=300, justify='left').pack(fill='x', pady=4)
        self.summary = tk.StringVar(master=window)
        ttk.Label(right, textvariable=self.summary, wraplength=300).pack(fill='x', pady=6)
        self.messagebox = messagebox
        self.refresh()
        self.tree.selection_set('0')
        window.bind('<Destroy>', self.destroyed, add='+')

    def refresh(self):
        for index in range(len(self.document)):
            values = (index + 1, _('Bilaga – tas bort') if index in self.excluded else _('Fakturasida – behålls'))
            if self.tree.exists(str(index)): self.tree.item(str(index), values=values)
            else: self.tree.insert('', 'end', iid=str(index), values=values)
        self.selected.set(self.page in self.excluded)
        self.caption.set(_('Sida {page} av {pages}', page=self.page + 1, pages=len(self.document)))
        self.summary.set(_('Behålls: {kept} · Bilagesidor tas bort: {removed}', kept=len(self.document)-len(self.excluded), removed=len(self.excluded)))

    def select_page(self, event=None):
        selection = self.tree.selection()
        if selection:
            self.page = int(selection[0]); self.selected.set(self.page in self.excluded)
            self.caption.set(_('Sida {page} av {pages}', page=self.page + 1, pages=len(self.document)))
            self.render()

    def change_page(self, delta):
        self.page = max(0, min(len(self.document)-1, self.page + delta))
        self.tree.selection_set(str(self.page)); self.tree.see(str(self.page))
        self.select_page()

    def toggle(self):
        if self.selected.get(): self.excluded.add(self.page)
        else: self.excluded.discard(self.page)
        self.refresh()

    def confirm(self):
        if len(self.excluded) == len(self.document):
            self.messagebox.showwarning(_('Bilagesidor'), _('Minst en fakturasida måste behållas.'), parent=self.window)
            return
        self.result = (set(self.excluded), self.remember.get())
        self.window.destroy()

    def queue_render(self, event=None):
        if self.job is not None: self.window.after_cancel(self.job)
        self.job = self.window.after(100, self.render)

    def render(self):
        import fitz
        if self.job is not None: self.window.after_cancel(self.job); self.job = None
        try:
            page = self.document[self.page]
            scale = preview_raster_scale(page.rect.width, page.rect.height, max(1, self.canvas.winfo_width()-8), max(1, self.canvas.winfo_height()-8))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            self.photo = self.tk.PhotoImage(master=self.window, data=pix.tobytes('ppm'), format='PPM')
            self.canvas.delete('all'); self.canvas.create_image(0, 0, image=self.photo, anchor='nw')
        except Exception:
            logger.exception('Could not preview original invoice attachment page')
            self.messagebox.showerror(_('Bilagesidor'), _('Sidan kunde inte förhandsgranskas. Avbryt importen om du inte kan kontrollera sidurvalet.'), parent=self.window)

    def destroyed(self, event):
        if event.widget is self.window:
            if self.job is not None: self.window.after_cancel(self.job); self.job = None
            self.photo = None


def review_original_attachments(owner, path, connect, directory, *, table_features=None):
    """Return a disposable import copy. No learning until the invoice is saved."""
    import fitz
    path = Path(path)
    digest = file_digest(path)
    with fitz.open(path) as document:
        if document.needs_pass or not document.is_pdf or not len(document):
            raise ValueError(_('Välj en olåst PDF med minst en sida.'))
        if len(document) == 1:
            return AttachmentImport(path, path, digest)
        store = AttachmentStore(connect)
        signatures = tuple(page_signature(page) for page in document)
        suggestions = store.suggestions(signatures)
        # Never preselect an entire document for removal, even if the user
        # previously taught an identical page in a different context.
        if len(suggestions) == len(document): suggestions = set()
        window = owner._new_toplevel(_('Originalfaktura – granska bilagesidor'))
        try:
            window._preview_preferred_width = owner._px(1200)
            dialog = AttachmentDialog(window, document, suggestions, table_features=table_features)
            window._attachment_dialog = dialog
            owner._prepare_modal_toplevel(window)
            window.wait_window()
            if dialog.result is None: return None
            excluded, remember = dialog.result
        finally:
            if window.winfo_exists(): window.destroy()
        return prepare_copy(path, directory, signatures, excluded, digest, store=store, remember=remember)
