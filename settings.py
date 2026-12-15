"""Read private settings from environment variables (Render) or otp_settings.json (your PC)."""
import json
import os

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "otp_settings.json")


def get(name):
    if name in os.environ:
        return os.environ[name].strip()
    try:
        with open(PATH, encoding="utf-8-sig") as file:
            return str(json.load(file).get(name, "")).strip()
    except FileNotFoundError:
        return ""
    except (ValueError, AttributeError):
        print("WARNING: otp_settings.json is not valid. Check the quotes and commas.", flush=True)
        return ""
