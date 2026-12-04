"""Fresh Growth only: collect distinct products before finalizing editorial groups."""
from datetime import datetime, timezone
import re

POOL_LIMIT = 30
FLAT_ID = 'popular'
# Only explicit, ordinary attributes. No installation, safety, efficacy, or
# performance inference. An unknown attribute does not make an item ineligible.
FACETS = (
    (('handle_detachable', '取っ手を外せるタイプ', r'取っ手(?:が|を)?(?:外せる|取れる)|着脱(?:式|できる)(?:の)?(?:取っ手|ハンドル)|(?<!non-)(?<!non )\bremovable handle|detachable handle'),
     ('fixed_handle', '取っ手が固定されたタイプ', r'固定(?:式)?(?:の)?(?:取っ手|ハンドル)|fixed handle|non.removable handle')),
    (('cordless', 'コードレスで使うタイプ', r'コードレス(?!非対応)|cordless'), ('corded', 'コードで給電するタイプ', r'コード式|AC電源専用|corded(?!less)')),
    (('usb_a', 'USB-Aで接続するタイプ', r'USB[ -]?(?:Type[ -]?)?A\b'), ('usb_c', 'USB-Cで接続するタイプ', r'USB[ -]?(?:Type[ -]?)?C\b')),
    (('foldable', '折りたためるタイプ', r'折りたたみ|折り畳み|foldable'), ('drawer', '引き出し式', r'引き出し式|引出し式|drawer')),
    (('cotton', '綿素材', r'綿\s*100\s*[%％]|100\s*[%％]\s*(?:cotton|綿)'), ('polyester', 'ポリエステル素材', r'ポリエステル\s*100\s*[%％]|100\s*[%％]\s*polyester')),
    (('front_open', '前開きタイプ', r'前開き|front.open'), ('zipper', 'ファスナーで開閉するタイプ', r'ファスナー付き|ファスナー式|zipper closure')),
    (('accessory_included', 'ケース付き', r'ケース(?:付き|付属)|with (?:a )?(?:storage |carrying )?case'), ('lid_included', 'ふた付き', r'(?:ふた|フタ|蓋)(?:付き|付属)|with (?:a )?(?:glass )?lid')),
)

def group_sizes(ids):
    """Old articles keep exactly three pairs; the fallback is only one popular group."""
    if ids == [FLAT_ID]:
        return (6,)
    if len(ids) == 3 and len(set(ids)) == 3:
        return (2, 2, 2)
    raise ValueError('expected three pairs or one popular group of six')

def _rank(p):
    return (-(p.get('review_count') or 0), -(p.get('rating') or 0),
            -(p.get('discovery_score') or 0), p['asin'])

def _verified_lines(product):
    for source in product.get('sources') or []:
        if source.get('verified') is not True or not source.get('url'):
            continue
        for line in str(source.get('excerpt') or '').splitlines():
            line = line.strip()
            if line:
                yield source['url'], line

def _proof(row, pattern):
    for url, line in _verified_lines(row):
        if re.search(pattern,line,re.I) and not re.search(r'非対応|対応していません|付属しません|別売|does not|not included|sold separately|compatible with',line,re.I):
            return {'source_url':url, 'quote':line}

def shortlist(pool):
    """Exact selection and grouping from one discovery pool, no slot-filling searches."""
    rows = sorted(pool, key=_rank)
    if len(rows) < 6:
        raise ValueError('fewer than six distinct eligible products')
    standard = rows[:2]
    rest = rows[2:]
    for left, right in FACETS:
        lm={p['asin']: proof for p in rest if (proof:=_proof(p,left[2]))}
        rm={p['asin']: proof for p in rest if (proof:=_proof(p,right[2]))}
        # A product that demonstrably fits both can't establish the distinction.
        lrows=[p for p in rest if p['asin'] in lm and p['asin'] not in rm]
        rrows=[p for p in rest if p['asin'] in rm and p['asin'] not in lm]
        if len(lrows)>=2 and len(rrows)>=2:
            return ('features', [(FLAT_ID,'人気・定番',standard,{}),
                    (left[0],left[1],lrows[:2],lm),(right[0],right[1],rrows[:2],rm)])
    # Compare only same-source same-day live observations, no cache or unit price.
    comparable={}
    for p in rest:
        price=p.get('observed_price')
        day=str(p.get('candidate_price_observed_at') or '')[:10]
        if type(price) is int and price>0 and day and p.get('candidate_price_source')=='amazon_jp_listing':
            comparable.setdefault(day,[]).append(p)
    for day, pool in sorted(comparable.items(),reverse=True):
        priced=sorted(pool,key=lambda p:(p['observed_price'],_rank(p)))
        if len(priced)>=4 and priced[-2]['observed_price'] >= priced[1]['observed_price'] * 1.25:
            proof={p['asin']:{'source':'amazon_jp_listing','observed_at':p['candidate_price_observed_at'],
                             'observed_price':p['observed_price']} for p in priced}
            return ('price',[(FLAT_ID,'人気・定番',standard,{}),
                    ('price_lower','候補の中で価格を抑えたいとき',priced[:2],proof),
                    ('price_higher','候補の中で予算に余裕があるとき',priced[-2:],proof)])
    return ('standard',[(FLAT_ID,'人気・定番の6商品',rows[:6],{})])

def materialize(topic,pool):
    mode,groups=shortlist(pool)
    axes=[]; selected=[]; assignments=[]
    for axis,label,rows,proof in groups:
        axes.append({'id':axis,'label':label,'keywords':[label]})
        entries=[]
        for p in rows:
            anchor=proof.get(p['asin'])
            reason=(anchor.get('quote') if anchor else None) or p['amazon_title']
            entries.append({'asin':p['asin'],'reason':reason,'anchor':anchor})
            selected.append({**p,'discovery_axis_id':axis,'selection_reason':reason})
        assignments.append({'axis_id':axis,'products':entries})
    return ({**topic,'comparison_axes':axes},selected,
            {'method':'candidate_first_v1','grouping_mode':mode,'candidate_count':len(pool),'axes':assignments})

def collect(topic, *, search, verify, dedupe, cache_only, exclude=(), prior=None):
    theme=topic['product_theme'].strip()
    # Query variants broaden wording for this product category, not preselected specs.
    recovery_queries=topic.get('_legacy_product_recovery_queries')
    qs=list(dict.fromkeys(recovery_queries or [theme,*topic.get('discovery_queries',[])]))[:3]
    seen=set(exclude); found=[]; attempts=[]
    for product in prior or []:
        if product['asin'] not in seen and len(found) < POOL_LIMIT:
            found.append(product)
            seen.add(product['asin'])
    for q in qs:
        if len(found)>=POOL_LIMIT:
            break
        started=datetime.now(timezone.utc).isoformat()
        before=len(found)
        for p in search({**topic,'query':q,'_raw_only':True,
                         '_exclude_asins':list(seen),'_max_products':POOL_LIMIT},cache_only=cache_only):
            if p['asin'] in seen:
                continue
            seen.add(p['asin'])
            product=verify(p,cache_only=cache_only)
            if not product:
                continue
            if len(dedupe([*found,product])[0])!=len(found)+1:
                continue
            price=product.get('observed_price')
            if not cache_only and type(price) is int and price>0:
                product={**product,'candidate_price_observed_at':started,'candidate_price_source':'amazon_jp_listing'}
            found.append(product)
            if len(found)>=POOL_LIMIT:
                break
        attempts.append({'query':q,'added':len(found)-before,'candidate_count':len(found)})
        if len(found)>=POOL_LIMIT:
            break
    return found,{'method':'candidate_first_v1','complete':len(found)>=6,'attempts':attempts}

def validate_group_evidence(axes,selection,products):
    ids=[a['id'] for a in axes]
    mode=selection.get('grouping_mode')
    if mode=='standard':
        if ids!=[FLAT_ID]:raise ValueError('standard must contain only the popular group')
        return
    if len(ids)!=3 or ids[0]!=FLAT_ID:
        raise ValueError('grouped mode requires popular and two discovery groups')
    by_asin={p['asin']:p for p in products}
    grouped=selection['axes'][1:]
    if mode=='features':
        pair=next((pair for pair in FACETS if [r[0] for r in pair]==ids[1:]),None)
        if not pair:raise ValueError('unsupported feature comparison')
        for axis,group,facet in zip(axes[1:],grouped,pair):
            if axis['label']!=facet[1]:raise ValueError('feature label changed')
            for entry in group['products']:
                anchor=entry.get('anchor')
                row=by_asin[entry['asin']]
                if not anchor or anchor!=_proof(row,facet[2]):
                    raise ValueError('feature quote is not from the selected product')
        return
    if mode!='price' or ids[1:]!=['price_lower','price_higher']:
        raise ValueError('invalid price grouping')
    prices=[];days=set()
    for group in grouped:
        values=[]
        for entry in group['products']:
            p=by_asin[entry['asin']]
            if p.get('candidate_price_source')!='amazon_jp_listing':
                raise ValueError('price must be from a live matching listing')
            price=p.get('observed_price')
            observed=p.get('candidate_price_observed_at')
            if type(price) is not int or price<=0 or not observed or entry.get('anchor')!={
                'source':'amazon_jp_listing','observed_at':observed,'observed_price':price}:
                raise ValueError('price observation is missing or changed')
            days.add(observed[:10]);values.append(price)
        prices.append(values)
    if len(days)!=1 or min(prices[1])<max(prices[0])*1.25:
        raise ValueError('price observations are not comparable or usefully distinct')
