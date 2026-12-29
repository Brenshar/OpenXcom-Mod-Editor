"""Details-only field grouping from structured report rows; no resource work."""
from urllib.parse import parse_qs, urlencode, urlparse

DETAILS_GROUPS_PATCH_VERSION = '1.30.0'


def field_groups(report):
    rows = tuple(report.lines)
    ends = {}; stack = []
    for row, line in enumerate(rows):
        text = line.text
        if not text.strip():
            continue
        indent = len(text) - len(text.lstrip())
        while stack and indent <= stack[-1][0]:
            ends[stack.pop()[1]] = row
        if any(segment.role in ('key', 'group') for segment in line.segments):
            stack.append((indent, row))
    while stack:
        ends[stack.pop()[1]] = len(rows)
    next_row = len(rows); next_content = {}
    for row in range(len(rows)-1, -1, -1):
        next_content[row] = next_row
        if rows[row].text.strip():
            next_row = row
    groups = {}; parents = []; counts = {}
    for row, line in enumerate(rows):
        while parents and row >= parents[-1][1]:
            parents.pop()
        end = ends.get(row, row+1)
        if next_content[row] >= end:
            continue
        label = line.text.strip().split(':', 1)[0]
        parent = parents[-1][0] if parents else ''
        identity = (parent, label)
        count = counts.get(identity, 0)+1; counts[identity] = count
        key = parent+'/'+label+'#'+str(count)
        groups[row] = (key, end)
        parents.append((key, end))
    return groups


def group_href(key, row, end):
    return 'detailsgroup://toggle?'+urlencode(dict(key=key, row=row, end=end))


def group_target(href):
    parsed = urlparse(str(href or ''))
    if parsed.scheme != 'detailsgroup':
        return None
    try:
        values = parse_qs(parsed.query)
        key = values['key'][0]; row = int(values['row'][0]); end = int(values['end'][0])
        if key and 0 <= row < end:
            return key, row, end
    except (KeyError, ValueError, IndexError):
        pass
    return None
