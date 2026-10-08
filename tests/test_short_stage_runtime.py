import hashlib, tempfile, unittest
from pathlib import Path
from short_stage_runtime import run_stage,mark_render

class ShortStageTests(unittest.TestCase):
    def test_exact_asset_and_independent_qa(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            def author(x):return {'hook':'product'}, {'provider':'codex','surface':'creative'}
            def qa(x):return ({'pass':True,'exact_asset_sha256':x['exact_asset_sha256'],
                **{k:True for k in ('hook_pass','pacing_pass','audio_pass','visual_editorial_pass','rights_pass','publish_suitability_pass')}}, {'surface':'qa'})
            state=run_stage('creative_authoring','short_a',{'source_evidence':'verified','featured_product':'a'}, data_root=root,author=author)
            self.assertEqual(state['stage'],'render_required')
            video=root/'exact.mp4';video.write_bytes(b'\x00\x00\x00\x18ftypisom'+b'0'*100)
            mark_render('short_a',video,data_root=root)
            digest=hashlib.sha256(video.read_bytes()).hexdigest()
            state=run_stage('independent_creative_qa','short_a',{'asset_path':str(video),'asset_sha256':digest,'perceptual_review_evidence':'independent playback evidence'},data_root=root,reviewer=qa)
            self.assertEqual(state['stage'],'ceo_review')
            self.assertEqual(state['asset_sha256'],digest)
    def test_reject_wrong_hash_and_no_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            run_stage('creative_authoring','short_a',{'source_evidence':'a','featured_product':'b'}, data_root=root,author=lambda x: ({'hook':'x'},{}))
            video=root/'asset.mp4';video.write_bytes(b'\x00\x00\x00\x18ftypisom'+b'0'*100)
            mark_render('short_a',video,data_root=root)
            with self.assertRaisesRegex(ValueError,'SHA mismatch'):
                run_stage('independent_creative_qa','short_a',{'asset_path':str(video),'asset_sha256':'0'*64,'perceptual_review_evidence':'x'},data_root=root)
            with self.assertRaisesRegex(ValueError,'perceptual'):
                run_stage('independent_creative_qa','short_a',{'asset_path':str(video),'asset_sha256':hashlib.sha256(video.read_bytes()).hexdigest()},data_root=root)
