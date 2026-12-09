from __future__ import annotations

import hashlib
import io
from urllib.parse import urlsplit
from PIL import Image

WEBP_QUALITY = 82


def cover_path(slug: str, suffix: str = 'webp') -> str:
    return f'img/{slug}/{slug}.{suffix}'


def cover_display_url(url: str, slug: str) -> str:
    path = urlsplit(url).path
    if path != '/' + cover_path(slug, 'png') or urlsplit(url).netloc not in ('', 'www.sellemy.jp'):
        raise ValueError('unexpected article cover master URL')
    if urlsplit(url).query or urlsplit(url).fragment:
        raise ValueError('unexpected query on article cover')
    return url[:-4] + '.webp'


def cover_card_path(row: dict) -> str:
    slug = str(row['slug'])
    candidate = urlsplit(str(row.get('img') or ''))
    approved = tuple('/' + cover_path(slug, ext) for ext in ('webp', 'png'))
    if candidate.netloc in ('', 'www.sellemy.jp') and candidate.path in approved:
        return candidate.path
    return '/' + cover_path(slug, 'png')


def make_webp(raw: bytes) -> tuple[bytes, dict]:
    with Image.open(io.BytesIO(raw)) as master:
        if master.format != 'PNG' or getattr(master, 'is_animated', False):
            raise ValueError('article cover master must be a still PNG')
        dimensions = master.size
        target = io.BytesIO()
        master.save(target, 'WEBP', quality=WEBP_QUALITY, method=4)
    data = target.getvalue()
    with Image.open(io.BytesIO(data)) as public:
        if public.format != 'WEBP' or public.size != dimensions:
            raise ValueError('invalid public cover derivative')
        public.load()
    return data, {
        'format': 'webp', 'quality': WEBP_QUALITY,
        'master_sha256': hashlib.sha256(raw).hexdigest(),
        'public_sha256': hashlib.sha256(data).hexdigest(),
        'width': dimensions[0], 'height': dimensions[1], 'bytes': len(data),
    }
