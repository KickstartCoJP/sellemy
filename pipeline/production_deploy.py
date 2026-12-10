from __future__ import annotations
import hashlib, html, json, re, subprocess, time, urllib.request
from urllib.parse import urljoin
from datetime import datetime, timezone
from pathlib import Path

class ProductionDeployError(RuntimeError):
    pass

REPO = "KickstartCoJP/sellemy"
BASE = "https://www.sellemy.jp"
STATE_PATH = Path.home()/"Library/Application Support/Sellemy/production-deploy/latest.json"

def _gh(path: str, *, method: str = "GET"):
    cmd = ["gh", "api"]
    if method != "GET":
        cmd += ["--method", method]
    cmd.append(path)
    p = subprocess.run(cmd, text=True, capture_output=True, check=False)
    if p.returncode:
        detail = (p.stderr or p.stdout).strip()[:500]
        raise ProductionDeployError(f"GitHub API failed: {detail}")
    return json.loads(p.stdout) if p.stdout.strip() else {}

def _get(url: str, timeout: int = 20):
    req = urllib.request.Request(url, headers={"User-Agent":"Sellemy-ProductionVerify/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return int(r.status), str(r.geturl()), r.read()

def _get_public_cover(url: str, timeout: int = 20):
    req = urllib.request.Request(url, headers={"User-Agent":"Sellemy-ProductionVerify/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return int(r.status), str(r.geturl()), r.headers.get_content_type(), r.read()


def _verify_webp_cover(slug: str, text: str, og: str, repo_root: Path) -> tuple[int, str]:
    expected_url = f'{BASE}/img/{slug}/{slug}.webp'
    if urljoin(BASE, html.unescape(og)) != expected_url:
        raise ProductionDeployError('OG cover URL differs from the released WebP')
    hero = re.search(r'<div class="item-eyecatch">\s*<img src="([^"]+)"', text)
    if not hero or urljoin(BASE, html.unescape(hero.group(1))) != expected_url:
        raise ProductionDeployError('article hero differs from the released WebP')
    catalog_status, _, catalog_data = _get(f'{BASE}/json/articles.json')
    catalog = json.loads(catalog_data)
    candidates = [row for row in catalog if row.get('slug') == slug]
    if catalog_status != 200 or len(candidates) != 1 or urljoin(BASE, candidates[0].get('img', '')) != expected_url:
        raise ProductionDeployError('catalog cover differs from the released WebP')
    status, final, mime, remote = _get_public_cover(expected_url)
    local = (repo_root / 'img' / slug / f'{slug}.webp').read_bytes()
    if (status != 200 or final != expected_url or mime != 'image/webp'
            or len(remote) < 12 or remote[:4] != b'RIFF' or remote[8:12] != b'WEBP'
            or hashlib.sha256(remote).digest() != hashlib.sha256(local).digest()):
        raise ProductionDeployError('public WebP bytes or MIME type differ from the released asset')
    return status, final


def verify(slug: str, category: str, commit: str, *, timeout_seconds: int = 420, poll_seconds: int = 10, expected_html_sha256: str | None = None) -> dict:
    article = f"{BASE}/article/{category}/{slug}.html"
    deadline = time.monotonic() + timeout_seconds
    triggered = False
    last = {}
    while time.monotonic() < deadline:
        pages = _gh(f"repos/{REPO}/pages")
        builds = _gh(f"repos/{REPO}/pages/builds?per_page=10")
        build = next((b for b in builds if b.get("commit") == commit), None)
        last = {"pages_status": pages.get("status"), "build": build}
        if build and build.get("status") == "built":
            break
        if not triggered and (not build or build.get("status") not in {"building", "queued"}):
            _gh(f"repos/{REPO}/pages/builds", method="POST")
            triggered = True
        time.sleep(poll_seconds)
    else:
        raise ProductionDeployError(f"Pages build not built for {commit}: {last}")
    status, final, body = _get(article)
    if status != 200:
        raise ProductionDeployError(f"article HTTP {status}: {final}")
    text = body.decode("utf-8", "replace")
    if expected_html_sha256 and hashlib.sha256(body).hexdigest() != expected_html_sha256:
        raise ProductionDeployError('deployed UPDATE HTML differs from accepted revision')
    # Verify the deployed six-product identity against the commit being certified.
    repo_root = Path(__file__).resolve().parents[1]
    evidence_file = repo_root / 'data' / 'evidence' / f'{slug}.json'
    if not evidence_file.is_file():
        raise ProductionDeployError('read-back evidence missing')
    evidence = json.loads(evidence_file.read_text(encoding='utf-8'))
    expected_asins = {p['asin'] for p in evidence['products']}
    observed_asins = re.findall(r'data-asin=["\']([A-Z0-9]{10})["\']', text)
    if len(observed_asins) != 6 or set(observed_asins) != expected_asins:
        raise ProductionDeployError('deployed article product ASIN mismatch')
    canonical = str(evidence.get('canonical_url') or '')
    if not canonical or canonical not in text:
        raise ProductionDeployError('deployed article canonical mismatch')
    match = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', text, re.I)
    if not match:
        match = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', text, re.I)
    if not match:
        raise ProductionDeployError("og:image missing from production article")
    og = match.group(1)
    if (repo_root / 'img' / slug / f'{slug}.webp').is_file():
        og_status, og_final = _verify_webp_cover(slug, text, og, repo_root)
    else:
        og_status, og_final, _ = _get(og)
        if og_status != 200:
            raise ProductionDeployError(f"OG image HTTP {og_status}: {og_final}")
    top_status, top_final, top_body = _get(f"{BASE}/")
    if top_status != 200 or (expected_html_sha256 is None and slug.encode() not in top_body):
        raise ProductionDeployError(
            f"TOP read-back missing required content; status={top_status} url={top_final}"
        )
    result = {
        "production_verified": True,
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "slug": slug,
        "category": category,
        "commit": commit,
        "article_url": final,
        "article_status": status,
        "top_url": top_final,
        "top_status": top_status,
        "og_url": og_final,
        "og_status": og_status,
        "pages_build_status": "built",
    }
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix('.tmp')
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding='utf-8')
    tmp.replace(STATE_PATH)
    return result

