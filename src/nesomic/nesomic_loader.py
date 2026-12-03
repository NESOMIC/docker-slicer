"""
NESOMIC loader: lets the platform put a DICOM study into this running 3D Slicer session.

Two halves, because Python threads inside Slicer barely run (the main thread holds the GIL while Qt waits;
extracting 20 files took half a minute in a thread):

  * a helper process (``python nesomic_loader.py serve``, started by slicerrc.py with Slicer's own Python)
    listens on NESOMIC_LOADER_PORT (2016) for

        POST /nesomic/load   {"url": "...", "name": "...", "study_uids": ["1.2...."]}
        GET  /nesomic/status

    downloads the ZIP and extracts it, then leaves "<job>.ready" in the spool directory;
  * inside Slicer, poll_spool() (a QTimer started by start()) imports each ready folder into the DICOM
    database and loads its studies, on the main thread as Qt requires, and writes the outcome back.

The only caller is the session hub (the session NetworkPolicy admits ingress from the hub pod only). "url" is a
single-use ticket of the NESOMIC backend (/pxy/dicom/ticket/<token>) answering with a ZIP of the study; it must
start with one of NESOMIC_LOAD_URL_PREFIXES, so the endpoint cannot make the session fetch arbitrary addresses.
"""
import json
import os
import re
import sys
import time

PORT = int(os.environ.get("NESOMIC_LOADER_PORT", "2016"))
URL_PREFIXES = tuple(p.strip() for p in os.environ.get(
    "NESOMIC_LOAD_URL_PREFIXES", "http://ngd-app/pxy/dicom/ticket/").split(",") if p.strip())
TARGET_DIR = os.environ.get("NESOMIC_LOAD_DIR", os.path.expanduser("~/Documents/NESOMIC"))
SPOOL_DIR = os.environ.get("NESOMIC_SPOOL_DIR", "/tmp/nesomic-loader")
MAX_BYTES = int(os.environ.get("NESOMIC_LOAD_MAX_BYTES", str(20 * 1024 ** 3)))
_UID = re.compile(r"^[0-9.]{1,64}$")


# ---------------------------------------------------------------------------------------------
# Job files (shared by both halves): <spool>/<id>.json holds the state; <id>.ready marks "import me"
# ---------------------------------------------------------------------------------------------

def _job_path(job_id):
    return os.path.join(SPOOL_DIR, f"{job_id}.json")


def _read_job(job_id):
    try:
        with open(_job_path(job_id)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_job(job_id, **changes):
    job = _read_job(job_id) or {"id": job_id}
    job.update(changes)
    tmp = _job_path(job_id) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(job, f)
    os.replace(tmp, _job_path(job_id))
    return job


def _safe_name(name):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name or "study").strip("._")[:80] or "study"


# ---------------------------------------------------------------------------------------------
# Helper process
# ---------------------------------------------------------------------------------------------

def _download_and_extract(job_id, url, name):
    import urllib.request
    import zipfile
    tmp_zip = None
    try:
        os.makedirs(TARGET_DIR, exist_ok=True)
        dest = os.path.join(TARGET_DIR, f"{_safe_name(name)}-{time.strftime('%Y%m%d-%H%M%S')}")
        tmp_zip = os.path.join(TARGET_DIR, f".download-{job_id}.zip")
        _write_job(job_id, state="downloading")
        total, next_report = 0, 0
        with urllib.request.urlopen(url, timeout=60) as resp, open(tmp_zip, "wb") as out:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BYTES:
                    raise ValueError(f"the study is larger than {MAX_BYTES} bytes")
                out.write(chunk)
                if total >= next_report:
                    _write_job(job_id, message=f"{total // (1024 * 1024)} MB")
                    next_report = total + 16 * 1024 * 1024
        _write_job(job_id, state="extracting", message=f"{total // (1024 * 1024)} MB")
        os.makedirs(dest, exist_ok=True)
        root = os.path.realpath(dest)
        with zipfile.ZipFile(tmp_zip) as z:
            for member in z.infolist():
                target = os.path.realpath(os.path.join(dest, member.filename))
                if not target.startswith(root + os.sep):  # zip slip
                    raise ValueError(f"unsafe path in the archive: {member.filename}")
            z.extractall(dest)
        os.unlink(tmp_zip)
        _write_job(job_id, state="importing", folder=dest, message="")
        open(os.path.join(SPOOL_DIR, f"{job_id}.ready"), "w").close()
    except Exception as e:
        _write_job(job_id, state="error", message=str(e)[:300])
        if tmp_zip and os.path.exists(tmp_zip):
            os.unlink(tmp_zip)


def serve():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        server_version = "nesomic-loader/1"

        def _answer(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):
            print("nesomic-loader:", fmt % args, flush=True)

        def do_GET(self):
            if self.path.rstrip("/") != "/nesomic/status":
                return self._answer(404, {"error": "not found"})
            jobs = [j for j in (_read_job(n[:-5]) for n in sorted(os.listdir(SPOOL_DIR)) if n.endswith(".json")) if j]
            return self._answer(200, {"jobs": [{k: v for k, v in j.items() if k != "url"} for j in jobs[-50:]]})

        def do_POST(self):
            if self.path.rstrip("/") != "/nesomic/load":
                return self._answer(404, {"error": "not found"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 64 * 1024:
                    return self._answer(413, {"error": "body too large"})
                body = json.loads(self.rfile.read(length) or b"{}")
                url = str(body.get("url") or "")
                name = str(body.get("name") or "study")[:200]
                uids = [u for u in (body.get("study_uids") or []) if isinstance(u, str) and _UID.match(u)]
            except Exception:
                return self._answer(400, {"error": "invalid JSON"})
            if not url.startswith(URL_PREFIXES):
                return self._answer(400, {"error": "URL not allowed"})
            job_id = f"{int(time.time() * 1000):x}"
            _write_job(job_id, name=name, study_uids=uids, state="queued", message="", started=time.time())
            threading.Thread(target=_download_and_extract, args=(job_id, url, name), daemon=True).start()
            return self._answer(202, {"id": job_id, "state": "queued"})

    os.makedirs(SPOOL_DIR, exist_ok=True)
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    except OSError as e:  # Slicer restarted by the startup loop: the helper of the previous run still serves
        print(f"nesomic-loader: port {PORT} busy ({e}); assuming a helper is already running", flush=True)
        return
    print(f"nesomic-loader: listening on {PORT}; ticket URLs starting with {URL_PREFIXES}", flush=True)
    server.serve_forever()


# ---------------------------------------------------------------------------------------------
# Inside Slicer
# ---------------------------------------------------------------------------------------------

_timer = None


def poll_spool():
    """QTimer slot (main thread): import every ready folder and load its studies"""
    try:
        ready = [n[:-6] for n in os.listdir(SPOOL_DIR) if n.endswith(".ready")]
    except OSError:
        return
    if not ready:
        return
    import slicer
    for job_id in sorted(ready):
        os.unlink(os.path.join(SPOOL_DIR, f"{job_id}.ready"))
        job = _read_job(job_id) or {}
        folder, study_uids, name = job.get("folder"), job.get("study_uids") or [], job.get("name", "")
        try:
            from DICOMLib import DICOMUtils
            if slicer.dicomDatabase is None or not slicer.dicomDatabase.isOpen:
                DICOMUtils.openTemporaryDatabase()
            DICOMUtils.importDicom(folder)
            db = slicer.dicomDatabase
            if study_uids:
                series = [se for st in study_uids for se in db.seriesForStudy(st)]
            else:  # None given: the series whose files are in the folder
                root = os.path.realpath(folder)
                series = [se for p in db.patients() for st in db.studiesForPatient(p) for se in db.seriesForStudy(st)
                          if any(os.path.realpath(f).startswith(root) for f in db.filesForSeries(se))]
            loaded = DICOMUtils.loadSeriesByUID(series) or [] if series else []
            _write_job(job_id, state="loaded", message=f"{len(loaded)} node(s)")
            slicer.util.showStatusMessage(f"NESOMIC: '{name}' loaded ({len(loaded)} node(s))", 10000)
        except Exception as e:
            import traceback
            traceback.print_exc()
            _write_job(job_id, state="error", message=str(e)[:300])
            slicer.util.showStatusMessage(f"NESOMIC: loading '{name}' failed: {e}", 15000)


def start():
    """Called once from slicerrc.py inside Slicer's main thread: start the helper, poll its spool"""
    global _timer
    import subprocess
    import qt
    os.makedirs(SPOOL_DIR, exist_ok=True)
    python = os.path.join(os.path.dirname(sys.executable), "PythonSlicer")
    if not os.path.exists(python):
        python = "/slicer/bin/PythonSlicer"
    log = open(os.path.join(SPOOL_DIR, "loader.log"), "ab")
    subprocess.Popen([python, os.path.abspath(__file__), "serve"], start_new_session=True,
                     stdout=log, stderr=subprocess.STDOUT)
    _timer = qt.QTimer()
    _timer.setInterval(1000)
    _timer.timeout.connect(poll_spool)
    _timer.start()


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "serve":
    serve()
