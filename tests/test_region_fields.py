"""Field overlays and per-field removal never mutate financial data."""
import copy
import unittest
from unittest.mock import Mock

from region_fields import FIELD_COLORS,draw_field_zone
from payment_regions import PaymentRegionPicker
from test_payment_suggestions import payment_doc
from test_payment_templates import rectangle


class RegionFieldsTests(unittest.TestCase):
    def test_field_colors_and_names_on_overlay_preserve_normalized_rect(self):
        self.assertEqual(len({FIELD_COLORS[k] for k in ('reference','amount','date')}),3)
        zone=dict(page=0,record=0,field='amount',rect=[.1,.2,.4,.3]);before=copy.deepcopy(zone)
        canvas=Mock();canvas.bbox.return_value=(13,5,100,20)
        draw_field_zone(canvas,zone,600,800,'Inbetalt belopp',True)
        rectangle_call=canvas.create_rectangle.call_args_list[0]
        self.assertEqual(rectangle_call.args,(60,160,240,240))
        self.assertEqual(rectangle_call.kwargs['outline'],FIELD_COLORS['amount'])
        self.assertEqual(rectangle_call.kwargs['width'],3)
        self.assertEqual(canvas.create_text.call_args.kwargs['text'],'Inbetalt belopp')
        self.assertEqual(zone,before)

    def picker(self,document,zones):
        picker=object.__new__(PaymentRegionPicker)
        picker.document=document;picker.page_index=0;picker.record_page=0
        picker.zones=zones;picker.scale=1;picker.start=None;picker.draft=None
        picker.canvas=Mock();picker.canvas.bbox.return_value=(0,0,30,15)
        picker.field=Mock(get=Mock(return_value='reference'))
        picker.field_labels=dict(reference='Fakturanr',amount='Inbetalt belopp',date='Betalningsdatum',skip='Hoppa över rad',file_ignore='Ignorera fil: kännetecken')
        picker._=lambda text,**kw:text.format(**kw)
        picker.field_list=Mock();picker.ignore_similar=Mock();picker.on_change=Mock()
        picker.read_values=dict(reference='6585',amount='1250,00',date='2026-11-25')
        return picker

    def test_remove_field_preserves_other_fields_pages_and_known_read_values(self):
        with payment_doc(reference='6585') as doc:
            zones=[dict(page=0,field='reference',rect=rectangle(doc[0],'6585')),
                   dict(page=0,field='amount',rect=rectangle(doc[0],'1250,00')),
                   dict(page=1,field='reference',rect=[.1,.1,.2,.2])]
            picker=self.picker(doc,zones);before=dict(picker.read_values)
            picker.remove_field('reference')
            self.assertEqual([z['field'] for z in picker.zones],['amount','reference'])
            self.assertEqual(picker.zones[-1]['page'],1)
            self.assertEqual(picker.read_values,before)
            picker.on_change.assert_called_once_with('reference','',picker.zones)

    def test_clear_only_current_page_and_disable_empty_file_ignore(self):
        with payment_doc() as doc:
            zones=[dict(page=0,field='file_ignore',rect=rectangle(doc[0],'Example payment')),
                   dict(page=1,field='reference',rect=[.1,.1,.2,.2])]
            picker=self.picker(doc,zones);picker.clear_regions()
            self.assertEqual(len(picker.zones),1);self.assertEqual(picker.zones[0]['page'],1)
            picker.ignore_similar.set.assert_called_with(False)
            picker.on_change.assert_called_once_with('','',picker.zones)

    def test_previews_are_raw_and_empty_region_is_not_a_guessed_payment(self):
        with payment_doc(reference='6585') as doc:
            zones=[dict(page=0,field='reference',rect=rectangle(doc[0],'6585')),
                   dict(page=0,field='date',rect=[.8,.8,.9,.9])]
            picker=self.picker(doc,zones);picker.refresh_previews()
            picker.field_list.set_value.assert_any_call('reference','6585')
            picker.field_list.set_value.assert_any_call('date','(ingen läsbar text)')
            picker.on_change.assert_not_called()
