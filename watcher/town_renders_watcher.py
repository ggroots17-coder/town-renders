"""Town renders watcher: renders new videos from GitHub on this PC, by itself.

Put this file (and start_watcher.bat) in your town-story-engine folder, next to make_video.py.
Start it by double-clicking start_watcher.bat, or by typing:

    python town_renders_watcher.py

Every few minutes it looks in the incoming/ folder of the town-renders repository on GitHub
(every branch). For each video zip it has not rendered yet, it:

  1. downloads the zip and unpacks it into this folder (bounce/clips/<name>/ plus any new
     characters, sets or engine files inside it; any engine file it replaces is backed up first),
  2. runs   python make_video.py final <name>
  3. copies the finished video to finished_videos/<name>.mp4
  4. writes what it did to town_renders_log.txt, and remembers it in town_renders_done.json,
     so it never renders the same zip twice. If a zip is changed on GitHub, it renders the new one.

Optional, in keys.env (one line each, never paste them into a chat):
    TOWN_RENDERS_TOKEN=...      a GitHub token. Only needed if the repository is private, or if you want
                                finished videos uploaded back to renders/ (the token then needs write access).

Other options:
    python town_renders_watcher.py --once          check one time, render what is new, then stop
    python town_renders_watcher.py --forget NAME   render NAME again next time (after a failed render)
    python town_renders_watcher.py --every 10      check every 10 minutes (default 5)

Stop it any time with Ctrl+C, or by closing its window. Only uses Python's standard library.
"""
import argparse
import base64
import datetime
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

REPO = "ggroots17-coder/town-renders"
API = "https://api.github.com"
ROOT = os.path.dirname(os.path.abspath(__file__))
DONE_FILE = os.path.join(ROOT, "town_renders_done.json")
LOG_FILE = os.path.join(ROOT, "town_renders_log.txt")
LOG_DIR = os.path.join(ROOT, "town_renders_logs")
DOWNLOADS = os.path.join(ROOT, "town_renders_downloads")
BACKUPS = os.path.join(ROOT, "town_renders_backup")
FINISHED = os.path.join(ROOT, "finished_videos")
NAME_OK = re.compile(r"^[A-Za-z0-9_\-]+$")
# files a video zip may never replace
PROTECTED = {"keys.env", "settings.json", "town_renders_watcher.py", "start_watcher.bat",
             "town_renders_done.json", "town_renders_log.txt"}
UPLOAD_LIMIT = 45 * 1024 * 1024          # GitHub's file API is unreliable above this
LOCK_PORT = 47613                         # used only to stop two watchers running at once

_etags = {}           # url -> (etag, data): unchanged answers from GitHub don't count against its limits
_upload_off = False


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg):
    line = "[%s] %s" % (now(), msg)
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def read_key(name):
    """A value from the environment or keys.env (lines like NAME=value). Never printed."""
    if os.environ.get(name):
        return os.environ[name].strip()
    path = os.path.join(ROOT, "keys.env")
    if os.path.exists(path):
        for line in open(path, encoding="utf8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if k.strip() == name and v.strip().strip('"'):
                    return v.strip().strip('"')
    return None


TOKEN = None


class RateLimited(Exception):
    def __init__(self, wait):
        Exception.__init__(self, "GitHub asks us to wait")
        self.wait = wait


def request(url, method="GET", data=None, accept="application/vnd.github+json", to_file=None, cache=False):
    headers = {"Accept": accept, "User-Agent": "town-renders-watcher", "X-GitHub-Api-Version": "2022-11-28"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    if cache and url in _etags:
        headers["If-None-Match"] = _etags[url][0]
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        resp = urllib.request.urlopen(req, timeout=120)
    except urllib.error.HTTPError as e:
        if e.code == 304 and cache and url in _etags:
            return _etags[url][1]
        if e.code in (403, 429) and e.headers.get("X-RateLimit-Remaining") == "0":
            reset = int(e.headers.get("X-RateLimit-Reset", "0") or 0)
            raise RateLimited(max(60, reset - int(time.time()) + 5))
        raise
    with resp:
        if to_file:
            with open(to_file, "wb") as f:
                shutil.copyfileobj(resp, f, 1024 * 1024)
            return None
        raw = resp.read()
        out = json.loads(raw.decode("utf8")) if raw else None
        if cache and resp.headers.get("ETag"):
            _etags[url] = (resp.headers["ETag"], out)
        return out


def load_done():
    if os.path.exists(DONE_FILE):
        try:
            return json.load(open(DONE_FILE, encoding="utf8"))
        except ValueError:
            log("town_renders_done.json was damaged; keeping a copy and starting a new one")
            shutil.copy(DONE_FILE, DONE_FILE + ".broken")
    return {}


def save_done(done):
    tmp = DONE_FILE + ".tmp"
    json.dump(done, open(tmp, "w", encoding="utf8"), indent=2)
    os.replace(tmp, DONE_FILE)


def find_zips():
    """Every incoming/<name>.zip on every branch: list of (name, sha, branch)."""
    branches = request("%s/repos/%s/branches?per_page=100" % (API, REPO), cache=True) or []
    found, seen = [], set()
    for b in branches:
        branch = b["name"]
        url = "%s/repos/%s/contents/incoming?ref=%s" % (API, REPO, urllib.parse.quote(branch, safe=""))
        try:
            items = request(url, cache=True) or []
        except urllib.error.HTTPError as e:
            if e.code == 404:          # no incoming/ folder on this branch
                continue
            raise
        for it in items if isinstance(items, list) else []:
            if it.get("type") != "file" or not it["name"].lower().endswith(".zip"):
                continue
            name = it["name"][:-4]
            if not NAME_OK.match(name):
                log("skipping %s: a video name may only have letters, numbers, _ and -" % it["name"])
                continue
            if it["sha"] in seen:
                continue
            seen.add(it["sha"])
            found.append((name, it["sha"], branch))
    return sorted(found)


def safe_members(zf, name):
    """Checks every path in the zip; returns [(member, relative path)] to unpack into this folder."""
    names = [m for m in zf.namelist() if not m.endswith("/")]
    norm = [m.replace("\\", "/") for m in names]
    # forgive one extra top folder (e.g. the zip holds town-story-engine/bounce/...)
    tops = {n.split("/", 1)[0] for n in norm}
    strip = ""
    if len(tops) == 1 and not any(n.startswith("bounce/") for n in norm):
        strip = tops.pop() + "/"
    out = []
    for m, n in zip(names, norm):
        rel = n[len(strip):] if strip and n.startswith(strip) else n
        parts = rel.split("/")
        if (not rel or rel.startswith("/") or ":" in parts[0] or ".." in parts or ".git" in parts):
            raise ValueError("the zip has an unsafe path: %r" % m)
        if rel in PROTECTED:
            log("  not replacing your %s" % rel)
            continue
        out.append((m, rel))
    if not any(rel.startswith("bounce/clips/%s/" % name) for _, rel in out):
        raise ValueError("the zip has no bounce/clips/%s/ folder" % name)
    return out


def unpack(zip_path, name):
    with zipfile.ZipFile(zip_path) as zf:
        bad = zf.testzip()
        if bad:
            raise ValueError("the zip is damaged (%s)" % bad)
        members = safe_members(zf, name)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        backed = 0
        for m, rel in members:
            dest = os.path.join(ROOT, *rel.split("/"))
            if not os.path.abspath(dest).startswith(ROOT + os.sep):
                raise ValueError("the zip has an unsafe path: %r" % m)
            # back up engine files the zip replaces (the video's own folder needs no backup)
            if os.path.isfile(dest) and not rel.startswith("bounce/clips/%s/" % name):
                bdest = os.path.join(BACKUPS, "%s_%s" % (name, stamp), *rel.split("/"))
                os.makedirs(os.path.dirname(bdest), exist_ok=True)
                shutil.copy2(dest, bdest)
                backed += 1
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with zf.open(m) as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)
    log("  unpacked %d files%s" % (len(members),
        (" (backed up %d engine files it replaced in town_renders_backup)" % backed) if backed else ""))


def render(name):
    os.makedirs(LOG_DIR, exist_ok=True)
    out = os.path.join(ROOT, "bounce", "clips", name, "out.mp4")
    before = os.path.getmtime(out) if os.path.exists(out) else 0
    rlog = os.path.join(LOG_DIR, name + ".txt")
    log("  rendering: python make_video.py final %s   (details: town_renders_logs\\%s.txt)" % (name, name))
    t0 = time.time()
    with open(rlog, "w", encoding="utf8", errors="replace") as f:
        f.write("[%s] python make_video.py final %s\n" % (now(), name))
        f.flush()
        code = subprocess.call([sys.executable, os.path.join(ROOT, "make_video.py"), "final", name],
                               cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
    mins = (time.time() - t0) / 60
    if code != 0 or not os.path.exists(out) or os.path.getmtime(out) <= before:
        raise RuntimeError("the render stopped with an error after %.0f min (exit code %s). "
                           "Last lines are in town_renders_logs\\%s.txt" % (mins, code, name))
    os.makedirs(FINISHED, exist_ok=True)
    final = os.path.join(FINISHED, name + ".mp4")
    shutil.copy2(out, final)
    log("  done in %.0f min: finished_videos\\%s.mp4" % (mins, name))
    return final


def upload(path, name, branch):
    """Optional: put the finished video in renders/<name>.mp4 on GitHub (needs a token with write access)."""
    global _upload_off
    if not TOKEN or _upload_off:
        return
    size = os.path.getsize(path)
    if size > UPLOAD_LIMIT:
        log("  not uploading: the video is %.0f MB, GitHub's limit here is 45 MB" % (size / 1048576.0))
        return
    url = "%s/repos/%s/contents/renders/%s.mp4" % (API, REPO, name)
    sha = None
    try:
        sha = request(url + "?ref=" + urllib.parse.quote(branch, safe=""))["sha"]
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    data = {"message": "Rendered %s on PC" % name, "branch": branch,
            "content": base64.b64encode(open(path, "rb").read()).decode("ascii")}
    if sha:
        data["sha"] = sha
    try:
        request(url, method="PUT", data=data)
        log("  uploaded to renders/%s.mp4 on GitHub (branch %s)" % (name, branch))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            _upload_off = True
            log("  not uploading: your token can only read (that's fine). Videos stay on this PC.")
        else:
            log("  upload failed (GitHub said %s); the video is still on this PC" % e.code)


def check_once(done):
    zips = find_zips()
    new = [z for z in zips if "%s@%s" % (z[0], z[1]) not in done]
    if not new:
        return 0
    log("found %d new video(s): %s" % (len(new), ", ".join(z[0] for z in new)))
    os.makedirs(DOWNLOADS, exist_ok=True)
    for name, sha, branch in new:
        key = "%s@%s" % (name, sha)
        log("%s (branch %s)" % (name, branch))
        entry = {"name": name, "sha": sha, "branch": branch, "started": now()}
        zpath = os.path.join(DOWNLOADS, "%s_%s.zip" % (name, sha[:7]))
        try:
            request("%s/repos/%s/git/blobs/%s" % (API, REPO, sha), accept="application/vnd.github.raw",
                    to_file=zpath)
            log("  downloaded %.1f MB" % (os.path.getsize(zpath) / 1048576.0))
            unpack(zpath, name)
            final = render(name)
            entry.update(status="done", finished=now(), video=os.path.relpath(final, ROOT))
            try:
                upload(final, name, branch)
            except Exception as e:          # uploading is optional; never fail a render for it
                log("  upload skipped: %s" % e)
        except (RateLimited, urllib.error.URLError, socket.timeout, ConnectionError) as e:
            log("  could not download it yet (%s); will try again next check" % e)
            continue
        except Exception as e:
            entry.update(status="failed", finished=now(), error=str(e))
            log("  FAILED: %s" % e)
            log("  it won't be tried again unless the zip changes, or you run:"
                "  python town_renders_watcher.py --forget %s" % name)
        done[key] = entry
        save_done(done)
    return len(new)


def keep_awake():
    """Asks Windows not to go to sleep while this window is open (stops when it closes). Screen may still turn off."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
            return True
        except Exception:
            pass
    return False


def main():
    global TOKEN
    ap = argparse.ArgumentParser(description="Renders new videos from GitHub (town-renders) on this PC.")
    ap.add_argument("--once", action="store_true", help="check one time, then stop")
    ap.add_argument("--every", type=float, default=5, help="minutes between checks (default 5)")
    ap.add_argument("--forget", metavar="NAME", help="render NAME again at the next check")
    a = ap.parse_args()

    if not os.path.exists(os.path.join(ROOT, "make_video.py")):
        sys.exit("Put this file in your town-story-engine folder (next to make_video.py), then start it again.")
    done = load_done()
    if a.forget:
        keys = [k for k, v in done.items() if v.get("name") == a.forget]
        for k in keys:
            del done[k]
        save_done(done)
        print("OK: %s will be rendered again at the next check." % a.forget if keys
              else "Nothing called %s in the list yet." % a.forget)
        return

    try:
        lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        sys.exit("The watcher is already running in another window. You only need one.")

    TOKEN = read_key("TOWN_RENDERS_TOKEN")
    awake = keep_awake()
    log("watcher started: checking github.com/%s every %g min%s" % (
        REPO, a.every, " (asked Windows not to sleep while this window is open)" if awake else ""))
    print("Leave this window open. Press Ctrl+C to stop.", flush=True)
    said_quiet = False
    while True:
        wait = a.every * 60
        try:
            if check_once(done) == 0:
                if not said_quiet:
                    log("nothing new right now; still watching")
                    said_quiet = True
            else:
                said_quiet = False
        except RateLimited as e:
            log("GitHub asked us to slow down; waiting %d min" % (e.wait // 60 + 1))
            wait = e.wait
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                log("GitHub said %s: if the repository is private, put TOWN_RENDERS_TOKEN=... in keys.env "
                    "(a read-only token for town-renders), then restart" % e.code)
            else:
                log("GitHub had a problem (%s); trying again later" % e.code)
        except (urllib.error.URLError, socket.timeout, ConnectionError) as e:
            log("no internet right now (%s); trying again later" % getattr(e, "reason", e))
        if a.once:
            break
        try:
            time.sleep(wait)
        except KeyboardInterrupt:
            break
    log("watcher stopped")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("watcher stopped")
