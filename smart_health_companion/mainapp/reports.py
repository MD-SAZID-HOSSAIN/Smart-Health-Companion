"""Writing health reports without making the page wait.

A model can take minutes. The request only records that a report is wanted; a
background thread writes it, and the dashboard asks how it is going. If the server
restarts meanwhile the job is lost, so a report pending too long counts as failed.
"""
import logging
from datetime import timedelta
from functools import partial

from django.utils import timezone

from .ai_service import AIPlan
from .background import run_report_in_background
from .models import Profile

logger = logging.getLogger(__name__)

PENDING, FAILED, READY, NONE = 'pending', 'failed', 'ready', 'none'
# Longer than the three models can take together.
LOST_AFTER = timedelta(minutes=10)


def request_report(profile, profile_data):
    """Queue a report from these answers. A newer request replaces an older one."""
    stamp = timezone.now()
    Profile.objects.filter(pk=profile.pk).update(report_status=PENDING, report_requested_at=stamp)
    run_report_in_background(partial(_write_report, profile.pk, stamp, profile_data))


def report_state(profile):
    """PENDING, FAILED, READY (there is a report to read) or NONE."""
    if profile.report_status == PENDING:
        lost = not profile.report_requested_at or profile.report_requested_at < timezone.now() - LOST_AFTER
        return FAILED if lost else PENDING
    if profile.report_status == FAILED:
        return FAILED
    return READY if profile.weight_loss_plan else NONE


def forget_failure(profile):
    """The user has been told."""
    Profile.objects.filter(pk=profile.pk, report_requested_at=profile.report_requested_at).update(report_status='')


def _write_report(profile_id, stamp, profile_data):
    # Only the newest request may write: newer answers must not be overwritten.
    mine = Profile.objects.filter(pk=profile_id, report_requested_at=stamp)
    if not mine.exists():
        return
    try:
        plan = AIPlan().generate_plan(profile_data)
    except Exception:
        logger.exception("Report generation failed")
        plan = None
    # On failure the report the user already has stays.
    if plan:
        mine.update(weight_loss_plan=plan, report_status='')
    else:
        mine.update(report_status=FAILED)
