"""WhatsApp notice (via Photon) when a run reaches the review screen, in the language of the request.

Off unless PHOTON_PROJECT_ID, PHOTON_API_KEY, PHOTON_AGENT_ID and PHOTON_SPACE_ID are set.
PHOTON_SPACE_ID is the conversation created when the recipient first messaged the agent (WhatsApp opt-in).
"""
from __future__ import annotations
import os
import threading

API = "https://api.photon.codes/v1/projects"
APPOINTMENTS = ("quest", "dmv", "passport")   # the wording only fits these
TEXT = {
    "en": "Your appointment is ready to confirm: {date}, {time}, {location}. Nothing has been booked yet.",
    "es": "Su cita está lista para confirmar: {date}, {time}, {location}. Todavía no se ha reservado nada.",
    "pa": "ਤੁਹਾਡੀ ਅਪਾਇੰਟਮੈਂਟ ਪੱਕੀ ਕਰਨ ਲਈ ਤਿਆਰ ਹੈ: {date}, {time}, {location}। ਅਜੇ ਕੁਝ ਵੀ ਬੁੱਕ ਨਹੀਂ ਹੋਇਆ।",
}


def config() -> dict | None:
    names = ("PHOTON_PROJECT_ID", "PHOTON_API_KEY", "PHOTON_AGENT_ID", "PHOTON_SPACE_ID")
    values = {n: os.getenv(n) for n in names}
    return values if all(values.values()) else None


def message(result: dict, language: str) -> str:
    rd = result.get("review_details") or {}
    return TEXT.get(language, TEXT["en"]).format(date=rd.get("date", ""), time=rd.get("time", ""),
                                                 location=rd.get("location", ""))


def send(text: str, key: str, cfg: dict) -> str:
    """Send one WhatsApp text into the existing conversation. key makes a retry safe."""
    import httpx
    r = httpx.post(f"{API}/{cfg['PHOTON_PROJECT_ID']}/messages", timeout=20,
                   headers={"Authorization": "Bearer " + cfg["PHOTON_API_KEY"], "Photon-Version": "2026-07-01",
                            "Idempotency-Key": key},
                   json={"spaceId": cfg["PHOTON_SPACE_ID"], "senderId": cfg["PHOTON_AGENT_ID"],
                         "content": {"type": "text", "format": "plain", "text": text}})
    if r.status_code >= 300:
        try:
            code = r.json().get("code", "")
        except ValueError:
            code = ""
        raise RuntimeError(f"photon send {r.status_code} {code}")   # no bodies: they can hold phone numbers
    d = r.json()
    return str((d.get("message") or d).get("id", "accepted"))


def run_finished(result: dict, language: str) -> threading.Thread | None:
    """Notify in the background. Never blocks or fails a run; stub runs send nothing."""
    cfg = config()
    stub = (result.get("metrics") or {}).get("notte_session_id") == "stub-session"
    if not cfg or stub or result.get("status") != "review_ready" or result.get("task_type") not in APPOINTMENTS:
        return None

    def work():
        try:
            send(message(result, language), "run-" + str(result.get("run_id")), cfg)
            print("[notify] WhatsApp accepted for run", result.get("run_id"))
        except Exception as e:  # noqa: BLE001
            print("[notify] WhatsApp failed:", str(e)[:160])

    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t
