import time
from engine import DownloadTask
from limiter import parse_speed_limit
from speed import format_bytes, format_eta


def run_cli(url, filepath, workers=4, speed_limit=None):
    task = DownloadTask(url, filepath, workers=workers, speed_limit=speed_limit)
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
    raw_limit = input("Speed limit (e.g. 500KB, 2MB, or Enter for unlimited): ")
    try:
        speed_limit = parse_speed_limit(raw_limit)
    except ValueError:
        print("Invalid speed format. Running with unlimited speed.")
        speed_limit = None

    run_cli(
        "https://proof.ovh.net/files/100Mb.dat",
        "test_100mb.dat",
        workers=4,
        speed_limit=speed_limit,
    )