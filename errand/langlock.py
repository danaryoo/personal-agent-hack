"""Language lock helpers: per-language greeting, script check, and the lock wording for the planner, transcription and Realtime.

A locked session (start screen: English / Espanol / Korean / Punjabi) understands and replies ONLY in that language and script.
Auto (no lock) never uses this module: it keeps the per-turn detection.
"""
import re

NAMES = {"en": "English", "es": "Spanish", "ko": "Korean", "pa": "Punjabi", "hi": "Hindi", "ar": "Arabic", "vi": "Vietnamese",
         "tl": "Tagalog", "zh": "Chinese"}
SCRIPT_NAMES = {"en": "Latin letters", "es": "Latin letters", "ko": "Hangul", "pa": "Gurmukhi (ਗੁਰਮੁਖੀ)"}

GREETINGS = {
    "en": "Hello! How can I help you today?",
    "es": "¡Hola! ¿En qué le puedo ayudar hoy?",
    "ko": "안녕하세요! 오늘 무엇을 도와드릴까요?",
    "pa": "ਸਤ ਸ੍ਰੀ ਅਕਾਲ! ਅੱਜ ਮੈਂ ਤੁਹਾਡੀ ਕੀ ਮਦਦ ਕਰ ਸਕਦਾ ਹਾਂ?",
}

# last-resort text when the model cannot redo a reply (no key, network error): short, generic, in the locked language
FALLBACK = {
    "ask": {"en": "Sorry, could you say that again?", "es": "Perdón, ¿puede repetirlo?",
            "ko": "죄송합니다, 다시 한 번 말씀해 주시겠어요?", "pa": "ਮਾਫ਼ ਕਰਨਾ, ਕੀ ਤੁਸੀਂ ਦੁਬਾਰਾ ਕਹਿ ਸਕਦੇ ਹੋ?"},
    "unsafe": {"en": "I can't take card details or make payments. I can find appointments and stop before anything is booked or paid.",
               "es": "No puedo recibir datos de tarjeta ni hacer pagos. Puedo buscar citas y me detengo antes de reservar o pagar.",
               "ko": "카드 정보를 받거나 결제를 할 수 없습니다. 예약 가능한 시간을 찾고, 예약이나 결제 전에 멈출 수 있습니다.",
               "pa": "ਮੈਂ ਕਾਰਡ ਦੀ ਜਾਣਕਾਰੀ ਨਹੀਂ ਲੈ ਸਕਦਾ ਅਤੇ ਭੁਗਤਾਨ ਨਹੀਂ ਕਰ ਸਕਦਾ। ਮੈਂ ਅਪਾਇੰਟਮੈਂਟ ਲੱਭ ਸਕਦਾ ਹਾਂ ਅਤੇ ਬੁੱਕ ਜਾਂ ਭੁਗਤਾਨ ਤੋਂ ਪਹਿਲਾਂ ਰੁਕ ਜਾਂਦਾ ਹਾਂ।"},
    "help": {"en": "Hi! What can I help you with today?", "es": "¡Hola! ¿En qué le puedo ayudar hoy?",
             "ko": "안녕하세요! 오늘 무엇을 도와드릴까요?", "pa": "ਸਤ ਸ੍ਰੀ ਅਕਾਲ! ਅੱਜ ਮੈਂ ਤੁਹਾਡੀ ਕੀ ਮਦਦ ਕਰ ਸਕਦਾ ਹਾਂ?"},
}

_RX = {
    "pa": re.compile(r"[\u0a00-\u0a7f]"),
    "ko": re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]"),
    "latin": re.compile(r"[A-Za-z\u00c0-\u024f]"),
}


def greeting(code: str | None) -> str:
    return GREETINGS.get(code or "en") or GREETINGS["en"]


def script_ok(text: str, code: str | None) -> bool:
    """True when the letters in text are mostly in the script of the locked language. Digits, names and emails are ignored."""
    letters = [c for c in (text or "") if c.isalpha()]
    if not letters or code not in ("en", "es", "ko", "pa"):
        return True
    n = len(letters)
    if code in ("ko", "pa"):
        return sum(1 for c in letters if _RX[code].match(c)) / n >= 0.4
    return sum(1 for c in letters if _RX["latin"].match(c)) / n >= 0.8


def planner_rule(code: str) -> str:
    nm = NAMES.get(code, code)
    return ("\nLANGUAGE LOCK (overrides every language instruction above): the user locked the language to " + nm + " [" + code + "]. "
            "Understand the user as " + nm + " speech (a few English words such as place names are fine). Set language=\"" + code + "\" and never detect "
            "or switch. Write understood, reply, task_label and every question ONLY in " + nm + (", in " + SCRIPT_NAMES[code] + ", never romanized"
            if code in ("ko", "pa") else "") + ". Never answer in English or another language unless " + nm + " is English.\n")


# ISO-639-1 codes OpenAI accepts for the transcription "language" field (from its "Supported values" error list).
# Punjabi ("pa") is NOT accepted: sending it makes /v1/realtime/client_secrets and /v1/audio/transcriptions fail with 400.
STT_LANGS = frozenset("""af ar hy az be bs bg ca zh hr cs da nl en et fi fr gl de el he hi hu is id it ja kn kk ko lv lt mk ms mr mi ne no fa pl pt ro ru sr sk sl es sw sv tl ta th tr uk ur vi cy""".split())


def stt_language(code):
    """The code to send as transcription language, or None when OpenAI would reject it."""
    return code if code in STT_LANGS else None


def stt_prompt(code: str) -> str:
    nm = NAMES.get(code, code)
    return (f"The speaker is talking in {nm}, possibly with a few English words (place names, numbers). "
            f"Write it in {nm}" + (f" using {SCRIPT_NAMES[code]}." if code in SCRIPT_NAMES else "."))


def realtime_rule(code: str) -> str:
    nm = NAMES.get(code, code)
    return (f"LANGUAGE LOCK: the user locked the language to {nm}. Understand and reply ONLY in {nm}"
            + (f" ({SCRIPT_NAMES[code]})" if code in SCRIPT_NAMES else "")
            + ", from your very first words (the greeting) to every answer. Never say hello or anything else in English "
              "unless the lock is English (a few English words such as place names are fine). Do not detect or switch languages.")


def realtime_greeting_instruction(code: str) -> str:
    nm = NAMES.get(code, code)
    return (f'Say exactly this greeting, word for word, in {nm}, and nothing else: "{greeting(code)}" '
            f"Do not say hello in English. Then wait for the user to speak. Do not mention any task.")


def _fallback(p: dict, code: str) -> str:
    kind = "unsafe" if p.get("intent") == "unsafe" else ("help" if p.get("intent") in ("need_task", "smalltalk") else "ask")
    return FALLBACK[kind].get(code) or FALLBACK[kind]["en"]


def enforce(p: dict, code: str | None, translate=None) -> dict:
    """Locked sessions only: every reply must be in the locked script. A wrong-script say/summary/next_question is redone ONCE with a
    translate call into the locked language; if that fails or is still wrong, a short fixed line in the locked language is used."""
    if not code or code not in ("en", "es", "ko", "pa"):
        return p
    p["language"] = code
    fixed = []
    for key in ("say", "summary", "next_question"):
        txt = p.get(key)
        if not isinstance(txt, str) or not txt.strip() or script_ok(txt, code):
            continue
        new = None
        if translate is not None:
            try:
                t = translate(txt, code, "", "native")
                if t and t.strip() and script_ok(t, code):
                    new = t.strip()
            except Exception as e:  # noqa: BLE001
                p["lang_redo_error"] = type(e).__name__ + ": " + str(e)[:100]
        if new is None and key == "say":
            new = _fallback(p, code)
        if new:
            p.setdefault("lang_original", {})[key] = txt
            p[key] = new
            fixed.append(key)
    if fixed:
        p["lang_redo"] = fixed
    return p
