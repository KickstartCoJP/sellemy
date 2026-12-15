import subprocess,unittest,hashlib,xml.etree.ElementTree as ET,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE="faaacc144501174d9df12ba95d3cccdc36b6f2cf"
class HealthReconcileTest(unittest.TestCase):
 def test_qa_bytes(self):
  for p,h in [("themes/health-routine.html","762c97ed8ce470941bf24c199727977f4cdab2eced7983306d69b3f934b0eecc"),("img/themes/health-routine.png","7549769fae349c7a41c70941528eba28f1a2bbae1395d66898cefad1684ffbd7")]:self.assertEqual(hashlib.sha256((ROOT/p).read_bytes()).hexdigest(),h)
 def test_sitemap_main_preserved(self):
  def e(text):
   ns={"s":"http://www.sitemaps.org/schemas/sitemap/0.9"};root=ET.fromstring(text);return {x.find("s:loc",ns).text:ET.tostring(x,encoding="unicode").strip() for x in root.findall("s:url",ns)}
  main=e(subprocess.check_output(["git","show",BASE+":sitemap.xml"],cwd=ROOT).decode());new=e((ROOT/"sitemap.xml").read_text());self.assertEqual(set(new)-set(main),{"https://www.sellemy.jp/themes/health-routine.html"});self.assertEqual({k:new[k] for k in main},main)
 def test_sitemap_anchor_and_independent_growth_tail(self):
  import re
  source=subprocess.check_output(["git","show",BASE+":sitemap.xml"],cwd=ROOT).decode()
  actual=(ROOT/"sitemap.xml").read_text()
  loc="https://www.sellemy.jp/themes/health-routine.html"
  feature=re.search(r"  <url>\s*<loc>"+re.escape(loc)+r"</loc>.*?</url>\n",actual,re.S)
  theme=re.search(r"  <url>\s*<loc>https://www\.sellemy\.jp/themes/</loc>.*?</url>\n",source,re.S)
  self.assertIsNotNone(feature);self.assertIsNotNone(theme)
  self.assertEqual(actual,source.replace(theme.group(),theme.group()+feature.group(),1))
  growth="  <url>\n    <loc>https://www.sellemy.jp/article/gadget/future-growth-append.html</loc>\n    <lastmod>2026-12-15</lastmod>\n  </url>\n"
  merged=actual.replace("</urlset>",growth+"</urlset>")
  self.assertEqual(merged.replace(feature.group(),"",1),source.replace("</urlset>",growth+"</urlset>"))
 def test_reverse_links_exactly_six(self):
  paths=["body-composition-scales-6-picks","digital-thermometers-6-picks","fitness-smartwatches-6-picks","health-management-blood-pressure-monitors","home-exercise-bikes-6-picks","smart-rings-6-picks"]
  for slug in paths:self.assertEqual((ROOT/"article/gadget"/(slug+".html")).read_text().count("href=\"/themes/health-routine.html\""),1)
  self.assertEqual((ROOT/"themes/index.html").read_text().count("href=\"/themes/health-routine.html\""),1)
 def test_exact_feature_thumbnails_exist(self):
  from html.parser import HTMLParser
  class Images(HTMLParser):
   def __init__(self):super().__init__();self.src=[]
   def handle_starttag(self,tag,attrs):
    if tag=="img":self.src.extend(value for key,value in attrs if key=="src")
  parser=Images();parser.feed((ROOT/"themes/health-routine.html").read_text())
  local=[x for x in parser.src if x.startswith("/img/")]
  self.assertEqual(len(local),8)
  for ref in local:self.assertTrue((ROOT/ref.lstrip("/")).is_file(),ref)
  self.assertEqual(sum(x.endswith(".webp") for x in local),6)
 def test_reviewed_relations(self):
  rows=json.loads((ROOT/"config/purpose_relation_seed.json").read_text())["relations"];self.assertEqual(sum(x["feature_id"]=="PH-HEALTH" for x in rows),6);self.assertGreaterEqual(sum(x["feature_id"]=="PH-HEALTH" and x["confidence"]>=0.95 for x in rows),5)
if __name__=="__main__":unittest.main()
