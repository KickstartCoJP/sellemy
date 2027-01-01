"""Respect explicit access restrictions on the existing Amazon item HTTP route.

The authenticated browser flow and search route are not changed. Never copy
cookies, change network identity or attempt to solve the challenge.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

# A bounded quiet period is a local protection against repeated requests,
# not a claim about Amazon's restriction duration.
QUIET_SECONDS = 1800
MARKER = 'amazon-item-http-access.json'


def _restriction(response):
    u = urlsplit(str(response.url))
    if u.scheme != 'https' or u.hostname != 'www.amazon.co.jp':
        return None
    status = int(response.status_code)
    if status == 429:
        return 'http_429'
    body = str(response.text)
    if status in (200, 403) and not re.search(r'id=["\']productTitle["\']', body, re.I):
        if ('validatecaptcha' in u.path.lower() or
                re.search(r'validatecaptcha|robot check|captchacharacters|bm-verify|<title>\s*captcha\s*</title>', body, re.I)):
            return 'manual_verification'
    return None


def _retry_after(response, now):
    try:
        value = response.headers.get('Retry-After', '')
        if str(value).isdigit():
            return int(value)
        if value:
            dt = parsedate_to_datetime(value)
            return max(0, int(dt.replace(tzinfo=dt.tzinfo or timezone.utc).timestamp() - now))
    except (AttributeError, ValueError, TypeError, OverflowError):
        pass
    return 0


def _write(path, value):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, prefix=path.name + '.', delete=False) as f:
        json.dump(value, f, sort_keys=True)
        f.write('\n')
        name = f.name
    os.replace(name, path)


def get_item(url, get, *, state_root=None, now=time.time, **kwargs):
    """One ordinary HTTP request; honour an explicit restriction before more.

    Only the supervised production caller shares durable state. Other callers
    are unchanged unless they supply a separate test state root explicitly.
    """
    if state_root is None:
        if os.environ.get('SELLEMY_GROWTH_LOCKED') != '1':
            return get(url, **kwargs)
        state_root = Path(os.environ.get('SELLEMY_GROWTH_RECOVERY_ROOT',
            str(Path.home() / 'Library/Application Support/Sellemy/growth-recovery'))).expanduser()
    root = Path(state_root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / MARKER
    lock_path = root / (MARKER + '.lock')

    def record(response, reason):
        observed = now()
        _write(path, {'reason': reason, 'status_code': int(response.status_code),
            'observed_at': observed, 'retry_not_before': observed + max(QUIET_SECONDS, _retry_after(response, observed))})

    # The normal direct path retains its existing concurrency. Only the
    # first observed restriction and subsequent recovery probe are serialized.
    if not path.exists():
        response = get(url, **kwargs)
        reason = _restriction(response)
        if reason:
            with lock_path.open('a') as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                record(response, reason)
        return response

    with lock_path.open('a') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if not path.exists():
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            return get_item(url, get, state_root=root, now=now, **kwargs)
        try:
            previous = json.loads(path.read_text())
            if not isinstance(previous, dict):
                return None
            if float(previous.get('retry_not_before', 0)) > now():
                return None
        except (ValueError, TypeError, OSError):
            return None  # Don't send requests with unreadable restriction state.
        try:
            response = get(url, **kwargs)
        except Exception:
            observed = now()
            _write(path, {'reason': 'recovery_probe_unavailable', 'observed_at': observed,
                          'retry_not_before': observed + QUIET_SECONDS})
            raise
        reason = _restriction(response)
        if reason:
            record(response, reason)
        else:
            final = urlsplit(str(response.url))
            requested = re.fullmatch(r'/(?:dp|gp/product)/([A-Z0-9]{10})/?', urlsplit(url).path, re.I)
            returned = re.match(r'^/(?:dp|gp/product)/([A-Z0-9]{10})(?:/|$)', final.path, re.I)
            if (requested and returned and requested.group(1).upper() == returned.group(1).upper()
                    and re.search(r'(?<![A-Z0-9])' + re.escape(requested.group(1)) + r'(?![A-Z0-9])', str(response.text), re.I)
                    and int(response.status_code) == 200 and final.scheme == 'https'
                    and final.hostname == 'www.amazon.co.jp'
                    and re.search(r'id=["\']productTitle["\']', str(response.text), re.I)):
                path.unlink(missing_ok=True)
            else:
                record(response, 'recovery_probe_unverified')
        return response
