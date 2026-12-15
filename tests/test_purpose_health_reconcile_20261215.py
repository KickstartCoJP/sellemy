import subprocess,unittest,hashlib,xml.etree.ElementTree as ET,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE="364ec35b1a18afbaa8c6942449fdaf0635a29051"
class HealthReconcileTest(unittest.TestCase):
 def test_qa_bytes(self):
  for p,h in [("themes/health-routine.html","874e7277092f99c49edf1cb596f67fbec49b8fcfeacc850aa1296f6069103856"),("img/themes/health-routine.png","7549769fae349c7a41c70941528eba28f1a2bbae1395d66898cefad1684ffbd7")]:self.assertEqual(hashlib.sha256((ROOT/p).read_bytes()).hexdigest(),h)
 def test_sitemap_main_preserved(self):
  def e(text):
   ns={"s":"http://www.sitemaps.org/schemas/sitemap/0.9"};root=ET.fromstring(text);return {x.find("s:loc",ns).text:ET.tostring(x,encoding="unicode").strip() for x in root.findall("s:url",ns)}
  main=e(subprocess.check_output(["git","show",BASE+":sitemap.xml"],cwd=ROOT).decode());new=e((ROOT/"sitemap.xml").read_text());self.assertEqual(set(new)-set(main),{"https://www.sellemy.jp/themes/health-routine.html"});self.assertEqual({k:new[k] for k in main},main)
 def test_reverse_links_exactly_six(self):
  paths=["body-composition-scales-6-picks","digital-thermometers-6-picks","fitness-smartwatches-6-picks","health-management-blood-pressure-monitors","home-exercise-bikes-6-picks","smart-rings-6-picks"]
  for slug in paths:self.assertEqual((ROOT/"article/gadget"/(slug+".html")).read_text().count("href=\"/themes/health-routine.html\""),1)
  self.assertEqual((ROOT/"themes/index.html").read_text().count("href=\"/themes/health-routine.html\""),1)
 def test_reviewed_relations(self):
  rows=json.loads((ROOT/"config/purpose_relation_seed.json").read_text())["relations"];self.assertEqual(sum(x["feature_id"]=="PH-HEALTH" for x in rows),6);self.assertGreaterEqual(sum(x["feature_id"]=="PH-HEALTH" and x["confidence"]>=0.95 for x in rows),5)
if __name__=="__main__":unittest.main()
