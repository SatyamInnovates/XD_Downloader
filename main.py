import time
from engine import DownloadTask
from limiter import parse_speed_limit
from speed import format_bytes, format_eta
import argparse
import os
import sys
from filenames import extract_filename,resolve_unique_path,sanitize_filename,validate_url
from probe import probe_filename_info



def run_cli(url, filepath, workers=4, speed_limit=None, overwrite=False):
    task = DownloadTask(url, filepath, workers=workers, speed_limit=speed_limit, overwrite=overwrite)
    task.start()
    last_printed_event = None

    try:
        while True:
            snap = task.get_status()
            status = snap["status"]

            if snap["last_event"] and snap["last_event"] != last_printed_event:
                print(f"\n[{status}] {snap['last_event']}")
                last_printed_event = snap["last_event"]

            if status == "probing":
                print("\rProbing server...", end="", flush=True)
            elif status in ("downloading", "pausing"):
                speed = snap["speed"]
                total_text = format_bytes(snap["total"]) if snap["total"] > 0 else "Unknown"
                eta = format_eta(max(0, snap["total"] - snap["done"]), speed) if snap["total"] > 0 else "--:--"
                print(
                    f"\r{snap['percent']:5.1f}% | {format_bytes(snap['done'])} / {total_text} "
                    f"| {format_bytes(speed)}/s | ETA: {eta}   ",
                    end="",
                    flush=True,
                )
            elif status == "completed":
                print(
                    f"\r100.0% | {format_bytes(snap['done'])} / {format_bytes(snap['total'])} | Done!            "
                )
                return
            elif status == "paused":
                if snap["resumable"]:
                    print(f"\nPaused safely at {snap['done']:,} / {snap['total']:,} bytes. Run again to resume.")
                else:
                    print(f"\nPaused at {snap['done']:,} bytes (server does not support resume; running again will restart from 0).")
                return
            
            elif status == "error":
                print(f"\nError: {snap['error']}")
                return

            time.sleep(0.2)

    except KeyboardInterrupt:
            print("\nPausing... stopping threads cleanly.")
            task.pause(wait=True)
            snap = task.get_status()
            if snap["resumable"]:
                print(f"Paused safely at {snap['done']:,} / {snap['total']:,} bytes. Run again to resume.")
            else:
                print(f"Paused at {snap['done']:,} bytes (server does not support resume; running again will restart from 0).")    


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="XD_Downloader")
    parser.add_argument("url", help="URL to download")
    parser.add_argument("-o", "--output", default=".", help="Output folder")
    parser.add_argument("-n", "--name", default=None, help="Custom filename")
    parser.add_argument("-w", "--workers", type=int, default=4, help="Parallel chunks")
    parser.add_argument("-l", "--limit", default=None, help="Speed limit (e.g. 500KB, 2MB)")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing file")

    args = parser.parse_args()

    try:
        url = validate_url(args.url)
        speed_limit = parse_speed_limit(args.limit) if args.limit else None
        if args.workers < 1:
            raise ValueError("Workers must be at least 1")
    except ValueError as err:
        print(f"Error: {err}",file=sys.stderr)
        sys.exit(1)

    os.makedirs(args.output,exist_ok=True)

    if args.name:
        filename = sanitize_filename(args.name)
    else:
        final_url, content_disposition = probe_filename_info(url)
        filename = extract_filename(final_url, content_disposition)

    filepath = resolve_unique_path(args.output, filename, overwrite=args.overwrite, url=url)
    print(f"Saving to: {filepath}")

    run_cli(url, filepath, workers=args.workers, speed_limit=speed_limit, overwrite=args.overwrite)