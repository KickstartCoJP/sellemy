import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from legacy_recovery_batch_release import _scope, _changes, _verify_seal

class LegacyOnlyBatchTest(unittest.TestCase):
    @patch('legacy_recovery_batch_release._inputs')
    def test_selection_is_explicit_unique_bounded_and_pinned(self, inputs):
        cohort={'old-a':{},'old-b':{}}
        for slugs in (['old-a'],['old-a','old-a'],['old-a','fresh-article'],
                      ['old-a','../other'],['old-a']*9):
            with self.subTest(slugs=slugs), self.assertRaises(ValueError):
                _scope(slugs,cohort)
        inputs.assert_not_called()
        self.assertEqual(len(_scope(['old-a','old-b'],cohort)),2)
        self.assertEqual(inputs.call_count,2)

    @patch('legacy_recovery_batch_release.subprocess.check_output')
    def test_porcelain_preserves_leading_worktree_status(self, output):
        output.return_value=' M article/gadget/old-a.html\n?? recheck.json\n'
        self.assertEqual(_changes(),{'article/gadget/old-a.html','recheck.json'})

    def test_manifest_file_and_rows_must_match_reverified_content(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            rows=[{'slug':'old-a'},{'slug':'old-b'}]
            (root/'receipt.json').write_text(json.dumps({'schema':'sellemy-legacy-batch-receipt/v1',
                      'articles': rows,'file_sha256':{'only-a':'hash'}}))
            with patch('legacy_recovery_batch_release.ROOT',root), patch('legacy_recovery_batch_release._file_hash',return_value='hash'):
                _verify_seal('receipt.json',rows,{'only-a'})
                for articles, changed in ((list(reversed(rows)),{'only-a'}),(rows,{'extra'})):
                    with self.assertRaises(ValueError):
                        _verify_seal('receipt.json',articles,changed)

if __name__=='__main__':
    unittest.main()
