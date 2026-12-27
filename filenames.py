import os
import re
from urllib.parse import unquote,urlparse

from state import load_state


RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def validate_url(url):
    if not isinstance(url,str) or not url.strip():
        raise ValueError("URL cannot be empty")

    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http","https"):
        raise ValueError(f"Unsupported URL scheme: '{parsed.scheme or 'none'}' (use http or https only)")
    if not parsed.hostname or any(c.isspace() for c in parsed.netloc):
        raise ValueError(f"Invalid URL (missing hostname): {cleaned}")

    if parsed.port == 0:
        raise ValueError("Invalid port")
    return cleaned


def _parse_content_disposition(header):
    if not header:
        return None

    match_ext = re.search(r"filename\*\s*=\s*([^;]+)",header,re.IGNORECASE)

    if match_ext:
        raw = match_ext.group(1).strip().strip('"').strip("'")
        parts = raw.split("'",2)
        if len(parts) == 3:
            charset,_,encoded_name = parts
            try:
                return unquote(encoded_name,encoding=charset or "utf-8")
            except LookupError:
                return unquote(encoded_name)
        return unquote(raw)

    match_quoted = re.search(r'filename\s*=\s*"([^"]+)"', header, re.IGNORECASE)
    if match_quoted:
        return match_quoted.group(1)
    
    match_plain = re.search(r"filename\s*=\s*([^;\s]+)", header, re.IGNORECASE)
    if match_plain:
        return match_plain.group(1).strip('"').strip("'")

    return None


def good_filename(name,default="download",max_length=200):
    if not name or not isinstance(name,str):
        return default

    cleaned = name.replace("\\","/").split("/")[-1]
    cleaned = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", cleaned)
    cleaned = cleaned.strip(" .")

    if not cleaned:
        return default

    stem, ext = os.path.splitext(cleaned)
    if stem.upper() in RESERVED_NAMES:
        stem = f"_{stem}"
        cleaned = stem + ext

    if len(cleaned) > max_length:
        keep_ext = ext[:32]
        cleaned = stem[: max_length - len(keep_ext)].rstrip(" .") + keep_ext

    return cleaned or default



def extract_filename(url, content_disposition=None, default="download"):
    raw_name = _parse_content_disposition(content_disposition)

    if not raw_name:
        path = urlparse(url).path.rstrip("/")
        if path:
            raw_name = unquote(os.path.basename(path))

    return good_filename(raw_name, default=default)


def _is_same_url_part(path, url):
    if not url or os.path.exists(path):
        return False
    part_path = path + ".part"
    if not os.path.exists(part_path):
        return False
    saved = load_state(part_path)
    return isinstance(saved, dict) and saved.get("url") == url



def download_paths(filepath):
    part = os.fspath(filepath) + ".part"
    return (filepath,part,part + ".state.json",part + ".state.json.tmp")


def resolve_unique_path(directory,filename,overwrite=False,url=None,reserved=None):
    target_dir = directory or "."
    stem, ext = os.path.splitext(filename)
    counter = 0
    while True:
        name = filename if not counter else f"{stem} ({counter}){ext}"
        candidate = os.path.join(target_dir,name)
        paths = download_paths(candidate)
        if reserved and any(os.path.normcase(os.path.abspath(path)) in reserved for path in paths):
            if overwrite:
                raise FileExistsError(f"Destination already in use: {candidate}")
        elif overwrite or _is_same_url_part(candidate,url) or not any(os.path.lexists(path) for path in paths):
            return candidate
        counter += 1
