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
        footer=ttk.Frame(window,padding=10);footer.pack(side='bottom',fill='x')
        self.confirm_button=ttk.Button(footer,text=translate('Koppla och registrera betalning'),command=self.confirm,style='Accent.TButton')
        later=ttk.Button(footer,text=translate('Granska senare'),command=window.destroy)
        skip_button=ttk.Button(footer,text=translate('Bekräfta markerad rad – hoppa över'),command=self.confirm_skip)
        ResponsiveActions(footer,(self.confirm_button,skip_button,later),ttk.Frame,gap=8,row_gap=6)
        surface=ScrollableForm(window,tk,ttk,padding=12);body=surface.form
        self.surface=surface
        header=ttk.Label(body,text=translate('Aktivt företag: {name}',name=company),style='Heading.TLabel',wraplength=650)
        header.pack(fill='x',pady=6)
        self.bank_label=ttk.Label(body,text=translate('Välj fakturan som betalningen gäller. Kontrollera belopp och datum – appen lär av din bekräftade koppling.\nUnderlag: {file} · sida {page} · Avläst referens: {reference}',file=self.source.name,page=row['page']+1,reference=self.bank_reference or '—'),wraplength=650,justify='left')
        self.bank_label.pack(fill='x',pady=6)
        payer=str(row.get('values',{}).get('payer','')).strip()
        if payer:ttk.Label(body,text=translate('Avläst kund / betalare: {payer}',payer=payer),wraplength=650).pack(fill='x')
        regions_host=ttk.Frame(body);regions_host.pack(fill='x',pady=4)
        self.regions_host=regions_host
        self.region_picker=None
        ttk.Button(regions_host,text=translate('Markera var appen ska läsa'),command=self.toggle_regions).pack(anchor='w')
        fields=ttk.Frame(body);fields.pack(fill='x',pady=6)
        for index,(label,variable) in enumerate((('Inbetalt belopp',self.amount),('Betalningsdatum',self.day),('Valuta (tomt = SEK)',self.currency))):
            fields.columnconfigure(index,weight=1)
            ttk.Label(fields,text=translate(label)).grid(row=0,column=index,sticky='w',padx=4)
            ttk.Entry(fields,textvariable=variable,width=14).grid(row=1,column=index,sticky='ew',padx=4)
        ttk.Label(body,text=translate('Kontrollera mottagare mot aktivt företag. Saknade värden fylls från bankunderlaget, aldrig från fakturans saldo. Datum anges ÅÅÅÅ-MM-DD.'),wraplength=650,justify='left').pack(fill='x',pady=4)
        searchbar=ttk.Frame(body);searchbar.pack(fill='x',pady=8)
        self.search=tk.StringVar(master=window)
        ttk.Label(searchbar,text=translate('Sök faktura eller kund:')).pack(anchor='w')
        entry=ttk.Entry(searchbar,textvariable=self.search);entry.pack(fill='x')
        entry.bind('<Return>',lambda e:self.reload())
        ttk.Button(searchbar,text=translate('Sök faktura'),command=self.reload).pack(anchor='e')
        table=ttk.Frame(body);table.pack(fill='both',expand=True)
        columns=('invoice_no','customer','amount','paid','balance','currency')
        labels=dict(zip(columns,[translate(v) for v in ('Fakturanr','Kund','Fakturabelopp','Betalt','Saldo','Valuta')]))
        self.tree=ttk.Treeview(table,columns=columns,show='headings',selectmode='browse',height=7)
        self.tree.grid(row=0,column=0,sticky='nsew');table.rowconfigure(0,weight=1);table.columnconfigure(0,weight=1)
        scroll=ttk.Scrollbar(table,orient='vertical',command=self.tree.yview);scroll.grid(row=0,column=1,sticky='ns')
        horizontal=ttk.Scrollbar(table,orient='horizontal',command=self.tree.xview);horizontal.grid(row=1,column=0,sticky='ew')
        self.tree.configure(yscrollcommand=scroll.set,xscrollcommand=horizontal.set)
        for key in columns:
            self.tree.heading(key,text=labels[key]);self.tree.column(key,width=160 if key=='customer' else 105,minwidth=80)
        table_features(self.tree,columns,labels,initial_sort='invoice_no')
        self.tree.bind('<<TreeviewSelect>>',lambda e:self.select())
        self.details=tk.StringVar(master=window)
        label=ttk.Label(body,textvariable=self.details,wraplength=650,justify='left');label.pack(fill='x',pady=10)
        label.bind('<Configure>',lambda e:label.configure(wraplength=max(180,e.width)))
        actions=ttk.Frame(body);actions.pack(fill='x',pady=8)
        buttons=(ttk.Button(actions,text=translate('Visa bankunderlag'),command=self.toggle_regions),
                 ttk.Button(actions,text=translate('Visa originalfaktura'),command=self.open_invoice))
        ResponsiveActions(actions,buttons,ttk.Frame,gap=8,row_gap=6)
        for variable in (self.amount,self.day,self.currency):variable.trace_add('write',lambda *args:self.select())
        self.reload()
        self.toggle_regions()

    def toggle_regions(self):
        if self.region_picker is None:
            from payment_regions import PaymentRegionPicker
            self.region_picker=PaymentRegionPicker(self.regions_host,self.source,self.row['page'],self.row.get('record',0),self._,self.region_changed)
        picker=self.region_picker
        if picker.frame.winfo_manager():
            picker.frame.pack_forget()
        else:
            picker.frame.pack(fill='both',expand=True,pady=4)
            picker.show()
            if self.row.get('reading_zones'):
                picker.zones=deepcopy(self.row['reading_zones'])

    def region_changed(self,field,value,zones):
        self.row['reading_zones']=deepcopy(zones)
        self.row['simple_review']=True
        if field=='reference' and value.strip():
            self.bank_reference=value
            self.row['values']['reference']=value
            self.bank_label.configure(text=self._('Välj fakturan som betalningen gäller. Kontrollera belopp och datum – appen lär av din bekräftade koppling.\nUnderlag: {file} · sida {page} · Avläst referens: {reference}',file=self.source.name,page=self.row['page']+1,reference=value or '—'))
            self.reload()
        elif field=='amount' and value.strip():self.amount.set(value)
        elif field=='date' and value.strip():self.day.set(value)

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
        reason=self._('Fakturanumret stämmer med bankunderlaget.') if str(invoice['invoice_no']).strip()==self.bank_reference else self._('Vald faktura har ett annat nummer än bankunderlaget – kontroll krävs.')
        if reference_kind(self.bank_reference)=='review':reason=self._('Referensen är oklar – du väljer vilken faktura betalningen gäller.')
        if balance==0:reason=self._('Redan betald – kopplingen sparas utan att öka betalt belopp.')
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
        if already_paid:text=self._('Koppla underlaget till redan betald faktura {invoice}? Betalt belopp ändras inte.',invoice=self.expected['invoice_no'])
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
