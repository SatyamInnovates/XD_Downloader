import requests




def probe_url(url):
    with requests.get(url, headers={"Range": "bytes=0-0"}, stream=True, timeout=15) as r:
        r.raise_for_status()
        etag = r.headers.get("ETag") or r.headers.get("Last-Modified")

        if r.status_code == 206 and "Content-Range" in r.headers:
            total_str = r.headers["Content-Range"].split("/")[-1]
            if total_str.isdigit():
                return int(total_str), True, etag

        size_str = r.headers.get("Content-Length", "0")
        total_size = int(size_str) if size_str.isdigit() else 0
        return total_size, False, etag


if __name__ == "__main__":
    print("OVH file:", probe_url("http://proof.ovh.net/files/10Mb.dat"))
    print("Webpage: ", probe_url("https://example.com"))