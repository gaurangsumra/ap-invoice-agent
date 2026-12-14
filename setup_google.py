"""One-time Google setup: sign in (a browser window opens once), create the stand-in files, fill them with the dummy data.

    ~/.ap-agent/venv/bin/python setup_google.py

Running it again reuses the same files, so their links never change.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apagent import google_io  # noqa: E402
from apagent.store import GoogleStore  # noqa: E402


def main():
    g = google_io.Google(interactive=True)
    links = g.ensure_files()
    GoogleStore(google=g).reset()
    print("Google stand-ins ready, filled with the starting data:")
    for title, url in links.items():
        print(f"  {title}: {url}")


if __name__ == "__main__":
    main()
