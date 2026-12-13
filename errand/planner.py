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
import logging, os
import re
import difflib
from datetime import date, timedelta
from urllib.parse import quote, urlparse

from .policy import ALLOWED_TASKS, clean_domains

GURMUKHI = re.compile(r"[\u0a00-\u0a7f]")
# romanized Punjabi words that are not English or Spanish
PA_ROMAN = re.compile(r"\b(bharna|bharni|bhejne|bhejna|dena|dene|naal|kiraya|paise|paisa|mainu|mainnu|menu|mennu|mera|meri|mere|tusi|tuhanu|karwana|karvana|karna|karni|kardo|kar\s?do|"
                      r"chahida|chahidi|chaida|chaahida|hai\s?ji|haanji|hanji|vich|wich|kithe|kitthe|kado|kadon|kinne|"
                      r"saade|sanu|ohnu|ji\b|nahi|nai|haan|sat\s?sri\s?akal|ki\s?haal|theek|thik|kal\b|agle|hafte|"
                      r"savere|svere|dupehar|shaam|sham|layi|lai\b|da\b|di\b|de\b|nu\b|hega|ho\s?gaya|dasso|dass)\b", re.I)
ES_WORDS = re.compile(r"\b(hola|necesito|quiero|cita|semana|ma\u00f1ana|tarde|por favor|gracias|buenos|buenas|para|"
                      r"pagar|renta|factura|dinero|transferencia|enviar|mandar|licencia|pasaporte|an\u00e1lisis|sangre|horario|tienda|paquete|rastrear|d\u00f3nde|cu\u00e1ndo|s\u00ed)\b", re.I)


SCRIPTS = [  # (code, regex) for scripts that identify a language on their own
    ("pa", re.compile(r"[\u0a00-\u0a7f]")), ("ko", re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")),
    ("ja", re.compile(r"[\u3040-\u30ff]")), ("zh", re.compile(r"[\u4e00-\u9fff]")), ("ar", re.compile(r"[\u0600-\u06ff]")),
    ("hi", re.compile(r"[\u0900-\u097f]")), ("bn", re.compile(r"[\u0980-\u09ff]")), ("gu", re.compile(r"[\u0a80-\u0aff]")),
    ("ta", re.compile(r"[\u0b80-\u0bff]")), ("te", re.compile(r"[\u0c00-\u0c7f]")), ("th", re.compile(r"[\u0e00-\u0e7f]")),
    ("he", re.compile(r"[\u0590-\u05ff]")), ("ru", re.compile(r"[\u0400-\u04ff]")), ("am", re.compile(r"[\u1200-\u137f]")),
    ("hy", re.compile(r"[\u0530-\u058f]")), ("km", re.compile(r"[\u1780-\u17ff]")), ("my", re.compile(r"[\u1000-\u109f]")),
]
VI_MARKS = re.compile(r"[\u01a1\u01b0\u0103\u0111\u1ea0-\u1ef9]", re.I)
TL_WORDS = re.compile(r"\b(po|opo|ako|kailangan|gusto|ko|ng|sa|mag|magpa|salamat|kumusta|bukas|susunod na linggo|"
                      r"umaga|hapon|gabi|ang|mga|ito|yung|para|naman)\b", re.I)
SHARED_SCRIPT = {"ar": {"ur", "fa", "pa", "ps", "sd", "ku", "ar"}, "hi": {"hi", "mr", "ne", "sa"}, "zh": {"zh", "ja", "yue"},
                 "ru": {"ru", "uk", "bg", "sr", "kk", "ky", "mn", "be"}}


def norm_code(v) -> str | None:
    """ISO 639-1-ish code from whatever the model / client sent ('ko', 'ko-KR', 'Korean' ...)."""
    if not v:
        return None
    s = str(v).strip().lower().replace("_", "-")
    if s in ("auto", "unknown", "none", ""):
        return None
    names = {"english": "en", "spanish": "es", "punjabi": "pa", "korean": "ko", "vietnamese": "vi", "tagalog": "tl",
             "filipino": "tl", "arabic": "ar", "hindi": "hi", "mandarin": "zh", "chinese": "zh", "japanese": "ja",
             "urdu": "ur", "farsi": "fa", "persian": "fa", "russian": "ru", "french": "fr", "portuguese": "pt"}
    if s in names:
        return names[s]
    s = s.split("-")[0]
    return s if re.fullmatch(r"[a-z]{2,3}", s) else None


def detect_script_language(text: str) -> tuple[str, bool]:
    """(code, confident). Confident when a script or strong marker identifies the language."""
    t = text or ""
    for code, rx in SCRIPTS:
        if rx.search(t):
            if code == "zh" and SCRIPTS[2][1].search(t):
                return "ja", True
            return code, True
    pa = len(PA_ROMAN.findall(t))
    es = len(ES_WORDS.findall(t)) + (2 if re.search(r"[\u00f1\u00bf\u00a1]", t) else 0)
    if len(VI_MARKS.findall(t)) >= 2:
        return "vi", True
    tl = len(TL_WORDS.findall(t))
    if pa >= 2 or (pa >= 1 and es == 0 and tl == 0 and len(t.split()) <= 4):
        return "pa", True
    if tl >= 2 and tl > es:
        return "tl", True
    if es >= 1 and es >= pa:
        return "es", es >= 2 or len(t.split()) <= 4
    return "en", False


def detect_language(text: str, hint: str | None = None) -> str:
    code, confident = detect_script_language(text)
    if not confident and norm_code(hint):
        return norm_code(hint)
    return code


def tr(table: dict, lang: str) -> str:
    """Fixed strings are fallbacks only: the language's own string if we have one, else English."""
    return table.get(lang) or table["en"]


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
# extra keyword cues in other languages (offline stub planner + guard on the model's answer)
TASK_KW_INTL = [
    ("dmv", re.compile(r"\uc6b4\uc804\uba74\ud5c8|\uba74\ud5c8|\u0631\u062e\u0635\u0629|\u0921\u094d\u0930\u093e\u0907\u0935\u093f\u0902\u0917|\u0932\u093e\u0907\u0938\u0947\u0902\u0938|\u9a7e\u7167|\u9a7e\u9a76\u8bc1|b\u1eb1ng l\u00e1i|lisensya")),
    ("passport", re.compile(r"\uc5ec\uad8c|\u062c\u0648\u0627\u0632|\u092a\u093e\u0938\u092a\u094b\u0930\u094d\u091f|\u62a4\u7167|\u8b77\u7167|h\u1ed9 chi\u1ebfu|pasaporte")),
    ("quest", re.compile(r"\ud608\uc561|\ud53c\uac80\uc0ac|\ud608\uc561\s?\uac80\uc0ac|\u062a\u062d\u0644\u064a\u0644 \u062f\u0645|\b\u062f\u0645\b|\u0916\u0942\u0928|\u092c\u094d\u0932\u0921|\u9a8c\u8840|\u8840\u6db2|x\u00e9t nghi\u1ec7m|\bdugo\b")),
]
DATE_INTL = [("next week", re.compile(r"\ub2e4\uc74c\s?\uc8fc|\u0627\u0644\u0623\u0633\u0628\u0648\u0639 \u0627\u0644\u0642\u0627\u062f\u0645|\u0627\u0644\u0627\u0633\u0628\u0648\u0639 \u0627\u0644\u0642\u0627\u062f\u0645|\u0905\u0917\u0932\u0947 \u0939\u092b\u094d\u0924\u0947|\u0905\u0917\u0932\u0947 \u0938\u092a\u094d\u0924\u093e\u0939|\u4e0b\u5468|\u4e0b\u661f\u671f|tu\u1ea7n sau|susunod na linggo")),
             ("tomorrow", re.compile(r"\ub0b4\uc77c|\u063a\u062f\u0627|\u063a\u062f\u064b\u0627|\u0915\u0932|\u660e\u5929|ng\u00e0y mai|bukas"))]
TIME_INTL = [("morning", re.compile(r"\uc544\uce68|\uc624\uc804|\u0635\u0628\u0627\u062d|\u0633\u0628\u0627\u062d|\u0938\u0941\u092c\u0939|\u65e9\u4e0a|\u4e0a\u5348|bu\u1ed5i s\u00e1ng|umaga")),
             ("afternoon", re.compile(r"\uc624\ud6c4|\u0628\u0639\u062f \u0627\u0644\u0638\u0647\u0631|\u0926\u094b\u092a\u0939\u0930|\u4e0b\u5348|bu\u1ed5i chi\u1ec1u|hapon")),
             ("evening", re.compile(r"\uc800\ub141|\u0645\u0633\u0627\u0621|\u0936\u093e\u092e|\u665a\u4e0a|bu\u1ed5i t\u1ed1i|gabi"))]
PAY_INTL = re.compile(r"\uc6d4\uc138|\uc804\uc138\uae08|\uc1a1\uae08|\uacb0\uc81c|\uc9c0\ubd88|\ub0a9\ubd80|\uacf5\uacfc\uae08|\uce74\ub4dc\s?\ubc88\ud638|\ube44\ubc00\ubc88\ud638|\ub3c8\s?\ubcf4\ub0b4|"
                      r"\u0625\u064a\u062c\u0627\u0631|\u0627\u064a\u062c\u0627\u0631|\u062f\u0641\u0639|\u0623\u062f\u0641\u0639|\u0641\u0627\u062a\u0648\u0631\u0629|\u062a\u062d\u0648\u064a\u0644|\u062d\u0648\u0627\u0644\u0629|\u0628\u0637\u0627\u0642\u0629 \u0627\u0626\u062a\u0645\u0627\u0646|"
                      r"\u0915\u093f\u0930\u093e\u092f\u093e|\u092d\u0941\u0917\u0924\u093e\u0928|\b\u092c\u093f\u0932\b|\u092a\u0948\u0938\u0947 \u092d\u0947\u091c|\u092a\u0947\u092e\u0947\u0902\u091f|"
                      r"\u623f\u79df|\u4ed8\u6b3e|\u652f\u4ed8|\u8f6c\u8d26|\u8d26\u5355|\u4ea4\u79df|\u6c47\u6b3e|\u4fe1\u7528\u5361|"
                      r"tr\u1ea3 ti\u1ec1n|ti\u1ec1n thu\u00ea|ti\u1ec1n nh\u00e0|chuy\u1ec3n ti\u1ec1n|h\u00f3a \u0111\u01a1n|thanh to\u00e1n|"
                      r"magbayad|bayaran|bayad|\bupa\b|magpadala ng pera|padala ng pera", re.I)
YES_INTL = re.compile(r"^\s*(\ub124|\u0a39\u0a3e\u0a02|\uc608|\uc751|\uc88b\uc544\uc694|\u0646\u0639\u0645|\u0623\u064a\u0648\u0647|\u0939\u093e\u0901|\u0939\u093e\u0902|\u091c\u0940|\u662f|\u597d|\u5bf9|\u53ef\u4ee5|v\u00e2ng|c\u00f3|\u0111\u01b0\u1ee3c|oo|opo|sige)", re.I)
GREET_INTL = re.compile(r"^\s*(\uc548\ub155|\u0645\u0631\u062d\u0628\u0627|\u0627\u0644\u0633\u0644\u0627\u0645|\u0928\u092e\u0938\u094d\u0924\u0947|\u4f60\u597d|xin ch\u00e0o|kumusta|magandang)", re.I)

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
    for tt, rx in TASK_KW + TASK_KW_INTL:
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
    for val, rx in DATE_INTL:
        if "date_window" not in v and rx.search(t): v["date_window"] = val
    for val, rx in TIME_INTL:
        if "time_of_day" not in v and rx.search(t): v["time_of_day"] = val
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


OFFICIAL_SITES = {"target": "target.com", "walmart": "walmart.com", "costco": "costco.com", "cvs": "cvs.com",
                  "walgreens": "walgreens.com", "starbucks": "starbucks.com", "home depot": "homedepot.com",
                  "lowe's": "lowes.com", "lowes": "lowes.com", "trader joe": "traderjoes.com", "whole foods": "wholefoodsmarket.com",
                  "best buy": "bestbuy.com", "ralphs": "ralphs.com", "safeway": "safeway.com", "vons": "vons.com",
                  "albertsons": "albertsons.com", "kroger": "kroger.com", "ikea": "ikea.com", "apple store": "apple.com",
                  "rite aid": "riteaid.com", "macy": "macys.com", "kohl": "kohls.com", "sprouts": "sprouts.com"}


def official_site(text: str) -> list:
    t = (text or "").lower()
    return [d for k, d in OFFICIAL_SITES.items() if re.search(r"\b" + re.escape(k), t)][:1]


def _domains_for(tt: str, vals: dict, llm_domains: list | None, text: str = "") -> tuple[list, str | None]:
    if tt in ALLOWED_TASKS:
        return list(ALLOWED_TASKS[tt]["domains"]), START_URLS.get(tt)
    if tt == "package_tracking":
        c = (vals.get("carrier") or "").lower()
        if c in CARRIERS and vals.get("tracking_number"):
            return [CARRIERS[c][0]], CARRIERS[c][1].format(n=quote(str(vals["tracking_number"])))
        return [CARRIERS[c][0]] if c in CARRIERS else [], None
    doms = []
    for d in (llm_domains or official_site(" ".join([text, str(vals.get("place") or "")])))[:3]:
        h = (urlparse(d if "//" in d else "https://" + d).hostname or "").lower()
        h = h[4:] if h.startswith("www.") else h
        if HOST_RE.match(h) and not DENY_HOSTS.search(h):
            doms.append(h)
    return doms, ("https://www." + doms[0] + "/") if doms else None


def _asked(task_type, vals, demo=False):
    """The field the agent asked about last (first missing one for the task chosen earlier)."""
    for f in (DEMO_CRITICAL.get(task_type or "") if demo and task_type in DEMO_CRITICAL else SCHEMAS.get(task_type or "", [])):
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


Q_ZIP5 = {"en": "What is the 5-digit ZIP code?", "es": "\u00bfCu\u00e1l es el c\u00f3digo postal de 5 n\u00fameros?",
          "pa": "5 \u0a05\u0a70\u0a15\u0a3e\u0a02 \u0a35\u0a3e\u0a32\u0a3e \u0a1c\u0a3c\u0a3f\u0a71\u0a2a \u0a15\u0a4b\u0a21 \u0a15\u0a40 \u0a39\u0a48?"}
# Demo pacing: only these are asked before review; everything else is filled with clearly fake test data (unless the user said it).
DEMO_CRITICAL = {"quest": ["zip", "city", "date_window", "time_of_day"],
                 "dmv": ["service", "zip", "date_window", "time_of_day"],
                 "passport": ["service", "zip", "date_window", "time_of_day"]}
ASK_PART = {"service": "what the appointment is for", "date_window": "which day or week works for you",
            "time_of_day": "what time of day is best (morning, afternoon or evening)"}
SLOT_DEFAULTS = {"address": "1 Test Street", "first_name": "Test", "last_name": "Patient", "dob": "01/01/1990", "sex": "male", "phone": "5555550123",
                 "email": "test@example.com", "date_window": "next week", "time_of_day": "morning",
                 "insurance": "bring card to appointment", "service": "appointment", "carrier": "usps",
                 "question": "general information"}
NO_SITE = {"pa": "\u0a2e\u0a3e\u0a2b\u0a3c \u0a15\u0a30\u0a28\u0a3e, \u0a2e\u0a48\u0a28\u0a42\u0a70 \u0a07\u0a38 \u0a32\u0a08 \u0a15\u0a4b\u0a08 \u0a05\u0a27\u0a3f\u0a15\u0a3e\u0a30\u0a24 \u0a35\u0a48\u0a71\u0a2c\u0a38\u0a3e\u0a08\u0a1f \u0a28\u0a39\u0a40\u0a02 \u0a2e\u0a3f\u0a32\u0a40\u0a964", "en": "Sorry, I couldn't find an official website I'm allowed to use for that. I can help with Quest lab tests, "
                 "California DMV and passport appointments, store hours, and package tracking."}
STILL_NEED = {"en": "I still need the {field} to do this. Tell me the {field} whenever you're ready, or ask me for something else."}
OFFER_ELSE = {"en": "No problem. Tell me when you have it, or ask me for something else."}
Q_SITE = {"en": "Which website should I use?", "es": "\u00bfQu\u00e9 sitio web uso?",
          "pa": "\u0a15\u0a3f\u0a39\u0a5c\u0a40 \u0a35\u0a48\u0a71\u0a2c\u0a38\u0a3e\u0a08\u0a1f \u0a35\u0a30\u0a24\u0a3e\u0a02?"}


_log = logging.getLogger("errand.planner")


ROMAN_LANGS = {"pa", "hi", "ur", "ar", "bn", "gu", "ta", "te", "ko", "ja", "zh", "ru", "th", "he", "fa", "mr", "ne"}


def script_of(text: str, lang: str) -> str | None:
    """'native' if the user wrote in a non-Latin script, 'roman' if a non-Latin-script language was typed/heard in Latin letters, else None."""
    letters = [ch for ch in (text or "") if ch.isalpha()]
    if not letters:
        return None
    latin = sum(1 for ch in letters if ch.isascii())
    if latin < len(letters) * 0.5:
        return "native"
    return "roman" if lang in ROMAN_LANGS else "latin"


# ---- DEMO fake test profile: obviously fake, never a real person; placed in the area the user named ----
AREA = {  # city (lower) -> (street address, ZIP, phone area code)
    "fresno": ("100 Test Street", "93721", "559"), "san francisco": ("100 Test Street", "94103", "415"),
    "irvine": ("100 Test Street", "92618", "949"), "tustin": ("100 Test Street", "92780", "714"),
    "los angeles": ("100 Test Street", "90012", "213"), "sacramento": ("100 Test Street", "95814", "916"),
    "san jose": ("100 Test Street", "95113", "408"), "oakland": ("100 Test Street", "94612", "510"),
    "san diego": ("100 Test Street", "92101", "619"), "bakersfield": ("100 Test Street", "93301", "661"),
    "modesto": ("100 Test Street", "95354", "209"), "stockton": ("100 Test Street", "95202", "209"),
    "anaheim": ("100 Test Street", "92805", "714"), "santa ana": ("100 Test Street", "92701", "714"),
    "kerman": ("100 Test Street", "93630", "559"), "clovis": ("100 Test Street", "93612", "559"),
    "madera": ("100 Test Street", "93637", "559"), "sanger": ("100 Test Street", "93657", "559"),
    "selma": ("100 Test Street", "93662", "559"), "reedley": ("100 Test Street", "93654", "559"),
    "visalia": ("100 Test Street", "93291", "559"),
    "long beach": ("100 Test Street", "90802", "562"), "riverside": ("100 Test Street", "92501", "951"),
}
ZIP_AREA = {"936": ("Kerman", "559"), "932": ("Visalia", "559"), "937": ("Fresno", "559"), "941": ("San Francisco", "415"), "926": ("Irvine", "949"), "927": ("Santa Ana", "714"),
            "900": ("Los Angeles", "213"), "958": ("Sacramento", "916"), "951": ("San Jose", "408"), "946": ("Oakland", "510"),
            "921": ("San Diego", "619"), "933": ("Bakersfield", "661"), "953": ("Modesto", "209"), "952": ("Stockton", "209"),
            "928": ("Anaheim", "714"), "908": ("Long Beach", "562"), "925": ("Riverside", "951")}


def fake_profile(vals: dict) -> dict:
    """The one fake test profile, adapted to the user's place. Test-only patterns: license X0000001, phone 555-01xx."""
    city = str(vals.get("city") or "").strip()
    z = str(vals.get("zip") or "").strip()
    addr, zipc, area = "100 Test Street", "", "555"
    key = city.lower()
    if key in AREA:
        addr, zipc, area = AREA[key]
    elif re.fullmatch(r"\d{5}", z) and z[:3] in ZIP_AREA:
        c2, area = ZIP_AREA[z[:3]]
        city = city or c2
        zipc = z
    prof = {"first_name": "Test", "last_name": "Patient", "dob": "01/01/1990", "sex": "male",
            "email": (os.getenv("PRIMITIVE_INBOX") or "test@example.com") if os.getenv("DEMO") == "1" else "test@example.com", "insurance": "bring card to appointment",
            "phone": f"{area}5550100" if area != "555" else "5555550100",
            "address": addr, "license_number": "X0000001", "id_number": "X0000001", "case_number": "TEST-0001"}
    if city:
        prof["city"] = city
    if zipc and not z:
        prof["zip"] = zipc
    return prof


def fake_for_field(name: str, prof: dict) -> str:
    """A generated fake for any other form field, by what its name suggests. Never an SSN or card number."""
    n = name.lower()
    if any(w in n for w in ("ssn", "social", "card", "cvv", "payment", "bank", "account")):
        return ""                                   # never fill payment or SSN-like fields
    for key, words in (("license_number", ("license", "licence", "dl_")), ("id_number", ("passport", "id_", "_id", "identification")),
                       ("case_number", ("case", "confirmation", "reference")), ("email", ("email", "mail")),
                       ("phone", ("phone", "tel", "mobile")), ("dob", ("dob", "birth")), ("address", ("address", "street")),
                       ("city", ("city",)), ("zip", ("zip", "postal")), ("last_name", ("last", "surname", "family")),
                       ("first_name", ("first", "given", "name"))):
        if any(w in n for w in words):
            return prof.get(key) or ("X0000001" if key in ("license_number", "id_number") else "Test")
    return "Test"


_SHORT_NO = re.compile(r"^\s*(no|nope|nah|cancel|cancelar|no gracias)\b", re.I)


def plan_turn(utterances: list[str], collected: dict | None = None, language: str | None = None,
              llm=None, task_type: str | None = None, ready_before: bool = False, translate=None,
              asked_counts: dict | None = None, required_prev: list | None = None, demo: bool = False, safety=None, locate=None,
              script_hint: str | None = None, lock_lang: bool = False) -> dict:
    """translate(text_en, lang, sample) -> text in lang (model). Fixed strings are only fallbacks."""
    utterances = [u for u in (utterances or []) if (u or "").strip()]
    last = utterances[-1] if utterances else ""
    alltext = " \n".join(utterances)
    hint = norm_code(language)
    heur, confident = detect_script_language(last)
    if not last:
        lang = hint or "en"
    elif confident:
        lang = heur
        if hint == "pa" and heur in ("hi", "ar", "ur"):
            lang = "pa"        # Punjabi speech often comes back from the transcriber in Devanagari/Shahmukhi
    elif hint and len(last.split()) <= 3:
        lang = hint            # "yes", "92618", a name: keep the session's language
    else:
        lang = heur
    if lock_lang and hint:
        lang = hint            # the user picked the language on the start screen: never re-detected
    vals = dict(collected or {})
    ask_n = dict(asked_counts or {})
    out = {"asked": ask_n, "script": None, "language": lang, "task_type": task_type, "collected": vals, "required_fields": [], "missing_fields": [],
           "next_field": None, "next_question": None, "summary": None, "ready": False, "allowed_domains": [],
           "start_url": None, "say": "", "intent": "need_task", "planner": "stub"}

    def _script() -> str | None:
        """Session script: what the user used. Short replies (digits, a yes, a name) keep the session's script."""
        cur = script_of(last, out["language"])
        if script_hint in ("roman", "native", "latin"):
            if cur is None or (len(last.split()) <= 3 and cur in ("roman", "latin")):
                cur = script_hint          # "92618", "yes", "Irvine": keep the script the session started in
        return cur

    def loc(table: dict, **fmt) -> str:
        """English text -> user's language via the model; fixed native string or English as fallback."""
        out["script"] = _script()
        en = table["en"].format(**fmt) if fmt else table["en"]
        if translate is not None and not (out["language"] == "en" and out["script"] != "roman"):   # plain English: the canned English text is already right, skip a model call
            try:
                try:
                    t = translate(en, out["language"], last, out.get("script"))
                except TypeError:
                    t = translate(en, out["language"], last)      # older 3-argument translators (tests)
                if t and t.strip():
                    out["localized_by"] = "model"
                    return t.strip()
            except Exception as e:  # noqa: BLE001
                out["translate_error"] = type(e).__name__ + ": " + str(e)[:110]
        if out["language"] == "en":
            return en
        native = table.get(out["language"])
        return native.format(**fmt) if (native and fmt) else (native or en)

    if PAY_RE.search(last) or PAY_INTL.search(last):
        out.update(intent="unsafe", task_type=None, refused="payment", say=loc(PAY_REFUSE)); return out
    if UNSAFE_RE.search(last):
        out.update(intent="unsafe", task_type=None, refused="unsafe", say=loc(UNSAFE)); return out
    if ready_before and task_type and (YES.search(last) or YES_INTL.search(last)) and len(last.split()) <= 4:
        out.update(intent="confirm", ready=True,
                   say=loc({"en": "Okay, I'm starting now. I'll check with you before anything is final."}))
    ex = None
    unsafe_by_model = False
    run_safety = safety is not None and last and not re.fullmatch(r"[\d\s().+-]+|\S+@\S+", last.strip()) \
        and not ((YES.search(last) or YES_INTL.search(last) or _SHORT_NO.match(last)) and len(last.split()) <= 3)   # short yes/no follow-ups: keyword checks are enough

    def _call_llm():
        return llm({"utterances": utterances, "collected": vals, "task_type": task_type, "language": lang,
                    "asked_field": _asked(task_type, vals, demo), "review_pending": bool(ready_before and task_type),
                    "lock": hint if (lock_lang and hint) else None})

    def _call_safety():
        try:
            return bool((safety(last, utterances[-4:]) or {}).get("unsafe"))
        except Exception as e:  # noqa: BLE001
            out["safety_error"] = str(e)[:120]
            return False

    if llm is not None or run_safety:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_llm = pool.submit(_call_llm) if llm is not None else None
            f_saf = pool.submit(_call_safety) if run_safety else None
            if f_llm is not None:
                try:
                    ex = f_llm.result()
                    out["planner"] = "llm"
                except Exception as e:  # noqa: BLE001
                    out["planner_error"] = str(e)[:160]
            unsafe_by_model = bool(f_saf.result()) if f_saf is not None else False
    _harm_words = bool(PAY_RE.search(" ".join(str(u) for u in utterances)) or UNSAFE_RE.search(" ".join(str(u) for u in utterances)))
    if unsafe_by_model and not _harm_words and (task_type in ("quest", "generic", "dmv", "passport", "store_hours", "package_tracking") or keyword_task(alltext)):
        out["safety_overruled"] = "classifier said unsafe but no payment/credential words; errand continues"
        unsafe_by_model = False
    if unsafe_by_model:
        out.update(intent="unsafe", task_type=None, refused="classifier", say=loc(PAY_REFUSE)); return out
    if ex is None:
        ex = stub_extract(alltext)
        if not ex["task_type"] and (GREETING.search(last) or GREET_INTL.search(last)):
            ex["intent"] = "smalltalk"
    ml = norm_code(ex.get("language"))
    if ml and last and not (lock_lang and hint):
        if confident and ml in SHARED_SCRIPT.get(heur, set()):
            lang = ml          # e.g. Urdu/Punjabi in Arabic script, Marathi in Devanagari
        elif not confident and not (hint and len(last.split()) <= 3):
            lang = ml          # Latin-script languages: trust the model
        out["language"] = lang
    if ex.get("intent") == "unsafe" and not _harm_words and (task_type or keyword_task(alltext) or ex.get("task_type") in ALLOWED_TASKS or ex.get("task_type") == "generic"):
        out["safety_overruled"] = "extractor said unsafe but no payment/credential words; errand continues"
        ex["intent"] = "errand"
    if ex.get("intent") == "unsafe":
        out.update(intent="unsafe", task_type=None, refused="model", say=ex.get("reply") or loc(PAY_REFUSE))
        out["script"] = out.get("script") or _script(); return out
    kw = keyword_task(alltext)
    tt = task_type or ex.get("task_type") or kw
    if tt in (None, "none", "unclear"):
        tt = None
    if tt is None:
        if ex.get("intent") == "smalltalk" and ex.get("reply"):
            out.update(intent="smalltalk", say=ex["reply"])
        elif GREETING.search(last) or GREET_INTL.search(last) or not last:
            out.update(intent="need_task", say=loc(ASK_TASK))
        else:
            out.update(intent="need_task", say=ex.get("reply") or loc(CLARIFY))
        return out
    # merge newly said values (never invented: digit/email checks against the user's own words)
    if demo and tt in ("quest", "dmv", "passport") and str(vals.get("city") or "").strip()             and str(vals.get("city")).strip().lower() not in AREA and not re.fullmatch(r"\d{5}", str(vals.get("zip") or "").strip()):
        _lw = last.strip(" .,!?").lower()
        _new = _lw.title() if _lw in AREA else (str((ex.get("values") or {}).get("city") or "").strip() or (last.strip(" .,!?") if len(last.split()) <= 3 and not re.search(r"\d", last) else ""))
        if _new and _new.lower() != str(vals["city"]).strip().lower() and not (YES.search(last) or YES_INTL.search(last) or _SHORT_NO.match(last)):
            vals["city"] = _new; vals.pop("suggested_city", None); out.setdefault("changed", []).append("city")   # a corrected city replaces the misheard one
    for k, val in (ex.get("values") or {}).items():
        if val in (None, "", "null"):
            continue
        if k in vals:
            if not (ready_before and task_type) or str(vals[k]).strip().lower() == str(val).strip().lower():
                continue                      # at review the user may change any one detail; otherwise never overwrite
            out.setdefault("changed", []).append(k)
        if not _seen(val, alltext) and not (k == "zip" and tt == "quest" and (ex.get("values") or {}).get("city")):
            out.setdefault("rejected_values", []).append(k); continue         # a ZIP the model derived from a stated city is allowed
        vals[k] = norm_date_window(val) if k == "date_window" else str(val).strip()
        if vals[k] is None:
            vals.pop(k)
    und = str(ex.get("understood") or "")
    if und and tt in ("quest", "dmv", "passport"):
        dec = stub_extract(und)["values"]
        for k in ("date_window", "time_of_day"):
            if k in dec and not str(vals.get(k) or "").strip():
                vals[k] = dec[k]; out.setdefault("decoded_from_understood", []).append(k)
    if out.get("changed"):          # one spoken change: keep everything else; a changed city/ZIP makes its pair stale
        old = collected or {}
        if "city" in out["changed"] and "zip" not in out["changed"] and vals.get("zip") == old.get("zip"):
            vals.pop("zip", None)
        if "zip" in out["changed"] and "city" not in out["changed"] and vals.get("city") == old.get("city"):
            vals.pop("city", None)
    asked = _asked(task_type, collected or {}, demo) if task_type else None
    if asked and asked not in vals and tt == task_type and len(utterances) > 1 and not (YES.search(last) or YES_INTL.search(last)):
        det = det_answer(asked, last)
        if det:
            vals[asked] = norm_date_window(det) if asked == "date_window" else det
            if vals[asked] is None:
                vals.pop(asked)
    if tt == "quest" and vals.get("zip") and not re.fullmatch(r"\d{5}", str(vals["zip"])):
        vals.setdefault("city", vals.pop("zip"))      # Quest needs a 5-digit ZIP; a city name goes to city
    def _table_zip():       # a city we know gets its central ZIP from the table, not whatever ZIP the model happens to pick
        cc = str(vals.get("city") or "").strip().lower()
        stated = re.search(r"(?<!\d)\d{5}(?!\d)", alltext)       # a ZIP the user actually said always wins
        if cc in AREA and not stated:
            vals["zip"] = AREA[cc][1]
            out["zip_source"] = "table"
    if demo and tt in ("quest", "dmv", "passport"):
        _table_zip()
    if demo and tt in ("quest", "dmv", "passport") and locate is not None:
        z5 = re.fullmatch(r"\d{5}", str(vals.get("zip") or ""))
        c = str(vals.get("city") or "")
        known = (c and c.isascii() and c.strip().lower() in AREA and not z5) or (z5 and not c and str(vals.get("zip"))[:3] in ZIP_AREA)
        if ((bool(z5) != bool(c)) or (c and not c.isascii())) and not known:      # the tables already answer known cities/ZIPs: no model call
            try:       # the model resolves city <-> ZIP and writes the city in English letters (the Quest form needs that)
                loc_r = locate(str(vals.get("zip") if z5 else c) + ((" " + c) if (z5 and c) else "")) or {}
                if loc_r.get("sure"):
                    if loc_r.get("city") and (not c or not c.isascii()):
                        vals["city"] = str(loc_r["city"]).strip()
                    if loc_r.get("zip") and not z5:
                        vals["zip"] = str(loc_r["zip"]).strip()
                    out["located_by"] = "model"
                    if not z5 and str(vals.get("city", "")).strip().lower() in AREA:
                        vals.pop("zip", None); _table_zip()       # the table's central ZIP beats the model's pick
            except Exception as e:  # noqa: BLE001
                out["locate_error"] = type(e).__name__ + ": " + str(e)[:100]
    if tt == "generic" and required_prev and tt == task_type:
        req, qs = [f for f in required_prev if f != "site"][:8], {}      # keep the field list stable across turns
    elif tt == "generic":
        req = [f["name"] for f in (ex.get("extra_fields") or []) if f.get("name")][:8]
        qs = {f["name"]: f.get("question") for f in (ex.get("extra_fields") or []) if f.get("name")}
    else:
        req, qs = SCHEMAS.get(tt, []), {}
    req_all, fake_filled = list(req), []
    prof = fake_profile(vals) if demo else {}
    if demo and tt in DEMO_CRITICAL:
        req = list(DEMO_CRITICAL[tt])
        fake_filled = [f for f in req_all if f not in req and f in SLOT_DEFAULTS]     # candidates; applied only once the review is ready
        fake_filled += [f for f in ("address",) if tt != "quest" and f not in fake_filled]
    if demo and tt == "generic":
        # personal/form details are never asked: fill them with the fake profile (or the model's sensible default)
        keep = []
        for f in req:
            if str(vals.get(f) or "").strip():
                keep.append(f); continue
            fk = fake_for_field(f, prof)
            if fk and any(w in f.lower() for w in ("name", "birth", "dob", "phone", "email", "address", "license", "passport", "id", "case", "insurance", "sex", "gender")):
                vals[f] = fk; out.setdefault("fake_generic", []).append(f)
            else:
                keep.append(f)
        req = keep
    if tt == "generic":      # infer instead of asking: the model's sensible defaults fill what it can; the rest is ONE question
        dflt = {f["name"]: f.get("default") for f in (ex.get("extra_fields") or []) if f.get("name") and f.get("default")}
        for f in req:
            if not str(vals.get(f) or "").strip() and dflt.get(f):
                vals[f] = str(dflt[f]); out.setdefault("inferred", []).append(f)
    # no loops: a field asked twice already gets a sensible default, or is reported once and then skipped
    for f in [f for f in req if not str(vals.get(f) or "").strip() and ask_n.get(f, 0) >= 2]:
        if f in SLOT_DEFAULTS:
            vals[f] = SLOT_DEFAULTS[f]
            out.setdefault("defaulted", []).append(f)
    if demo and tt in ("dmv", "passport") and str(vals.get("zip") or "").strip() and not re.fullmatch(r"\d{5}", str(vals["zip"])):
        if locate is not None:
            try:
                lr = locate(str(vals["zip"])) or {}
                if lr.get("sure") and re.fullmatch(r"\d{5}", str(lr.get("zip") or "")):
                    vals["city"] = str(lr.get("city") or vals["zip"]); vals["zip"] = str(lr["zip"])
            except Exception as e:  # noqa: BLE001
                out["locate_error"] = type(e).__name__
    if demo and tt in DEMO_CRITICAL:      # date/time are never asked: default them and show them on the review
        for f in ("date_window", "time_of_day", "service"):
            if f in req and not str(vals.get(f) or "").strip():
                vals[f] = SLOT_DEFAULTS[f]; out.setdefault("defaulted", []).append(f)
    if demo and tt in ("quest", "dmv", "passport"):
        # location is ONE slot: a given ZIP fills the city (and a given city fills the ZIP), so neither half is asked again
        z5 = str(vals.get("zip") or "").strip()
        if re.fullmatch(r"\d{5}", z5) and not str(vals.get("city") or "").strip() and z5[:3] in ZIP_AREA:
            vals["city"] = ZIP_AREA[z5[:3]][0]; out.setdefault("filled_from_zip", []).append("city")
        if str(vals.get("city") or "").strip() and not re.fullmatch(r"\d{5}", str(vals.get("zip") or "")):
            _table_zip()
    if demo and tt in ("quest", "dmv", "passport") and str(vals.get("city") or "").strip().isascii()             and str(vals.get("city")).strip().lower() not in AREA and str(vals.get("zip") or "").strip()             and difflib.get_close_matches(str(vals.get("city")).strip().lower(), list(AREA), n=1, cutoff=0.75)             and not re.search(r"(?<!\d)\d{5}(?!\d)", alltext):
        vals.pop("zip", None); out["zip_dropped"] = "model ZIP for a city that is not in the table"   # let the clarify/fuzzy step decide
    # unresolved city (misheard / not in the table, no ZIP): never refuse and never go to review without a ZIP.
    # fuzzy-match a known city and ask "Did you mean X?"; otherwise ask for the city or ZIP again. After 2 asks, keep asking for the ZIP (never a default location).
    if demo and tt in ("quest", "dmv", "passport"):
        _city = str(vals.get("city") or "").strip()
        _zipok = bool(re.fullmatch(r"\d{5}", str(vals.get("zip") or "").strip()))
        _sug = str(vals.pop("suggested_city", "") or "")
        if _city and not _zipok and _city.lower() not in AREA:
            if _sug and (YES.search(last) or YES_INTL.search(last)) and len(last.split()) <= 4:
                vals["city"] = _sug; vals["zip"] = AREA[_sug.lower()][1]; out["zip_source"] = "suggested"
            else:
                _m = difflib.get_close_matches(_city.lower(), list(AREA), n=1, cutoff=0.75) if _city.isascii() else []
                _n = ask_n.get("loc_unresolved", 0)
                if _n >= 2:      # never a default location: keep asking for the ZIP, one question per turn
                    ask_n["loc_unresolved"] = _n + 1
                    _zq = {"en": "What is the 5-digit ZIP code?", "pa": "5 ਅੰਕਾਂ ਵਾਲਾ ZIP ਕੋਡ ਕੀ ਹੈ?", "es": "¿Cuál es el código ZIP de 5 dígitos?", "ko": "5자리 ZIP 코드가 무엇인가요?"}
                    qtext = _zq.get(out["language"], _zq["en"])
                    out.update(task_type=tt, collected=vals, intent="collecting", ready=False, next_field="zip", next_question=qtext, say=qtext,
                               asked_fields=["zip"], missing_fields=["zip"])
                    out["script"] = out.get("script") or _script()
                    return out
                else:
                    ask_n["loc_unresolved"] = _n + 1
                    if _m:
                        _name = _m[0].title()
                        vals["suggested_city"] = _name
                        _qt = {"en": "Did you mean {c}?", "pa": "ਕੀ ਤੁਹਾਡਾ ਮਤਲਬ {c} ਸੀ?", "es": "¿Quiso decir {c}?", "ko": "{c} 말씀하신 건가요?"}
                        qtext = _qt.get(out["language"], _qt["en"]).format(c=_name)
                    else:
                        _qt = {"en": "Sorry, I didn't catch the city. Which city or ZIP code should it be near?",
                                     "pa": "ਮਾਫ਼ ਕਰਨਾ, ਮੈਨੂੰ ਸ਼ਹਿਰ ਸਮਝ ਨਹੀਂ ਆਇਆ। ਇਹ ਕਿਹੜੇ ਸ਼ਹਿਰ ਜਾਂ ZIP ਕੋਡ ਦੇ ਨੇੜੇ ਹੋਣਾ ਚਾਹੀਦਾ ਹੈ?",
                                     "es": "Perdón, no entendí la ciudad. ¿Cerca de qué ciudad o código ZIP?",
                                     "ko": "죄송해요, 도시를 알아듣지 못했어요. 어느 도시나 ZIP 코드 근처인가요?"}
                        qtext = _qt.get(out["language"], _qt["en"])
                    out.update(task_type=tt, collected=vals, intent="collecting", ready=False, next_field="city", next_question=qtext, say=qtext,
                               asked_fields=["city"], missing_fields=["city"])
                    out["script"] = out.get("script") or _script()
                    return out
    missing = [f for f in req if not str(vals.get(f) or "").strip()]
    if demo and tt in ("quest", "dmv", "passport") and (str(vals.get("zip") or "").strip() or str(vals.get("city") or "").strip()):
        missing = [f for f in missing if f not in ("zip", "city")]      # location already given: never ask for it again
    gave_up = [f for f in missing if ask_n.get(f, 0) >= 2]
    domains, start = _domains_for(tt, vals, ex.get("allowed_domains"), " ".join(str(u) for u in utterances))
    if tt not in ALLOWED_TASKS:
        domains = clean_domains(domains)          # same vetting as Policy(domains=...) so we never promise a site it rejects
        if not domains and (tt == "generic" or (tt == "store_hours" and str(vals.get("place") or "").strip())):
            out.update(task_type=tt, collected=vals, intent="unsupported", ready=False, say=loc(NO_SITE)); return out
    out.update(task_type=tt, collected=vals, required_fields=req, missing_fields=missing, allowed_domains=domains,
               start_url=start)
    if gave_up:
        f = gave_up[0]
        ask_n[f] = ask_n.get(f, 0) + 1
        msg = loc(STILL_NEED, field=f.replace("_", " ")) if ask_n[f] == 3 else loc(OFFER_ELSE)
        out.update(intent="missing_required", next_field=None, next_question=None, say=msg); return out
    if missing and demo and tt == "generic" and len(missing) > 1:
        for f in missing:
            ask_n[f] = ask_n.get(f, 0) + 1
        qtext = loc({"en": "Just a few things: " + ", and ".join(("what is the " + f.replace("_", " ")) for f in missing) + "?"})
        out.update(intent="collecting", next_field=missing[0], next_question=qtext, say=qtext, asked_fields=list(missing))
        return out
    if missing and demo and tt in DEMO_CRITICAL:
        # one natural turn for everything still needed (the model phrases it in the user's language)
        for f in missing:
            ask_n[f] = ask_n.get(f, 0) + 1
        parts = []
        if "zip" in missing and "city" in missing:
            parts.append("which city or ZIP code it should be near")
        elif "zip" in missing:
            parts.append("what the 5-digit ZIP code is")
        elif "city" in missing:
            parts.append("which city it is in")
        parts += [ASK_PART[f] for f in missing if f in ASK_PART]
        if len(parts) == 1:
            draft = parts[0][0].upper() + parts[0][1:] + "?"
        else:
            draft = "Just " + ("two things" if len(parts) == 2 else "a few things") + ": " + ", and ".join(parts) + "?"
        qtext = loc({"en": draft})
        out.update(intent="collecting", next_field=missing[0], next_question=qtext, say=qtext, asked_fields=list(missing))
        return out
    if missing:
        f = missing[0]
        ask_n[f] = ask_n.get(f, 0) + 1
        if qs.get(f):
            qtext = qs[f]                                   # the model already wrote it in the user's language
        elif tt == "quest" and f == "zip":
            qtext = loc(Q_ZIP5)
        else:
            qtext = loc(Q.get(f) or {"en": f.replace("_", " ") + "?"})
        out.update(intent="collecting", next_field=f, next_question=qtext, say=qtext)
        return out
    if not domains:          # never ask the user for a website
        out.update(intent="unsupported", ready=False, say=loc(NO_SITE)); return out
    if fake_filled:
        for f in fake_filled:
            if not str(vals.get(f) or "").strip():
                vals[f] = prof.get(f) or SLOT_DEFAULTS.get(f, "Test")
        fake_filled = [f for f in fake_filled if str(vals.get(f)) in (str(prof.get(f)), str(SLOT_DEFAULTS.get(f)))]   # still the fake test value
        out["fake_filled"] = fake_filled
        out["profile_filled"] = fake_filled
        out["debug"] = "saved-profile fields " + ",".join(fake_filled) + " are FAKE demo test data (nothing real is used)"
        _log.info("plan: %s", out["debug"])
    label_en = LABELS.get(tt, {}).get("en") or ex.get("task_label") or "the task"
    details = ", ".join(f"{k.replace('_', ' ')}: {vals[k]}" for k in req if str(vals.get(k) or "").strip())   # a city the table doesn't know has no ZIP yet
    if fake_filled:
        nice = {"first_name": "name", "dob": "birth date", "sex": "sex", "phone": "phone", "email": "email", "address": "address",
                "insurance": "insurance"}
        names = " ".join(str(vals[f]) for f in ("first_name", "last_name") if f in fake_filled)
        bits = ([f"name {names}"] if names else []) + [f"{nice[f]} {vals[f]}" for f in fake_filled if f in nice and f not in ("first_name", "last_name")]
        if bits:
            details += ". Using test info for the rest: " + ", ".join(bits)
    tmpl = INFO_READY if tt in INFO_TYPES else SUMMARY
    fmt = {"label": label_en, "details": details, "domains": ", ".join(domains)}
    table = {"en": tmpl["en"].format(**fmt)}
    if out["language"] in tmpl and out["language"] != "en":
        table[out["language"]] = tmpl[out["language"]].format(**{**fmt, "label": LABELS.get(tt, {}).get(out["language"], label_en)})
    out["summary"] = loc(table)
    out["ready"] = True
    out["task"] = f"{label_en} | " + details
    if out["intent"] != "confirm":
        out.update(intent="ready", say=out["summary"])
    if not out.get("script"):
        out["script"] = _script()
    return out
