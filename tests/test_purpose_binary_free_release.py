"""Release changes must never carry a stale shared SQLite snapshot."""
from pathlib import Path
import json,sqlite3,sys
import unittest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'pipeline'))
import article_feature_relations as feature
class PurposeBinaryFreeRelease(unittest.TestCase):
 def test_approved_page_and_seeds_preserved_without_shared_db_change(self):
  feature_id='PH-SUMMER-COMFORT';slug='summer-comfort'
  assert (ROOT/'themes'/f'{slug}.html').is_file()
  a=json.loads((ROOT/'config/purpose_features_seed.json').read_text())['features']
  b=json.loads((ROOT/'config/purpose_relation_seed.json').read_text())['relations']
  self.assertEqual(sum(x['feature_id']==feature_id for x in a),1)
  self.assertEqual(sum(x['feature_id']==feature_id for x in b),8)
  self.assertEqual((ROOT/'themes'/f'{slug}.html').read_text().count('class="feature-article-card"'),8)
 def test_reconcile_missing_released_feature_and_do_not_duplicate(self):
  # Copy current canonical DB to memory. The production DB is never mutated here.
  with sqlite3.connect(ROOT/'data/sellemy.db') as src, sqlite3.connect(':memory:') as conn:
   src.backup(conn)
   conn.execute("delete from article_feature_relations where feature_id='PH-SUMMER-COMFORT'")
   conn.execute("delete from features where feature_id='PH-SUMMER-COMFORT'")
   old=conn.execute('select count(*) from features').fetchone()[0]
   added=feature.reconcile_published_feature_seeds(conn,root=ROOT)
   self.assertIn('PH-SUMMER-COMFORT',added)
   self.assertEqual(conn.execute('select count(*) from features').fetchone()[0],old+len(added))
   self.assertEqual(conn.execute("select count(*) from article_feature_relations where feature_id='PH-SUMMER-COMFORT'").fetchone()[0],8)
   self.assertNotIn('PH-SUMMER-COMFORT',feature.reconcile_published_feature_seeds(conn,root=ROOT))
   self.assertEqual(conn.execute('pragma integrity_check').fetchone()[0],'ok')
if __name__=='__main__':unittest.main()
