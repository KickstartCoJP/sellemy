"""Read public market taxonomy on demand for the ordinary new-topic Planner.

The source is for theme discovery, not item selection or product-claim evidence.
Existing job artifacts are the durable picked flags; this module adds no ledger.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4
from urllib.error import URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from bs4 import BeautifulSoup

ORIGIN = 'https://www.amazon.co.jp'
ROOTS = {'beauty': 'beauty', 'dailygoods': 'kitchen', 'gadget': 'electronics'}
PATH = re.compile(r'/gp/bestsellers/(beauty|kitchen|electronics)(?:/([0-9]{5,14}))?/?')
MAX_BYTES = 1_500_000
CACHE_SECONDS = 4 * 60 * 60


class MarketThemeDiscoveryUnavailable(RuntimeError):
    pass


def _allowed(url):
    parsed = urlsplit(url)
    return (parsed.scheme == 'https' and parsed.netloc == 'www.amazon.co.jp'
            and not parsed.query and not parsed.fragment and PATH.fullmatch(parsed.path))


class _RankingRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed(newurl):
            raise MarketThemeDiscoveryUnavailable('market catalog redirect outside ranking paths')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def parse_categories(body, page_url):
    if not _allowed(page_url):
        raise MarketThemeDiscoveryUnavailable('invalid marketplace ranking page')
    soup = BeautifulSoup(body, 'html.parser')
    title = soup.title.get_text(' ', strip=True) if soup.title else ''
    if '売れ筋ランキング' not in title:
        raise MarketThemeDiscoveryUnavailable('market catalog response is not a ranking page')
    dept = _allowed(page_url).group(1)
    rows = {}
    for a in soup.select("li[class*='zg-browse-item'] a[href]"):
        path = urlsplit(urljoin(page_url, a.get('href', ''))).path
        linked = urlsplit(urljoin(page_url, a.get('href', '')))
        if linked.netloc != 'www.amazon.co.jp' or linked.scheme != 'https':
            continue
        match = PATH.fullmatch(path)
        name = ' '.join(a.stripped_strings).strip()
        if (not match or match.group(1) != dept or not match.group(2)
                or not 2 <= len(name) <= 70 or re.search(r'栄養補助食品|サプリメント|歯のベニア', name)):
            continue
        identifier = 'amazon-bsr:' + match.group(2)
        rows.setdefault(identifier, {'id': identifier, 'theme': name, 'url': ORIGIN + path.rstrip('/')})
    return list(rows.values())


def _market_page(url, now):
    if not _allowed(url):
        raise MarketThemeDiscoveryUnavailable('invalid marketplace ranking URL')
    # Cache only externally observed browse nodes, not jobs or any picked flags.
    root = Path(tempfile.gettempdir()) / f'sellemy-market-rank-v1-{os.getuid()}'
    root.mkdir(mode=0o700, exist_ok=True)
    path = root / (hashlib.sha256(url.encode()).hexdigest() + '.json')
    try:
        cached = json.loads(path.read_text())
        age = (now - datetime.fromisoformat(cached['observed_at'])).total_seconds()
        if 0 <= age < CACHE_SECONDS:
            return cached['nodes'], cached['observed_at']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        with build_opener(_RankingRedirects()).open(url, timeout=8) as response:
            if response.status != 200 or not _allowed(response.url):
                raise MarketThemeDiscoveryUnavailable('marketplace ranking returned no usable page')
            raw = response.read(MAX_BYTES + 1)
    except (URLError, OSError) as exc:
        raise MarketThemeDiscoveryUnavailable(f'marketplace ranking unavailable: {type(exc).__name__}') from exc
    if len(raw) > MAX_BYTES:
        raise MarketThemeDiscoveryUnavailable('marketplace ranking response exceeded size limit')
    nodes = parse_categories(raw, url)
    seen_at = now.isoformat()
    with tempfile.NamedTemporaryFile(mode='w', dir=root, encoding='utf-8', delete=False) as tmp:
        json.dump({'nodes': nodes, 'observed_at': seen_at}, tmp, ensure_ascii=False)
        tmp_path = Path(tmp.name)
    tmp_path.replace(path)
    return nodes, seen_at


def picked_index():
    """Return only adopted theme markers, including landed jobs later discarded."""
    from growth_recovery import all_jobs, read_artifact
    from planning_runtime import theme_dedupe_key
    ids, keys = set(), set()
    path = _pick_log()
    for event in _pick_events(path.read_text() if path.is_file() else ''):
        ids.add(event['market_id'])
        keys.update((event['theme_key'], event['market_theme_key']))
    for job in all_jobs():
        topic = read_artifact(job['slug'], 'topic.json', {}) or {}
        pick = topic.get('market_discovery') or {}
        if pick.get('picked') is True and re.fullmatch(r'amazon-bsr:[0-9]{5,14}', str(pick.get('id', ''))):
            ids.add(pick['id'])
            keys.update(theme_dedupe_key(v) for v in (topic.get('product_theme', ''), pick.get('theme', '')) if v)
    return ids, keys


def discover_market_themes(*, offset=0, exclude_ids=()):
    """Walk live marketplace branches instead of asking for an invented topic."""
    from planning_runtime import ARTICLES, _active_topic_intents, product_theme, theme_dedupe_key
    now = datetime.now(timezone.utc)
    cursor = int(now.timestamp()) // 900 + max(0, offset) * 3
    picked_ids, blocked = picked_index()
    picked_ids.update(exclude_ids)
    published = json.loads(ARTICLES.read_text(encoding='utf-8'))
    active = _active_topic_intents()
    blocked.update(theme_dedupe_key(t) for t in
                   [*(product_theme(row) for row in published),
                    *(row.get('product_theme') or '' for row in active)] if t)

    def lane(item):
        category, department = item
        observed = []
        try:
            root, _ = _market_page(f'{ORIGIN}/gp/bestsellers/{department}', now)
        except MarketThemeDiscoveryUnavailable:
            return [], False
        # Use two independently offset branches without fixing an article topic.
        if not root:
            return [], False
        head = (cursor + sum(map(ord, category))) % len(root)
        success = False
        for parent in (root[head:] + root[:head])[:2]:
            try:
                children, seen_at = _market_page(parent['url'], now)
            except MarketThemeDiscoveryUnavailable:
                continue
            success = True
            children = [x for x in children if x['id'] not in picked_ids
                        and theme_dedupe_key(x['theme']) not in blocked]
            if not children:
                continue
            start = cursor % len(children)
            for child in (children[start:] + children[:start])[:6]:
                observed.append({**child, 'category': category, 'market_parent': parent['theme'],
                                 'observed_at': seen_at})
        return observed, success

    with ThreadPoolExecutor(max_workers=len(ROOTS)) as pool:
        outcomes = list(pool.map(lane, ROOTS.items()))
    if not any(ok for _, ok in outcomes):
        raise MarketThemeDiscoveryUnavailable('no live marketplace branches available for theme discovery')
    unique = {}
    for items, _ in outcomes:
        for row in items:
            unique.setdefault(row['id'], row)
    return list(unique.values())


def _pick_log():
    from growth_recovery import STATE_ROOT
    return STATE_ROOT / 'fresh-topic-attempts.jsonl'


def _pick_events(raw):
    for line in raw.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get('status') == 'PLANNING_PICKED'
                and all(row.get(k) for k in
                        ('pick_id', 'market_id', 'theme_key', 'market_theme_key', 'slug'))):
            yield row


def reserve_pick(candidate):
    """Record the first accepted market topic before handing it to Product."""
    from growth_recovery import NoFreshTheme, utcnow
    from planning_runtime import theme_dedupe_key
    marker = candidate['market_discovery']
    identifier = marker['id']
    key = theme_dedupe_key(candidate['product_theme'])
    market_key = theme_dedupe_key(marker['theme'])
    if (not key or not market_key or not _allowed(marker['url'])
            or identifier != 'amazon-bsr:' + str(_allowed(marker['url']).group(2))):
        raise MarketThemeDiscoveryUnavailable('invalid marketplace topic receipt')
    path = _pick_log()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+', encoding='utf-8') as log:
        fcntl.flock(log.fileno(), fcntl.LOCK_EX)
        log.seek(0)
        for event in _pick_events(log.read()):
            if (event['market_id'] == identifier or event['slug'] == candidate['slug']
                    or {key, market_key} & {event['theme_key'], event['market_theme_key']}):
                raise NoFreshTheme('market topic has already been picked')
        when = utcnow().isoformat()
        receipt = uuid4().hex
        event = {'at': when, 'status': 'PLANNING_PICKED', 'pick_id': receipt,
                 'slug': candidate['slug'], 'product_theme': candidate['product_theme'],
                 'market_id': identifier, 'theme_key': key, 'market_theme_key': market_key,
                 'market_url': marker['url']}
        log.write(json.dumps(event, ensure_ascii=False) + '\n')
        log.flush()
        os.fsync(log.fileno())
    return {**candidate, 'market_discovery': {**marker, 'picked': True,
                                              'picked_at': when, 'pick_id': receipt}}


def require_pick(candidate):
    """Only the matching prior Planner pick may enter the existing creation path."""
    from planning_runtime import theme_dedupe_key
    marker = candidate.get('market_discovery')
    if not marker:
        return
    path = _pick_log()
    events = _pick_events(path.read_text() if path.is_file() else '')
    if not marker.get('picked') or not any(
        (r['pick_id'], r['market_id'], r['slug'], r['theme_key'],
         r['market_theme_key'], r.get('market_url'))
        == (marker.get('pick_id'), marker.get('id'), candidate['slug'],
            theme_dedupe_key(candidate['product_theme']),
            theme_dedupe_key(marker.get('theme', '')), marker.get('url'))
        for r in events
    ):
        raise MarketThemeDiscoveryUnavailable('fresh job requires the matching Planner pick receipt')
