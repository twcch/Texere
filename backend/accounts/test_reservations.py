"""永久預扣收據與回收。測試不依賴 AI 日誌、計時器或真實供應商。"""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, IntegrityError, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from books.idea_models import PromptIdeaBatch

from .models import CreditReservation, User
from .reservations import (
    ReservationClosed,
    _expire,
    expired,
    recover_expired,
    refund,
    renew,
    reserve,
    reserve_group,
    settle,
)


class ReservationTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(username="reserve-author", credits=100, birth_date="1990-01-01")
        self.other = User.objects.create_user(username="other", credits=50, birth_date="1990-01-01")

    def expire(self, *holds):
        CreditReservation.objects.filter(pk__in=[hold.pk for hold in holds]).update(
            expires_at=timezone.now() - timedelta(minutes=1),
        )

    def assert_balance(self, credits, entries=()):
        self.author.refresh_from_db()
        self.assertEqual(self.author.credits, credits)
        self.assertEqual(list(self.author.transactions.values_list("delta", flat=True)), list(entries))

    def test_invalid_or_unaffordable_holds_leave_neither_charge_nor_receipt(self):
        for amount in [0, True, 3.7, -20]:
            with self.assertRaises(ValueError):
                reserve(self.author, amount, "chat")
        with self.assertRaises(ValueError):
            reserve(self.author, 10, "unknown")
        self.assertIsNone(reserve_group(self.author, {"chapter": 100, "recap": 1}, operation_id=uuid4()))
        self.assertFalse(CreditReservation.objects.exists())
        self.assert_balance(100)

    def test_receipt_write_failure_or_reuse_rolls_back_debit(self):
        with patch.object(CreditReservation.objects, "bulk_create", side_effect=DatabaseError):
            with self.assertRaises(DatabaseError):
                reserve(self.author, 30, "chat")
        self.assert_balance(100)
        token = uuid4()
        amounts = {"chapter": 15, "notes": 5, "recap": 0}
        reserve_group(self.author, amounts, operation_id=token)
        with self.assertRaises(IntegrityError):
            reserve_group(self.author, amounts, operation_id=token)
        self.assertEqual(CreditReservation.objects.count(), 2)
        self.assert_balance(80)

    def test_replay_wrong_owner_and_inflated_debit_cannot_change_ledger(self):
        hold = reserve(self.author, 32, "chat")
        stale = CreditReservation.objects.get(pk=hold.pk)
        self.assertFalse(refund(self.other, hold))
        with self.assertRaises(ReservationClosed):
            settle(self.other, hold, 1, "wrong account")
        for invalid in [-1, 33, 2.5, True]:
            with self.assertRaises(ValueError):
                settle(self.author, hold, invalid, "invalid")
        self.assert_balance(68)
        settle(self.author, hold, 12, "done")
        self.assertFalse(renew(stale))
        self.assertFalse(refund(self.author, stale))
        with self.assertRaises(ReservationClosed):
            settle(self.author, stale, 12, "replay")
        self.assert_balance(88, [-12])
        self.other.refresh_from_db()
        self.assertEqual(self.other.credits, 50)
        hold.refresh_from_db()
        self.assertEqual((hold.status, hold.charged_credits), ("settled", 12))
        self.assertIsNotNone(hold.completed_at)

    def test_result_write_rollback_leaves_a_refundable_hold(self):
        hold = reserve(self.author, 30, "recap")
        with self.assertRaises(DatabaseError), transaction.atomic():
            settle(self.author, hold, 5, "result")
            raise DatabaseError("結果寫入失敗")
        self.assert_balance(70)
        self.assertTrue(refund(self.author, hold))
        self.assertFalse(refund(self.author, hold))
        self.assert_balance(100)

    def test_stale_sweep_snapshot_loses_to_renewal_or_settlement(self):
        first = reserve(self.author, 10, "chat")
        second = reserve(self.author, 20, "recap")
        self.expire(first, second)
        candidates = list(expired(self.author))
        self.assertEqual(len(candidates), 2)
        self.assertTrue(renew(first))
        settle(self.author, second, 2, "paid")
        for old in candidates:
            self.assertFalse(_expire(old, self.author))
        self.assert_balance(88, [-2])

    def test_refund_failure_keeps_hold_for_retry_and_late_result_cannot_charge(self):
        hold = reserve(self.author, 30, "prompt_fill")
        self.expire(hold)
        with patch.object(User, "settle_credits", side_effect=DatabaseError), self.assertRaises(DatabaseError):
            recover_expired()
        self.assert_balance(70)
        self.assertEqual(recover_expired(), (1, 30))
        with self.assertRaises(ReservationClosed):
            settle(self.author, hold, 5, "late")
        self.assertEqual(recover_expired(), (0, 0))
        self.assert_balance(100)

    def test_page_recovery_is_scoped_to_signed_in_user_and_only_expired_rows(self):
        mine = reserve(self.author, 12, "prompt_fill")
        theirs = reserve(self.other, 13, "recap")
        reserve(self.author, 4, "recap")
        self.expire(mine, theirs)
        self.client.force_login(self.author)
        response = self.client.get(reverse("books:my_books"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.user.credits, 96)
        self.assert_balance(96)
        self.assertEqual(expired().get().pk, theirs.pk)
        self.other.refresh_from_db()
        self.assertEqual(self.other.credits, 37)

    def test_command_counts_both_queues_dry_run_and_repeat(self):
        first = reserve(self.author, 10, "prompt_fill")
        second = reserve(self.author, 5, "recap")
        self.expire(first, second)
        self.assertTrue(self.author.reserve_credits(12))
        batch = PromptIdeaBatch.objects.create(
            user=self.author, scope="global", resource_id=1, estimated_credits=12,
        )
        PromptIdeaBatch.objects.filter(pk=batch.pk).update(started_at=timezone.now() - timedelta(minutes=20))

        def command(*args):
            out = StringIO()
            call_command("recover_credit_reservations", *args, stdout=out)
            return out.getvalue()

        with self.assertRaises(CommandError):
            command("--limit", "0")
        self.assertIn("3 筆，共 27 點", command("--dry-run"))
        report = StringIO()
        call_command("check_operations", "--json", stdout=report)
        self.assertEqual(json.loads(report.getvalue())["metrics"]["credits_overdue"], 2)
        self.assert_balance(73)
        self.assertIn("2 筆，共 22 點", command("--limit", "1"))
        self.assertIn("1 筆，共 5 點", command())
        self.assertIn("0 筆，共 0 點", command())
        self.assert_balance(100)


class ReservationRaceTests(TransactionTestCase):
    def test_sweeper_and_worker_can_only_close_a_reservation_once(self):
        user = User.objects.create_user(username="sweep-race", credits=100, birth_date="1990-01-01")
        hold = reserve(user, 30, "prompt_fill")
        CreditReservation.objects.filter(pk=hold.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        start = Barrier(2, timeout=10)

        def finish(sweep):
            try:
                author = User.objects.get(pk=user.pk)
                candidate = expired(author).get()
                start.wait()
                if sweep:
                    return _expire(candidate, author)
                try:
                    settle(author, candidate, 7, "補完")
                except ReservationClosed:
                    return False
                return True
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(finish, [False, True])), 1)
        user.refresh_from_db()
        hold.refresh_from_db()
        self.assertIn((hold.status, hold.charged_credits, user.credits), {("settled", 7, 93), ("expired", 0, 100)})
        self.assertEqual(list(user.transactions.values_list("delta", flat=True)), [-7] if hold.charged_credits else [])
        self.assertEqual(recover_expired(), (0, 0))
