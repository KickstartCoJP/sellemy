"""Fetch attributable marketplace product text; absence remains absence."""
from html.parser import HTMLParser
import re
import unicodedata
from threading import BoundedSemaphore

import requests


class SourceTemporarilyUnavailable(RuntimeError):
    """Unavailable evidence; an ASIN identifies an item request, not a shared outage."""

    def __init__(self, message, *, asin=None):
        super().__init__(message)
        self.asin = asin if re.fullmatch(r'[A-Z0-9]{10}', asin or '') else None


class ProductAccessRestricted(SourceTemporarilyUnavailable):
    """Exact, positive access restriction; not a transient provider failure."""
    def __init__(self, request_url, observed_url):
        from vm_amazon_session import exact_restricted_item, RESTRICTED_MESSAGE
        if not exact_restricted_item(request_url, observed_url):
            raise ValueError("Unbound item restriction")
        asin = request_url.rstrip("/").rsplit("/", 1)[-1]
        super().__init__(RESTRICTED_MESSAGE + " for " + asin, asin=asin)
        self.request_url = request_url
        self.observed_url = observed_url


class _ItemText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.active = None
        self.depth = 0
        self.parts = []
        self.lines = []
        self.brand_lines = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if self.active is not None:
            self.depth += 1
        elif attributes.get('id') in {'productTitle', 'feature-bullets', 'productDetails_detailBullets_sections1', 'productDetails_techSpec_section_1', 'productOverview_feature_div', 'bylineInfo'}:
            self.active = attributes['id']
            self.depth = 1
        if self.active is not None and tag in {'li', 'tr', 'br'}:
            self.parts.append('\n')

    def handle_data(self, data):
        if self.active is not None:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if self.active is None:
            return
        self.depth -= 1
        if self.depth == 0:
            value = re.sub(r'[ \t]+', ' ', ''.join(self.parts))
            self.lines.extend(x.strip() for x in value.splitlines() if x.strip())
            if self.active in {'productOverview_feature_div', 'bylineInfo'}:
                self.brand_lines.extend(x.strip() for x in value.splitlines() if x.strip())
            self.active = None
            self.parts = []


def _normalized(value):
    return re.sub(r'[^a-z0-9ぁ-んァ-ヶ一-龥]', '', unicodedata.normalize('NFKC', value).lower())


def _manufacturer_excerpt(soup, brand, identity):
    """Keep verbatim product blocks from a page whose identity is already verified."""
    from bs4 import BeautifulSoup

    root = soup.select_one('main') or soup.select_one('article') or soup.body or soup
    content = BeautifulSoup(str(root), 'html.parser')
    for node in content.select('script, style, nav, header, footer, aside, form, noscript'):
        node.decompose()
    unrelated = re.compile(r'おすすめ|関連商品|こちらもチェック|人気商品|you may also like|related products|recommendations', re.I)
    for node in content.select('section, article, div'):
        if node.parent is None:
            continue
        label = ' '.join((node.get('id', ''), ' '.join(node.get('class', []))))
        heading = node.find(re.compile(r'^h[1-6]$'), recursive=False)
        if unrelated.search(label) or (heading and unrelated.search(heading.get_text(' ', strip=True))):
            node.decompose()
    blocks = []
    for node in content.find_all(re.compile(r'^h[1-6]$|^(p|li|dt|dd|tr)$')):
        if node.find_parent(['p', 'li', 'dt', 'dd', 'tr']):
            continue
        value = re.sub(r'\s+', ' ', node.get_text(' ', strip=True)).strip()
        if value and len(value) <= 1000 and value not in blocks:
            blocks.append(value)
    if not blocks:
        blocks = [re.sub(r'\s+', ' ', x).strip() for x in content.stripped_strings]
    # Keep the product heading and its adjacent facts; a model mention need not recur
    # in every specification row. The verified page, not search text, supplies all lines.
    excerpt = '\n'.join(blocks)
    return excerpt[:8000].rsplit('\n', 1)[0] if len(excerpt) > 8000 and '\n' in excerpt[:8000] else excerpt[:8000]


_ITEM_BROWSER_LIMIT = BoundedSemaphore(2)


def _fetch_item_via_browser(url):
    """Fetch in isolated VM visible Chrome without sharing other BU desktops."""
    import json
    import subprocess
    from pathlib import Path
    from vm_amazon_session import validated_failure_receipt, MANUAL_MESSAGE
    script = str(Path(__file__).with_name('vm_amazon_item.py'))
    argv = ['/opt/homebrew/bin/colima', 'ssh', '--',
            '/home/kickstart.guest/.ai-role-playwright/bin/python', script, url]
    with _ITEM_BROWSER_LIMIT:
        try:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=65)
            if result.returncode:
                failure = validated_failure_receipt(result, url)
                if failure and failure["kind"] == "manual_verification":
                    raise SourceTemporarilyUnavailable(MANUAL_MESSAGE)
                if failure and failure["kind"] == "medical_restriction":
                    raise ProductAccessRestricted(url, failure["observed_url"])
                return None
            receipt = json.loads(result.stdout)
            path = Path(receipt.get('html_path') or '')
            allowed = Path('/Users/kickstart/Library/Application Support/Sellemy/tmp')
            if path.parent != allowed or not path.name.startswith('amazon-vm-item-'):
                return None
            try:
                html = path.read_text(encoding='utf-8')
            finally:
                path.unlink(missing_ok=True)
            return {'url': receipt['url'], 'status_code': receipt['status_code'], 'text': html}
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            return None


def fetch_amazon_item_source(asin, listing_title, *, review_status=False, include_image=False, include_price=False):
    """Return only text fetched from the matching HTTPS item page."""
    if not re.fullmatch(r'[A-Z0-9]{10}', asin or ''):
        return None
    url = f'https://www.amazon.co.jp/dp/{asin}'
    try:
        from amazon_http_item_access import get_item
        response = get_item(url, requests.get, timeout=20, headers={'User-Agent': 'Mozilla/5.0'})
        direct = ({'url': response.url, 'status_code': response.status_code, 'text': response.text}
                  if response is not None else None)
    except requests.RequestException:
        direct = None
    valid_url = lambda value: bool(re.match(
        r'^https://www\.amazon\.co\.jp/(?:dp|gp/product)/' + re.escape(asin) + r'(?:[/?#]|$)',
        str(value or ''), re.I))
    if direct is not None and not valid_url(direct['url']):
        from urllib.parse import urlsplit
        from vm_amazon_session import is_medical_url, exact_restricted_item
        if is_medical_url(direct['url']):
            if review_status:
                if exact_restricted_item(url, direct['url']):
                    raise ProductAccessRestricted(url, direct['url'])
                raise SourceTemporarilyUnavailable('mandatory Amazon item redirected to unavailable source for '+asin, asin=asin)
            return None
        redirected = urlsplit(direct['url'])
        # A normal 200 CAPTCHA redirect can be inspected by the same dedicated
        # visible browser, where any remaining challenge must wait for an operator.
        if (direct['status_code'] == 200 and redirected.scheme == 'https'
                and redirected.netloc == 'www.amazon.co.jp'
                and 'validatecaptcha' in redirected.path.lower()):
            direct = None
        else:
            if review_status and (direct['status_code'] in (403,408,429) or direct['status_code']>=500
                    or re.search(r'/ap/(?:signin|cvf)|captcha|validateCaptcha',str(direct['url']),re.I)):
                raise SourceTemporarilyUnavailable('mandatory Amazon item redirected to unavailable source for '+asin, asin=asin)
            return None
    usable = bool(direct and direct['status_code'] == 200 and
                  re.search(r'(?<![A-Z0-9])' + re.escape(asin) + r'(?![A-Z0-9])', direct['text'], re.I) and
                  re.search(r'id=["\']productTitle["\']', direct['text'], re.I))
    if not usable:
        try:
            direct = _fetch_item_via_browser(url)
        except SourceTemporarilyUnavailable:
            if review_status:
                raise
            return None
        except Exception as exc:
            if review_status:
                raise SourceTemporarilyUnavailable('mandatory Amazon item browser unavailable for '+asin, asin=asin) from exc
            return None
    if not direct or direct['status_code'] != 200 or not valid_url(direct['url']):
        if review_status and (not direct or direct.get('status_code') in (403,408,429) or int(direct.get('status_code',0))>=500):
            raise SourceTemporarilyUnavailable('mandatory Amazon review-status source unavailable for '+asin, asin=asin)
        return None
    body = direct['text']
    if review_status and not re.search(r'id=["\']productTitle["\']',body,re.I):
        raise SourceTemporarilyUnavailable('mandatory Amazon item response incomplete for '+asin, asin=asin)
    if not re.search(r'(?<![A-Z0-9])' + re.escape(asin) + r'(?![A-Z0-9])', body, re.I):
        return None
    # Exclude page scripts and CSS from the attribution excerpt, retaining the real item fields.
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(body, 'html.parser')
    identifiers = ('productTitle', 'feature-bullets', 'productDetails_detailBullets_sections1',
                   'productDetails_techSpec_section_1', 'productOverview_feature_div', 'bylineInfo')
    nodes = [soup.find(id=identifier) for identifier in identifiers]
    nodes = [node for node in nodes if node is not None]
    if not nodes or nodes[0].get('id') != 'productTitle':
        return None
    parts = []
    for node in nodes:
        for unwanted in node.select('script, style, noscript'):
            unwanted.decompose()
        parts.append(str(node))
    clean_body = ''.join(parts)
    parser = _ItemText()
    parser.feed(clean_body)
    if not parser.lines:
        return None
    title = parser.lines[0]
    normalized_title = _normalized(title)
    listing = _normalized(listing_title)
    if len(normalized_title) < 8 or not any(normalized_title[i:i+8] in listing for i in range(len(normalized_title) - 7)):
        return None
    excerpt = '\n'.join(parser.lines)[:6000]
    brand = ''
    for index, line in enumerate(parser.brand_lines):
        match = re.search(r'(?:ブランド|Brand)\s*[:：]?\s*(.+)', line, re.I)
        if match:
            brand = match.group(1).strip()
            break
        if re.fullmatch(r'ブランド|Brand', line, re.I) and index + 1 < len(parser.brand_lines):
            brand = parser.brand_lines[index + 1]
            break
        match = re.match(r'(.+?)のストアを表示', line)
        if match:
            brand = match.group(1).strip()
            break
    result = {'url': direct['url'], 'title': title, 'excerpt': excerpt,
              'source_type': 'marketplace_item', 'http_status': direct['status_code'],
              'verified': True, 'brand': brand}
    if include_image:
        node = soup.select_one('#landingImage, #imgBlkFront')
        if node:
            from urllib.parse import urlsplit
            image = node.get('data-old-hires') or node.get('src') or ''
            host = (urlsplit(image).hostname or '').lower()
            if urlsplit(image).scheme == 'https' and (host == 'm.media-amazon.com' or host.endswith('.ssl-images-amazon.com')):
                result['image_url'] = image
    if include_price:
        # Only current, non-struck-through one-time price in the primary buy box.
        price_nodes=soup.select('#corePrice_feature_div .a-price:not(.a-text-price) .a-offscreen, #corePriceDisplay_desktop_feature_div .a-price:not(.a-text-price) .a-offscreen')
        prices=set()
        for node in price_nodes:
            match=re.fullmatch(r'[￥¥]\s*([0-9,]+)(?:\.00)?',node.get_text(strip=True))
            if match:
                price=int(match.group(1).replace(',',''))
                if price>0: prices.add(price)
        if len(prices)==1:
            from datetime import datetime,timezone
            result['observed_price']=prices.pop()
            result['candidate_price_observed_at']=datetime.now(timezone.utc).isoformat()
            result['candidate_price_source']='amazon_jp_listing'
    if review_status:
        # Absence of a search-card count is not proof of zero ratings.
        review_nodes = soup.select('#averageCustomerReviews, #acrCustomerReviewText, #customerReviews, #reviewsMedley')
        review_text = ' '.join(x.get_text(' ', strip=True) for x in review_nodes)
        count_node = soup.select_one('#acrCustomerReviewText')
        count_text = count_node.get_text(' ', strip=True) if count_node else ''
        count_match = re.search(r'([0-9][0-9,]*)\s*(?:個の(?:グローバル)?評価|件の(?:グローバル)?評価|件のレーティング|ratings?)', count_text, re.I)
        if count_match:
            result['observed_review_count'] = int(count_match.group(1).replace(',', ''))
        # Current English Amazon item UI renders its exact product review
        # node as "(7,370)" with aria-label="7,370 Your Review". Do not
        # infer a count from unrelated seller ratings or generic text.
        elif count_node is not None and (compact := re.fullmatch(r'\(([1-9][0-9,]*)\)', count_text)):
            label = re.fullmatch(r'([1-9][0-9,]*)\s+(?:Your Review|ratings?)',
                                 count_node.get('aria-label', ''), re.I)
            if label and label.group(1).replace(',', '') == compact.group(1).replace(',', ''):
                result['observed_review_count'] = int(compact.group(1).replace(',', ''))
        elif re.search(r'評価はまだありません|評価がまだありません|まだ評価されていません|no (?:customer )?ratings|0\s*個の(?:グローバル)?評価',review_text,re.I):
            result['observed_review_count'] = 0
        # A positive star score contradicts a zero-rating observation.
        if re.search(r'5つ星のうち\s*[1-5]|[1-5](?:\.\d+)?\s*out of 5',review_text,re.I):
            result['has_observed_rating'] = True
        elif ('observed_review_count' not in result and not soup.select_one('#averageCustomerReviews')
              and re.search(r'まだカスタマーレビューはありません|カスタマーレビューはまだありません|no customer reviews',review_text,re.I)):
            # The item explicitly has no reviews and no aggregate rating widget.
            result['observed_review_count'] = 0
    return result


def fetch_manufacturer_source(url, product, *, exact_identity=False):
    """Accept a search candidate only when the actual HTTPS page proves product identity."""
    from urllib.parse import urlsplit
    from bs4 import BeautifulSoup

    def site_name(host):
        labels = host.lower().split('.')
        return labels[-3] if len(labels) >= 3 and labels[-2:] in (['co', 'jp'], ['com', 'jp']) else labels[-2] if len(labels) >= 2 else ''

    def allowed(value):
        parts = urlsplit(str(value))
        host = (parts.hostname or '').lower()
        return (parts.scheme == 'https' and host and not host.endswith((
            'amazon.co.jp', 'rakuten.co.jp', 'yahoo.co.jp', 'shopping.yahoo.co.jp',
            'qoo10.jp', 'wowma.jp', 'mercari.com', 'shopify.com', 'myshopify.com', 'stores.jp', 'base.shop',
            'shop-pro.jp', 'makeshop.jp'))
            and not any(x in host for x in ('amazon.', 'rakuten.', 'marketplace')))

    if not allowed(url):
        return None
    try:
        response = requests.get(url, timeout=12, headers={'User-Agent': 'Mozilla/5.0'})
        response.raise_for_status()
    except requests.RequestException as exc:
        status=getattr(getattr(exc,'response',None),'status_code',None)
        if exact_identity and (status is None or status in (403,408,429) or status>=500):
            raise SourceTemporarilyUnavailable('mandatory official source unavailable') from exc
        return None
    if response.status_code != 200 or not allowed(response.url):
        return None
    # Cross-domain redirects cannot prove that the researched official URL is still official.
    if urlsplit(url).hostname.lower() != urlsplit(response.url).hostname.lower():
        return None
    soup = BeautifulSoup(response.text, 'html.parser')
    excerpt_soup = BeautifulSoup(response.text, 'html.parser')
    title = soup.title.get_text(' ', strip=True) if soup.title else ''
    ownership_text = ' '.join(x.get_text(' ', strip=True) for x in soup.select('main, footer'))
    footer_text = ' '.join(x.get_text(' ', strip=True) for x in soup.select('footer'))
    image_text = ' '.join(x.get('alt', '') for x in soup.select('main img'))
    for node in soup(['script', 'style', 'nav', 'footer', 'header']):
        node.decompose()
    lines = [re.sub(r'\s+', ' ', x).strip() for x in soup.stripped_strings]
    lines = [x for x in lines if x and len(x) <= 500]
    body = '\n'.join(lines)
    title = title or (lines[0] if lines else '')
    listing = _normalized(product.get('amazon_title', ''))
    brand = _normalized(product.get('brand', ''))
    normalized = _normalized(body)
    # Require a distinctive product identity and independent manufacturer attribution.
    title_tokens = re.findall(r'[A-Za-z][A-Za-z0-9-]{3,}|[0-9]+[A-Za-z][A-Za-z0-9-]*|[ァ-ヶー]{4,}|[一-龥]{3,}',
                              unicodedata.normalize('NFKC', product.get('amazon_title', '')))
    distinctive = [t for t in title_tokens if len(_normalized(t)) >= 5 and _normalized(t) != brand]
    identity = next((t for t in distinctive if _normalized(t) in normalized), None)
    if brand and brand not in _normalized(body + ' ' + image_text):
        return None
    site = _normalized(site_name(urlsplit(response.url).hostname))
    domain_brand = bool(brand and len(brand) >= 3 and brand in site)
    official_title = bool(brand and brand in _normalized(title) and
                          re.search(r'公式|official', title, re.I))
    # Corporate footers can use legal-name syntax without a labeled field.
    corporate_footer = bool(re.search(r'株式会社|(?:co\.?\s*,?\s*ltd\.?|corporation|inc\.?|合同会社)', footer_text, re.I))
    footer_brand = bool(brand and brand in _normalized(footer_text))
    # Japanese legal names sometimes transliterate a Roman brand (UGREEN -> ユーグリーン).
    romanized_brand = {'ugreen': 'ユーグリーン'}
    footer_brand = footer_brand or bool(brand in romanized_brand and
                                         _normalized(romanized_brand[brand]) in _normalized(footer_text))
    corporate_relation = bool(corporate_footer and footer_brand and official_title)
    if not identity:
        # Short model names need two separate exact product tokens, with stronger ownership proof.
        page_text = unicodedata.normalize('NFKC', body).lower()
        short_tokens = {t.lower() for t in title_tokens if len(_normalized(t)) >= 3
                        and _normalized(t) != brand}
        matches = [t for t in short_tokens if re.search(
            r'(?<![a-z0-9])' + re.escape(t) + r'(?![a-z0-9])', page_text)]
        if not (len(matches) >= 2 and domain_brand and corporate_relation):
            return None
        identity = matches[0]
    attribution = bool(re.search(r'(?:製造販売元|販売元|会社名|製造元|メーカー|manufacturer|brand owner)\s*[:：]\s*[^\s:：]{2,}', ownership_text, re.I))
    if not brand:
        # Without a listing brand, a generic product name on an arbitrary shop is insufficient.
        # A model code plus a named company and its matching domain establishes the association.
        model = next((t for t in title_tokens if re.search(r'[A-Za-z]', t) and re.search(r'\d', t)
                      and len(_normalized(t)) >= 5 and _normalized(t) in normalized), None)
        host_label = urlsplit(response.url).hostname.lower().split('.')[-2]
        company = re.search(r'(?:製造販売元|販売元|会社名|製造元|メーカー|manufacturer|brand owner)\s*[:：]\s*([^\s:：]{2,})', ownership_text, re.I)
        company_text = _normalized(company.group(1)) if company else ''
        if not (model and company and len(host_label) >= 4 and
                _normalized(host_label) in company_text + _normalized(body + ' ' + title)):
            return None
    if brand and not (domain_brand or corporate_relation):
        return None
    if not (domain_brand or corporate_relation or (not brand and attribution)):
        return None
    excerpt = _manufacturer_excerpt(excerpt_soup, brand, identity)
    if not excerpt:
        return None
    result = {'url': response.url, 'title': title, 'excerpt': excerpt,
              'source_type': 'manufacturer_official', 'http_status': 200, 'verified': True}
    if exact_identity:
        # Match exact product, not just brand/category. Keep the older optional
        # manufacturer-evidence behavior unchanged for all existing jobs.
        heading = excerpt_soup.select_one('main h1, article h1, h1')
        if heading is None or not _exact_official_identity(product, heading.get_text(' ', strip=True), excerpt):
            return None
        result['exact_product_match'] = True
    return result

def _exact_official_identity(product, heading, excerpt):
    """Conservative exact-name/code confirmation with annual/variant guards."""
    listing = unicodedata.normalize('NFKC', str(product.get('amazon_title') or ''))
    heading = unicodedata.normalize('NFKC', heading)
    detail = unicodedata.normalize('NFKC', excerpt)
    brand = _normalized(product.get('brand') or '')
    def name(text):
        norm = _normalized(text)
        return norm[len(brand):] if brand and norm.startswith(brand) else norm
    left, right = name(listing), name(heading)
    # The actual product heading must contain the exact code or full name;
    # related-product mentions elsewhere on the page cannot identify it.
    code_pattern = r'(?<![A-Za-z0-9])(?:[A-Za-z]{1,12}[- ]?[0-9][A-Za-z0-9-]{2,}|(?:No\.?|品番|型番)\s*[:：]?\s*[0-9A-Za-z-]{2,}|[0-9]{13})(?![A-Za-z0-9])'
    codes = {_normalized(x) for x in re.findall(code_pattern, listing, re.I)
             if len(_normalized(x)) >= 3}
    code_fields = ' '.join(line for line in detail.splitlines()
                           if re.match(r'^\s*(?:品番|型番|商品番号|JAN(?:コード)?|Model|Product code)\s*[:：]',line,re.I))
    official_codes = {_normalized(x) for x in re.findall(code_pattern, heading+' '+code_fields, re.I)}
    # Explicit labelled fields can have numeric-only codes. Match the entire value.
    official_codes.update(_normalized(x) for x in re.findall(
        r'(?:品番|型番|商品番号|JAN(?:コード)?|Model|Product code)\s*[:：]\s*([0-9A-Za-z-]+)',code_fields,re.I))
    exact_code = bool(codes & official_codes)
    exact_name = len(left) >= 8 and left == right
    if not (exact_code or exact_name):
        return False
    # Year/size/capacity/pack values in the Amazon title must be present on
    # the official product itself. A prior-year item is not the same SKU.
    variants = r'(?<![0-9])(?:20[0-9]{2}(?:年|年度)?|[AB][0-9](?![A-Za-z0-9])|[0-9]+(?:\.[0-9]+)?\s*(?:ml|kg|g|cm|mm|L|冊|個|枚|本|点|セット))(?![A-Za-z0-9])'
    for value in re.findall(variants, listing, re.I):
        token = _normalized(value).removesuffix('年度').removesuffix('年')
        if token not in {_normalized(x).removesuffix('年度').removesuffix('年')
                         for x in re.findall(variants, heading+' '+detail, re.I)}:
            return False
    years = set(re.findall(r'(?<![0-9])20[0-9]{2}(?![0-9])',listing))
    head_years = set(re.findall(r'(?<![0-9])20[0-9]{2}(?![0-9])',heading))
    return not (years and head_years and years != head_years)
