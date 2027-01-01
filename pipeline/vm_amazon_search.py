"""Amazon search through the dedicated visible VM Chrome."""
from __future__ import annotations
import json
import sys
from discovery_adapters import parse_amazon_search_results
from vm_amazon_session import (read_page, ManualVerificationRequired,
                               MedicalProfessionalRestriction, MANUAL_EXIT,
                               RESTRICTED_EXIT, failure_receipt)


def main() -> int:
    url = sys.argv[1]
    limit = int(sys.argv[2])
    try:
        page = read_page(url)
    except ManualVerificationRequired as exc:
        print(json.dumps(failure_receipt(url, exc)))
        print(str(exc), file=sys.stderr)
        return MANUAL_EXIT
    except MedicalProfessionalRestriction as exc:
        print(json.dumps(failure_receipt(url, exc)))
        print(str(exc), file=sys.stderr)
        return RESTRICTED_EXIT
    status = page['status_code']
    if status != 200:
        print(f'Amazon VM Chrome HTTP {status}', file=sys.stderr)
        return 2
    rows = parse_amazon_search_results(page['html'], limit=limit)
    sys.stdout.write(json.dumps(rows, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
