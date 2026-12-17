"""Direct click zoom with focus-gated wheel/keys and independent drag marking."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from payment_regions import PaymentRegionPicker


class MouseZoomTests(unittest.TestCase):
    def picker(self,focused=False):
        picker=object.__new__(PaymentRegionPicker)
        picker.document=[SimpleNamespace(rect=SimpleNamespace(width=600,height=800))]
        picker.page_index=0;picker.zoom=1;picker.scale=1
        picker.canvas=Mock();picker.canvas.canvasx.side_effect=lambda x:x
        picker.canvas.canvasy.side_effect=lambda y:y
        picker.canvas.focus_get.return_value=picker.canvas if focused else None
        picker.photo=Mock();picker.photo.width.return_value=1000;picker.photo.height.return_value=1000
        picker.set_zoom=Mock();picker.start=None;picker.draft=None
        picker.field=Mock(get=Mock(return_value='reference'))
        return picker

    def test_unfocused_wheel_and_keys_never_zoom_scroll_or_steal_focus(self):
        picker=self.picker()
        for event in (SimpleNamespace(delta=120),SimpleNamespace(num=4),SimpleNamespace(num=5)):
            self.assertEqual(picker.wheel(event),'break');picker.scroll(event)
        picker.arrow_scroll(SimpleNamespace(keysym='Down'))
        picker.set_zoom.assert_not_called()
        picker.canvas.yview_scroll.assert_not_called()
        picker.canvas.focus_set.assert_not_called()

    def test_right_click_directly_zooms_and_focuses_without_checkbox(self):
        picker=self.picker()
        picker.right_click(SimpleNamespace(x=100,y=100))
        picker.canvas.focus_set.assert_called_once_with()
        picker.set_zoom.assert_called_once_with(1.25)
        self.assertFalse(hasattr(picker,'mouse_zoom'))

    def test_focused_plain_wheel_scrolls_ctrl_wheel_zooms_and_keys_pan(self):
        picker=self.picker(True)
        picker.scroll(SimpleNamespace(delta=120))
        picker.canvas.yview_scroll.assert_called_with(-3,'units')
        picker.set_zoom.assert_not_called()
        picker.wheel(SimpleNamespace(num=5,x=100,y=100));picker.set_zoom.assert_called_with(.75)
        picker.wheel(SimpleNamespace(num=4,x=100,y=100));picker.set_zoom.assert_called_with(1.25)
        picker.arrow_scroll(SimpleNamespace(keysym='Right'));picker.canvas.xview_scroll.assert_called_with(3,'units')
        picker.arrow_scroll(SimpleNamespace(keysym='Left'));picker.canvas.xview_scroll.assert_called_with(-3,'units')
        picker.arrow_scroll(SimpleNamespace(keysym='Down'));picker.canvas.yview_scroll.assert_called_with(3,'units')
        picker.arrow_scroll(SimpleNamespace(keysym='Up'));picker.canvas.yview_scroll.assert_called_with(-3,'units')

    def test_left_click_or_tiny_jitter_zooms_out_without_reading_a_region(self):
        for x,y in ((100,100),(102,101)):
            picker=self.picker()
            picker.start_draw(SimpleNamespace(x=100,y=100))
            picker.set_zoom.assert_not_called()  # wait for release: may be a drag
            picker.end_draw(SimpleNamespace(x=x,y=y))
            picker.set_zoom.assert_called_once_with(.75)
            self.assertIsNone(picker.start);self.assertIsNone(picker.draft)

    def test_zero_delta_and_zoom_limits_do_not_render_again(self):
        picker=self.picker(True)
        picker.wheel(SimpleNamespace(delta=0))
        picker.zoom=6;picker.right_click(SimpleNamespace(x=100,y=100))
        picker.zoom=.5;picker.zoom_at(SimpleNamespace(x=100,y=100),-.25)
        picker.set_zoom.assert_not_called()

    def test_focus_loss_or_escape_discards_only_unfinished_rectangle(self):
        picker=self.picker()
        picker.start=(10,20);picker.draft=42
        picker.zones=[dict(field='amount',rect=[.1,.1,.2,.2])]
        picker.cancel_draw()
        picker.canvas.delete.assert_called_once_with(42)
        self.assertIsNone(picker.start);self.assertIsNone(picker.draft)
        self.assertEqual(len(picker.zones),1)
        picker.end_draw(SimpleNamespace(x=100,y=100))
        picker.set_zoom.assert_not_called()

    def test_zoom_keeps_pointer_pdf_position(self):
        picker=self.picker()
        picker.canvas.canvasx.side_effect=lambda x:x+100
        picker.canvas.canvasy.side_effect=lambda y:y+200
        def render(value):picker.zoom=value;picker.scale=2
        picker.set_zoom.side_effect=render
        picker.right_click(SimpleNamespace(x=50,y=80))
        picker.canvas.xview_moveto.assert_called_once_with(.25)
        picker.canvas.yview_moveto.assert_called_once_with(.48)
