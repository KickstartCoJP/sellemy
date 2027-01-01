"""Fetch one Amazon item through the dedicated visible VM Chrome."""
from __future__ import annotations
import json
import os
import sys
import tempfile
from pathlib import Path

from vm_amazon_session import (read_page, ManualVerificationRequired,
                               MedicalProfessionalRestriction, MANUAL_EXIT,
                               RESTRICTED_EXIT, failure_receipt)

OUTPUT_DIR = Path('/Users/kickstart/Library/Application Support/Sellemy/tmp')


def main() -> int:
    try:
        page = read_page(sys.argv[1])
    except ManualVerificationRequired as exc:
        print(json.dumps(failure_receipt(sys.argv[1], exc)))
        print(str(exc), file=sys.stderr)
        return MANUAL_EXIT
    except MedicalProfessionalRestriction as exc:
        print(json.dumps(failure_receipt(sys.argv[1], exc)))
        print(str(exc), file=sys.stderr)
        return RESTRICTED_EXIT
    status = page['status_code']
    if status != 200 or not page['has_product_title']:
        print(json.dumps({'status_code': status, 'url': page['url']}))
        return 2
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=OUTPUT_DIR,
                                     prefix='amazon-vm-item-', suffix='.html',
                                     delete=False) as stream:
        stream.write(page['html'])
        path = Path(stream.name)
    os.chmod(path, 0o600)
    print(json.dumps({'status_code': status, 'url': page['url'], 'html_path': str(path)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
