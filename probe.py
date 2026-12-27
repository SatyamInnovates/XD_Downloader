import requests
import time
import re
import requests


RETRYABLE_STATUSES = {429, 500, 502, 503, 504}

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Accept-Encoding": "identity",
}


def probe_url(url, stop_event=None, return_url=False):
    def _pack(total_size, supports_ranges, etag, resolved_url):
        if return_url:
            return total_size, supports_ranges, etag, resolved_url
        return total_size, supports_ranges, etag

    if stop_event is not None and stop_event.is_set():
        return _pack(0, False, None, url)

    final_url = url
    head_size = 0

    try:
        with requests.head(
            url, headers=DEFAULT_HEADERS, allow_redirects=True, timeout=15
        ) as resp:
            if resp.ok:
                final_url = resp.url or url
                content_length = resp.headers.get("Content-Length")
                total_size = (
                    int(content_length)
                    if content_length and content_length.isdigit()
                    else 0
                )
                head_size = total_size
                accept_ranges = resp.headers.get("Accept-Ranges", "").lower()
                etag = resp.headers.get("ETag")

                if content_length == "0":
                    return _pack(0, False, etag, final_url)
                if accept_ranges == "bytes" and total_size > 0:
                    return _pack(total_size, True, etag, final_url)
    except requests.RequestException:
        pass

    if stop_event is not None and stop_event.is_set():
        return _pack(0, False, None, final_url)

    # 2. Fallback to a 1-byte Range GET on the already-resolved final_url
    range_headers = {**DEFAULT_HEADERS, "Range": "bytes=0-0"}
    with requests.get(
        final_url,
        headers=range_headers,
        stream=True,
        allow_redirects=True,
        timeout=15,
    ) as r:
        final_url = r.url or final_url
        etag = r.headers.get("ETag")

        if r.status_code == 206:
            content_range = r.headers.get("Content-Range", "").strip()
            match = re.search(r"/(\d+)$", content_range)
            if match:
                return _pack(int(match.group(1)), True, etag, final_url)
            return _pack(0, False, etag, final_url)

        if r.status_code == 200:
            content_length = r.headers.get("Content-Length")
            total_size = (
                int(content_length)
                if content_length and content_length.isdigit()
                else head_size
            )
            return _pack(total_size, False, etag, final_url)

        raise RuntimeError(f"HTTP {r.status_code} while probing URL")


def probe_filename_info(url,timeout=15):
    try:
        r = requests.head(url,allow_redirects=True,timeout=timeout)
        if r.status_code < 400:
            return r.url , r.headers.get("Content-Disposition")
    except requests.RequestException:
        pass


    try:
        with requests.get(url,stream=True,allow_redirects=True,timeout=timeout) as r:
            r.raise_for_status()
            return r.url,r.headers.get("Content-Disposition")
    except requests.RequestException:
        return url,None





if __name__ == "__main__":
    print("OVH file:", probe_url("http://proof.ovh.net/files/10Mb.dat"))
    print("Webpage: ", probe_url("https://example.com"))

