"""Visual payment PDF template editor; deliberately no payment posting path."""
from __future__ import annotations

import logging
from pathlib import Path

from accessibility import ScrollableForm, ResponsiveActions, preview_raster_scale
from payment_templates import FIELDS, preview_page
from region_fields import RegionFieldList,FIELD_COLORS,draw_field_zone
from payment_import import reference_kind, confirmed_reading

logger = logging.getLogger(__name__)


class PaymentTemplateEditor:
    def __init__(self, window, store, translate, on_confirm=None):
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox
        self.tk, self.ttk, self.filedialog, self.messagebox = tk, ttk, filedialog, messagebox
        self.window, self.store, self._ = window, store, translate
        self.on_confirm = on_confirm
        self.document = None
        self.photo = None
        self.page = 0
        self.zoom = 1.0
        self.scale = 1.0
        self.render_job = None
        self.start = None
        self.draft = None
        self.identity = None
        self.dirty = False
        self.layout = {'format': 1, 'zones': [], 'ignored_pages': []}
        window.protocol('WM_DELETE_WINDOW', self.close)
        window.bind('<Destroy>', self._destroyed, add='+')
        top = ttk.Frame(window, padding=8); top.pack(fill='x')
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text=translate('Betalningsmall:')).grid(row=0, column=0, sticky='w')
        self.templates = ttk.Combobox(top, state='readonly', width=25)
        self.templates.grid(row=0, column=1, sticky='ew', padx=8)
        self.templates.bind('<<ComboboxSelected>>', self.load_template)
        self.name = tk.StringVar(master=window)
        ttk.Label(top, text=translate('Mallnamn:')).grid(row=1, column=0, sticky='w')
        ttk.Entry(top, textvariable=self.name).grid(row=1, column=1, sticky='ew', padx=8, pady=4)
        self.name.trace_add('write', lambda *args: self.mark_dirty())
        actions = ttk.Frame(window, padding=(8, 0)); actions.pack(fill='x')
        buttons = [ttk.Button(actions, text=translate(label), command=command) for label, command in (
            ('Ny betalningsmall', self.new_template), ('Öppna betalnings-PDF…', self.open_pdf),
            ('Spara mall', self.save), ('Ta bort mall', self.delete), ('Stäng', self.close))]
        if on_confirm is not None:
            buttons[1].state(['disabled'])
            buttons.insert(0,ttk.Button(actions,text=translate('Bekräfta läsning och lär mallen'),command=self.confirm_import,style='Accent.TButton'))
        self.actions = ResponsiveActions(actions, buttons, ttk.Frame, gap=6, row_gap=4)
        help_label = ttk.Label(window, text=translate('Välj ett fält och dra en ruta runt värdet. Gröna rutor läses, röda områden ignoreras. Mallar sparas endast för aktivt företag. Ingen betalning registreras här.'), wraplength=900, justify='left')
        help_label.pack(fill='x', padx=8, pady=6)
        help_label.bind('<Configure>', lambda e: help_label.configure(wraplength=max(150, e.width)))
        self.status = tk.StringVar(master=window, value=translate('Öppna en PDF för att skapa eller testa en mall.'))
        status_label = ttk.Label(window, textvariable=self.status, wraplength=900, justify='left')
        status_label.pack(side='bottom', fill='x', padx=8, pady=6)
        status_label.bind('<Configure>', lambda e: status_label.configure(wraplength=max(150, e.width)))
        body = ttk.Frame(window, padding=8); body.pack(fill='both', expand=True)
        body.columnconfigure(0, weight=1); body.columnconfigure(1, weight=0)
        body.rowconfigure(0, weight=1)
        pdf = ttk.Frame(body); pdf.grid(row=0, column=0, sticky='nsew')
        pdf.columnconfigure(0, weight=1); pdf.rowconfigure(2, weight=1)
        navigation = ttk.Frame(pdf); navigation.grid(row=0, column=0, columnspan=2, sticky='ew')
        self.page_label = ttk.Label(navigation, text=''); self.page_label.pack(side='left', padx=4)
        for label, command in (('◀', lambda: self.change_page(-1)), ('▶', lambda: self.change_page(1))):
            ttk.Button(navigation, text=label, width=3, command=command).pack(side='left', padx=2)
        zoom_bar=ttk.Frame(pdf);zoom_bar.grid(row=1,column=0,columnspan=2,sticky='ew',pady=4)
        self.zoom_percent=tk.StringVar(master=window,value='100 %')
        self.zoom_choice=ttk.Combobox(zoom_bar,state='readonly',textvariable=self.zoom_percent,values=[f'{n} %' for n in (50,75,100,125,150,200,300,400,600)],width=7)
        self.zoom_choice.bind('<<ComboboxSelected>>',lambda e:self.set_zoom(float(self.zoom_percent.get().split()[0])/100))
        self.zoom_in_button=ttk.Button(zoom_bar,text=translate('Zooma in'),command=lambda:self.change_zoom(0.25))
        self.zoom_out_button=ttk.Button(zoom_bar,text=translate('Zooma ut'),command=lambda:self.change_zoom(-0.25))
        self.fit_button=ttk.Button(zoom_bar,text=translate('Anpassa sida'),command=self.fit_page)
        self.zoom_actions=ResponsiveActions(zoom_bar,(self.zoom_out_button,self.zoom_choice,self.zoom_in_button,self.fit_button),ttk.Frame,gap=4,row_gap=4)
        self.canvas = tk.Canvas(pdf, background='#eeeeee', highlightthickness=1, width=400, height=300)
        self.canvas.grid(row=2, column=0, sticky='nsew')
        vertical = ttk.Scrollbar(pdf, orient='vertical', command=self.canvas.yview)
        vertical.grid(row=2, column=1, sticky='ns')
        horizontal = ttk.Scrollbar(pdf, orient='horizontal', command=self.canvas.xview)
        horizontal.grid(row=3, column=0, sticky='ew')
        self.canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.canvas.bind('<Configure>', self.queue_render)
        self.canvas.bind('<ButtonPress-1>', self.start_draw)
        self.canvas.bind('<B1-Motion>', self.move_draw)
        self.canvas.bind('<ButtonRelease-1>', self.end_draw)
        for sequence in ('<Control-MouseWheel>','<Control-Button-4>','<Control-Button-5>'):
            self.canvas.bind(sequence,self.zoom_wheel)
        for sequence in ('<Control-plus>','<Control-equal>','<Control-KP_Add>'):
            self.window.bind(sequence,lambda e:self.zoom_key(0.25),add='+')
        for sequence in ('<Control-minus>','<Control-KP_Subtract>'):
            self.window.bind(sequence,lambda e:self.zoom_key(-0.25),add='+')
        self.window.bind('<Control-0>',lambda e:self.fit_page(),add='+')
        sidebar = ttk.Frame(body, width=310); sidebar.grid(row=0, column=1, sticky='nsew', padx=(8,0))
        sidebar.grid_propagate(False)
        self.surface = ScrollableForm(sidebar, tk, ttk, padding=6)
        form = self.surface.form
        ttk.Label(form,text=translate('Betalning på sidan (en uppsättning rutor per betalning)') ,wraplength=270).pack(anchor='w')
        self.record = tk.StringVar(master=window,value='1')
        record_combo=ttk.Combobox(form,state='readonly',textvariable=self.record,values=[str(n) for n in range(1,51)],width=5)
        record_combo.pack(anchor='w',pady=4)
        record_combo.bind('<<ComboboxSelected>>',lambda e:self.test_page())
        ttk.Label(form, text=translate('Fält att markera'), style='Heading.TLabel').pack(anchor='w')
        self.field = tk.StringVar(master=window, value=translate(FIELDS['reference']))
        self.field_keys = list(FIELDS)
        ordered={key:FIELDS[key] for key in ('reference','amount','date','payer','recipient','transaction_id','currency','skip','ignore')}
        self.field_list=RegionFieldList(form,ordered,translate,self.select_field,self.remove_field)
        self.results=self.field_list.values
        self.field.trace_add('write',lambda *args:self.field_list.set_active(self.field_key()))
        self.field_list.set_active('reference')
        self.ignore_page = tk.BooleanVar(master=window)
        ttk.Checkbutton(form, text=translate('Ignorera hela sidan'), variable=self.ignore_page,
                        command=self.toggle_ignore_page).pack(anchor='w', pady=4)
        ttk.Button(form, text=translate('Ångra senaste rutan på sidan'), command=self.undo_zone).pack(fill='x', pady=4)
        ttk.Button(form, text=translate('Testa mallen på aktuell sida'), command=self.test_page).pack(fill='x', pady=4)
        ttk.Button(form,text=translate('Rensa denna betalnings rutor'),command=self.clear_regions).pack(fill='x',pady=4)
        ttk.Label(form, text=translate('Fasta områden per sida, inte automatisk tabelläsning. Skannade bilder utan textlager kräver OCR och kan inte läsas i denna vy.'), wraplength=270, justify='left').pack(fill='x', pady=12)
        rule=ttk.Label(form,text=translate('C/IF + tvåsiffrigt årtal ignoreras per betalning, även äldre år. Endast numeriska referenser räknas som Fortnox. Annat kräver granskning.'),wraplength=270,justify='left')
        rule.pack(fill='x',pady=8)
        ttk.Label(form,text=translate('Zoom: Ctrl + mushjul eller Ctrl +/−. Ctrl+0 anpassar sidan. 100 % betyder anpassad sida. Rutorna följer PDF:en vid zoomning.'),wraplength=270,justify='left').pack(fill='x',pady=8)
        self.learning_status=tk.StringVar(master=window)
        ttk.Label(form,textvariable=self.learning_status,wraplength=270,justify='left').pack(fill='x',pady=8)
        self.refresh_templates()
        self.dirty = False

    def field_key(self):
        return next(key for key in FIELDS if self._(FIELDS[key])==self.field.get())

    def select_field(self,field):
        self.field.set(self._(FIELDS[field]))
        self.draw_zones()
        self.status.set(self._('Rita en ruta för {field}. Rita om för att justera; Ta bort ruta tar bara bort markeringen.',field=self._(FIELDS[field])))

    def remove_field(self,field):
        self.start=None
        if self.draft is not None:self.canvas.delete(self.draft);self.draft=None
        record=int(self.record.get())-1
        self.layout['zones']=[z for z in self.layout['zones'] if (z['page'],z.get('record',0),z['field'])!=(self.page,record,field)]
        self.dirty=True;self.draw_zones();self.test_page()

    def clear_regions(self):
        self.start=None
        if self.draft is not None:self.canvas.delete(self.draft);self.draft=None
        record=int(self.record.get())-1
        self.layout['zones']=[z for z in self.layout['zones'] if (z['page'],z.get('record',0))!=(self.page,record)]
        self.dirty=True;self.draw_zones();self.test_page()

    def mark_dirty(self):
        self.dirty = True

    def update_learning_status(self):
        count=self.store.example_count(self.identity) if self.identity is not None else 0
        self.learning_status.set(self._('Bekräftade layoutvarianter: {count}. Mallar förbättras med dina bekräftade rättningar vid betalningsinläsning, inte med osäkra gissningar.',count=count))

    def refresh_templates(self):
        self.update_learning_status()
        self.entries = self.store.list()
        self.templates.configure(values=[name for identity, name in self.entries])
        self.templates.set('')
        for index, (identity, name) in enumerate(self.entries):
            if identity == self.identity:
                self.templates.current(index)

    def confirm_discard(self):
        return not self.dirty or self.messagebox.askyesno(self._('Betalningsmallar'), self._('Kasta osparade ändringar i betalningsmallen?'), parent=self.window)

    def error(self, exc):
        logger.error('Payment template operation failed: %s', exc, exc_info=True)
        self.messagebox.showerror(self._('Betalningsmallar'), str(exc), parent=self.window)

    def new_template(self):
        if not self.confirm_discard():
            return
        self.identity = None
        self.layout = {'format': 1, 'zones': [], 'ignored_pages': []}
        self.name.set(''); self.templates.set(''); self.dirty = False
        self.update_learning_status()
        self.render()
        self.clear_results()

    def load_template(self, event=None):
        index = self.templates.current()
        if not 0 <= index < len(self.entries):
            return
        identity = self.entries[index][0]
        if not self.confirm_discard():
            self.refresh_templates(); return
        try:
            name, layout = self.store.load(identity)
            self.identity, self.layout = identity, layout
            self.name.set(name); self.dirty = False
            self.update_learning_status()
            self.render(); self.clear_results()
        except Exception as exc:
            self.error(exc)
            self.refresh_templates()

    def save(self):
        try:
            self.identity = self.store.save(self.identity, self.name.get(), self.layout)
            self.dirty = False
            self.refresh_templates()
            self.status.set(self._('Betalningsmallen sparades. Inga fakturor har ändrats.'))
        except Exception as exc:
            self.error(exc)

    def confirm_import(self):
        if self.document is None:
            return
        if not self.messagebox.askyesno(self._('Betalningsmallar'),self._('Har du markerat alla betalningar som ska läsas och kontrollerat referenser, belopp samt ignorerade områden? Endast denna bekräftelse lär appen. Ingen faktura betalmarkeras.'),parent=self.window):
            return
        try:
            confirmed_reading(self.document,self.layout)
            identity=self.store.save(self.identity,self.name.get(),self.layout)
            self.identity=identity
            rows=self.store.learn(identity,self.document)
            self.dirty=False
            self.on_confirm(rows)
            self.release()
            self.window.destroy()
        except Exception as exc:
            self.error(exc)

    def delete(self):
        if self.identity is None:
            return
        if not self.messagebox.askyesno(self._('Betalningsmallar'), self._('Ta bort den sparade betalningsmallen?'), parent=self.window):
            return
        try:
            self.store.delete(self.identity)
            self.dirty = False
            self.new_template(); self.refresh_templates()
        except Exception as exc:
            self.error(exc)

    def open_pdf(self):
        if self.on_confirm is not None:return
        path = self.filedialog.askopenfilename(parent=self.window, title=self._('Öppna betalnings-PDF…'), filetypes=[('PDF', '*.pdf')])
        if not path:
            return
        try:
            self.load_pdf(path)
        except Exception as exc:
            self.error(exc)

    def load_pdf(self, path):
        import fitz
        document = fitz.open(path)
        if document.needs_pass or not len(document) or not document.is_pdf:
            document.close()
            raise ValueError(self._('Välj en olåst PDF med minst en sida.'))
        self.cancel_render()
        if self.document is not None:
            self.document.close()
        self.document, self.page, self.zoom = document, 0, 1.0
        self.window.title(f"{self._('Betalningsmallar')} · {Path(path).name}")
        self.start = None
        self.clear_results()
        self.render()
        self.status.set(self._('PDF öppnad. Markera fält eller testa en sparad mall.'))

    def clear_results(self):
        for value in self.results.values():
            value.set('—')

    def test_page(self):
        self.clear_results()
        if self.document is None:
            return
        try:
            values = preview_page(self.document, self.layout, self.page, int(self.record.get())-1)
            for field, value in values.items():
                self.results[field].set(value or self._('(ingen läsbar text)'))
            kind=reference_kind(values.get('reference',''))
            if self.page in self.layout['ignored_pages']:
                self.status.set(self._('Sidan ignoreras.'))
            elif kind=='ignored':
                self.status.set(self._('Denna betalning ignoreras: referensen hör till C/IF-systemet. Andra betalningar i PDF:en påverkas inte.'))
            elif kind=='review':
                self.status.set(self._('Referensen är oklar. Markera bara en referens för denna betalning.'))
            else:
                self.status.set(self._('Test klart. Kontrollera texten. Inga betalningar har registrerats.'))
        except Exception as exc:
            self.error(exc)

    def toggle_ignore_page(self):
        if self.document is None:
            self.ignore_page.set(False); return
        pages = set(self.layout['ignored_pages'])
        if self.ignore_page.get():
            pages.add(self.page)
        else:
            pages.discard(self.page)
        self.layout['ignored_pages'] = sorted(pages)
        self.dirty = True
        self.draw_zones(); self.test_page()

    def undo_zone(self):
        for index in range(len(self.layout['zones'])-1, -1, -1):
            if self.layout['zones'][index]['page'] == self.page and self.layout['zones'][index].get('record',0)==int(self.record.get())-1:
                del self.layout['zones'][index]
                self.dirty = True
                self.draw_zones(); self.test_page(); return

    def change_page(self, delta):
        if self.document is not None:
            self.page = min(len(self.document)-1, max(0, self.page+delta))
            self.start = None
            self.render(); self.clear_results()

    def zoom_key(self,delta):
        self.change_zoom(delta)
        return 'break'

    def zoom_wheel(self,event):
        direction=1 if getattr(event,'num',None)==4 or getattr(event,'delta',0)>0 else -1
        if getattr(event,'num',None) not in (4,5) and not getattr(event,'delta',0):return 'break'
        self.set_zoom(self.zoom+direction*0.25,anchor=(event.x,event.y))
        return 'break'

    def change_zoom(self, delta):
        self.set_zoom(self.zoom+delta)

    def set_zoom(self,value,anchor=None):
        value=min(6.0,max(0.5,value))
        self.zoom_percent.set(f'{round(value*100)} %')
        if self.document is None:
            self.zoom=value;return
        page=self.document[self.page]
        old_width,old_height=page.rect.width*self.scale,page.rect.height*self.scale
        x,y=anchor if anchor is not None else (min(self.canvas.winfo_width(),old_width)/2,min(self.canvas.winfo_height(),old_height)/2)
        # Keep the PDF point under the cursor (or viewport centre) fixed.
        u=max(0,min(1,self.canvas.canvasx(x)/old_width))
        v=max(0,min(1,self.canvas.canvasy(y)/old_height))
        self.zoom=value
        self.render()
        if self.photo is None:return
        self.canvas.xview_moveto((u*page.rect.width*self.scale-x)/self.photo.width())
        self.canvas.yview_moveto((v*page.rect.height*self.scale-y)/self.photo.height())

    def fit_page(self):
        self.zoom=1.0
        self.render()
        self.canvas.xview_moveto(0);self.canvas.yview_moveto(0)
        return 'break'

    def cancel_render(self):
        if self.render_job is not None:
            self.window.after_cancel(self.render_job)
            self.render_job = None

    def queue_render(self, event=None):
        self.cancel_render()
        self.render_job = self.window.after(120, self.render)

    def render(self):
        self.cancel_render()
        self.zoom_percent.set(f'{round(self.zoom*100)} %')
        self.canvas.delete('all'); self.photo = None; self.draft = None; self.start = None
        self.ignore_page.set(self.page in self.layout['ignored_pages'])
        if self.document is None:
            return
        try:
            import fitz
            page = self.document[self.page]
            self.scale = preview_raster_scale(page.rect.width, page.rect.height,
                max(1, self.canvas.winfo_width()-8), max(1, self.canvas.winfo_height()-8), self.zoom)
            pixmap = page.get_pixmap(matrix=fitz.Matrix(self.scale, self.scale), alpha=False)
            self.photo = self.tk.PhotoImage(master=self.window, data=pixmap.tobytes('ppm'), format='PPM')
            self.canvas.create_image(0, 0, image=self.photo, anchor='nw')
            self.canvas.configure(scrollregion=(0,0,pixmap.width,pixmap.height))
            self.page_label.configure(text=self._('Sida {page} av {pages}', page=self.page+1, pages=len(self.document)))
            self.draw_zones()
        except Exception as exc:
            self.error(exc)

    def draw_zones(self):
        self.canvas.delete('zone')
        if self.document is None:
            return
        page = self.document[self.page]
        width, height = page.rect.width*self.scale, page.rect.height*self.scale
        for zone in self.layout['zones']:
            if zone['page'] != self.page:
                continue
            draw_field_zone(self.canvas,zone,width,height,
                            f"{zone.get('record',0)+1}: {self._(FIELDS[zone['field']])}",
                            zone['field']==self.field_key() and zone.get('record',0)==int(self.record.get())-1)
        if self.page in self.layout['ignored_pages']:
            self.canvas.create_rectangle(1,1,width-1,height-1,outline='#ae2222',width=4,tags='zone')
            self.canvas.create_text(12,12,text=self._('Sidan ignoreras.'),anchor='nw',fill='#ae2222',tags='zone')

    def start_draw(self, event):
        if self.document is None:
            return
        self.start = (self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))
        if self.draft is not None:
            self.canvas.delete(self.draft)
        x,y = self.start
        self.draft = self.canvas.create_rectangle(x,y,x,y,outline=FIELD_COLORS.get(self.field_key(),'#334155'),width=2,dash=(5,3))

    def move_draw(self, event):
        if self.start is not None and self.draft is not None:
            self.canvas.coords(self.draft, *self.start, self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))

    def end_draw(self, event):
        if self.start is None or self.document is None:
            return
        page = self.document[self.page]
        width,height = page.rect.width*self.scale,page.rect.height*self.scale
        x,y = self.start
        self.start = None
        if self.draft is not None:
            self.canvas.delete(self.draft); self.draft = None
        x0,x1 = sorted((max(0,min(1,x/width)),max(0,min(1,self.canvas.canvasx(event.x)/width))))
        y0,y1 = sorted((max(0,min(1,y/height)),max(0,min(1,self.canvas.canvasy(event.y)/height))))
        if (x1-x0)*width < 4 or (y1-y0)*height < 4:
            self.status.set(self._('Rutan blev för liten. Dra en större ruta.')); return
        field = next(key for key in FIELDS if self._(FIELDS[key]) == self.field.get())
        record=int(self.record.get())-1
        if field != 'ignore':
            self.layout['zones'] = [z for z in self.layout['zones'] if (z['page'],z.get('record',0),z['field']) != (self.page,record,field)]
        self.layout['zones'].append({'page':self.page,'record':record,'field':field,'rect':[x0,y0,x1,y1]})
        self.dirty = True
        self.draw_zones(); self.test_page()

    def release(self):
        self.cancel_render()
        if self.document is not None:
            self.document.close(); self.document = None
        self.photo = None

    def _destroyed(self, event):
        if event.widget is self.window:
            self.release()

    def close(self):
        if self.confirm_discard():
            self.release()
            self.window.destroy()
