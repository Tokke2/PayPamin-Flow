"""Small inline bank-PDF region picker for the invoice-matching dialog.

Only proposes text and normalized rectangles. Never saves evidence or payments.
"""
import logging

from accessibility import preview_raster_scale, ResponsiveActions
from payment_templates import preview_page
from region_fields import RegionFieldList,FIELD_COLORS,draw_field_zone

logger=logging.getLogger(__name__)


class PaymentRegionPicker:
    def __init__(self,parent,source,page_index,record,translate,on_change,*,controls_parent=None):
        import tkinter as tk
        from tkinter import ttk
        self.tk,self._,self.on_change=tk,translate,on_change
        self.source,self.page_index,self.record=source,page_index,record
        self.document=None;self.photo=None;self.job=None;self.start=None;self.draft=None
        self.scale=1;self.zoom=1;self.zones=[];self.fit_mode='page'
        self.record_page=page_index
        self.frame=ttk.Frame(parent)
        host=controls_parent if controls_parent is not None else self.frame
        self.field=tk.StringVar(master=parent,value='reference')
        self.field_labels=dict(reference='Fakturanr',amount='Inbetalt belopp',date='Betalningsdatum',
                               payer='Betalare',recipient='Mottagare / konto',transaction_id='Transaktions-ID',currency='Valuta',
                               skip='Hoppa över rad',file_ignore='Ignorera fil: kännetecken')
        self.read_values={}
        self.field_list=RegionFieldList(host,self.field_labels,translate,self.select_field,self.remove_field)
        zoom_bar=ttk.Frame(host);zoom_bar.pack(fill='x')
        controls=[]
        for label,command in (('−',lambda:self.set_zoom(self.zoom-.25)),('+',lambda:self.set_zoom(self.zoom+.25)),('Anpassa sida',lambda:self.fit('page')),('Anpassa bredd',lambda:self.fit('width'))):
            controls.append(ttk.Button(zoom_bar,text=translate(label),command=command,width=12 if len(label)>2 else 3))
        self.zoom_text=tk.StringVar(master=parent,value='100 %')
        controls.append(ttk.Label(zoom_bar,textvariable=self.zoom_text))
        self.actions=ResponsiveActions(zoom_bar,controls,ttk.Frame,gap=4,row_gap=4)
        nav=ttk.Frame(host);nav.pack(fill='x',pady=3)
        ttk.Button(nav,text='◀',width=3,command=lambda:self.change_page(-1)).pack(side='left')
        self.page_text=tk.StringVar(master=parent)
        ttk.Label(nav,textvariable=self.page_text).pack(side='left',padx=8)
        ttk.Button(nav,text='▶',width=3,command=lambda:self.change_page(1)).pack(side='left')
        ttk.Button(host,text=translate('Ångra senaste markeringen'),command=self.undo_zone).pack(fill='x',pady=3)
        ttk.Button(host,text=translate('Rensa denna betalnings rutor'),command=self.clear_regions).pack(fill='x',pady=3)
        self.ignore_similar=tk.BooleanVar(master=parent,value=False)
        ttk.Checkbutton(host,text=translate('Ignorera även filer med markerad text'),variable=self.ignore_similar).pack(anchor='w',pady=3)
        self.status=tk.StringVar(master=parent,value=translate('Vänsterklick zoomar in, högerklick zoomar ut. Ctrl+mushjul zoomar. Vänsterdrag markerar läsrader. Vanligt mushjul är avstängt i PDF:en; använd rullister eller piltangenter.'))
        status=ttk.Label(host,textvariable=self.status,wraplength=360,justify='left')
        status.pack(fill='x',pady=4)
        status.bind('<Configure>',lambda e:status.configure(wraplength=max(100,e.width)))
        viewport=ttk.Frame(self.frame);viewport.pack(fill='both',expand=True)
        self.canvas=tk.Canvas(viewport,width=500,height=420,background='#eeeeee',highlightthickness=1,takefocus=1,cursor='crosshair')
        self.canvas.grid(row=0,column=0,sticky='nsew');viewport.columnconfigure(0,weight=1);viewport.rowconfigure(0,weight=1)
        vertical=ttk.Scrollbar(viewport,orient='vertical',command=self.canvas.yview);vertical.grid(row=0,column=1,sticky='ns')
        horizontal=ttk.Scrollbar(viewport,orient='horizontal',command=self.canvas.xview);horizontal.grid(row=1,column=0,sticky='ew')
        self.canvas.configure(xscrollcommand=horizontal.set,yscrollcommand=vertical.set)
        self.canvas.bind('<Configure>',self.queue_render)
        self.canvas.bind('<ButtonPress-1>',self.start_draw)
        self.canvas.bind('<B1-Motion>',self.move_draw)
        self.canvas.bind('<ButtonRelease-1>',self.end_draw)
        self.canvas.bind('<ButtonPress-3>',self.right_click)
        self.canvas.bind('<FocusOut>',self.cancel_draw)
        self.canvas.bind('<Escape>',self.cancel_draw)
        for key in ('Up','Down','Left','Right'):
            self.canvas.bind('<'+key+'>',self.arrow_scroll)
        # Aqua maps the secondary mouse button to Button-2 on some Tk builds.
        import sys
        if sys.platform=='darwin':self.canvas.bind('<ButtonPress-2>',self.right_click)
        self.canvas.bind('<Control-MouseWheel>',self.wheel)
        self.canvas.bind('<Control-Button-4>',self.wheel);self.canvas.bind('<Control-Button-5>',self.wheel)
        for sequence in ('<MouseWheel>','<Button-4>','<Button-5>'):
            self.canvas.bind(sequence,self.scroll)
        self.frame.bind('<Destroy>',self.destroyed,add='+')
        self.field.trace_add('write',lambda *args:self.active_changed())
        self.field_list.set_active(self.field.get())

    def show(self):
        if self.document is None:
            import fitz
            try:
                self.document=fitz.open(self.source)
                if self.document.needs_pass or not 0<=self.page_index<len(self.document):
                    raise ValueError(self._('Välj en olåst PDF med minst en sida.'))
                if not self.document[self.page_index].get_text().strip():
                    self.status.set(self._('Underlaget saknar läsbar text. Rutor kan inte läras utan OCR.'))
            except Exception as exc:
                logger.exception('Could not open inline payment preview')
                self.status.set(str(exc));self.release();return
        self.queue_render()

    def queue_render(self,event=None):
        if self.job is not None:self.frame.after_cancel(self.job)
        self.job=self.frame.after(100,self.render)

    def fit(self,mode):
        self.fit_mode=mode;self.set_zoom(1)
        self.canvas.xview_moveto(0);self.canvas.yview_moveto(0)

    def change_page(self,delta):
        if self.document is None:return
        self.page_index=min(len(self.document)-1,max(0,self.page_index+delta))
        self.render();self.canvas.xview_moveto(0);self.canvas.yview_moveto(0)

    def select_field(self,field):
        self.cancel_draw()
        if field!='file_ignore' and self.page_index!=self.record_page:
            self.page_index=self.record_page;self.render()
        self.field.set(field)
        self.status.set(self._('Rita en ruta för {field}. Rita om för att justera; Ta bort ruta tar bara bort markeringen.',field=self._(self.field_labels[field])))

    def active_changed(self):
        self.field_list.set_active(self.field.get());self.draw_zones()

    def refresh_previews(self):
        for field in self.field_labels:
            values=[]
            if self.document is not None:
                for zone in self.zones:
                    if zone['field']!=field or zone['page']!=self.page_index:continue
                    mapped=dict(zone,field='reference') if field=='file_ignore' else zone
                    layout=dict(format=1,zones=[mapped],ignored_pages=[])
                    value=preview_page(self.document,layout,zone['page'],zone.get('record',0)).get(mapped['field'],'')
                    values.append(value or self._('(ingen läsbar text)'))
            text=' / '.join(values) if values else str(self.read_values.get(field,''))
            self.field_list.set_value(field,text[:160]+('…' if len(text)>160 else ''))

    def changed_zones(self,field='',value=''):
        if value.strip() and field in ('reference','amount','date','payer','recipient','transaction_id','currency'):self.read_values[field]=value
        self.draw_zones();self.refresh_previews()
        if not any(z['field']=='file_ignore' for z in self.zones):self.ignore_similar.set(False)
        self.on_change(field,value,list(self.zones))

    def remove_field(self,field):
        self.cancel_draw()
        self.zones=[z for z in self.zones if not (z['field']==field and z['page']==self.page_index)]
        self.changed_zones(field)

    def clear_regions(self):
        self.cancel_draw()
        self.zones=[z for z in self.zones if z['page']!=self.page_index]
        self.changed_zones()

    def undo_zone(self):
        if not self.zones:return
        removed=self.zones.pop()
        self.changed_zones(removed['field'])

    def scroll(self,event):
        # Never leak plain wheel events into the surrounding form, regardless
        # of focus. Only Ctrl+wheel is a zoom gesture in this PDF viewport.
        return 'break'

    def set_zoom(self,value):
        self.zoom=max(.5,min(6,value));self.zoom_text.set(f'{round(self.zoom*100)} %');self.render()

    def has_focus(self):
        return self.canvas.focus_get() is self.canvas

    def cancel_draw(self,event=None):
        self.start=None
        if self.draft is not None:self.canvas.delete(self.draft);self.draft=None

    def arrow_scroll(self,event):
        if not self.has_focus():return 'break'
        key=getattr(event,'keysym','')
        if key in ('Left','Right'):self.canvas.xview_scroll(-3 if key=='Left' else 3,'units')
        elif key in ('Up','Down'):self.canvas.yview_scroll(-3 if key=='Up' else 3,'units')
        return 'break'

    @staticmethod
    def wheel_direction(event):
        number=getattr(event,'num',None);delta=getattr(event,'delta',0) or 0
        if number==4 or delta>0:return 1
        if number==5 or delta<0:return -1
        return 0

    def zoom_at(self,event,step):
        if self.document is None:return 'break'
        target=max(.5,min(6,self.zoom+step))
        if target==self.zoom:return 'break'
        # Keep the PDF point under the mouse in place while zooming. The canvas
        # clamps the view at page edges; rectangles stay in PDF coordinates.
        x,y=getattr(event,'x',0),getattr(event,'y',0)
        px,py=self.canvas.canvasx(x)/self.scale,self.canvas.canvasy(y)/self.scale
        self.set_zoom(target)
        if self.photo is not None:
            self.canvas.xview_moveto((px*self.scale-x)/self.photo.width())
            self.canvas.yview_moveto((py*self.scale-y)/self.photo.height())
        return 'break'

    def right_click(self,event):
        self.canvas.focus_set()
        self.cancel_draw()
        return self.zoom_at(event,-.25)

    def wheel(self,event):
        direction=self.wheel_direction(event)
        if direction:
            self.canvas.focus_set()
            self.cancel_draw()
        return self.zoom_at(event,direction*.25) if direction else 'break'

    def render(self):
        if self.job is not None:self.frame.after_cancel(self.job);self.job=None
        if self.document is None:return
        try:
            import fitz
            page=self.document[self.page_index]
            width=max(1,self.canvas.winfo_width()-8)
            height=max(1,self.canvas.winfo_height()-8)
            self.scale=preview_raster_scale(page.rect.width,page.rect.height,
                width,height if self.fit_mode=='page' else width*page.rect.height/page.rect.width,self.zoom)
            self.page_text.set(self._('Sida {page} av {pages}',page=self.page_index+1,pages=len(self.document)))
            pixmap=page.get_pixmap(matrix=fitz.Matrix(self.scale,self.scale),alpha=False)
            self.photo=self.tk.PhotoImage(master=self.frame,data=pixmap.tobytes('ppm'),format='PPM')
            self.canvas.delete('all');self.start=None;self.draft=None
            self.canvas.create_image(0,0,image=self.photo,anchor='nw')
            self.canvas.configure(scrollregion=(0,0,pixmap.width,pixmap.height))
            self.draw_zones();self.refresh_previews()
        except Exception as exc:
            logger.exception('Inline payment preview failed');self.status.set(str(exc))

    def draw_zones(self):
        self.canvas.delete('zone')
        if self.document is None:return
        page=self.document[self.page_index]
        for zone in self.zones:
            if zone['page']!=self.page_index:continue
            draw_field_zone(self.canvas,zone,page.rect.width*self.scale,page.rect.height*self.scale,
                            self._(self.field_labels[zone['field']]),zone['field']==self.field.get())

    def start_draw(self,event):
        self.canvas.focus_set()
        if self.document is None:return
        self.start=(self.canvas.canvasx(event.x),self.canvas.canvasy(event.y))
        if self.draft is not None:self.canvas.delete(self.draft)
        self.draft=self.canvas.create_rectangle(*self.start,*self.start,outline=FIELD_COLORS.get(self.field.get(),'#334155'),width=2,dash=(5,3))

    def move_draw(self,event):
        if self.start is not None:self.canvas.coords(self.draft,*self.start,self.canvas.canvasx(event.x),self.canvas.canvasy(event.y))

    def end_draw(self,event):
        if self.start is None or self.document is None:return
        page=self.document[self.page_index]
        end=(self.canvas.canvasx(event.x),self.canvas.canvasy(event.y))
        x0,x1=sorted((self.start[0],end[0]));y0,y1=sorted((self.start[1],end[1]));self.start=None
        if self.draft is not None:self.canvas.delete(self.draft);self.draft=None
        # A click zooms in; a deliberate drag selects. Ignore one-pixel hand
        # jitter so focusing the preview cannot create an accidental rule.
        if max(x1-x0,y1-y0)<4:return self.zoom_at(event,.25)
        width,height=page.rect.width*self.scale,page.rect.height*self.scale
        # Canvas rounds event coordinates to screen pixels. Expand outward by
        # one pixel so fit-page selections do not truncate a glyph's bounds.
        x0-=1;y0-=1;x1+=1;y1+=1
        rect=[max(0,min(1,x0/width)),max(0,min(1,y0/height)),max(0,min(1,x1/width)),max(0,min(1,y1/height))]
        if rect[2]<=rect[0] or rect[3]<=rect[1]:return
        field=self.field.get()
        if self.page_index!=self.record_page and field!='file_ignore':
            self.status.set(self._('Markera på betalningens sida. Övriga sidor kan förhandsgranskas.'));return
        zone=dict(page=self.page_index,record=self.record,field=field,rect=rect)
        mapped=dict(zone,field='reference') if field=='file_ignore' else zone
        layout=dict(format=1,zones=[mapped],ignored_pages=[])
        try:
            values=preview_page(self.document,layout,self.page_index,self.record)
            value=values.get(mapped['field'],'')
            if field=='file_ignore':
                if len([z for z in self.zones if z['field']==field])>=8:
                    self.status.set(self._('Högst åtta kännetecken. Ångra en markering för att välja om.'));return
                self.zones.append(zone);self.ignore_similar.set(True)
            else:self.zones=[z for z in self.zones if z['field']!=field]+[zone]
            self.changed_zones(field,value)
            self.status.set(self._('Avläst i rutan: {value}',value=value or '—'))
        except Exception as exc:
            logger.exception('Inline payment region read failed');self.status.set(str(exc))

    def release(self):
        if self.job is not None:self.frame.after_cancel(self.job);self.job=None
        if self.document is not None:self.document.close();self.document=None
        self.photo=None

    def destroyed(self,event):
        if event.widget is self.frame:self.release()
