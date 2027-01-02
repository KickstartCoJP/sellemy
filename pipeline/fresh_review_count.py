"""Fresh Growth only: relax review counts without relaxing rated-product quality."""
from __future__ import annotations

from candidate_first import POOL_LIMIT, _rank
from urllib.parse import urlsplit
from datetime import datetime, timezone

POLICY = 'fresh_review_count_v1'
TIERS = (100, 50, 20, 5, 0)


def eligible_rating(row, minimum):
    count, rating = row.get('review_count'), row.get('rating')
    return (type(count) is int and count > 0 and count >= minimum
            and type(rating) in (int, float) and 4.0 <= rating <= 5.0)


def possible_unrated(row):
    count = row.get('review_count')
    return (count is None or type(count) is int and count == 0) and row.get('rating') is None


def official_confirmed(product):
    return any(s.get('verified') is True and s.get('source_type') == 'manufacturer_official'
               and s.get('exact_product_match') is True
               and urlsplit(str(s.get('url') or '')).scheme == 'https'
               and str(s.get('excerpt') or '').strip()
               for s in product.get('sources', []) if isinstance(s, dict))


def has_verified_excerpt_for_recovery(product):
    from comparison_acceptance import has_verified_excerpt
    return has_verified_excerpt(product)


def eligible_prior(product):
    return eligible_rating(product, 0) or (
        type(product.get('review_count')) is int and product['review_count'] == 0
        and possible_unrated(product) and official_confirmed(product))


class FreshReviewPool:
    """Reuse one query snapshot and verified candidates; relax only on shortage."""
    def __init__(self, topic, *, search, verify, verify_unrated, dedupe, exclude=(), prior=None, checkpoint=None, saved=None,
                 require_verified_source=False, recover_unverified_asins=()):
        self.topic = topic
        self.verify = verify
        self.verify_unrated = verify_unrated
        self.dedupe = dedupe
        self.excluded = set(exclude)
        self.require_verified_source = require_verified_source
        self.pool = [p for p in prior or [] if p['asin'] not in self.excluded and self._eligible(p)]
        self.pool = self.dedupe(self.pool)[0][:POOL_LIMIT]
        self.checkpoint=checkpoint
        saved=saved or {}
        self.examined = {p['asin'] for p in self.pool} | self.excluded | set((saved.get('discovery_trace') or {}).get('examined_asins',[]))
        self.raw = {p['asin']:p for p in saved.get('raw_candidates',[]) if p['asin'] not in self.excluded}
        self.trace = saved.get('discovery_trace') or {'method':'candidate_first_v1','review_count_policy':POLICY,
                      'attempts':[], 'review_count_tiers':[]}
        qs = list(dict.fromkeys([topic['product_theme'].strip(), *topic.get('discovery_queries', [])]))[:3]
        self.search = search
        self.queries = qs
        self.done_queries=set(saved.get('done_queries',[]))
        self.searched = len(self.done_queries)==len(self.queries)
        # A bounded repair of old source-interrupted snapshots. The prior
        # optional item fetch could silently mark a rated candidate examined
        # even when no item evidence had been obtained. Never reopen an
        # explicit rejection, an already verified product, or a new snapshot.
        if (self.require_verified_source and len(self.pool) < 6
                and self.trace.get("verification_complete") is False
                and not self.trace.get("source_failure_recheck_v1")
                and recover_unverified_asins):
            verified = {p['asin'] for p in prior or [] if has_verified_excerpt_for_recovery(p)}
            restricted = set((self.trace.get("restricted_items") or {}).keys())
            recheck = (set(recover_unverified_asins) & self.examined & set(self.raw)
                       - self.excluded - verified - restricted)
            recheck = {asin for asin in recheck if eligible_rating(self.raw[asin], 0)}
            if recheck:
                self.examined.difference_update(recheck)
                self.trace["source_failure_recheck_v1"] = {"reopened_asins": sorted(recheck)}
                self._save()

    def _eligible(self, product):
        from comparison_acceptance import has_verified_excerpt
        return eligible_prior(product) and (not self.require_verified_source or has_verified_excerpt(product))

    def supplement_shortage(self):
        # One bounded new search only after the saved raw candidates have been
        # exhausted and fewer than six eligible products remain.
        if len(self.pool) >= 6 or self.trace.get('grouping_shortage_search_attempted'):
            return self.pool
        self.trace['grouping_shortage_search_attempted'] = True
        self.trace['verification_complete'] = False
        self.done_queries.clear()
        self.searched = False
        self._save()
        return self.fill()

    def _save(self):
        self.trace['examined_asins']=sorted(self.examined)
        if self.checkpoint is not None:
            self.checkpoint(self.pool,self.raw,self.done_queries,self.excluded,self.trace)

    def _search(self):
        if self.searched:
            return
        for q in self.queries:
            if q in self.done_queries:
                continue
            rows = self.search({**self.topic,'query':q,'_raw_only':True,
                                '_fresh_review_candidates':True,
                                '_exclude_asins':sorted(self.examined),'_max_products':POOL_LIMIT},
                               cache_only=False)
            observed_at = datetime.now(timezone.utc).isoformat()
            for p in rows:
                if p['asin'] in self.excluded:
                    continue
                if type(p.get('observed_price')) is int and p['observed_price']>0:
                    p={**p,'candidate_price_observed_at':observed_at,'candidate_price_source':'amazon_jp_listing'}
                # Preserve the best actual rated observation, not a missing one.
                if p['asin'] not in self.raw or _rank(p) < _rank(self.raw[p['asin']]):
                    self.raw[p['asin']] = p
            self.trace['attempts'].append({'query':q,'raw_candidate_count':len(rows)})
            self.done_queries.add(q); self._save()
        self.searched = True

    def complete_from_saved_peers(self, failed_asin):
        """One bounded attempt to finish an already verified near-complete pool.

        No new search, no renewed access to the failed item, no lower rating
        tier, no exclusion based on unavailability. Any new source failure
        propagates immediately through the usual provider backoff.
        """
        marker = 'near_complete_item_alternate_v1'
        if (not self.require_verified_source or not self.searched
                or len(self.pool) not in (4, 5) or self.trace.get(marker)
                or failed_asin not in self.raw or failed_asin in self.examined
                or not eligible_rating(self.raw[failed_asin], 100)):
            return None
        need = 6 - len(self.pool)
        choices = [c for c in sorted(self.raw.values(), key=_rank)
                   if c['asin'] != failed_asin and c['asin'] not in self.examined
                   and eligible_rating(c, 100)
                   and len(self.dedupe([*self.pool,c])[0]) == len(self.pool)+1]
        if len(choices) < need:
            return None
        from product_sources import SourceTemporarilyUnavailable, ProductAccessRestricted
        self.trace[marker] = {'pending_asin': failed_asin, 'attempted_asins': [],
                              'verified_asins': [], 'status': 'attempting'}
        self._save()
        entry = self.trace[marker]
        for candidate in choices[:need]:
            asin = candidate['asin']
            if len(self.dedupe([*self.pool,candidate])[0]) != len(self.pool)+1:
                break
            entry['attempted_asins'].append(asin)
            self._save()
            try:
                product = self.verify(candidate, cache_only=False)
            except ProductAccessRestricted as exc:
                if exc.asin != asin:
                    raise
                self.examined.add(asin)
                self.excluded.add(asin)
                self.raw.pop(asin, None)
                self.trace.setdefault('restricted_items', {})[asin] = {
                    'requested_url': exc.request_url, 'observed_url': exc.observed_url,
                    'reason': 'medical_professional_restriction'}
                break
            except SourceTemporarilyUnavailable:
                entry['status'] = 'source_failed'
                self._save()
                raise
            self.examined.add(asin)
            if not product or not self._eligible(product) or len(self.dedupe([*self.pool,product])[0]) != len(self.pool)+1:
                break
            self.pool.append(product)
            entry['verified_asins'].append(asin)
            self._save()
        if len(self.pool) == 6:
            entry['status'] = 'six_verified'
            self.trace['complete'] = self.trace['verification_complete'] = True
            self._save()
            return self.pool
        entry['status'] = 'insufficient'
        self.trace['verification_complete'] = False
        self._save()
        # The original source gap remains unresolved; this is not a verified
        # inventory shortage and must not trigger another search or rejection.
        raise SourceTemporarilyUnavailable(
            'previous exact item source still pending after bounded alternate attempt for ' + failed_asin,
            asin=failed_asin)

    def fill(self):
        if len(self.pool) >= 6 and (self.trace.get('verification_complete') is True or not self.raw):
            self.trace['complete'] = True
            self.trace['verification_complete'] = True
            self._save()
            return self.pool
        self.trace['verification_complete']=False
        self._search()
        for minimum in TIERS:
            before = len(self.pool)
            for candidate in sorted(self.raw.values(), key=_rank):
                if len(self.pool) >= (POOL_LIMIT if minimum == 100 else 6):
                    break
                asin = candidate['asin']
                if asin in self.examined:
                    continue
                rated = eligible_rating(candidate, minimum)
                unrated = minimum == 0 and possible_unrated(candidate)
                if not (rated or unrated):
                    continue
                # Do not mark a candidate examined until its verification completes.
                if len(self.dedupe([*self.pool,candidate])[0]) != len(self.pool)+1:
                    self.examined.add(asin); self._save()
                    continue
                from product_sources import ProductAccessRestricted
                try:
                    product = self.verify(candidate,cache_only=False) if rated else self.verify_unrated(candidate)
                except ProductAccessRestricted as exc:
                    if exc.asin != asin:
                        raise
                    # Positive exact access restriction is not a provider outage.
                    # Persist only this topic's exclusion and original proof.
                    self.examined.add(asin)
                    self.excluded.add(asin)
                    self.raw.pop(asin, None)
                    self.trace.setdefault("restricted_items", {})[asin] = {
                        "requested_url": exc.request_url, "observed_url": exc.observed_url,
                        "reason": "medical_professional_restriction"}
                    self._save()
                    continue
                self.examined.add(asin)
                if product and self._eligible(product) and len(self.dedupe([*self.pool,product])[0]) == len(self.pool)+1:
                    self.pool.append(product)
                self._save()
            self.trace['review_count_tiers'].append({'minimum':minimum,'added':len(self.pool)-before,
                                                    'candidate_count':len(self.pool)})
            if len(self.pool) >= 6:
                break
        self.trace['complete'] = len(self.pool) >= 6
        self.trace['verification_complete']=True
        self._save()
        return self.pool

    def final_grouping_saved_peers(self, asins):
        """One bounded repair from the same saved search, resumable by ASIN.

        Never open a new search, relax ratings, or try a different peer after
        an incomplete mandatory source. A started checkpoint is resumed
        only for its exact unverified choices.
        """
        key = 'grouping_saved_peer_final_pass_v1'
        rejected = set(asins)
        if not self.require_verified_source or not self.searched or not rejected:
            return None
        from product_candidate_registry import is_ng
        entry = self.trace.get(key)
        if entry:
            if entry.get('status') != 'started' or set(entry.get('excluded_asins',[])) != rejected:
                return self.pool if entry.get('status') == 'six_verified' and set(entry.get('excluded_asins',[])) == rejected else None
            chosen = entry.get('chosen_asins') or []
            verified = set(entry.get('verified_asins') or [])
            if not 1 <= len(chosen) <= 2 or not verified.issubset(chosen):
                return None
            if not verified.issubset({p['asin'] for p in self.pool}):
                return None
            if any(asin not in self.raw or asin in self.examined | self.excluded or is_ng(asin)
                   for asin in chosen if asin not in verified):
                return None
            choices = [self.raw[asin] for asin in chosen if asin not in verified]
        else:
            retained = [p for p in self.pool if p['asin'] not in rejected]
            need = max(0, 6 - len(retained))
            if not need or need > 2 or (len(retained) == len(self.pool) and not rejected.issubset(self.excluded)):
                return None
            choices = []
            for candidate in sorted(self.raw.values(), key=_rank):
                if (candidate['asin'] in self.examined | self.excluded | rejected
                        or not eligible_rating(candidate, 0) or is_ng(candidate['asin'])):
                    continue
                if len(self.dedupe([*retained, *choices, candidate])[0]) == len(retained)+len(choices)+1:
                    choices.append(candidate)
                    if len(choices) == need:
                        break
            if len(choices) != need:
                return None
            entry = {'excluded_asins': sorted(rejected), 'chosen_asins': [p['asin'] for p in choices],
                     'verified_asins': [], 'status': 'started'}
            self.trace[key] = entry
            self.pool = retained
            self.examined.update(rejected)
            self.excluded.update(rejected)
            self.trace['verification_complete'] = False
            self._save()
        from product_sources import ProductAccessRestricted
        for candidate in choices:
            asin = candidate['asin']
            try:
                product = self.verify(candidate, cache_only=False)
            except ProductAccessRestricted as exc:
                if exc.asin != asin:
                    raise
                self.examined.add(asin)
                self.excluded.add(asin)
                self.raw.pop(asin, None)
                self.trace.setdefault('restricted_items', {})[asin] = {
                    'requested_url': exc.request_url, 'observed_url': exc.observed_url,
                    'reason': 'medical_professional_restriction'}
                break
            self.examined.add(asin)
            if not product or not self._eligible(product) or len(self.dedupe([*self.pool,product])[0]) != len(self.pool)+1:
                break
            self.pool.append(product)
            entry['verified_asins'].append(asin)
            self._save()
        entry['status'] = 'six_verified' if len(self.pool) >= 6 else 'insufficient'
        self.trace['complete'] = len(self.pool) >= 6
        self.trace['verification_complete'] = True
        self._save()
        return self.pool

    def reject(self, asins):
        self.examined.update(asins)
        self.excluded.update(asins)
        self.pool = [p for p in self.pool if p['asin'] not in asins]
        self.trace['verification_complete']=False
        self._save()
        return self.fill()
