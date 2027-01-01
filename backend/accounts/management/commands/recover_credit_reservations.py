"""處理已經失去執行程序的 AI 預扣，包含有獨立防重送收據的構想建議。"""
from django.core.management.base import BaseCommand, CommandError

from accounts.reservations import expired, recover_expired
from books.application.prompt_ideas import expire_idea, expired_ideas


class Command(BaseCommand):
    help = "退回逾時且未結算的 AI 預扣，重複執行不會重複退款。"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100, help="每類最多處理的筆數（1 到 1000）")
        parser.add_argument("--dry-run", action="store_true", help="只統計逾時預扣，不修改資料")

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 1000:
            raise CommandError("--limit 必須介於 1 和 1000。")
        if options["dry_run"]:
            amounts = list(expired().values_list("amount", flat=True)[:limit])
            amounts.extend(expired_ideas().values_list("estimated_credits", flat=True)[:limit])
            self.stdout.write(f"預計退回 {len(amounts)} 筆，共 {sum(amounts)} 點。")
            return
        count, credits = recover_expired(limit=limit)
        for batch in list(expired_ideas().select_related("user")[:limit]):
            if expire_idea(batch.user, batch):
                count += 1
                credits += batch.estimated_credits
        self.stdout.write(f"已退回 {count} 筆，共 {credits} 點。")
