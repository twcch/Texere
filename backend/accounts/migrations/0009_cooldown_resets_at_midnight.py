"""回購冷卻改以當地日曆日為界，並把既有的冷卻一起搬過去。

原本是「購買時間 + N×24 小時」，23:59 下單的人要等到隔天 23:59；
改成「購買當天 + N 天的 0 點」之後，同一天買的人一律同一刻解鎖。

既有的 SupportPackPurchaseState.next_eligible_at 是照舊規則算好的快照，
purchase_status 會優先採用它——不一起改的話，這些帳號會一直卡在舊規則。
新值必定不晚於舊值（某日 0 點 ≤ 當日任何時刻），所以沒有人的冷卻會因此變長。

SupportPackPurchase 是不可變的購買紀錄，記的是當時算出來的期間，不在此更動。
"""

from datetime import datetime, time, timedelta

from django.db import migrations, models
from django.utils import timezone


def _midnight_after(moment, interval_days):
    """從 moment 那一「天」起算 interval_days 天後的當地午夜。

    刻意以日曆日為界而不是加 N×24 小時：同一天下單的人一律同時解鎖，
    不會因為晚幾分鐘買就整整多等一天。
    """
    tz = timezone.get_current_timezone()
    day = timezone.localtime(moment, tz).date() + timedelta(days=interval_days)
    return timezone.make_aware(datetime.combine(day, time.min), tz)


def move_to_day_boundary(apps, schema_editor):
    """把既有的「下次可購買時間」從「購買時間 + N 天」改成當地午夜。

    新規則從這一刻起適用於所有人，包含改版前就已經在冷卻中的購買紀錄。
    """
    State = apps.get_model("accounts", "SupportPackPurchaseState")
    rows = State.objects.filter(
        next_eligible_at__isnull=False,
        support_pack__purchase_interval_days__gt=0,
        last_purchased_at__isnull=False,
    ).select_related("support_pack")
    updated = []
    for state in rows:
        moved = _midnight_after(
            state.last_purchased_at, state.support_pack.purchase_interval_days
        )
        if moved != state.next_eligible_at:
            state.next_eligible_at = moved
            updated.append(state)
    State.objects.bulk_update(updated, ["next_eligible_at"])


def back_to_rolling_hours(apps, schema_editor):
    """倒退：把解鎖時間改回「購買時間 + N×24 小時」。"""
    State = apps.get_model("accounts", "SupportPackPurchaseState")
    rows = State.objects.filter(
        next_eligible_at__isnull=False,
        support_pack__purchase_interval_days__gt=0,
        last_purchased_at__isnull=False,
    ).select_related("support_pack")
    updated = []
    for state in rows:
        state.next_eligible_at = state.last_purchased_at + timedelta(
            days=state.support_pack.purchase_interval_days
        )
        updated.append(state)
    State.objects.bulk_update(updated, ["next_eligible_at"])


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0008_invite_codes'),
    ]

    operations = [
        migrations.AlterField(
            model_name='supportpack',
            name='purchase_interval_days',
            field=models.PositiveIntegerField(default=0, help_text='0 表示每個帳號終身只能購買一次；大於 0 時，從上次成功購買的**當天**起算，於第 N 天的 0 點（網站時區）解鎖，而不是購買時間加 N×24 小時。', verbose_name='再次購買間隔（天）'),
        ),
        migrations.RunPython(move_to_day_boundary, back_to_rolling_hours),
    ]
