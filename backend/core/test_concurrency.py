"""AI 生成並行上限：全站與每會員各有名額，釋放可重複呼叫，0 表示不限。"""
from django.test import SimpleTestCase

from .concurrency import GenerationSlots, SlotUnavailable


class GenerationSlotsTests(SimpleTestCase):
    def test_global_limit_refuses_the_next_caller_until_a_slot_is_released(self):
        slots = GenerationSlots(global_limit=2, per_user_limit=0)
        release_a = slots.acquire(1)
        slots.acquire(2)
        with self.assertRaises(SlotUnavailable) as refused:
            slots.acquire(3)
        self.assertEqual(refused.exception.scope, "global")
        self.assertEqual(slots.active(), 2)
        release_a()
        release_a()  # 重複釋放不會把別人的名額放掉
        self.assertEqual(slots.active(), 1)
        slots.acquire(3)
        self.assertEqual(slots.active(), 2)

    def test_per_user_limit_is_independent_of_other_members(self):
        slots = GenerationSlots(global_limit=0, per_user_limit=1)
        slots.acquire(7)
        with self.assertRaises(SlotUnavailable) as refused:
            slots.acquire(7)
        self.assertEqual(refused.exception.scope, "user")
        slots.acquire(8)
        self.assertEqual((slots.active(), slots.active(7), slots.active(8)), (2, 1, 1))

    def test_zero_limits_mean_unlimited(self):
        slots = GenerationSlots(global_limit=0, per_user_limit=0)
        for _ in range(50):
            slots.acquire(1)
        self.assertEqual(slots.active(1), 50)
