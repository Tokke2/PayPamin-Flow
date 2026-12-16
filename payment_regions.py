"""Small inline bank-PDF region picker for the invoice-matching dialog.

Only proposes text and normalized rectangles. Never saves evidence or payments.
"""
import logging

from accessibility import preview_raster_scale, ResponsiveActions
from payment_templates import preview_page

logger=logging.getLogger(__name__)


class PaymentRegionPicker:
    def __init__(self,parent,source,page_index,record,translate,on_change):
        import tkinter as tk
        from tkinter import ttk
        self.tk,self._,self.on_change=tk,translate,on_change
        self.source,self.page_index,self.record=source,page_index,record
        self.document=None;self.photo=None;self.job=None;self.start=None;self.draft=None
        self.scale=1;self.zoom=1;self.zones=[]
        self.frame=ttk.Frame(parent)
        toolbar=ttk.Frame(self.frame);toolbar.pack(fill='x')
        self.field=tk.StringVar(master=parent,value='reference')
        controls=[]
        for key,label in (('reference','Fakturanr'),('amount','Inbetalt belopp'),('date','Betalningsdatum')):
            controls.append(ttk.Radiobutton(toolbar,text=translate(label),variable=self.field,value=key))
        for label,command in (('−',lambda:self.set_zoom(self.zoom-.25)),('+',lambda:self.set_zoom(self.zoom+.25)),('Anpassa bredd',lambda:self.set_zoom(1))):
            controls.append(ttk.Button(toolbar,text=translate(label),command=command,width=12 if len(label)>2 else 3))
        self.zoom_text=tk.StringVar(master=parent,value='100 %')
        controls.append(ttk.Label(toolbar,textvariable=self.zoom_text))
        self.actions=ResponsiveActions(toolbar,controls,ttk.Frame,gap=4,row_gap=4)
        self.status=tk.StringVar(master=parent,value=translate('Välj fält och dra en ruta runt värdet i bankunderlaget. Rutorna lärs först när fakturakopplingen bekräftas.'))
        ttk.Label(self.frame,textvariable=self.status,wraplength=650,justify='left').pack(fill='x',pady=4)
        viewport=ttk.Frame(self.frame);viewport.pack(fill='both',expand=True)
        self.canvas=tk.Canvas(viewport,width=500,height=270,background='#eeeeee',highlightthickness=1)
        self.canvas.grid(row=0,column=0,sticky='nsew');viewport.columnconfigure(0,weight=1);viewport.rowconfigure(0,weight=1)
        vertical=ttk.Scrollbar(viewport,orient='vertical',command=self.canvas.yview);vertical.grid(row=0,column=1,sticky='ns')
        horizontal=ttk.Scrollbar(viewport,orient='horizontal',command=self.canvas.xview);horizontal.grid(row=1,column=0,sticky='ew')
        self.canvas.configure(xscrollcommand=horizontal.set,yscrollcommand=vertical.set)
        self.canvas.bind('<Configure>',self.queue_render)
        self.canvas.bind('<ButtonPress-1>',self.start_draw)
        self.canvas.bind('<B1-Motion>',self.move_draw)
        self.canvas.bind('<ButtonRelease-1>',self.end_draw)
        self.canvas.bind('<Control-MouseWheel>',self.wheel)
        self.canvas.bind('<Control-Button-4>',self.wheel);self.canvas.bind('<Control-Button-5>',self.wheel)
        self.frame.bind('<Destroy>',self.destroyed,add='+')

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

    def set_zoom(self,value):
        self.zoom=max(.5,min(6,value));self.zoom_text.set(f'{round(self.zoom*100)} %');self.render()

    def wheel(self,event):
        direction=1 if getattr(event,'num',None)==4 or getattr(event,'delta',0)>0 else -1
        self.set_zoom(self.zoom+direction*.25)
        return 'break'

    def render(self):
        if self.job is not None:self.frame.after_cancel(self.job);self.job=None
        if self.document is None:return
        try:
            import fitz
            page=self.document[self.page_index]
            # Start at readable page width, not a full A4 page squeezed into
            # a 270px-tall viewport. Vertical scrolling preserves room for the
            # invoice choice. Keep the shared strict raster-memory bound.
            width=max(300,self.canvas.winfo_width()-8)
            self.scale=preview_raster_scale(page.rect.width,page.rect.height,
                width,width*page.rect.height/page.rect.width,self.zoom)
            pixmap=page.get_pixmap(matrix=fitz.Matrix(self.scale,self.scale),alpha=False)
            self.photo=self.tk.PhotoImage(master=self.frame,data=pixmap.tobytes('ppm'),format='PPM')
            self.canvas.delete('all');self.start=None;self.draft=None
            self.canvas.create_image(0,0,image=self.photo,anchor='nw')
            self.canvas.configure(scrollregion=(0,0,pixmap.width,pixmap.height))
            self.draw_zones()
        except Exception as exc:
            logger.exception('Inline payment preview failed');self.status.set(str(exc))

    def draw_zones(self):
        self.canvas.delete('zone')
        if self.document is None:return
        page=self.document[self.page_index]
        for zone in self.zones:
            x0,y0,x1,y1=zone['rect']
            self.canvas.create_rectangle(x0*page.rect.width*self.scale,y0*page.rect.height*self.scale,
                x1*page.rect.width*self.scale,y1*page.rect.height*self.scale,outline='#146c43',width=2,tags='zone')

    def start_draw(self,event):
        if self.document is None:return
        self.start=(self.canvas.canvasx(event.x),self.canvas.canvasy(event.y))
        if self.draft is not None:self.canvas.delete(self.draft)
        self.draft=self.canvas.create_rectangle(*self.start,*self.start,outline='#ed6b24',width=2)

    def move_draw(self,event):
        if self.start is not None:self.canvas.coords(self.draft,*self.start,self.canvas.canvasx(event.x),self.canvas.canvasy(event.y))

    def end_draw(self,event):
        if self.start is None or self.document is None:return
        page=self.document[self.page_index]
        end=(self.canvas.canvasx(event.x),self.canvas.canvasy(event.y))
        x0,x1=sorted((self.start[0],end[0]));y0,y1=sorted((self.start[1],end[1]));self.start=None
        if self.draft is not None:self.canvas.delete(self.draft);self.draft=None
        width,height=page.rect.width*self.scale,page.rect.height*self.scale
        rect=[max(0,min(1,x0/width)),max(0,min(1,y0/height)),max(0,min(1,x1/width)),max(0,min(1,y1/height))]
        if rect[2]<=rect[0] or rect[3]<=rect[1]:return
        field=self.field.get()
        zone=dict(page=self.page_index,record=self.record,field=field,rect=rect)
        layout=dict(format=1,zones=[zone],ignored_pages=[])
        try:
            values=preview_page(self.document,layout,self.page_index,self.record)
            self.zones=[z for z in self.zones if z['field']!=field]+[zone]
            self.draw_zones()
            self.status.set(self._('Avläst i rutan: {value}',value=values.get(field,'') or '—'))
            self.on_change(field,values.get(field,''),list(self.zones))
        except Exception as exc:
            logger.exception('Inline payment region read failed');self.status.set(str(exc))

    def release(self):
        if self.job is not None:self.frame.after_cancel(self.job);self.job=None
        if self.document is not None:self.document.close();self.document=None
        self.photo=None

    def destroyed(self,event):
        if event.widget is self.frame:self.release()
