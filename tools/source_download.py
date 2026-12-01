"""Read size-bounded dependency sources from their pinned URLs."""
import socket
import sys
import time
import urllib.error
import urllib.request

SOURCE_DOWNLOAD_ATTEMPTS = 3


def expired_redirect(error):
    return (isinstance(error, urllib.error.HTTPError)
            and error.code == 618 and error.reason == 'jwt:expired')


def transient_download_error(error):
    if isinstance(error, urllib.error.HTTPError):
        return expired_redirect(error) or error.code in (408, 429, 500, 502, 503, 504)
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    return isinstance(reason, (socket.gaierror, TimeoutError, ConnectionError))


def download_source(url, max_bytes):
    request = url
    for attempt in range(1, SOURCE_DOWNLOAD_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read(max_bytes + 1)
        except OSError as error:
            print(f'source download attempt {attempt}/{SOURCE_DOWNLOAD_ATTEMPTS} failed: '
                  f'{url}: {error}', file=sys.stderr)
            if attempt == SOURCE_DOWNLOAD_ATTEMPTS or not transient_download_error(error):
                raise
            if expired_redirect(error):
                # Revalidate the original release URL so a cache can refresh
                # its redirect to the time-limited asset.
                request = urllib.request.Request(url, headers={'Cache-Control': 'no-cache'})
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            # Retry the same pinned URL after one, then two seconds. Certificate
            # failures and archive validation never enter the retry path.
            time.sleep(attempt)
