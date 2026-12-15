"""Get free reading text about a topic from Wikipedia (no API key, no AI)."""
import json
import re
import urllib.parse
import urllib.request

API = "https://en.wikipedia.org/w/api.php"


def _call(params):
    url = API + "?" + urllib.parse.urlencode(dict(params, format="json", formatversion=2))
    request = urllib.request.Request(
        url, headers={"User-Agent": "SmartExam/1.0 (college exam project)"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def clean(text):
    text = re.split(r"\n==+ *(?:See also|References|Notes|External links|Further reading) *==+", text)[0]
    text = re.sub(r"(?m)^=+.*=+\s*$", " ", text)              # headings
    for _ in range(2):                                      # remove (bracketed notes)
        text = re.sub(r"\s*\([^()]*\)", "", text)
    return text


def fetch_topic_text(topic, pages=4):
    """Return (text, list_of_page_titles). Raises an error if Wikipedia cannot be reached."""
    found = _call({"action": "query", "list": "search", "srsearch": topic, "srlimit": pages})
    texts, titles = [], []
    for item in found.get("query", {}).get("search", []):
        data = _call({"action": "query", "prop": "extracts", "explaintext": 1,
                      "redirects": 1, "titles": item["title"]})
        for page in data.get("query", {}).get("pages", []):
            if page.get("extract"):
                texts.append(clean(page["extract"]))
                titles.append(page["title"])
    return "\n".join(texts), titles
