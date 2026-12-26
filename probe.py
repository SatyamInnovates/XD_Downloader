import requests
import time



RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


def probe_url(url, timeout=15, max_retries=3):
    for attempt in range(max_retries):
        try:
            with requests.get(url, headers={"Range": "bytes=0-0"}, stream=True, timeout=timeout) as r:
                if r.status_code in RETRYABLE_STATUSES:
                    if attempt == max_retries - 1:
                        r.raise_for_status()
                    retry_after = r.headers.get("Retry-After")
                    delay = int(retry_after) if retry_after and retry_after.isdigit() else (2 ** attempt)
                    time.sleep(delay)
                    

                r.raise_for_status()
                etag = r.headers.get("ETag") or r.headers.get("Last-Modified")

                if r.status_code == 206 and "Content-Range" in r.headers:
                    total_str = r.headers["Content-Range"].split("/")[-1]
                    if total_str.isdigit():
                        return int(total_str), True, etag

                size_str = r.headers.get("Content-Length", "0")
                total_size = int(size_str) if size_str.isdigit() else 0
                return total_size, False, etag

        except requests.RequestException:
            if attempt == max_retries - 1:
                raise
            time.sleep(2 ** attempt)


def probe_filename_info(url,timeout=15):
    try:
        r = requests.head(url,allow_redirects=True,timeout=timeout)
        if r.status_code < 400:
            return r.url , r.headers.get("Content-Disposition")
    except requests.RequestException:
        pass


    try:
        with requests.get(url,stream=True,allow_redirects=True,timeout=timeout) as r:
            r.url,r.headers.get("Content-Dispositiion")
    except requests.RequestException:
        return url,None





if __name__ == "__main__":
    print("OVH file:", probe_url("http://proof.ovh.net/files/10Mb.dat"))
    print("Webpage: ", probe_url("https://example.com"))

