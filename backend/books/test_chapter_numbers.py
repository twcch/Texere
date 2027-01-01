"""章節序號的中文寫法：第十二章、第一百一十章、第一千零一十章。"""
from django.test import SimpleTestCase

from books.models import cn_number


class ChineseNumberTests(SimpleTestCase):
    def test_the_one_before_ten_is_dropped_only_when_ten_leads_the_number(self):
        """「十幾」不寫成「一十幾」，但前面有千或百時「一」要寫出來：一千零一十，不是一千零十。"""
        cases = {
            10: "十",
            15: "十五",
            110: "一百一十",
            1010: "一千零一十",
            1015: "一千零一十五",
            1110: "一千一百一十",
            2019: "二千零一十九",
        }
        for number, expected in cases.items():
            with self.subTest(number=number):
                self.assertEqual(cn_number(number), expected)
