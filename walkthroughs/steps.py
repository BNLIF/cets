"""What a topic's steps are made of: (what to do, the control's selector, the value)."""
import datetime as dt


def fill(**fields):
    return [("fill", f"[name={n}]", v) for n, v in fields.items()]


def tick(name):
    return [("check", f"[name={name}]", None)]


def attach(name, filename):
    return [("file", f"[name={name}]", {"name": filename, "mimeType": "application/pdf", "buffer": b"%PDF-1.4 example"})]


def day(n, time="10:00"):
    """``n`` days from today, as a date-and-time field takes it."""
    return f"{dt.date.today() + dt.timedelta(days=n)}T{time}"
