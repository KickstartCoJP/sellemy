"""Fresh Growth only: collect distinct products before finalizing editorial groups."""
from datetime import datetime, timezone
import re

class InvalidGroupingOutput(ValueError):
    """Planner returned a grouping that does not satisfy its output contract."""


POOL_LIMIT = 30
FLAT_ID = 'popular'
# Historical evidence verification only. Never used to choose new axes.
LEGACY_FACETS = (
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

def grouping_lines(row):
    # Listing title is observed product evidence, even when a detail-page
    # excerpt could not be acquired. Keep its identity tied to the ASIN.
    title=str(row.get('amazon_title') or '').strip()
    if title and re.fullmatch(r'[A-Z0-9]{10}',str(row.get('asin') or '')):
        yield 'https://www.amazon.co.jp/dp/'+row['asin'],title
    yield from _verified_lines(row)


def _exact_anchor(row, anchor):
    """A Planner quote must occur in the selected product's observed title or verified source."""
    if not isinstance(anchor,dict):
        return False
    quote, url = anchor.get('quote'), anchor.get('source_url')
    return (isinstance(quote,str) and bool(quote.strip()) and isinstance(url,str)
            and any(url==source and quote.strip() in line for source,line in grouping_lines(row)))


def shortlist(topic, pool):
    """Use the existing Planner after collection; code only resolves IDs and facts."""
    from planning_runtime import plan_candidate_groups
    rows = sorted(pool,key=_rank)
    if len(rows)<6:
        raise ValueError('fewer than six distinct eligible products')
    plan,metadata = plan_candidate_groups(topic,rows)
    if not isinstance(plan,dict):
        raise InvalidGroupingOutput('Planner grouping is not an object')
    mode, chosen = plan.get('mode'),plan.get('groups')
    if mode=='standard' and chosen==[]:
        return mode,[(FLAT_ID,'人気・定番の6商品',rows[:6],{})],metadata
    if mode not in ('features','price') or not isinstance(chosen,list) or len(chosen)!=2:
        raise InvalidGroupingOutput('Planner must return two grounded groups or standard')
    used={p['asin'] for p in rows[:2]}
    ids={FLAT_ID}; labels={'人気・定番'}
    by_asin={p['asin']:p for p in rows[2:]}
    groups=[(FLAT_ID,'人気・定番',rows[:2],{})]
    for group in chosen:
        if not isinstance(group,dict):
            raise InvalidGroupingOutput('Planner returned a non-object group')
        axis,label,entries=group.get('id'),group.get('label'),group.get('products')
        if (not isinstance(axis,str) or not axis.strip() or axis in ids
                or not isinstance(label,str) or not label.strip() or label in labels
                or not isinstance(entries,list) or len(entries)!=2):
            raise InvalidGroupingOutput('Planner returned invalid or duplicate group')
        ids.add(axis); labels.add(label)
        selected=[]; anchors={}
        for entry in entries:
            if not isinstance(entry,dict):
                raise InvalidGroupingOutput('Planner returned a non-object product assignment')
            asin=entry.get('asin')
            if not isinstance(asin,str) or asin not in by_asin or asin in used:
                raise InvalidGroupingOutput('Planner selected a duplicate or uncollected product')
            row=by_asin[asin]
            if mode=='features':
                anchor={k:entry.get(k) for k in ('source_url','quote')}
                if not _exact_anchor(row,anchor):
                    raise InvalidGroupingOutput('Planner feature quote is not from the selected product')
            else:
                anchor={'source':row.get('candidate_price_source'),
                        'observed_at':row.get('candidate_price_observed_at'),
                        'observed_price':row.get('observed_price')}
            used.add(asin); selected.append(row); anchors[asin]=anchor
        groups.append((axis,label,selected,anchors))
    return mode,groups,metadata


def materialize(topic,pool):
    mode,groups,metadata=shortlist(topic,pool)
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
    selection={'method':'candidate_first_v1','grouping_mode':mode,'candidate_count':len(pool),
               'planner_grouping_version':1,'axes':assignments}
    try:
        validate_group_evidence(axes,selection,selected)
    except ValueError as exc:
        raise InvalidGroupingOutput(str(exc)) from exc
    return ({**topic,'comparison_axes':axes,'_grouping_provider_metadata':metadata},selected,selection)

def materialize_replacement(topic, pool, previous, excluded, *, refresh_price=None):
    """Repair only the rejected slots; retain prior axes, order and exact evidence."""
    from copy import deepcopy
    from planning_runtime import plan_candidate_groups
    old_selection=previous.get('selection') or {}
    mode=old_selection.get('grouping_mode')
    axes=previous.get('comparison_axes') or []
    old_groups=old_selection.get('axes') or []
    old_products=previous.get('products') or []
    if mode not in ('features','price','standard') or len(old_products)!=6 or not old_groups:
        raise ValueError('targeted replacement requires an existing accepted grouping')
    rejected=set(excluded)
    by_asin={p['asin']:p for p in pool if p['asin'] not in rejected}
    retained={p['asin']:p for p in old_products if p['asin'] not in rejected}
    by_asin.update(retained)
    if len(retained)==6 or len(by_asin)<6:
        raise ValueError('targeted replacement has no rejected slot or insufficient candidates')
    used=set(retained)
    ranked=sorted((p for p in by_asin.values() if p['asin'] not in used),key=_rank)
    selection=deepcopy(old_selection)
    groups=selection['axes']
    # Fixed popularity group: fill only its rejected positions, preserving the rest.
    for i,entry in enumerate(groups[0]['products']):
        if entry['asin'] in rejected:
            if not ranked:
                raise ValueError('no replacement for fixed popular slot')
            p=ranked.pop(0);used.add(p['asin'])
            groups[0]['products'][i]={'asin':p['asin'],'reason':p['amazon_title'],'anchor':None}
    metadata={}
    if mode!='standard' and any(e['asin'] in rejected for g in groups[1:] for e in g['products']):
        # Planner may choose only replacement products for the existing feature/price groups.
        pinned_groups=[{'id':g['axis_id'],'label':axis['label'],
                        'retained_asins':[e['asin'] for e in g['products'] if e['asin'] not in rejected],
                        'vacancies':sum(e['asin'] in rejected for e in g['products'])}
                       for axis,g in zip(axes[1:],groups[1:])]
        popular=[e['asin'] for e in groups[0]['products']]
        plan,metadata=plan_candidate_groups(topic,list(by_asin.values()),
                    replacement={'mode':mode,'popular_asins':popular,'groups':pinned_groups})
        if not isinstance(plan,dict):
            raise InvalidGroupingOutput('replacement grouping is not an object')
        proposed=plan.get('groups') or []
        if plan.get('mode')!=mode or not isinstance(proposed,list) or len(proposed)!=len(pinned_groups):
            raise InvalidGroupingOutput('replacement changed existing grouping mode')
        for group,axis,new,pinned in zip(groups[1:],axes[1:],proposed,pinned_groups):
            if not isinstance(new,dict):
                raise InvalidGroupingOutput('replacement returned a non-object group')
            entries=new.get('products') or []
            if not isinstance(entries,list) or not all(isinstance(e,dict) for e in entries):
                raise InvalidGroupingOutput('replacement returned invalid product assignments')
            ids=[e.get('asin') for e in entries]
            if (new.get('id')!=axis['id'] or new.get('label')!=axis['label'] or len(entries)!=2
                    or not all(isinstance(a,str) for a in ids) or len(set(ids))!=2 or not set(pinned['retained_asins'])<=set(ids)
                    or not set(ids)<=set(by_asin)):
                raise InvalidGroupingOutput('replacement changed an accepted group or retained product')
            replacements=[e for e in entries if e['asin'] not in pinned['retained_asins']]
            if len(replacements)!=pinned['vacancies'] or any(e['asin'] in used for e in replacements):
                raise InvalidGroupingOutput('replacement reused an accepted or duplicate slot')
            for i,entry in enumerate(group['products']):
                if entry['asin'] not in rejected:
                    continue
                chosen=replacements.pop(0);p=by_asin[chosen['asin']]
                if mode=='features':
                    anchor={k:chosen.get(k) for k in ('source_url','quote')}
                    if not _exact_anchor(p,anchor):
                        raise InvalidGroupingOutput('replacement quote is not from the selected product')
                else:
                    anchor={'source':p.get('candidate_price_source'),
                            'observed_at':p.get('candidate_price_observed_at'),
                            'observed_price':p.get('observed_price')}
                group['products'][i]={'asin':p['asin'],'reason':anchor.get('quote') or p['amazon_title'],'anchor':anchor}
                used.add(p['asin'])
    selected=[]
    for group in groups:
        for entry in group['products']:
            p=by_asin[entry['asin']]
            selected.append(p if p['asin'] in retained else
                            {**p,'discovery_axis_id':group['axis_id'],'selection_reason':entry['reason']})
    if len(selected)!=6 or len({p['asin'] for p in selected})!=6 or not set(retained)<= {p['asin'] for p in selected}:
        raise ValueError('replacement did not retain all accepted products')
    selection['candidate_count']=len(by_asin)
    selection['retained_qa_passed_asins']=sorted(retained)
    if mode=='price':
        grouped_asins={e['asin'] for g in groups[1:] for e in g['products']}
        days={str(p.get('candidate_price_observed_at') or '')[:10]
              for p in selected if p['asin'] in grouped_asins}
        if len(days)!=1 or '' in days or next(iter(days))!=datetime.now(timezone.utc).date().isoformat():
            if refresh_price is None:
                raise ValueError('price refresh required for retained and replacement products')
            updated=[]
            for p in selected:
                if p['asin'] in grouped_asins:
                    fresh=refresh_price(p)
                    if not fresh:
                        raise RuntimeError('product price source unavailable for '+p['asin'])
                    p={**p,**fresh}
                updated.append(p)
            selected=updated
            by_id={p['asin']:p for p in selected}
            for group in groups[1:]:
                for entry in group['products']:
                    p=by_id[entry['asin']]
                    entry['anchor']={'source':p.get('candidate_price_source'),
                                     'observed_at':p.get('candidate_price_observed_at'),
                                     'observed_price':p.get('observed_price')}
    validate_group_evidence(axes,selection,selected)
    return {**topic,'comparison_axes':axes,'_grouping_provider_metadata':metadata},selected,selection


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
        if selection.get('planner_grouping_version')==1:
            if any(a in ('price_lower','price_higher') for a in ids[1:]):
                raise ValueError('price groups cannot masquerade as features')
            for group in grouped:
                for entry in group['products']:
                    if not _exact_anchor(by_asin[entry['asin']],entry.get('anchor')):
                        raise ValueError('Planner feature quote is not from the selected product')
            return
        # Existing stored evidence remains readable under its original contract.
        pair=next((pair for pair in LEGACY_FACETS if [r[0] for r in pair]==ids[1:]),None)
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
