import hmac, logging, os, signal, threading, unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from azure.core.exceptions import AzureError, ResourceExistsError
from flask import Flask, render_template, request, abort

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 4096
SLOTS = ["09:00", "10:00", "11:00", "12:00", "15:00", "16:00", "17:00"]
TZ = ZoneInfo(os.getenv("CLINIC_TZ", "Asia/Kolkata"))
local, lock, table = {}, threading.Lock(), None
if os.getenv("TABLE_ENDPOINT"):
    from azure.data.tables import TableClient
    from azure.identity import DefaultAzureCredential
    table = TableClient(os.environ["TABLE_ENDPOINT"], "bookings", credential=DefaultAzureCredential(),
                        connection_timeout=5, read_timeout=5, retry_total=2)
elif os.getenv("CONTAINER_APP_NAME"):
    raise RuntimeError("TABLE_ENDPOINT is required in Azure")

def now():
    return datetime.now(TZ)

def save(day, slot, name):
    """Atomically reserve a slot. Returns False if it is already taken."""
    if table is None:
        with lock:
            if (day, slot) in local:
                return False
            local[(day, slot)] = name
            return True
    try:
        table.create_entity({"PartitionKey": day, "RowKey": slot, "name": name})
        return True
    except ResourceExistsError:
        return False

def validate(name, day, slot):
    if not 2 <= len(name) <= 60 or not name[0].isalpha() or not all(
            c.isalpha() or c in " .'-" or unicodedata.category(c).startswith("M") for c in name):
        return "Enter a name of 2 to 60 letters."
    if slot not in SLOTS:
        return "Choose a time from the list."
    try:
        chosen = date.fromisoformat(day)
        if chosen.isoformat() != day:
            raise ValueError
    except ValueError:
        return "Enter a valid date."
    current = now()
    if chosen < current.date() or (chosen == current.date() and slot <= current.strftime("%H:%M")):
        return "That time has passed. Choose a later one."
    if chosen > current.date() + timedelta(days=90):
        return "Bookings open up to 90 days ahead."

@app.route("/", methods=["GET", "POST"])
def home():
    message, ok, status = "", False, 200
    if request.method == "POST":
        name, day, slot = (request.form.get(k, "").strip() for k in ("name", "day", "slot"))
        error = validate(name, day, slot)
        if error:
            message, status = error, 400
        else:
            try:
                if save(day, slot, name):
                    message, ok = f"Booking confirmed for {day} at {slot}.", True
                else:
                    message, status = "That time is taken. Choose another.", 409
            except AzureError:
                logging.exception("Booking storage failed")
                message, status = "We couldn't confirm your booking. Please try again shortly.", 503
    today = now().date()
    return render_template("index.html", slots=SLOTS, message=message, ok=ok, today=today.isoformat(),
                           last=(today + timedelta(days=90)).isoformat()), status

@app.get("/health")
def health():
    """Liveness: the process is serving requests."""
    return {"status": "ok", "version": os.getenv("APP_VERSION", "local"),
            "revision": os.getenv("CONTAINER_APP_REVISION", "local")}

@app.get("/ready")
def ready():
    """Release check: storage is reachable."""
    if os.getenv("FAIL_READY") == "true":
        return {"status": "simulated failure"}, 503
    try:
        if table is not None:
            next(iter(table.query_entities("PartitionKey eq 'ready'")), None)
    except AzureError:
        logging.exception("Readiness check failed")
        return {"status": "storage unavailable"}, 503
    return health()

@app.post("/crash")
def crash():
    key, sent = os.getenv("CHAOS_KEY"), request.headers.get("X-Chaos-Key", "")
    if not key or not hmac.compare_digest(sent.encode(), key.encode()):
        abort(404)
    if not request.environ.get("SERVER_SOFTWARE", "").startswith("gunicorn"):
        return {"status": "only available under gunicorn"}, 409
    threading.Timer(0.5, os.kill, (os.getppid(), signal.SIGTERM)).start()
    return {"status": "stopping"}, 202
