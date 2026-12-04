"""Purpose section grids must retain card-width for one-card sections."""
from pathlib import Path
import unittest
ROOT=Path(__file__).resolve().parents[1]
class PurposeSingleCardGrid(unittest.TestCase):
    def test_runtime_and_served_css_have_fixed_desktop_columns(self):
        for path in ('pipeline/purpose_feature_runtime.py','css/style.css'):
            css=(ROOT/path).read_text()
            self.assertIn('.feature-article-list{display:grid;grid-template-columns:repeat(3,minmax(0,1fr))',css)
            self.assertIn('@media screen and (max-width:950px){.feature-article-list{grid-template-columns:repeat(2,minmax(0,1fr))}}',css)
            self.assertIn('@media screen and (max-width:700px){.feature-article-list{grid-template-columns:minmax(0,1fr)}}',css)
            self.assertNotIn('grid-template-columns:repeat(auto-fit,minmax(280px,1fr))',css)
if __name__=='__main__': unittest.main()
