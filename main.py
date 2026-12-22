import requests
from concurrent.futures import ThreadPoolExecutor
import hashlib
import time
from probe import probe_url
from ranges import split_ranges



# r = requests.head("https://x.com/SAN_AI_FACTS/status/2135287977529995487",allow_redirects=True)
# print(r.status_code)
# print(r.headers)

# r = requests.get("http://proof.ovh.net/files/100Mb.dat", headers={"Range": "bytes=0-0"}, stream=True)
# print(r.status_code, r.headers.get("Content-Range"))





def download_chunk(url,start,end,filepath):
    headers = {"Range":f"bytes={start}-{end}"}
    bytes_written = 0

    with requests.get(url,headers=headers,stream=True,timeout=30) as r:
        if r.status_code != 206:
            raise RuntimeError(f"Expected 206 partial content but got {r.status_code}")

        with open(filepath,"r+b") as f:
            f.seek(start)
            for data in r.iter_content(chunk_size=65536):
                if data:
                    f.write(data)
                    bytes_written += len(data)
    expected = end - start + 1
    if bytes_written != expected:
        raise IOError(f"Incomplete chunk: expected {expected} bytes")


def download_single(url,filepath):
    with requests.get(url,stream=True,timeout=30) as r:
        r.raise_for_status()
        with open(filepath,"wb") as f:
            for data in r.iter_content(chunk_size=65536):
                if data:
                    f.write(data)




def download_file(url,filepath,workers=4):
    total_size,supports_ranges = probe_url(url)

    if not supports_ranges or total_size == 0:
        print("parallel download not supports. Falling back to single stream.")
        download_single(url,filepath)
        return

    with open(filepath,"wb") as f:
        f.truncate(total_size)

    chunks = split_ranges(total_size,workers)
    print(f"Downloadding {total_size} bytes across {len(chunks)} threads..")

    with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
        futures = [
                    pool.submit(download_chunk, url, start, end, filepath)
                    for start, end in chunks
                ]
        for future in futures:
            future.result()


def sha256_file(filepath):
    h = hashlib.sha256()
    with open(filepath,"rb") as f:
        while True:
            block = f.read(65536)
            if not block:
                break
            h.update(block)
    return h.hexdigest()




if __name__ == "__main__":
    url = "http://proof.ovh.net/files/10Mb.dat"

    t0 = time.time()
    download_file(url, "test_1thread.dat", workers=1)
    t1 = time.time()

    download_file(url, "test_4threads.dat", workers=4)
    t2 = time.time()

    h1 = sha256_file("test_1thread.dat")
    h4 = sha256_file("test_4threads.dat")

    print(f"1 thread:  {t1 - t0:.2f}s | sha256: {h1}")
    print(f"4 threads: {t2 - t1:.2f}s | sha256: {h4}")
    print("Files match exactly:", h1 == h4)