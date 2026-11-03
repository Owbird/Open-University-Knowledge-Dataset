from collections import Counter
import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit


CALENDAR_FORMATS = {'ics', 'ical', 'icalendar', 'vcs', 'vcalendar'}
EXPORT_KEYS = {'ical', 'outlook-ical', 'ical_download', 'ical-export', 'tribe_ical'}
EMBEDDED_ADDRESS = re.compile(
    r'(?:^|/)(?:\.?https?:/|www\.[a-z0-9-]+\.[a-z]{2,}(?:[/:]|$)|'
    r'(?:facebook\.com|twitter\.com|x\.com|linkedin\.com|instagram\.com|'
    r'youtube\.com|youtu\.be)(?:/|$))', re.I)
REPOSITORY_PATH_QUERY = re.compile(
    r'(?:^|/)(?:sort_by|order|rpp|etal|starts_with|filtertype|'
    r'filter_relational_operator|filter|filterorder)=', re.I)
CALENDAR_VIEW = re.compile(
    r'(?:^|/)(?:events|calendar)/(?:category/[^/]+/|tag/[^/]+/)?'
    r'(?:day|week|month|today|list|past|upcoming|\d{4}-\d{2}(?:-\d{2})?)'
    r'(?:/\d{4}-\d{2}(?:-\d{2})?)?(?:/page/\d+)?/?$', re.I)
CALENDAR_QUERY_KEYS = {
    'tribe-bar-date', 'tribe_event_display', 'eventdisplay', 'eventdate', 'iccaldate',
}


def crawl_trap_reason(url: str) -> str:
    """Reject redundant listing combinations, preserving detail pages."""
    if has_recursive_path(url):
        return 'recursive_path'
    parts = urlsplit(url)
    host = canonical_host(parts.hostname or '')
    path = unquote(parts.path)
    segments = path.strip('/').split('/')
    query = [(k.lower(), v.lower()) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
    # UG menu links loop; repeated slugs elsewhere can be legitimate.
    if host == 'ug.edu.gh' or host.endswith('.ug.edu.gh'):
        navigation = Counter(s.lower() for s in segments
                             if s.lower() in {'about', 'academics', 'content', 'courses', 'staff'})
        if any(count >= 2 for count in navigation.values()):
            return 'recursive_navigation'
    singleton_keys = Counter(k for k, v in query
                             if k in {'sort', 'order', 'sort_by', 'page'})
    if any(count > 1 for count in singleton_keys.values()):
        return 'recursive_query'
    if (path.lower().rstrip('/').endswith(('.ics', '.ical', '.vcs'))
            or any(k in EXPORT_KEYS for k, v in query)
            or any(k in {'format', 'output', 'export', 'type'} and v in CALENDAR_FORMATS
                   for k, v in query)
            or (any(s.lower() in {'events', 'event', 'calendar'} for s in segments)
                and any(k in {'action', 'task'} and v in {'ical', 'export', 'export_ical'}
                        for k, v in query))):
        return 'calendar_export'
    if EMBEDDED_ADDRESS.search(path.replace('\\', '').replace('"', '').replace("'", '')):
        return 'malformed_embedded_address'
    if (CALENDAR_VIEW.search(path)
            or (any(s.lower() in {'events', 'calendar'} for s in segments)
                and any(k in CALENDAR_QUERY_KEYS
                        or (k == 'view' and v in {'day', 'week', 'month', 'list'})
                        for k, v in query))):
        return 'calendar_view'
    if host == 'shop.umat.edu.gh' and segments[0] == 'products':
        if 'category' in segments or 'brand' in segments or parts.query:
            return 'shop_filter'
    repository = (host.startswith(('ir.', 'repository.', 'ugspace.', 'space.'))
                  or host == 'ets.ucc.edu.gh')
    if repository and REPOSITORY_PATH_QUERY.search(path):
        return 'malformed_path_query'
    if repository and any(s in {'browse', 'discover', 'search-filter', 'search', 'statistics'}
                          for s in segments):
        return 'repository_listing'
    if repository and any(k in {'show', 'mode'} and v == 'full'
                          for k, v in parse_qsl(parts.query)):
        return 'repository_metadata_variant'
    return ''


def has_recursive_path(url: str) -> bool:
    """Allow doubled segments except Drupal /node/node/; reject longer loops."""
    segments = [part for part in unquote(urlsplit(url).path).split('/') if part]
    if any(a.lower() == b.lower() == 'node' for a, b in zip(segments, segments[1:])):
        return True
    counts = Counter(segments)
    return any(count >= 3 for count in counts.values()) or len(segments) - len(counts) >= 3


def canonical_host(host: str) -> str:
    return host.lower().removeprefix('www.')


def url_key(url: str) -> str:
    parts = urlsplit(url)
    host = canonical_host(parts.hostname or '')
    if ':' in host:
        host = f'[{host}]'
    port = parts.port
    if port is not None and (parts.scheme, port) not in {('http', 80), ('https', 443)}:
        host += f':{port}'
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                             if not k.lower().startswith('utm_')
                             and k.lower() not in {'fbclid', 'gclid'}))
    return urlunsplit(('', host, parts.path or '/', query, ''))
