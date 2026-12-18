"""Explicit payment-to-invoice approval; no writes on selection or close."""
import logging
from copy import deepcopy
from pathlib import Path

from accessibility import ScrollableForm, ResponsiveActions
from payment_matching import payment_values, invoice_state, cents, PaymentMatchError
from payment_import import reference_kind

logger=logging.getLogger(__name__)


class PaymentMatchDialog:
    def __init__(self,window,matcher,row,digest,source,company,translate,*,table_features,open_path,source_unchanged):
        import tkinter as tk
        from tkinter import ttk,messagebox
        self.window,self.matcher,self.row,self.digest=window,matcher,deepcopy(row),digest
        self._,self.messagebox=translate,messagebox
        self.source,self.open_path,self.source_unchanged=Path(source),open_path,source_unchanged
        self.bank_reference=str(row.get('values',{}).get('reference','')).strip()
        self.result=None
        self.approved_row=None
        self.amount=tk.StringVar(master=window,value=str(row.get('values',{}).get('amount','')))
        self.day=tk.StringVar(master=window,value=str(row.get('values',{}).get('date','')))
        self.currency=tk.StringVar(master=window,value=str(row.get('values',{}).get('currency','')))

        self.invoices={}
        self.expected=None
        # The PDF is never inside the form's scrolling canvas. Both panes use
        # the full available height, with essential actions pinned on the right.
        self.panes=ttk.Panedwindow(window,orient='horizontal')
        self.panes.pack(fill='both',expand=True)
        self.preview_panel=ttk.Frame(self.panes,padding=8,width=650)
        self.controls_panel=ttk.Frame(self.panes,width=430)
        self.panes.add(self.preview_panel,weight=3)
        self.panes.add(self.controls_panel,weight=2)
        self.controls_panel.pack_propagate(False)
        footer=ttk.Frame(self.controls_panel,padding=8);footer.pack(side='bottom',fill='x')
        self.confirm_button=ttk.Button(footer,text=translate('Koppla och registrera betalning'),command=self.confirm,style='Accent.TButton')
        self.confirm_button.pack(fill='x',pady=3)
        self.skip_button=ttk.Button(footer,text=translate('Bekräfta markerad rad – hoppa över'),command=self.confirm_skip)
        self.skip_button.pack(fill='x',pady=3)
        self.ignore_button=ttk.Button(footer,text=translate('Ignorera hela filen…'),command=self.confirm_ignore_file)
        self.ignore_button.pack(fill='x',pady=3)
        ttk.Button(footer,text=translate('Granska senare'),command=window.destroy).pack(fill='x',pady=3)
        surface=ScrollableForm(self.controls_panel,tk,ttk,padding=10);body=surface.form
        self.surface=surface
        for sequence in ('<MouseWheel>','<Button-4>','<Button-5>'):
            window.bind(sequence,surface._on_mousewheel,add='+')
        def label(parent,text,**kwargs):
            widget=ttk.Label(parent,text=text,wraplength=380,justify='left',**kwargs)
            widget.pack(fill='x',pady=3)
            widget.bind('<Configure>',lambda e:widget.configure(wraplength=max(100,e.width)))
            return widget
        label(body,translate('Aktivt företag: {name}',name=company),style='Heading.TLabel')
        self.bank_label=label(body,translate('Underlag: {file} · sida {page} · Referens: {reference}',file=self.source.name,page=row['page']+1,reference=self.bank_reference or '—'))
        payer=str(row.get('values',{}).get('payer','')).strip()
        self.payer_label=label(body,translate('Avläst kund / betalare: {payer}',payer=payer or '—'))
        self.learning_label=label(body,translate('Inlärd läsning: appen har fyllt i uppgifterna och visar de sparade läsrutorna. Kontrollera och bekräfta kopplingen.') if row.get('learned_reading') else translate('Appen lär sig läsraderna när du bekräftar matchningen och hela filen är granskad. Redan säkert avlästa fält behöver inte markeras igen.'))
        self.picker_controls=ttk.LabelFrame(body,text=translate('1. Visa och markera i PDF'),padding=6)
        self.picker_controls.pack(fill='x',pady=6)
        self.regions_host=self.preview_panel
        self.region_picker=None
        fields=ttk.LabelFrame(body,text=translate('2. Kontrollera avlästa värden'),padding=6);fields.pack(fill='x',pady=6)
        fields.columnconfigure(1,weight=1)
        for index,(caption,variable) in enumerate((('Inbetalt belopp',self.amount),('Betalningsdatum',self.day),('Valuta (tomt = SEK)',self.currency))):
            ttk.Label(fields,text=translate(caption)).grid(row=index,column=0,sticky='w',padx=4,pady=3)
            ttk.Entry(fields,textvariable=variable,width=16).grid(row=index,column=1,sticky='ew',padx=4,pady=3)
        searchbar=ttk.LabelFrame(body,text=translate('3. Välj faktura'),padding=6);searchbar.pack(fill='x',pady=6)
        self.search=tk.StringVar(master=window)
        entry=ttk.Entry(searchbar,textvariable=self.search);entry.pack(fill='x')
        entry.bind('<Return>',lambda e:self.reload())
        ttk.Button(searchbar,text=translate('Sök faktura eller kund:'),command=self.reload).pack(fill='x',pady=3)
        table=ttk.Frame(body);table.pack(fill='both',expand=True)
        columns=('invoice_no','customer','amount','paid','balance','currency')
        labels=dict(zip(columns,[translate(v) for v in ('Fakturanr','Kund','Fakturabelopp','Betalt','Saldo','Valuta')]))
        self.tree=ttk.Treeview(table,columns=columns,show='headings',selectmode='browse',height=5)
        self.tree.grid(row=0,column=0,sticky='nsew');table.rowconfigure(0,weight=1);table.columnconfigure(0,weight=1)
        scroll=ttk.Scrollbar(table,orient='vertical',command=self.tree.yview);scroll.grid(row=0,column=1,sticky='ns')
        horizontal=ttk.Scrollbar(table,orient='horizontal',command=self.tree.xview);horizontal.grid(row=1,column=0,sticky='ew')
        self.tree.configure(yscrollcommand=scroll.set,xscrollcommand=horizontal.set)
        for key in columns:
            self.tree.heading(key,text=labels[key]);self.tree.column(key,width=150 if key=='customer' else 85,minwidth=65)
        table_features(self.tree,columns,labels,initial_sort='invoice_no')
        self.tree.bind('<<TreeviewSelect>>',lambda e:self.select())
        self.details=tk.StringVar(master=window)
        details=label(body,'');details.configure(textvariable=self.details)
        ttk.Button(body,text=translate('Visa originalfaktura'),command=self.open_invoice).pack(fill='x',pady=4)
        for variable in (self.amount,self.day,self.currency):variable.trace_add('write',lambda *args:self.select())
        self.reload()
        self.toggle_regions()

    def toggle_regions(self):
        if self.region_picker is None:
            from payment_regions import PaymentRegionPicker
            self.region_picker=PaymentRegionPicker(self.regions_host,self.source,self.row['page'],self.row.get('record',0),self._,self.region_changed,controls_parent=self.picker_controls)
            self.region_picker.frame.pack(fill='both',expand=True)
            self.region_picker.zones=deepcopy(self.row.get('reading_zones',[])+self.row.get('file_ignore_zones',[]))
        self.region_picker.read_values=dict(self.row.get('values',{}))
        self.region_picker.show()

    def region_changed(self,field,value,zones):
        self.row['reading_zones']=deepcopy([z for z in zones if z['field']!='file_ignore'])
        self.row['file_ignore_zones']=deepcopy([z for z in zones if z['field']=='file_ignore'])
        self.row['simple_review']=True
        if field=='reference' and value.strip():
            self.bank_reference=value
            self.row['values']['reference']=value
            self.bank_label.configure(text=self._('Underlag: {file} · sida {page} · Referens: {reference}',file=self.source.name,page=self.row['page']+1,reference=value or '—'))
            self.reload()
        elif field=='amount' and value.strip():self.amount.set(value)
        elif field=='date' and value.strip():self.day.set(value)
        elif field=='currency' and value.strip():self.currency.set(value)
        elif field in ('payer','recipient','transaction_id') and value.strip():
            self.row['values'][field]=value.strip()
            if field=='payer':self.payer_label.configure(text=self._('Avläst kund / betalare: {payer}',payer=value.strip()))

    def draft_row(self):
        row=deepcopy(self.row)
        row['values'].update(reference=self.bank_reference,amount=self.amount.get().strip(),date=self.day.get().strip(),currency=self.currency.get().strip())
        try:payment_values(row)
        except PaymentMatchError:row['status']='review'
        return row

    def confirm_skip(self):
        zones=self.row.get('reading_zones',[])
        if not any(z['field']=='skip' for z in zones):
            self.messagebox.showinfo(self._('Betalningsmatchning'),self._('Markera först raden som ska hoppas över med en ruta.'),parent=self.window);return
        if not self.messagebox.askyesno(self._('Betalningsmatchning'),self._('Hoppa över den markerade betalningsraden och lär appen detta? Ingen faktura ändras.'),parent=self.window):return
        try:
            if not self.source_unchanged():
                raise ValueError(self._('Bankunderlaget har ändrats. Läs in filen igen innan du kopplar betalningen.'))
        except Exception as exc:
            logger.exception('Could not confirm skipped payment row')
            self.messagebox.showerror(self._('Betalningsmatchning'),str(exc),parent=self.window);return
        self.approved_row=self.draft_row();self.approved_row['status']='skipped'
        self.result=dict(skipped=True,fully_paid=False,invoice_no='',invoice_id=None,paid=0,remaining=0)
        self.window.destroy()

    def confirm_ignore_file(self):
        # A file decision never requires an invoice, amount or payment date.
        picker=self.region_picker
        zones=self.row.get('file_ignore_zones',[])
        rule=None
        try:
            if not self.source_unchanged():
                raise ValueError(self._('Bankunderlaget har ändrats. Läs in filen igen innan du kopplar betalningen.'))
            if picker.ignore_similar.get():
                from payment_file_rules import make_rule
                if picker.document is None:raise ValueError(self._('Öppna PDF-filen innan du skapar en ignoreringsregel.'))
                rule=make_rule(picker.document,zones)
        except Exception as exc:
            logger.exception('Could not prepare file exclusion')
            self.messagebox.showerror(self._('Ignorera hela filen…'),str(exc),parent=self.window);return
        text=self._('Ignorera hela filen {file}? Inga fler betalningar i filen granskas. Tidigare bokningar ändras inte.',file=self.source.name)
        if rule:
            text+='\n\n'+self._('Ignorera även andra filer med samma sidantal, sidformat och ALLA markerade texter på samma plats:\n{features}\nDet kan dölja betalningar. Välj dokumenttypens kännetecken, inte bara bankens namn.',features='\n'.join(z['text'] for z in rule['selections']))
        if not self.messagebox.askyesno(self._('Ignorera hela filen…'),text,parent=self.window):return
        # Recheck after the confirmation; the document could have changed while
        # the user was reading the question.
        try:
            if not self.source_unchanged():raise ValueError(self._('Bankunderlaget har ändrats. Läs in filen igen innan du kopplar betalningen.'))
        except Exception as exc:
            logger.exception('Source changed during file-exclusion approval')
            self.messagebox.showerror(self._('Ignorera hela filen…'),str(exc),parent=self.window);return
        self.approved_row=self.draft_row()
        self.result=dict(ignored_file=True,ignore_rule=rule)
        self.window.destroy()

    def prepared_row(self):
        row=deepcopy(self.row)
        reference=self.bank_reference
        if reference_kind(reference)=='ignored':
            raise PaymentMatchError(self._('C/IF-betalningar ska ignoreras, inte kopplas till en Fortnox-faktura.'))
        if reference_kind(reference)!='fortnox':
            reference=str(self.expected['invoice_no']).strip() if self.expected else ''
        row['values'].update(reference=reference,amount=self.amount.get().strip(),date=self.day.get().strip(),currency=self.currency.get().strip())
        row['status']='fortnox'
        payment_values(row)
        return row

    def reload(self):
        for item in self.tree.get_children():self.tree.delete(item)
        self.invoices={str(r['id']):r for r in self.matcher.candidates(self.row,self.search.get())}
        for identity,invoice in self.invoices.items():
            values=[invoice['invoice_no'],invoice['customer'],f"{invoice['amount']:.2f}",f"{invoice['paid']:.2f}",f"{invoice['amount']-invoice['paid']:.2f}",invoice['currency']]
            self.tree.insert('','end',iid=identity,values=values)
        # Even a unique candidate is only a proposal. Nothing is booked here.
        if len(self.invoices)==1:self.tree.selection_set(next(iter(self.invoices)))
        self.select()

    def select(self):
        selection=self.tree.selection()
        invoice=self.invoices.get(selection[0]) if selection else None
        self.expected=invoice_state(invoice) if invoice else None
        self.confirm_button.state(['disabled'] if invoice is None else ['!disabled'])
        self.confirm_button.configure(text=self._('Koppla underlag – redan betald') if invoice and invoice['paid']==invoice['amount'] else self._('Koppla och registrera betalning'))
        if invoice is None:
            self.details.set(self._('Ingen entydig faktura vald. Välj i listan eller sök efter rätt faktura. Belopp ensamt väljer aldrig en faktura.'))
            return
        balance=cents(invoice['amount'])-cents(invoice['paid'])
        try:
            payment=payment_values(self.prepared_row())
        except PaymentMatchError:
            self.details.set(self._('Välj rätt faktura och fyll i giltigt inbetalt belopp och betalningsdatum från bankunderlaget.'))
            return
        after=max(0,balance-payment['amount'])
        reason=self._('Samma fakturanummer finns i reskontran. Vill du koppla betalningen till fakturan? Kontrollera datum och belopp, välj sedan Koppla.') if str(invoice['invoice_no']).strip()==self.bank_reference else self._('Vald faktura har ett annat nummer än bankunderlaget – kontroll krävs.')
        if reference_kind(self.bank_reference)=='review':reason=self._('Referensen är oklar – du väljer vilken faktura betalningen gäller.')
        if balance==0:reason=self._('Fakturan är redan betald. Vill du koppla underlaget och spara betalningsdatum? Bekräfta med Koppla underlag – redan betald. Betalt belopp ändras inte.')
        self.details.set(reason+'\n'+self._('Vald faktura: {invoice} · {customer}\nKvar före betalning: {before} {currency} · Kvar efter: {after} {currency}\nFull täckning avslutar fakturan som betald. Delbetalning lämnar återstående saldo öppet. Överbetalning eller annan valuta blockeras.',invoice=invoice['invoice_no'],customer=invoice['customer'],before=f'{balance/100:.2f}',after=f'{after/100:.2f}',currency=invoice['currency']))

    def open_document(self,path):
        try:self.open_path(path)
        except Exception as exc:
            logger.exception('Could not open payment matching document')
            self.messagebox.showerror(self._('Betalningsmatchning'),str(exc),parent=self.window)

    def open_invoice(self):
        selected=self.tree.selection()
        invoice=self.invoices.get(selected[0]) if selected else None
        if invoice and invoice.get('source'):self.open_document(Path(invoice['source']))
        else:self.messagebox.showinfo(self._('Betalningsmatchning'),self._('Originalfakturan saknar länkad fil.'),parent=self.window)

    def confirm(self):
        if self.expected is None:return
        try:
            approved=self.prepared_row()
            self.payment=payment_values(approved)
        except PaymentMatchError as exc:
            self.messagebox.showerror(self._('Betalningsmatchning'),str(exc),parent=self.window)
            return
        mismatch=reference_kind(self.bank_reference)=='fortnox' and str(self.expected['invoice_no']).strip()!=self.bank_reference
        text=self._('Registrera {amount} {currency} den {date} på faktura {invoice} för {customer}? Detta ändrar fakturans betalda belopp.',amount=f"{self.payment['amount']/100:.2f}",currency=self.payment['currency'],date=self.payment['date'],invoice=self.expected['invoice_no'],customer=self.expected['customer'])
        already_paid=cents(self.expected['amount'])==cents(self.expected['paid']) and cents(self.expected['paid'])>0
        if already_paid:text=self._('Koppla underlaget till redan betald faktura {invoice} för {customer}?\nBetalningsdatum {date} och inbetalt belopp {amount} {currency} sparas i kopplingen. Betalt belopp ändras inte.',invoice=self.expected['invoice_no'],customer=self.expected['customer'],date=self.payment['date'],amount=f"{self.payment['amount']/100:.2f}",currency=self.payment['currency'])
        text=self._('Bankunderlag: {file} · sida {page}\nAvläst referens: {reference}\n\n',file=self.source.name,page=self.row['page']+1,reference=self.bank_reference or '—')+text
        if mismatch:text+='\n\n'+self._('VARNING: Avläst fakturanummer avviker från vald faktura. Bekräfta bara om du har kontrollerat båda underlagen.')
        if not self.messagebox.askyesno(self._('Koppla och registrera betalning'),text,parent=self.window):return
        try:
            if not self.source_unchanged():
                raise ValueError(self._('Bankunderlaget har ändrats. Läs in filen igen innan du kopplar betalningen.'))
            self.result=self.matcher.apply(approved,self.digest,self.expected,allow_different_reference=mismatch,link_already_paid=already_paid)
            approved['manual_invoice_override']=str(self.expected['invoice_no']).strip()!=approved['values']['reference']
            self.approved_row=approved
        except Exception as exc:
            logger.exception('Payment allocation failed')
            self.messagebox.showerror(self._('Betalningsmatchning'),str(exc),parent=self.window)
            return
        self.window.destroy()
