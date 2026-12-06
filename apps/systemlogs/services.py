import logging
import traceback

from .qr import redact_qr_path

logger = logging.getLogger('mygym.events')


def get_client_ip(request):
    if not request:
        return None
    return request.META.get('REMOTE_ADDR')


def log_event(*, level='INFO', category='SYSTEM', event='event', message='', actor=None, request=None,
              related_model='', related_id='', metadata=None, exc_info=None):
    """Write operational events to both Python logging and the database.

    This function is intentionally defensive: logging must never break the product.
    If the database table is missing during deployment, file logging still works.
    """
    metadata = {
        key: redact_qr_path(value) if isinstance(value, str) else value
        for key, value in (metadata or {}).items()
    }
    message = redact_qr_path(str(message))
    if exc_info:
        if exc_info is True:
            import sys
            exc_info = sys.exc_info()
        metadata.setdefault('exception', redact_qr_path(''.join(traceback.format_exception(*exc_info))))

    log_message = f'[{category}] {event} | {message} | actor={getattr(actor, "username", None)} | related={related_model}:{related_id} | metadata={metadata}'
    log_level = getattr(logging, str(level).upper(), logging.INFO)
    logger.log(log_level, log_message)

    try:
        from .models import SystemLog
        SystemLog.objects.create(
            level=str(level).upper(),
            category=category,
            event=event,
            message=message,
            actor=actor if getattr(actor, 'is_authenticated', False) else None,
            related_model=related_model or '',
            related_id=str(related_id or ''),
            metadata=metadata,
            path=redact_qr_path(request.path) if request else '',
            ip_address=get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', '') if request else '',
        )
    except Exception:
        logger.exception('Failed to persist SystemLog database entry')
