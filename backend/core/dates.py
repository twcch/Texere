"""帳號與付款共同使用的時區規則。"""
from django.utils import timezone


def current_time(at=None):
    """未指定時取現在；naive 時間使用網站時區，aware 時間保留其時區。"""
    at = at or timezone.now()
    if timezone.is_naive(at):
        at = timezone.make_aware(at, timezone.get_current_timezone())
    return at
