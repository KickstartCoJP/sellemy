"""Contract gate is independent of Sellemy production article generation."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops'))
import change_contract_gate as gate


class ChangeContractGateTests(unittest.TestCase):
    def setUp(self):
        self.contract_path = 'change-contracts/TEST.json'
        self.code_path = 'pipeline/example.py'
        self.test_path = 'tests/test_example.py'
        self.data = {
            'schema': 'kickstart-change-contract/v1',
            'task_id': 'TASK-1',
            'instruction_ref': 'CEO instruction 1',
            'instruction': 'Change one explicit function',
            'implementer': 'implementation role',
            'canonical_refs': ['https://example.com/canonical'],
            'allowed_paths': [self.contract_path, self.code_path, self.test_path],
            'preserved_rules': ['Product QA is unchanged'],
            'acceptance_tests': [self.test_path],
        }
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'tests').mkdir()
        (self.root / self.test_path).write_text('pass\n')
        self.addCleanup(self.tmp.cleanup)

    def validate(self, changes, data=None):
        with patch.object(gate, 'ROOT', self.root), patch.object(gate, 'git', return_value=json.dumps(data or self.data)):
            return gate.validate_contract(set(changes), 'commit')

    def test_approved_exact_paths(self):
        self.assertEqual(self.validate([self.contract_path, self.code_path, self.test_path]), [])

    def test_unauthorized_code_file_rejected(self):
        issues = self.validate([self.contract_path, self.code_path, self.test_path, 'config/qa.json'])
        self.assertTrue(any('out-of-scope' in x for x in issues))

    def test_no_contract_rejected(self):
        self.assertTrue(gate.validate_contract({self.code_path}, 'HEAD'))

    def test_no_test_change_rejected(self):
        self.assertTrue(any('test change' in x for x in self.validate([self.contract_path, self.code_path])))

    def test_wildcard_scope_rejected(self):
        data = {**self.data, 'allowed_paths': [self.contract_path, 'pipeline/*', self.test_path]}
        self.assertTrue(any('exact' in x for x in self.validate([self.contract_path, self.code_path, self.test_path], data)))

    def test_missing_canonical_ref_rejected(self):
        data = {**self.data, 'canonical_refs': []}
        self.assertTrue(any('canonical_refs' in x for x in self.validate([self.contract_path, self.code_path, self.test_path], data)))

    def test_staging_contract_requires_exact_paths(self):
        self.assertEqual(self.validate([self.contract_path, self.code_path, self.test_path]), [])
        issues=self.validate([self.contract_path, self.code_path, self.test_path, 'ops/unauthorized.py'])
        self.assertTrue(any('out-of-scope' in item for item in issues))

    def test_direct_main_development_rejected(self):
        changed = {self.contract_path, self.code_path, self.test_path}
        with patch.object(gate, 'changed_paths', return_value=changed), patch.object(gate, 'is_publication_only', return_value=False):
            self.assertTrue(any('direct development' in x for x in gate.check('old', 'new', destination='refs/heads/main')))

    def test_single_article_publication_remains_allowed(self):
        slug, category = 'sample-article', 'dailygoods'
        changed = gate.publication_paths(slug, category)
        with patch.object(gate, 'git', return_value=gate.PREFIX + slug):
            self.assertTrue(gate.is_publication_only(changed, 'old', 'new'))
        with patch.object(gate, 'changed_paths', return_value=changed), patch.object(gate, 'git', return_value=gate.PREFIX + slug):
            self.assertEqual(gate.check('old', 'new', destination='refs/heads/main'), [])

    def test_verified_publication_pr_is_allowed(self):
        slug, category = 'sample-article', 'dailygoods'
        changed = gate.publication_paths(slug, category)
        with patch.object(gate, 'changed_paths', return_value=changed), patch.object(gate, 'git', return_value=gate.PREFIX + slug):
            self.assertEqual(gate.check('old', 'new', destination='refs/heads/pr'), [])

    def test_verified_purpose_publication_pr_is_allowed(self):
        feature_id, slug = 'PH-GROOMING', 'grooming-routine'
        articles = {f'article/beauty/article-{i}.html' for i in range(6)}
        changed = articles | {f'themes/{slug}.html', 'themes/index.html', 'sitemap.xml', 'data/sellemy.db'}
        def git(*args):
            if args[:2] == ('log', '--format=%s'):
                return gate.PURPOSE_PREFIX + feature_id
            if args == ('show', f'new:themes/{slug}.html'):
                return f'<link rel="canonical" href="https://www.sellemy.jp/themes/{slug}.html">'
            if args == ('show', 'new:sitemap.xml'):
                return f'<loc>https://www.sellemy.jp/themes/{slug}.html</loc>'
            if args == ('show', 'new:themes/index.html'):
                return f'<a href="/themes/{slug}.html">x</a>'
            if len(args) == 2 and args[0] == 'show' and args[1].startswith('new:article/'):
                return f'<a href="/themes/{slug}.html">Purpose</a>'
            raise AssertionError(args)
        with patch.object(gate, 'changed_paths', return_value=changed), patch.object(gate, 'git', side_effect=git):
            self.assertEqual(gate.check('old', 'new', destination='refs/heads/pr'), [])

    def test_purpose_content_seed_updates_are_feature_scoped(self):
        fid, slug = 'PH-MAKEUP', 'enjoy-makeup'
        articles = {f'article/beauty/article-{i}.html' for i in range(6)}
        feature_path='config/purpose_features_seed.json'
        relation_path='config/purpose_relation_seed.json'
        paths=articles|{f'themes/{slug}.html','themes/index.html','sitemap.xml','data/sellemy.db',
                        feature_path,relation_path,f'img/themes/{slug}.png',f'data/feature-eyecatch-receipts/{slug}.json'}
        other={'feature_id':'PH-OTHER','slug':'other','lifecycle_status':'published'}
        feature={'feature_id':fid,'slug':slug,'lifecycle_status':'published'}
        relations=[{'feature_id':fid,'slug':f'article-{i}','relation_type':'core'} for i in range(6)]
        old_features=[other];new_features=[other,feature]
        def git(*args):
            if args[:2]==('log','--format=%s'):return gate.PURPOSE_PREFIX+fid
            target=args[1]
            if target.endswith(feature_path):return json.dumps({'features':old_features if target.startswith('old:') else new_features})
            if target.endswith(relation_path):return json.dumps({'relations':[] if target.startswith('old:') else relations})
            if target==f'new:themes/{slug}.html':return f'<link rel="canonical" href="https://www.sellemy.jp/themes/{slug}.html">'
            if target=='new:sitemap.xml':return f'<loc>https://www.sellemy.jp/themes/{slug}.html</loc>'
            return f'<a href="/themes/{slug}.html">link</a>'
        with patch.object(gate,'git',side_effect=git):
            self.assertTrue(gate.is_purpose_publication_only(paths,'old','new'))
            self.assertFalse(gate.is_purpose_publication_only(paths|{'pipeline/code.py'},'old','new'))
            self.assertFalse(gate.is_purpose_publication_only(paths|{'img/themes/other.png'},'old','new'))
            self.assertFalse(gate.is_purpose_publication_only(paths|{'css/style.css'},'old','new'))
            new_features[0]={'feature_id':'PH-OTHER','slug':'changed'}
            self.assertFalse(gate.is_purpose_publication_only(paths,'old','new'))

    def test_purpose_publication_with_unrelated_file_is_rejected(self):
        feature_id, slug = 'PH-GROOMING', 'grooming-routine'
        articles = {f'article/beauty/article-{i}.html' for i in range(6)}
        changed = articles | {f'themes/{slug}.html', 'themes/index.html', 'sitemap.xml', 'data/sellemy.db', 'pipeline/evil.py'}
        with patch.object(gate, 'changed_paths', return_value=changed), patch.object(gate, 'git', return_value=gate.PURPOSE_PREFIX + feature_id):
            self.assertTrue(gate.check('old', 'new', destination='refs/heads/pr'))

    def test_publication_with_extra_code_is_rejected(self):
        changed = gate.publication_paths('sample-article', 'dailygoods') | {self.code_path}
        with patch.object(gate, 'changed_paths', return_value=changed), patch.object(gate, 'git', return_value=gate.PREFIX + 'sample-article'):
            self.assertTrue(gate.check('old', 'new', destination='refs/heads/main'))

    def test_existing_article_update_allows_only_verified_subset(self):
        slug, category = 'sample-article', 'dailygoods'
        changed = {f'article/{category}/{slug}.html',
                   f'data/evidence/{slug}.json', f'data/payloads/{slug}.json',
                   'json/articles.json'}
        registry = [{'slug':slug,'article_id':slug,'category':category,'status':'published'}]
        evidence = {'canonical_url':f'https://www.sellemy.jp/article/{category}/{slug}.html'}
        def git(*args):
            if args[:2] == ('log', '--format=%s'):
                return gate.PREFIX + slug
            if args == ('show','old:json/articles.json'):
                return json.dumps(registry)
            if args == ('show',f'old:data/evidence/{slug}.json'):
                return json.dumps(evidence)
            if args == ('show',f'old:article/{category}/{slug}.html'):
                return '<html>existing</html>'
            raise AssertionError(args)
        with patch.object(gate,'git',side_effect=git):
            self.assertTrue(gate.is_publication_only(changed,'old','new'))
            self.assertFalse(gate.is_publication_only(changed | {'pipeline/publish_payload.py'},'old','new'))

    def test_unpublished_or_renamed_article_update_is_rejected(self):
        slug,category='sample-article','dailygoods'
        changed={f'article/{category}/{slug}.html','json/articles.json'}
        for published,canon in [(False,True),(True,False)]:
            registry=[{'slug':slug,'article_id':slug,'category':category,
                       'status':'published' if published else 'draft'}]
            evidence={'canonical_url':f'https://www.sellemy.jp/article/{category}/{slug}.html' if canon else 'https://wrong.example/'}
            def git(*args):
                if args[:2]==('log','--format=%s'):return gate.PREFIX+slug
                if args==('show','old:json/articles.json'):return json.dumps(registry)
                if args==('show',f'old:data/evidence/{slug}.json'):return json.dumps(evidence)
                if args==('show',f'old:article/{category}/{slug}.html'):return '<html>old</html>'
                raise AssertionError(args)
            with patch.object(gate,'git',side_effect=git):
                self.assertFalse(gate.is_publication_only(changed,'old','new'))

    def test_multiple_publication_commits_not_whitelisted(self):
        changed = gate.publication_paths('sample-article', 'dailygoods')
        with patch.object(gate, 'git', return_value=(gate.PREFIX + 'sample-article\n') * 2):
            self.assertFalse(gate.is_publication_only(changed, 'old', 'new'))


if __name__ == '__main__':
    unittest.main()
