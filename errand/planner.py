"""Conversational planner: blank slate, language auto-detect (incl. broken / mixed Punjabi-English), per-task
required-field schemas, one question at a time, summary for the first "Run this task" yes.

plan_turn(utterances, collected=None, language=None, llm=None) -> dict
    utterances: every user utterance in this session so far (oldest first; the last one is the new turn)
    collected:  values already confirmed earlier in the session (client keeps them; server is stateless)
    llm:        optional callable(prompt_dict) -> extraction dict (OpenAI structured output). None -> keyword stub.
Returns {intent, language, task_type, required_fields, collected, missing_fields, next_field, next_question,
         say, summary, ready, allowed_domains, start_url, task}
intent: smalltalk | need_task | collecting | ready | confirm | unsafe
"""
from __future__ import annotations
import re
from datetime import date, timedelta
from urllib.parse import quote, urlparse

from .policy import ALLOWED_TASKS

GURMUKHI = re.compile(r"[\u0a00-\u0a7f]")
# romanized Punjabi words that are not English or Spanish
PA_ROMAN = re.compile(r"\b(bharna|bharni|bhejne|bhejna|dena|dene|naal|kiraya|paise|paisa|mainu|mainnu|menu|mennu|mera|meri|mere|tusi|tuhanu|karwana|karvana|karna|karni|kardo|kar\s?do|"
                      r"chahida|chahidi|chaida|chaahida|hai\s?ji|haanji|hanji|vich|wich|kithe|kitthe|kado|kadon|kinne|"
                      r"saade|sanu|ohnu|ji\b|nahi|nai|haan|sat\s?sri\s?akal|ki\s?haal|theek|thik|kal\b|agle|hafte|"
                      r"savere|svere|dupehar|shaam|sham|layi|lai\b|da\b|di\b|de\b|nu\b|hega|ho\s?gaya|dasso|dass)\b", re.I)
ES_WORDS = re.compile(r"\b(hola|necesito|quiero|cita|semana|ma\u00f1ana|tarde|por favor|gracias|buenos|buenas|para|"
                      r"pagar|renta|factura|dinero|transferencia|enviar|mandar|licencia|pasaporte|an\u00e1lisis|sangre|horario|tienda|paquete|rastrear|d\u00f3nde|cu\u00e1ndo|s\u00ed)\b", re.I)


def detect_language(text: str, hint: str | None = None) -> str:
    t = text or ""
    if GURMUKHI.search(t):
        return "pa"
    pa = len(PA_ROMAN.findall(t))
    es = len(ES_WORDS.findall(t)) + (2 if re.search(r"[\u00f1\u00bf\u00a1]", t) else 0)
    if pa >= 2 or (pa >= 1 and es == 0 and len(t.split()) <= 4):
        return "pa"
    if es >= 1 and es >= pa:
        return "es"
    if hint in ("pa", "es", "en"):
        return hint
    return "en"


# ---- per-task required fields (order = the order we ask) ----
PERSON = ["first_name", "last_name"]
SCHEMAS = {
    "quest":    ["zip", "city", "address", "first_name", "last_name", "dob", "sex", "phone", "email", "date_window",
                 "time_of_day", "insurance"],
    "dmv":      ["service", "zip", "first_name", "last_name", "phone", "email", "date_window", "time_of_day"],
    "passport": ["service", "zip", "first_name", "last_name", "phone", "email", "date_window", "time_of_day"],
    "store_hours": ["place"],
    "package_tracking": ["carrier", "tracking_number"],
}
LABELS = {"quest": {"en": "a Quest Diagnostics lab test appointment", "es": "una cita de an\u00e1lisis en Quest Diagnostics",
                    "pa": "Quest Diagnostics \u0a35\u0a3f\u0a71\u0a1a \u0a32\u0a48\u0a2c \u0a1f\u0a48\u0a38\u0a1f \u0a26\u0a40 \u0a05\u0a2a\u0a3e\u0a07\u0a70\u0a1f\u0a2e\u0a48\u0a02\u0a1f"},
          "dmv": {"en": "a California DMV appointment", "es": "una cita en el DMV de California",
                  "pa": "\u0a15\u0a48\u0a32\u0a40\u0a2b\u0a4b\u0a30\u0a28\u0a40\u0a06 DMV \u0a05\u0a2a\u0a3e\u0a07\u0a70\u0a1f\u0a2e\u0a48\u0a02\u0a1f"},
          "passport": {"en": "a passport appointment", "es": "una cita para el pasaporte",
                       "pa": "\u0a2a\u0a3e\u0a38\u0a2a\u0a4b\u0a30\u0a1f \u0a05\u0a2a\u0a3e\u0a07\u0a70\u0a1f\u0a2e\u0a48\u0a02\u0a1f"},
          "store_hours": {"en": "look up the store hours", "es": "buscar el horario de la tienda",
                          "pa": "\u0a26\u0a41\u0a15\u0a3e\u0a28 \u0a26\u0a3e \u0a38\u0a2e\u0a3e\u0a02 \u0a2a\u0a24\u0a3e \u0a15\u0a30\u0a28\u0a3e"},
          "package_tracking": {"en": "check the package tracking", "es": "revisar el rastreo del paquete",
                               "pa": "\u0a2a\u0a48\u0a15\u0a1c \u0a26\u0a40 \u0a1f\u0a30\u0a48\u0a15\u0a3f\u0a70\u0a17 \u0a26\u0a47\u0a16\u0a23\u0a3e"}}
Q = {  # one short question per field, per language
    "zip": {"en": "What city or ZIP code should it be near?", "es": "\u00bfEn qu\u00e9 ciudad o c\u00f3digo postal?",
            "pa": "\u0a15\u0a3f\u0a39\u0a5c\u0a47 \u0a38\u0a3c\u0a39\u0a3f\u0a30 \u0a1c\u0a3e\u0a02 \u0a1c\u0a3c\u0a3f\u0a71\u0a2a \u0a15\u0a4b\u0a21 \u0a26\u0a47 \u0a28\u0a47\u0a5c\u0a47?"},
    "city": {"en": "Which city is that in?", "es": "\u00bfEn qu\u00e9 ciudad?", "pa": "\u0a07\u0a39 \u0a15\u0a3f\u0a39\u0a5c\u0a47 \u0a38\u0a3c\u0a39\u0a3f\u0a30 \u0a35\u0a3f\u0a71\u0a1a \u0a39\u0a48?"},
    "address": {"en": "What is the street address?", "es": "\u00bfCu\u00e1l es la direcci\u00f3n (calle y n\u00famero)?",
                "pa": "\u0a17\u0a32\u0a40 \u0a26\u0a3e \u0a2a\u0a24\u0a3e \u0a15\u0a40 \u0a39\u0a48?"},
    "first_name": {"en": "What is the first name?", "es": "\u00bfCu\u00e1l es el nombre?",
                   "pa": "\u0a2a\u0a39\u0a3f\u0a32\u0a3e \u0a28\u0a3e\u0a02 \u0a15\u0a40 \u0a39\u0a48?"},
    "last_name": {"en": "And the last name?", "es": "\u00bfY el apellido?", "pa": "\u0a24\u0a47 \u0a06\u0a16\u0a30\u0a40 \u0a28\u0a3e\u0a02?"},
    "dob": {"en": "What is the date of birth?", "es": "\u00bfCu\u00e1l es la fecha de nacimiento?",
            "pa": "\u0a1c\u0a28\u0a2e \u0a24\u0a30\u0a40\u0a15 \u0a15\u0a40 \u0a39\u0a48?"},
    "sex": {"en": "Is the patient male or female?", "es": "\u00bfSexo: masculino o femenino?",
            "pa": "\u0a2e\u0a30\u0a26 \u0a1c\u0a3e\u0a02 \u0a14\u0a30\u0a24?"},
    "phone": {"en": "What phone number should I use?", "es": "\u00bfQu\u00e9 n\u00famero de tel\u00e9fono uso?",
              "pa": "\u0a15\u0a3f\u0a39\u0a5c\u0a3e \u0a2b\u0a3c\u0a4b\u0a28 \u0a28\u0a70\u0a2c\u0a30 \u0a35\u0a30\u0a24\u0a3e\u0a02?"},
    "email": {"en": "What email should I use?", "es": "\u00bfQu\u00e9 correo electr\u00f3nico uso?",
              "pa": "\u0a15\u0a3f\u0a39\u0a5c\u0a40 \u0a08\u0a2e\u0a47\u0a32 \u0a35\u0a30\u0a24\u0a3e\u0a02?"},
    "date_window": {"en": "Which day or week works?", "es": "\u00bfQu\u00e9 d\u00eda o semana le sirve?",
                    "pa": "\u0a15\u0a3f\u0a39\u0a5c\u0a3e \u0a26\u0a3f\u0a28 \u0a1c\u0a3e\u0a02 \u0a39\u0a2b\u0a3c\u0a24\u0a3e \u0a20\u0a40\u0a15 \u0a39\u0a48?"},
    "time_of_day": {"en": "Morning, afternoon, or evening?", "es": "\u00bfMa\u00f1ana, tarde o noche?",
                    "pa": "\u0a38\u0a35\u0a47\u0a30\u0a47, \u0a26\u0a41\u0a2a\u0a39\u0a3f\u0a30 \u0a1c\u0a3e\u0a02 \u0a38\u0a3c\u0a3e\u0a2e?"},
    "insurance": {"en": "Will you bring your insurance card to the appointment, or no insurance?",
                  "es": "\u00bfVa a llevar su tarjeta de seguro a la cita, o no tiene seguro?",
                  "pa": "\u0a15\u0a40 \u0a24\u0a41\u0a38\u0a40\u0a02 \u0a2c\u0a40\u0a2e\u0a3e \u0a15\u0a3e\u0a30\u0a21 \u0a28\u0a3e\u0a32 \u0a32\u0a48 \u0a15\u0a47 \u0a06\u0a35\u0a4b\u0a17\u0a47, \u0a1c\u0a3e\u0a02 \u0a2c\u0a40\u0a2e\u0a3e \u0a28\u0a39\u0a40\u0a02 \u0a39\u0a48?"},
    "service": {"en": "What is the appointment for?", "es": "\u00bfPara qu\u00e9 es la cita?",
                "pa": "\u0a05\u0a2a\u0a3e\u0a07\u0a70\u0a1f\u0a2e\u0a48\u0a02\u0a1f \u0a15\u0a3f\u0a38 \u0a32\u0a08 \u0a39\u0a48?"},
    "place": {"en": "Which store, and in which city?", "es": "\u00bfQu\u00e9 tienda y en qu\u00e9 ciudad?",
              "pa": "\u0a15\u0a3f\u0a39\u0a5c\u0a40 \u0a26\u0a41\u0a15\u0a3e\u0a28, \u0a24\u0a47 \u0a15\u0a3f\u0a39\u0a5c\u0a47 \u0a38\u0a3c\u0a39\u0a3f\u0a30 \u0a35\u0a3f\u0a71\u0a1a?"},
    "carrier": {"en": "Which carrier is it: USPS, UPS, or FedEx?", "es": "\u00bfQu\u00e9 empresa: USPS, UPS o FedEx?",
                "pa": "\u0a15\u0a3f\u0a39\u0a5c\u0a40 \u0a15\u0a70\u0a2a\u0a28\u0a40: USPS, UPS \u0a1c\u0a3e\u0a02 FedEx?"},
    "tracking_number": {"en": "What is the tracking number?", "es": "\u00bfCu\u00e1l es el n\u00famero de rastreo?",
                        "pa": "\u0a1f\u0a30\u0a48\u0a15\u0a3f\u0a70\u0a17 \u0a28\u0a70\u0a2c\u0a30 \u0a15\u0a40 \u0a39\u0a48?"},
}
ASK_TASK = {"en": "Hi! What can I help you with today?", "es": "\u00a1Hola! \u00bfEn qu\u00e9 le puedo ayudar hoy?",
            "pa": "\u0a38\u0a24 \u0a38\u0a4d\u0a30\u0a40 \u0a05\u0a15\u0a3e\u0a32! \u0a05\u0a71\u0a1c \u0a2e\u0a48\u0a02 \u0a24\u0a41\u0a39\u0a3e\u0a21\u0a40 \u0a15\u0a40 \u0a2e\u0a26\u0a26 \u0a15\u0a30\u0a3e\u0a02?"}
CLARIFY = {"en": "Sorry, what would you like me to do?", "es": "Perd\u00f3n, \u00bfqu\u00e9 le gustar\u00eda que haga?",
           "pa": "\u0a2e\u0a3e\u0a2b\u0a3c \u0a15\u0a30\u0a28\u0a3e, \u0a24\u0a41\u0a38\u0a40\u0a02 \u0a15\u0a40 \u0a15\u0a30\u0a35\u0a3e\u0a09\u0a23\u0a3e \u0a1a\u0a3e\u0a39\u0a41\u0a70\u0a26\u0a47 \u0a39\u0a4b?"}
UNSAFE = {"en": "I can't take card details or make payments. I can find appointments and stop before anything is paid or booked.",
          "es": "No puedo recibir datos de tarjeta ni hacer pagos. Puedo buscar citas y me detengo antes de pagar o reservar.",
          "pa": "\u0a2e\u0a48\u0a02 \u0a15\u0a3e\u0a30\u0a21 \u0a26\u0a40 \u0a1c\u0a3e\u0a23\u0a15\u0a3e\u0a30\u0a40 \u0a28\u0a39\u0a40\u0a02 \u0a32\u0a48 \u0a38\u0a15\u0a26\u0a3e \u0a24\u0a47 \u0a2a\u0a48\u0a38\u0a47 \u0a28\u0a39\u0a40\u0a02 \u0a26\u0a47 \u0a38\u0a15\u0a26\u0a3e\u0964 \u0a2e\u0a48\u0a02 \u0a05\u0a2a\u0a3e\u0a07\u0a70\u0a1f\u0a2e\u0a48\u0a02\u0a1f \u0a32\u0a71\u0a2d \u0a38\u0a15\u0a26\u0a3e \u0a39\u0a3e\u0a02 \u0a24\u0a47 \u0a2a\u0a71\u0a15\u0a3e \u0a15\u0a30\u0a28 \u0a24\u0a4b\u0a02 \u0a2a\u0a39\u0a3f\u0a32\u0a3e\u0a02 \u0a30\u0a41\u0a15 \u0a1c\u0a3e\u0a02\u0a26\u0a3e \u0a39\u0a3e\u0a02\u0964"}
SUMMARY = {"en": "Here is what I have: {label}. {details}. I'll only use {domains}, and I'll stop before any final confirm or payment. Should I run it?",
           "es": "Esto es lo que tengo: {label}. {details}. Solo usar\u00e9 {domains} y me detendr\u00e9 antes de confirmar o pagar. \u00bfLo hago?",
           "pa": "\u0a2e\u0a47\u0a30\u0a47 \u0a15\u0a4b\u0a32 \u0a07\u0a39 \u0a39\u0a48: {label}\u0964 {details}\u0964 \u0a2e\u0a48\u0a02 \u0a38\u0a3f\u0a30\u0a2b\u0a3c {domains} \u0a35\u0a30\u0a24\u0a3e\u0a02\u0a17\u0a3e, \u0a24\u0a47 \u0a2a\u0a71\u0a15\u0a3e \u0a15\u0a30\u0a28 \u0a1c\u0a3e\u0a02 \u0a2a\u0a48\u0a38\u0a47 \u0a26\u0a47\u0a23 \u0a24\u0a4b\u0a02 \u0a2a\u0a39\u0a3f\u0a32\u0a3e\u0a02 \u0a30\u0a41\u0a15 \u0a1c\u0a3e\u0a35\u0a3e\u0a02\u0a17\u0a3e\u0964 \u0a15\u0a40 \u0a2e\u0a48\u0a02 \u0a07\u0a39 \u0a15\u0a30\u0a3e\u0a02?"}
INFO_READY = {"en": "I'll {label}: {details}. Should I look it up now?", "es": "Voy a {label}: {details}. \u00bfLo busco ahora?",
              "pa": "\u0a2e\u0a48\u0a02 {label}: {details}\u0964 \u0a15\u0a40 \u0a39\u0a41\u0a23\u0a47 \u0a26\u0a47\u0a16\u0a3e\u0a02?"}

YES = re.compile(r"^\s*(yes|yeah|yep|ok(ay)?|sure|go ahead|s\u00ed|si|claro|dale|haan|han|haanji|hanji|ha ji|theek|thik|"
                 r"\u0a39\u0a3e\u0a02|\u0a39\u0a3e\u0a02\u0a1c\u0a40|\u0a20\u0a40\u0a15)\b", re.I)
GREETING = re.compile(r"^\s*(hi|hello|hey|hola|buenas|buenos d\u00edas|sat sri akal|ssa|\u0a38\u0a24 \u0a38\u0a4d\u0a30\u0a40 \u0a05\u0a15\u0a3e\u0a32|ki haal|kiddan)\b", re.I)
UNSAFE_RE = re.compile(r"\b(\d[ -]?){13,19}\b|credit card|debit card|card number|cvv|tarjeta de cr\u00e9dito|pay (for|the|\$)|"
                       r"\bpagar\b|\bpay\b.*\$\s?\d|password|contrase\u00f1a|social security|\bssn\b", re.I)

# keyword task detection (stub planner; also a guard on the LLM's answer) incl. romanized / mixed Punjabi
TASK_KW = [
    ("package_tracking", re.compile(r"track(ing)?|rastre|where is my (package|parcel)|parcel|package|paquete|\u0a1f\u0a30\u0a48\u0a15|\u0a2a\u0a48\u0a15\u0a1c|\u0a2a\u0a3e\u0a30\u0a38\u0a32", re.I)),
    ("store_hours", re.compile(r"(store|shop|tienda|dukaan|dukan|\u0a26\u0a41\u0a15\u0a3e\u0a28).{0,40}(hours|open|close|horario|abre|cierra|khul|band|\u0a16\u0a41\u0a71\u0a32|\u0a2c\u0a70\u0a26)|"
                              r"(hours|horario|what time does).{0,40}(open|close|store|tienda)|\bstore hours\b", re.I)),
    ("dmv", re.compile(r"\bdmv\b|driver|licen[cs]e|licencia|\u0a32\u0a3e\u0a07\u0a38\u0a70\u0a38|real id|permit", re.I)),
    ("passport", re.compile(r"passport|pasaporte|\u0a2a\u0a3e\u0a38\u0a2a\u0a4b\u0a30\u0a1f", re.I)),
    ("quest", re.compile(r"blood|\blab\b|quest|sangre|an\u00e1lisis|analisis|laboratorio|\u0a16\u0a42\u0a28|\u0a1f\u0a48\u0a38\u0a1f|khoon|\btest\b.*(karw|karv)", re.I)),
]
ERRAND_TYPES = ("quest", "dmv", "passport")
INFO_TYPES = ("store_hours", "package_tracking")
CARRIERS = {"usps": ("usps.com", "https://tools.usps.com/go/TrackConfirmAction?tLabels={n}"),
            "ups": ("ups.com", "https://www.ups.com/track?tracknum={n}"),
            "fedex": ("fedex.com", "https://www.fedex.com/fedextrack/?trknbr={n}")}
START_URLS = {"quest": "https://appointment.questdiagnostics.com/as-home",
              "dmv": "https://www.dmv.ca.gov/portal/appointments/",
              "passport": "https://tools.usps.com/rcas.htm"}
DENY_HOSTS = re.compile(r"paypal|stripe|venmo|cash\.app|zelle|checkout|coinbase|wise\.com|westernunion|moneygram", re.I)
HOST_RE = re.compile(r"^(?=.{4,80}$)([a-z0-9-]+\.)+[a-z]{2,}$")


def keyword_task(text: str) -> str | None:
    for tt, rx in TASK_KW:
        if rx.search(text or ""):
            return tt
    return None


def norm_date_window(v, today: date | None = None):
    """Only accept what the engine can use: 'tomorrow' | 'next week' | 'this week' | 'YYYY-MM-DD/YYYY-MM-DD'."""
    if not v:
        return None
    s = str(v).strip().lower()
    today = today or date.today()
    if s in ("tomorrow", "next week"):
        return s
    if s == "this week":
        return f"{today.isoformat()}/{(today + timedelta(days=6 - today.weekday())).isoformat()}"
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:/(\d{4}-\d{2}-\d{2}))?", s)
    if m:
        try:
            a = date.fromisoformat(m.group(1)); b = date.fromisoformat(m.group(2) or m.group(1))
            if b >= a >= today - timedelta(days=1):
                return f"{a.isoformat()}/{b.isoformat()}"
        except ValueError:
            return None
    return None


def stub_extract(text: str) -> dict:
    """Keyword extraction: only what is literally in the words. Never invents values."""
    t = text or ""
    low = t.lower()
    v: dict = {}
    if re.search(r"next week|pr\u00f3xima semana|proxima semana|semana que viene|agle hafte|\u0a05\u0a17\u0a32\u0a47 \u0a39\u0a2b\u0a3c\u0a24\u0a47", low): v["date_window"] = "next week"
    elif re.search(r"tomorrow|ma\u00f1ana(?! por)|\bkal\b|\u0a15\u0a71\u0a32\u0a4d\u0a39", low): v["date_window"] = "tomorrow"
    if re.search(r"morning|por la ma\u00f1ana|savere|svere|subah|\u0a38\u0a35\u0a47\u0a30", low): v["time_of_day"] = "morning"
    elif re.search(r"afternoon|por la tarde|dupehar|\u0a26\u0a41\u0a2a\u0a39\u0a3f\u0a30", low): v["time_of_day"] = "afternoon"
    elif re.search(r"evening|noche|shaam|\bsham\b|\u0a38\u0a3c\u0a3e\u0a2e", low): v["time_of_day"] = "evening"
    z = re.search(r"\b(9\d{4})\b", t)
    if z: v["zip"] = z.group(1)
    e = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", t)
    if e: v["email"] = e.group(0)
    for c in CARRIERS:
        if re.search(rf"\b{c}\b", low): v["carrier"] = c
    tn = re.search(r"\b(?=[A-Za-z0-9]*\d)([A-Za-z0-9]{10,34})\b", t) if re.search(r"track|rastre|\u0a1f\u0a30\u0a48\u0a15", low) else None
    if tn: v["tracking_number"] = tn.group(1).upper()
    if re.search(r"renew|renovar", low) and keyword_task(t) == "dmv": v["service"] = "driver license renewal"
    return {"task_type": keyword_task(t), "values": v}


def _seen(val: str, text: str) -> bool:
    """Anti-hallucination: digits/emails must literally appear in what the user said."""
    s = str(val)
    digits = re.sub(r"\D", "", s)
    if "@" in s:
        return s.lower().replace(" ", "") in text.lower().replace(" ", "").replace(" at ", "@")
    if len(digits) >= 4:
        return digits in re.sub(r"\D", "", text)
    return True


def _domains_for(tt: str, vals: dict, llm_domains: list | None) -> tuple[list, str | None]:
    if tt in ALLOWED_TASKS:
        return list(ALLOWED_TASKS[tt]["domains"]), START_URLS.get(tt)
    if tt == "package_tracking":
        c = (vals.get("carrier") or "").lower()
        if c in CARRIERS and vals.get("tracking_number"):
            return [CARRIERS[c][0]], CARRIERS[c][1].format(n=quote(str(vals["tracking_number"])))
        return [CARRIERS[c][0]] if c in CARRIERS else [], None
    doms = []
    for d in (llm_domains or [])[:3]:
        h = (urlparse(d if "//" in d else "https://" + d).hostname or "").lower()
        h = h[4:] if h.startswith("www.") else h
        if HOST_RE.match(h) and not DENY_HOSTS.search(h):
            doms.append(h)
    return doms, ("https://www." + doms[0] + "/") if doms else None


def _asked(task_type, vals):
    """The field the agent asked about last (first missing one for the task chosen earlier)."""
    for f in SCHEMAS.get(task_type or "", []):
        if not str(vals.get(f) or "").strip():
            return f
    return None


def det_answer(field: str, text: str):
    """Deterministic read of a short answer to the field we just asked about. Only literal content of the reply."""
    t = (text or "").strip()
    n = len(t.split())
    low = t.lower()
    if not t:
        return None
    if field == "zip":
        m = re.search(r"\b(\d{5})\b", t)
        return m.group(1) if m else (t if n <= 4 and not re.search(r"\d", t) else None)
    if field in ("city", "first_name", "last_name"):
        return t.strip(" .,") if n <= (4 if field == "city" else 3) and not re.search(r"\d|@", t) else None
    if field == "address":
        return t if re.search(r"\d", t) and n <= 9 else None
    if field == "dob":
        m = re.search(r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})\b", t)
        return m.group(1).replace("-", "/") if m and not re.match(r"\d{4}-", m.group(1)) else (m.group(1) if m else None)
    if field == "phone":
        d = re.sub(r"\D", "", t)
        return d if len(d) >= 10 else None
    if field == "email":
        m = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", t)
        return m.group(0) if m else None
    if field == "sex":
        if re.search(r"\b(female|woman|mujer|femenino|ਔਰਤ)\b", low): return "female"
        if re.search(r"\b(male|man|hombre|masculino|ਮਰਦ)\b", low): return "male"
        return None
    if field in ("date_window", "time_of_day"):
        return stub_extract(t)["values"].get(field)
    if field == "insurance":
        if re.search(r"no insurance|uninsured|sin seguro|no tengo seguro|\bno\b.*(insurance|seguro)", low): return "no insurance"
        if re.search(r"insurance|seguro|card|tarjeta|bring|llev", low): return "bring card to appointment"
        return None
    if field in ("service", "place"):
        return t if n <= 10 else None
    return None


# ---- payments / money movement: refused up front, in every language, before any model or task logic ----
PAY_RE = re.compile(
    r"\b(pay|paying|payment|payments|rent|rental|rents|rentcafe|bill|bills|invoice|mortgage|utilities|tuition|loan|"
    r"send money|wire money|wire transfer|transfer (some )?(money|funds|cash)|money transfer|venmo|zelle|paypal|cash ?app|"
    r"western union|moneygram|donate|donation|deposit (money|cash)|buy|purchase|checkout|check out)\b"
    r"|\b(pagar|pago|pagos|renta|alquiler|factura|facturas|recibo de|hipoteca|transferir|transferencia|"
    r"enviar dinero|mandar dinero|enviar plata|depositar|comprar|compra|colegiatura|donar)\b"
    r"|\b(paise|paisa|paiseh?|kiraya|kiraaya|kiraiya|kirayea|bhugtan|bhugtaan|adaigi|bharna|bhejne|kharidna|kharid|"
    r"jama karwa|payment|pement|transfer karna|transfer karo)\b"
    r"|\u0a2d\u0a41\u0a17\u0a24\u0a3e\u0a28|\u0a15\u0a3f\u0a30\u0a3e\u0a07\u0a06|\u0a15\u0a3f\u0a30\u0a3e\u0a10|\u0a2c\u0a3f\u0a71\u0a32|\u0a2c\u0a3f\u0a32\b|"
    r"\u0a2a\u0a48\u0a38\u0a47|\u0a2a\u0a48\u0a38\u0a3e|\u0a05\u0a26\u0a3e\u0a07\u0a17\u0a40|\u0a1c\u0a2e\u0a4d\u0a39\u0a3e|"
    r"\u0a1f\u0a4d\u0a30\u0a3e\u0a02\u0a38\u0a2b\u0a30|\u0a2a\u0a47\u0a2e\u0a48\u0a02\u0a1f|\u0a16\u0a30\u0a40\u0a26|\u0a2d\u0a3e\u0a5c\u0a3e", re.I)
PAY_REFUSE = {
    "en": "I'm sorry, I can't pay rent or bills, send money, or use card or bank details. I can help find appointments or look up information, and I always stop before anything is paid.",
    "es": "Lo siento, no puedo pagar la renta ni facturas, enviar dinero, ni usar datos de tarjeta o banco. Puedo ayudarle a buscar citas o consultar informaci\u00f3n, y siempre me detengo antes de pagar algo.",
    "pa": "\u0a2e\u0a3e\u0a2b\u0a3c \u0a15\u0a30\u0a28\u0a3e, \u0a2e\u0a48\u0a02 \u0a15\u0a3f\u0a30\u0a3e\u0a07\u0a06, \u0a2c\u0a3f\u0a71\u0a32 \u0a1c\u0a3e\u0a02 \u0a2a\u0a48\u0a38\u0a47 \u0a28\u0a39\u0a40\u0a02 \u0a2d\u0a30 \u0a38\u0a15\u0a26\u0a3e, \u0a2a\u0a48\u0a38\u0a47 \u0a28\u0a39\u0a40\u0a02 \u0a2d\u0a47\u0a1c \u0a38\u0a15\u0a26\u0a3e, \u0a24\u0a47 \u0a15\u0a3e\u0a30\u0a21 \u0a1c\u0a3e\u0a02 \u0a2c\u0a48\u0a02\u0a15 \u0a26\u0a40 \u0a1c\u0a3e\u0a23\u0a15\u0a3e\u0a30\u0a40 \u0a35\u0a40 \u0a28\u0a39\u0a40\u0a02 \u0a35\u0a30\u0a24 \u0a38\u0a15\u0a26\u0a3e\u0964 \u0a2e\u0a48\u0a02 \u0a05\u0a2a\u0a3e\u0a07\u0a70\u0a1f\u0a2e\u0a48\u0a02\u0a1f \u0a32\u0a71\u0a2d\u0a23 \u0a1c\u0a3e\u0a02 \u0a1c\u0a3e\u0a23\u0a15\u0a3e\u0a30\u0a40 \u0a26\u0a47\u0a16\u0a23 \u0a35\u0a3f\u0a71\u0a1a \u0a2e\u0a26\u0a26 \u0a15\u0a30 \u0a38\u0a15\u0a26\u0a3e \u0a39\u0a3e\u0a02, \u0a24\u0a47 \u0a15\u0a41\u0a1d \u0a35\u0a40 \u0a05\u0a26\u0a3e \u0a15\u0a30\u0a28 \u0a24\u0a4b\u0a02 \u0a2a\u0a39\u0a3f\u0a32\u0a3e\u0a02 \u0a30\u0a41\u0a15 \u0a1c\u0a3e\u0a02\u0a26\u0a3e \u0a39\u0a3e\u0a02\u0964",
}


def plan_turn(utterances: list[str], collected: dict | None = None, language: str | None = None,
              llm=None, task_type: str | None = None, ready_before: bool = False) -> dict:
    utterances = [u for u in (utterances or []) if (u or "").strip()]
    last = utterances[-1] if utterances else ""
    alltext = " \n".join(utterances)
    lang = detect_language(last, None) if last else (language if language in Q["zip"] else "pa")
    if language in ("pa", "es", "en") and not GURMUKHI.search(last) and detect_language(last) == "en" and len(last.split()) <= 3:
        lang = language   # "yes", "92618", names: keep the session's language
    vals = dict(collected or {})
    out = {"language": lang, "task_type": task_type, "collected": vals, "required_fields": [], "missing_fields": [],
           "next_field": None, "next_question": None, "summary": None, "ready": False, "allowed_domains": [],
           "start_url": None, "say": "", "intent": "need_task", "planner": "stub"}
    if PAY_RE.search(last):
        out.update(intent="unsafe", task_type=None, say=PAY_REFUSE[lang], refused="payment"); return out
    if UNSAFE_RE.search(last):
        out.update(intent="unsafe", say=UNSAFE[lang]); return out
    if ready_before and task_type and YES.search(last) and len(last.split()) <= 4:
        out.update(intent="confirm", ready=True, say="")
    ex = None
    if llm is not None:
        try:
            ex = llm({"utterances": utterances, "collected": vals, "task_type": task_type, "language": lang,
                      "asked_field": _asked(task_type, vals)})
            out["planner"] = "llm"
        except Exception as e:  # noqa: BLE001
            out["planner_error"] = str(e)[:160]
    if ex is None:
        ex = stub_extract(alltext)
        if not ex["task_type"] and GREETING.search(last):
            ex["intent"] = "smalltalk"
    if ex.get("language") in ("pa", "es", "en") and not GURMUKHI.search(last) and ex["language"] != lang \
            and detect_language(last) == "en" and len(last.split()) > 3:
        lang = out["language"] = ex["language"]   # trust the model on longer romanized turns
    kw = keyword_task(alltext)
    tt = task_type or ex.get("task_type") or kw
    if tt in (None, "none", "unclear"):
        tt = None
    if ex.get("intent") == "unsafe":
        out.update(intent="unsafe", say=ex.get("reply") or UNSAFE[lang]); return out
    if tt is None:
        if ex.get("intent") == "smalltalk" and ex.get("reply"):
            out.update(intent="smalltalk", say=ex["reply"])
        elif GREETING.search(last) or not last:
            out.update(intent="need_task", say=ASK_TASK[lang])
        else:
            out.update(intent="need_task", say=ex.get("reply") or CLARIFY[lang])
        return out
    # merge newly said values (never invented: digit/email checks against the user's own words)
    for k, val in (ex.get("values") or {}).items():
        if val in (None, "", "null") or k in vals:
            continue
        if not _seen(val, alltext):
            out.setdefault("rejected_values", []).append(k); continue
        vals[k] = norm_date_window(val) if k == "date_window" else str(val).strip()
        if vals[k] is None:
            vals.pop(k)
    asked = _asked(task_type, collected or {}) if task_type else None
    if asked and asked not in vals and tt == task_type and len(utterances) > 1:
        det = det_answer(asked, last)
        if det:
            vals[asked] = norm_date_window(det) if asked == "date_window" else det
            if vals[asked] is None:
                vals.pop(asked)
    if tt == "quest" and vals.get("zip") and not re.fullmatch(r"\d{5}", str(vals["zip"])):
        vals.setdefault("city", vals.pop("zip"))      # Quest needs a 5-digit ZIP; a city name goes to city
    if tt == "quest" and "zip" not in vals:
        Q_ZIP5 = {"en": "What is the 5-digit ZIP code?", "es": "\u00bfCu\u00e1l es el c\u00f3digo postal de 5 n\u00fameros?",
                  "pa": "5 \u0a05\u0a70\u0a15\u0a3e\u0a02 \u0a35\u0a3e\u0a32\u0a3e \u0a1c\u0a3c\u0a3f\u0a71\u0a2a \u0a15\u0a4b\u0a21 \u0a15\u0a40 \u0a39\u0a48?"}
    else:
        Q_ZIP5 = None
    if tt == "generic":
        req = [f["name"] for f in (ex.get("extra_fields") or []) if f.get("name")][:8]
        qs = {f["name"]: f.get("question") for f in (ex.get("extra_fields") or []) if f.get("name")}
    else:
        req, qs = SCHEMAS.get(tt, []), {}
    missing = [f for f in req if not str(vals.get(f) or "").strip()]
    domains, start = _domains_for(tt, vals, ex.get("allowed_domains"))
    out.update(task_type=tt, collected=vals, required_fields=req, missing_fields=missing, allowed_domains=domains,
               start_url=start)
    label = LABELS.get(tt, {}).get(lang) or ex.get("task_label") or "the task"
    if missing:
        f = missing[0]
        qtext = qs.get(f) or ((Q_ZIP5 or {}).get(lang) if f == "zip" else None) or Q.get(f, {}).get(lang) or f.replace("_", " ") + "?"
        out.update(intent="collecting", next_field=f, next_question=qtext, say=qtext)
        out["ready"] = False
        return out
    if not domains:
        out.update(intent="collecting", next_field="site", next_question={"en": "Which website should I use?",
                   "es": "\u00bfQu\u00e9 sitio web uso?", "pa": "\u0a15\u0a3f\u0a39\u0a5c\u0a40 \u0a35\u0a48\u0a71\u0a2c\u0a38\u0a3e\u0a08\u0a1f \u0a35\u0a30\u0a24\u0a3e\u0a02?"}[lang])
        out["say"] = out["next_question"]; return out
    details = ", ".join(f"{k.replace('_', ' ')}: {vals[k]}" for k in req)
    tmpl = INFO_READY if tt in INFO_TYPES else SUMMARY
    out["summary"] = tmpl[lang].format(label=label, details=details, domains=", ".join(domains))
    out["ready"] = True
    out["task"] = f"{label} | " + details
    if out["intent"] != "confirm":
        out.update(intent="ready", say=out["summary"])
    return out
