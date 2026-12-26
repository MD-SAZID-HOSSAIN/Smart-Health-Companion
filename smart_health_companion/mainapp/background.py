"""Work that must not delay a response, so that its duration tells the visitor nothing."""
import logging
from concurrent.futures import ThreadPoolExecutor

from django.db import connections

logger = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='background')
# Reports take minutes, so they queue apart and never hold back a password reset mail.
_report_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='report')


def run_in_background(task):
    _executor.submit(_run, task)


def run_report_in_background(task):
    _report_executor.submit(_run, task)


def _run(task):
    try:
        task()
    except Exception:
        logger.exception("Background task failed")
    finally:
        connections.close_all()  # only this thread's database connections
