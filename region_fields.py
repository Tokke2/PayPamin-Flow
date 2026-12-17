"""Shared Tk field rows and labelled PDF overlays, with no persistence path."""

FIELD_COLORS={
    'reference':'#2563eb','amount':'#b91c1c','date':'#047857',
    'payer':'#7c3aed','recipient':'#0f766e','transaction_id':'#92400e',
    'currency':'#475569','skip':'#9f1239','ignore':'#9f1239','file_ignore':'#9f1239',
}


def draw_field_zone(canvas,zone,width,height,label,active=False):
    """Paint a tagged overlay. Never change the normalized source rectangle."""
    color=FIELD_COLORS.get(zone['field'],'#334155')
    x0,y0,x1,y1=zone['rect'];x0*=width;x1*=width;y0*=height;y1*=height
    canvas.create_rectangle(x0,y0,x1,y1,outline=color,fill=color,stipple='gray12',
                            width=3 if active else 2,tags=('zone','zone-area'))
    text=canvas.create_text(x0+3,max(2,y0-18),text=label,anchor='nw',fill='white',tags=('zone','zone-label'))
    bounds=canvas.bbox(text)
    if bounds:
        canvas.create_rectangle(bounds[0]-2,bounds[1]-1,bounds[2]+2,bounds[3]+1,
                                fill=color,outline=color,tags=('zone','zone-caption'))
        canvas.tag_raise(text)


class RegionFieldList:
    """One visible field row: name, read value, Mark and Remove actions."""
    def __init__(self,parent,fields,translate,on_select,on_remove):
        import tkinter as tk
        from tkinter import ttk
        self._=translate;self.fields=dict(fields)
        self.frame=ttk.Frame(parent);self.frame.pack(fill='x',pady=4)
        self.values={};self.mark_buttons={};self.remove_buttons={}
        style=ttk.Style(parent)
        for field,caption in self.fields.items():
            row=ttk.Frame(self.frame);row.pack(fill='x',pady=3)
            row.columnconfigure(0,weight=1)
            title_style='Region.'+field+'.TLabel'
            style.configure(title_style,foreground=FIELD_COLORS.get(field,'#334155'))
            title=ttk.Label(row,text=translate(caption),style=title_style,wraplength=190)
            title.grid(row=0,column=0,sticky='ew',padx=(0,4))
            value=tk.StringVar(master=parent,value='—');self.values[field]=value
            preview=ttk.Label(row,textvariable=value,wraplength=190,justify='left')
            preview.grid(row=1,column=0,sticky='ew',padx=(0,4))
            for widget in (title,preview):
                widget.bind('<Configure>',lambda e,w=widget:w.configure(wraplength=max(70,e.width)))
            mark=ttk.Button(row,text=translate('Markera'),command=lambda key=field:on_select(key),width=8)
            mark.grid(row=0,column=1,sticky='ew',padx=2)
            remove=ttk.Button(row,text=translate('Ta bort ruta'),command=lambda key=field:on_remove(key),width=10)
            remove.grid(row=1,column=1,sticky='ew',padx=2)
            self.mark_buttons[field]=mark;self.remove_buttons[field]=remove

    def set_active(self,field):
        for key,button in self.mark_buttons.items():
            button.configure(text=self._('Ritar…') if key==field else self._('Markera'))

    def set_value(self,field,value):
        if field in self.values:self.values[field].set(value or '—')
