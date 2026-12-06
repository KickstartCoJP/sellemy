from pathlib import Path
import re
ROOT=Path(__file__).resolve().parents[1]
def test_slipper_copy():
    s=(ROOT/'article/dailygoods/warm-room-slippers-6-picks.html').read_text()
    assert '従来の23.0～23.5cm' not in s and '掲載品はグレーの24.0〜24.5cm' in s
    assert re.findall(r'/dp/([A-Z0-9]{10})',s)==['B09JYY71HW','B09BQ3J197','B0HJ1TG8RH','B0HHMKVDH8','B0HH9R6R5H','B09KNHBBKW']
