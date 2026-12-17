"""Mouse gestures are opt-in and never double as payment-region marking."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from payment_regions import PaymentRegionPicker


class MouseZoomTests(unittest.TestCase):
    def picker(self,enabled=False):
        picker=object.__new__(PaymentRegionPicker)
        picker.mouse_zoom=Mock(get=Mock(return_value=enabled))
        picker.document=object();picker.zoom=1;picker.scale=1
        picker.canvas=Mock();picker.canvas.canvasx.side_effect=lambda x:x
        picker.canvas.canvasy.side_effect=lambda y:y
        picker.photo=Mock();picker.photo.width.return_value=1000;picker.photo.height.return_value=1000
        picker.set_zoom=Mock();picker.start=None;picker.draft=None
        return picker

    def test_unchecked_wheel_ctrl_wheel_and_right_click_never_zoom(self):
        picker=self.picker()
        for event in (SimpleNamespace(delta=120),SimpleNamespace(num=4),SimpleNamespace(num=5)):
            self.assertEqual(picker.wheel(event),'break')
            picker.scroll(event)
        picker.right_click(SimpleNamespace(x=100,y=100))
        picker.set_zoom.assert_not_called()
        self.assertEqual(picker.canvas.yview_scroll.call_count,3)

    def test_enabled_left_click_out_right_in_and_wheel_both_platform_forms(self):
        picker=self.picker(True)
        event=SimpleNamespace(x=100,y=100,delta=120)
        picker.start_draw(event);picker.set_zoom.assert_called_with(.75)
        picker.right_click(event);picker.set_zoom.assert_called_with(1.25)
        picker.scroll(event);picker.set_zoom.assert_called_with(1.25)
        picker.wheel(SimpleNamespace(num=5,x=100,y=100));picker.set_zoom.assert_called_with(.75)
        picker.wheel(SimpleNamespace(delta=-1,x=100,y=100));picker.set_zoom.assert_called_with(.75)
        picker.wheel(SimpleNamespace(num=4,x=100,y=100));picker.set_zoom.assert_called_with(1.25)
        self.assertIsNone(picker.start)
        picker.canvas.create_rectangle.assert_not_called()
        picker.canvas.yview_scroll.assert_not_called()

    def test_zero_delta_and_zoom_limits_do_not_render_again(self):
        picker=self.picker(True)
        picker.wheel(SimpleNamespace(delta=0))
        picker.zoom=6;picker.right_click(SimpleNamespace(x=100,y=100))
        picker.zoom=.5;picker.start_draw(SimpleNamespace(x=100,y=100))
        picker.set_zoom.assert_not_called()

    def test_switching_mode_discards_only_unfinished_rectangle(self):
        picker=self.picker(True)
        picker.start=(10,20);picker.draft=42;picker.status=Mock();picker._=lambda text:text
        picker.zones=[dict(field='amount',rect=[.1,.1,.2,.2])]
        picker.mouse_mode_changed()
        picker.canvas.delete.assert_called_once_with(42)
        self.assertIsNone(picker.start);self.assertIsNone(picker.draft)
        self.assertEqual(len(picker.zones),1)
        picker.move_draw(SimpleNamespace(x=100,y=100))
        picker.end_draw(SimpleNamespace(x=100,y=100))
        picker.canvas.coords.assert_not_called()

    def test_zoom_keeps_pointer_pdf_position(self):
        picker=self.picker(True)
        picker.canvas.canvasx.side_effect=lambda x:x+100
        picker.canvas.canvasy.side_effect=lambda y:y+200
        def render(value):picker.zoom=value;picker.scale=2
        picker.set_zoom.side_effect=render
        picker.right_click(SimpleNamespace(x=50,y=80))
        picker.canvas.xview_moveto.assert_called_once_with(.25)
        picker.canvas.yview_moveto.assert_called_once_with(.48)
