from __future__ import annotations
import re
import os
from collections import Counter
from html.parser import HTMLParser
from comparison_acceptance import acceptance_issues

from affiliate_config import AMAZON_TRACKING_ID
from category_metadata import get_category

# Machine QA runs mechanical/structural checks against the RENDERED HTML plus the
# payload/evidence pair that produced it. It is intentionally separate from
# review_gate.py's content-integrity checks (which run first, before this QA pass).

LEAD_MIN = 180
SUMMARY_MIN = 130
HOW_TO_CHOOSE_MIN = 190
H3_LEN_RANGE = (6, 45)
NEAR_DUPLICATE_CONTAINMENT_THRESHOLD = 0.9
REPEATED_SENTENCE_MIN_LEN = 10

# Fixed, internal-ops, or template-filler phrases that must never appear in public copy.
# This list intentionally overlaps review_gate's jargon terms (defense in depth) and
# adds the literal boilerplate sentence fragments the old Python template used to
# stamp into every product card, so a regression back to fixed-template prose is caught.
BANNED_PHRASES = (
    '実在を確認', 'ストアを表示', 'identity', 'verified', 'fail-closed', 'fail closed',
    'discovery', 'retrieval', 'pipeline', 'evidence', 'legacy_asset', 'human_confirmation',
    'writer_status', 'qa_status', 'GROW-', 'observed_price', '観測価格',
    '価格は変動するため、最新の販売条件と仕様はリンク先で確認してください',
)

# Matches an explicit yen amount; must NOT match spec/unit tokens like "4000Pa",
# "1.0L", "1000W", "0.5kg" since those carry no currency symbol or 円 suffix.
FIXED_PRICE_PATTERN = re.compile(r'(?:[¥￥]\s*[0-9][0-9,]*|[0-9][0-9,]*\s*円)')

_TAG_PATTERN = re.compile(r'<[^>]+>')
_MAIN_PATTERN = re.compile(r'<main[^>]*>(.*?)</main>', re.S)


def strip_tags(html_fragment: str) -> str:
    return _TAG_PATTERN.sub('', html_fragment)


def main_text_length(html: str) -> int:
    match = _MAIN_PATTERN.search(html)
    if not match:
        return 0
    # Affiliate disclosure is fixed page chrome, not Writer-authored content.
    content = re.sub(r'<p class="affiliate-disclosure">.*?</p>', '', match.group(1), flags=re.S)
    return len(strip_tags(content))


def check_range(value: int, bounds: tuple[int, int]) -> bool:
    lo, hi = bounds
    return lo <= value <= hi


def find_banned_phrases(text: str) -> list[str]:
    lowered = text.lower()
    return [p for p in BANNED_PHRASES if p.lower() in lowered]


def find_fixed_prices(html: str) -> list[str]:
    visible = re.sub(r'<script\b.*?</script>|<style\b.*?</style>', ' ', html, flags=re.S | re.I)
    return FIXED_PRICE_PATTERN.findall(visible)


def _bigrams(text: str) -> set[str]:
    return {text[i:i + 2] for i in range(len(text) - 1)} if len(text) > 1 else {text}


def containment_similarity(a: str, b: str) -> float:
    ba, bb = _bigrams(a), _bigrams(b)
    if not ba or not bb:
        return 0.0
    inter = len(ba & bb)
    return max(inter / len(ba), inter / len(bb))


def find_near_duplicate_descriptions(descriptions: list[str]) -> list[tuple[int, int, float]]:
    hits = []
    for i in range(len(descriptions)):
        for j in range(i + 1, len(descriptions)):
            score = containment_similarity(descriptions[i], descriptions[j])
            if score >= NEAR_DUPLICATE_CONTAINMENT_THRESHOLD:
                hits.append((i, j, score))
    return hits


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r'(?<=。)', text) if s.strip()]


def find_repeated_sentences(descriptions: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    repeated = []
    for desc in descriptions:
        for sentence in _sentences(desc):
            s = sentence.strip()
            if len(s) < REPEATED_SENTENCE_MIN_LEN:
                continue
            seen[s] = seen.get(s, 0) + 1
    for s, count in seen.items():
        if count > 1:
            repeated.append(s)
    return repeated


def find_shared_openings_endings(descriptions: list[str], prefix_len: int = 12, suffix_len: int = 12):
    openings: dict[str, list[int]] = {}
    endings: dict[str, list[int]] = {}
    for idx, desc in enumerate(descriptions):
        openings.setdefault(desc[:prefix_len], []).append(idx)
        endings.setdefault(desc[-suffix_len:], []).append(idx)
    dup_openings = {k: v for k, v in openings.items() if len(v) > 1}
    dup_endings = {k: v for k, v in endings.items() if len(v) > 1}
    return dup_openings, dup_endings


# The same criterion set drives both the verdict and actionable Writer feedback.
QA_REQUIRED_FLAGS = (
    'semantic_acceptance_pass', 'lead_in_range', 'general_product_free_pass', 'h3_len_pass',
    'banned_phrase_pass', 'description_uniqueness_pass', 'no_repeated_sentences_pass',
    'nav_footer_pass', 'category_pass', 'canonical_pass', 'asin_pass', 'affiliate_pass',
    'image_identity_pass', 'fixed_price_pass',
)
QA_DIAGNOSTIC_FLAGS = frozenset((
    'summary_in_range', 'how_to_choose_in_range', 'distinct_openings_endings_pass',
    'lead_brand_free_pass', 'summary_brand_free_pass', 'conclusion_brand_free_pass',
))

class _CardLinkReader(HTMLParser):
    def __init__(self):
        super().__init__()
        self._divs = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'div':
            if 'item-card' in (attrs.get('class') or '').split():
                self._divs.append((attrs.get('data-asin'), attrs.get('data-product-id')))
            else:
                self._divs.append(self._divs[-1] if self._divs else None)
        elif tag == 'a' and self._divs and self._divs[-1] is not None:
            if 'link-button' in (attrs.get('class') or '').split():
                self.links.append((*self._divs[-1], attrs.get('href')))

    def handle_endtag(self, tag):
        if tag == 'div' and self._divs:
            self._divs.pop()


def _shop_search_identity(href):
    """Decode the actual nested destination independently of renderer."""
    from urllib.parse import urlsplit, parse_qs, unquote
    try:
        outer = urlsplit(href)
        if outer.scheme != 'https' or outer.fragment:
            return None
        args = parse_qs(outer.query, strict_parsing=True, keep_blank_values=True)
        if (outer.netloc == 'hb.afl.rakuten.co.jp'
                and outer.path == '/hgc/47664979.04b12aff.4766497a.9509b1ad/'
                and set(args) == {'pc'} and len(args['pc']) == 1):
            inner = urlsplit(args['pc'][0])
            prefix = '/search/mall/'
            if (inner.scheme == 'https' and inner.netloc == 'search.rakuten.co.jp'
                    and inner.path.startswith(prefix) and inner.path.endswith('/')
                    and not inner.query and not inner.fragment):
                return ('rakuten', unquote(inner.path[len(prefix):-1]))
        elif (outer.netloc == 'ck.jp.ap.valuecommerce.com' and outer.path == '/servlet/referral'
                and set(args) == {'sid', 'pid', 'vc_url'} and args['sid'] == ['2770133']
                and args['pid'] == ['891600365'] and len(args['vc_url']) == 1):
            inner = urlsplit(args['vc_url'][0])
            if (inner.scheme == 'https' and inner.netloc == 'shopping.yahoo.co.jp'
                    and inner.path == '/search' and not inner.fragment):
                query = parse_qs(inner.query, strict_parsing=True, keep_blank_values=True)
                if set(query) == {'p'} and len(query['p']) == 1:
                    return ('yahoo', query['p'][0])
    except (TypeError, ValueError, AttributeError):
        return None
    return None


def product_card_links_match(html, payload, evidence):
    # Decode the actual card destinations against approved identity, not the
    # link generator's own output: a generator bug must fail this QA check.
    from affiliate_config import amazon_url
    by_ref = {row['ref']: row for row in evidence['products']}
    expected, allowed = [], {}
    for article_product in payload['products']:
        evidence_product = by_ref.get(article_product['ref'])
        if evidence_product is None:
            return False
        asin = evidence_product['asin']
        product_id = evidence_product['product_id']
        title = ' '.join(article_product['h3'].split())
        if not title:
            return False
        allowed[(asin, product_id)] = amazon_url(asin)
        expected.extend((asin, product_id, store, value) for store, value in (
            ('amazon', amazon_url(asin)), ('rakuten', title), ('yahoo', title)))
    reader = _CardLinkReader()
    reader.feed(html)
    reader.close()
    actual = []
    for asin, product_id, href in reader.links:
        if (asin, product_id) not in allowed:
            return False
        if href == allowed[(asin, product_id)]:
            identity = ('amazon', href)
        else:
            identity = _shop_search_identity(href)
        if identity is None:
            return False
        actual.append((asin, product_id, *identity))
    return len(expected) == 18 and Counter(actual) == Counter(expected)


def run_qa(html: str, payload: dict, evidence: dict, *, acceptance: dict | None = None, require_semantic_acceptance: bool = True, image_audit: dict | None = None, require_product_image_audit: bool | None = None) -> dict:
    issues = acceptance_issues(payload, evidence, acceptance) if require_semantic_acceptance else []
    results: dict = {'semantic_acceptance_pass': not issues, 'semantic_acceptance_issues': issues}

    results['lead_len'] = len(payload['lead'])
    results['lead_in_range'] = results['lead_len'] >= LEAD_MIN
    # Reject exact, identifiable brand names in the introduction; generic product
    # class words (e.g. electronic writing tablet) are allowed.
    brands = {str(p.get('brand') or '').strip() for p in evidence.get('products', [])}
    brands = {b for b in brands if len(b) >= 3 and b not in {'ノーブランド', 'Generic', 'ブランドなし'}}
    results['lead_brand_hits'] = sorted(b for b in brands if b.casefold() in payload['lead'].casefold())
    results['lead_brand_free_pass'] = not results['lead_brand_hits']
    results['summary_brand_hits'] = sorted(b for b in brands if b.casefold() in payload['summary'].casefold())
    results['summary_brand_free_pass'] = not results['summary_brand_hits']
    results['conclusion_brand_hits'] = sorted(b for b in brands if b.casefold() in payload['conclusion'].casefold())
    results['conclusion_brand_free_pass'] = not results['conclusion_brand_hits']
    # Product-specific names, brand mentions and references belong only inside
    # product cassettes. General topic/ingredient names remain valid prose.
    general_parts = [payload['h1'], payload['lead'], payload['summary'],
                     payload['how_to_choose'], payload['conclusion']]
    general_parts += [group['title'] for group in payload['comparison_groups']]
    general_parts += [group['angle'] for group in payload['comparison_groups']]
    forbidden = {str(p.get('brand') or '').strip() for p in evidence['products']}
    forbidden = {name for name in forbidden if len(name) >= 3 and name not in
                 {'ノーブランド', 'Generic', 'ブランドなし'}}
    forbidden.update(str(p.get('amazon_title') or '').strip() for p in evidence['products'])
    forbidden = {name for name in forbidden if len(name) >= 3}
    results['general_product_mentions'] = sorted(
        name for name in forbidden if any(name.casefold() in part.casefold() for part in general_parts))
    # Catch indirect links back to the selected products even when no exact
    # brand or item title appears outside the product cassette.
    reference_pattern = re.compile(
        r'(?:上記|以下|前述|先ほど|本記事|この記事)[^。\n]{0,18}(?:紹介(?:した|する)?商品|掲載(?:した|する)?商品|商品(?:一覧|カード))'
        r'|(?:紹介(?:した|する)?商品|掲載(?:した|する)?商品)[^。\n]{0,18}(?:から選|をご覧|をチェック|へ|はこちら)')
    results['general_product_references'] = [m.group(0) for part in general_parts
                                             for m in reference_pattern.finditer(part)]
    results['general_product_free_pass'] = (not results['general_product_mentions']
                                            and not results['general_product_references'])
    results['summary_len'] = len(payload['summary'])
    results['summary_in_range'] = results['summary_len'] >= SUMMARY_MIN
    results['how_to_choose_len'] = len(payload['how_to_choose'])
    results['how_to_choose_in_range'] = results['how_to_choose_len'] >= HOW_TO_CHOOSE_MIN  # Diagnostic only; no publication gate.
    results['main_len'] = main_text_length(html)

    descriptions = [p['description'] for p in payload['products']]
    desc_lens = [len(d) for d in descriptions]
    results['description_lens'] = desc_lens
    # Measured for monitoring only: no per-product length gate or forced padding.

    h3_lens = [len(p['h3']) for p in payload['products']]
    results['h3_lens'] = h3_lens
    results['h3_len_pass'] = all(check_range(n, H3_LEN_RANGE) for n in h3_lens)

    banned_hits = {}
    all_prose = [payload['h1'], payload['lead'], payload['summary'], payload['how_to_choose'], payload['conclusion']]
    all_prose += [group['title'] for group in payload['comparison_groups']]
    all_prose += [group['angle'] for group in payload['comparison_groups']]
    all_prose += descriptions + [p['h3'] for p in payload['products']]
    for text in all_prose:
        hits = find_banned_phrases(text)
        if hits:
            banned_hits[text[:30]] = hits
    results['banned_phrase_hits'] = banned_hits
    results['banned_phrase_pass'] = not banned_hits

    near_dupes = find_near_duplicate_descriptions(descriptions)
    results['near_duplicate_descriptions'] = near_dupes
    results['description_uniqueness_pass'] = not near_dupes

    repeated = find_repeated_sentences(descriptions)
    results['repeated_sentences'] = repeated
    results['no_repeated_sentences_pass'] = not repeated

    dup_open, dup_end = find_shared_openings_endings(descriptions)
    results['duplicate_openings'] = dup_open
    results['duplicate_endings'] = dup_end
    results['distinct_openings_endings_pass'] = not dup_open and not dup_end

    category = get_category(evidence['category'])
    results['category_pass'] = (
        f'data-category="{category.slug}"' in html
        and f'href="{category.article_path}">{category.label}</a>' in html
    )
    results['nav_footer_pass'] = 'site-header' in html and '>Top<' in html and '<footer>' in html and 'All rights reserved' in html

    canonical_count = html.count(f'href="{evidence["canonical_url"]}"')
    results['canonical_count'] = canonical_count
    results['canonical_pass'] = canonical_count >= 1

    asins = re.findall(r'data-asin="([^"]+)"', html)
    results['asin_count'] = len(asins)
    results['asin_unique_count'] = len(set(asins))
    evidence_asins = {p['asin'] for p in evidence['products']}
    results['asin_pass'] = len(asins) == 6 and set(asins) == evidence_asins

    amazon_tag = AMAZON_TRACKING_ID
    amazon_link_count = len(re.findall(rf'amazon\.co\.jp/dp/[A-Z0-9]+\?tag={re.escape(amazon_tag)}', html))
    rakuten_link_count = html.count('>楽天</a>')
    yahoo_link_count = html.count('>Yahoo</a>')
    results['affiliate_counts'] = {
        'amazon': amazon_link_count, 'rakuten': rakuten_link_count, 'yahoo': yahoo_link_count,
    }
    results['affiliate_pass'] = (amazon_link_count == 6 and rakuten_link_count == 6 and yahoo_link_count == 6
                                 and product_card_links_match(html, payload, evidence))

    missing_images = [p['image_url'] for p in evidence['products'] if f'src="{p["image_url"]}"' not in html]
    results['missing_product_images'] = missing_images
    results['image_identity_pass'] = not missing_images and evidence['eyecatch_image'] in html

    fixed_prices = find_fixed_prices(html)
    results['fixed_price_hits'] = fixed_prices
    results['fixed_price_pass'] = not fixed_prices

    require_image_audit = (os.environ.get('SELLEMY_REQUIRE_PRODUCT_IMAGE_AUDIT') == '1'
                           if require_product_image_audit is None else require_product_image_audit)
    if require_image_audit or image_audit is not None:
        results['product_image_audit_pass'] = (image_audit or {}).get('status') == 'PASS'
        if image_audit is not None:
            results['product_image_audit'] = image_audit
    criteria = QA_REQUIRED_FLAGS + (('product_image_audit_pass',) if require_image_audit else ())
    results['overall_pass'] = all(results.get(key) is True for key in criteria)
    return results
