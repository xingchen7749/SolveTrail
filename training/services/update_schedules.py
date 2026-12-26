"""Dispatch site-wide account and public calendar updates on Shanghai time."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction

from training.contests import calendar_sources
from training.models import PlatformAccount, UpdateSchedule
from training.platforms import InputError
from training.services import sync

SHANGHAI = ZoneInfo("Asia/Shanghai")


def slots(times, now):
    local = now.astimezone(SHANGHAI)
    today = [datetime.combine(local.date(), time.fromisoformat(value), SHANGHAI) for value in times]
    previous = max((slot for slot in today if slot <= local), default=today[-1] - timedelta(days=1))
    upcoming = min((slot for slot in today if slot > local), default=today[0] + timedelta(days=1))
    return previous, upcoming


def dispatch_accounts():
    started = reused = skipped = 0
    accounts = PlatformAccount.objects.filter(owner__is_active=True).order_by("owner_id", "pk")
    for account in accounts.iterator():
        try:
            _, created = sync.enqueue(account)
        except InputError:
            skipped += 1
        else:
            if created:
                started += 1
            else:
                reused += 1
    return f"入队 {started} 个账号，复用 {reused} 个任务，跳过 {skipped} 个账号。"


def dispatch(schedule, now, slot=None):
    from training.contests.contest_center import CALENDAR, queue_source

    if schedule.kind == UpdateSchedule.Kind.ACCOUNTS:
        schedule.result = dispatch_accounts()
    else:
        count = sum(queue_source(CALENDAR, platform, now, slot=slot, force=slot is None)
                    for platform in calendar_sources.PLATFORMS)
        schedule.result = f"已为 {count} 个日程来源提交或复用任务。"
    schedule.dispatched_at = now
    schedule.trigger = "定时" if slot else "手动"
    schedule.save()


@transaction.atomic
def dispatch_due(kind, now):
    schedule = UpdateSchedule.objects.select_for_update().get(pk=kind)
    if not schedule.enabled or (schedule.next_at and schedule.next_at > now):
        return
    previous, schedule.next_at = slots(schedule.times, now)
    dispatch(schedule, now, slot=previous)
