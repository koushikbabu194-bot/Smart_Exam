"""Send email free from your own Gmail through a Google Apps Script web app."""
import json
import logging
import threading
import urllib.request

import settings


def is_configured():
    return bool(settings.get("GOOGLE_SCRIPT_URL") and settings.get("GOOGLE_SCRIPT_SECRET"))


def deliver(to, subject, message):
    """Send now. Raises an error if the email was not accepted."""
    data = {"secret": settings.get("GOOGLE_SCRIPT_SECRET"),
            "to": to, "subject": subject, "message": message}
    request = urllib.request.Request(
        settings.get("GOOGLE_SCRIPT_URL"), data=json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        reply = response.read().decode("utf-8", "replace").strip()
    if reply != "sent":
        raise RuntimeError("Google script did not send the email: " + reply[:200])


def _background(*args):
    try:
        deliver(*args)
    except Exception:
        logging.getLogger(__name__).exception("Could not send the OTP email")


def send_email(to, subject, message):
    """Send in the background so the web page does not wait."""
    threading.Thread(target=_background, args=(to, subject, message), daemon=True).start()
