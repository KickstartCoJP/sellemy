import unittest,tempfile,json
from pathlib import Path
from pipeline import affiliate_pipeline as ap
from pipeline import firefox_collectors as fc
from unittest.mock import patch
class AmazonRecovery(unittest.TestCase):
 def test_scoped_current_csv(self):
  with tempfile.TemporaryDirectory() as d:
   p=Path(d)/'amazon-official-2026-12-01-2026-12-04.csv'
   p.write_text('日付,ASIN,発送済み商品,紹介料合計\n12-04-2026,B001,1,65\n')
   digest=ap.sha256(p)
   self.assertEqual(ap.file_period(p),('2026-12-01','2026-12-04'))
   self.assertEqual(ap.amazon_rows(p,digest)[0][-1],'tracking_id_mismatch')
   p.with_suffix('.proof.json').write_text(json.dumps(dict(sha256=digest,tracking_id='sellemy-22',period_start='2026-12-01',period_end='2026-12-04')))
   row=ap.amazon_rows(p,digest)[0];self.assertEqual((row[2],row[10],row[-1]),('2026-12-04',65,'tracking_id_current_exact'))
 def test_route(self):
  with patch('pipeline.amazon_vm_collector.collect',return_value=[Path('test.csv')]) as collect:
   self.assertEqual(fc.collect_amazon('2026-12-01','2026-12-04'),[Path('test.csv')]);collect.assert_called_once()

 def test_direct_script_entry_import(self):
  import subprocess,sys
  root=Path(__file__).resolve().parents[1]
  code="import sys;sys.path.insert(0, 'pipeline');import firefox_collectors as fc;from unittest.mock import patch;from pathlib import Path;with_patch=patch('amazon_vm_collector.collect',return_value=[Path('ok.csv')]);with_patch.start();assert fc.collect_amazon('2026-12-01','2026-12-04')==[Path('ok.csv')]"
  subprocess.run([sys.executable,'-c',code],cwd=root,check=True)
