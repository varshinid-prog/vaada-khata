from pathlib import Path
import re

path = Path("voice_gateway/app.py")
s = path.read_text()

if "def _voice_customer_create_name(" not in s:
    anchor = '\ndef _speak(services: "Services", speak: List[str], want_audio: bool) -> AudioOut:\n'
    if anchor not in s:
        raise SystemExit("STOP: could not find _speak insertion point; no files changed.")
    helper = r"""

def _voice_customer_create_name(text: str) -> Optional[str]:
    \"\"\"Return a name only for an explicit spoken create-customer command.\"\"\"
    value = re.sub(r"[!?.,;]+", " ", (text or "").strip())
    value = re.sub(r"\s+", " ", value).strip()
    patterns = [
        r"^(.{1,80}?)\s+naam\s+ka\s+(?:ek\s+)?(?:naya\s+)?customer\s+(?:naya\s+wala\s+)?(?:banao|bana\s+do|create\s+karo|add\s+karo)$",
        r"^(.{1,80}?)\s+naam\s+ki\s+(?:ek\s+)?(?:nayi\s+)?customer\s+(?:banao|bana\s+do)$",
        r"^(?:naya\s+)?customer\s+(?:banao|bana\s+do)\s+(.{1,80})$",
        r"^(?:create|add)\s+(?:a\s+)?(?:new\s+)?customer\s+(?:named\s+)?(.{1,80})$",
        r"^(.{1,80})\s+naam\s+ka\s+customer\s+(?:banao|bana\s+do)$",
    ]
    for pattern in patterns:
        match = re.match(pattern, value, flags=re.IGNORECASE)
        if match:
            name = match.group(1).strip(" \t-'")
            if name and len(name) <= 80 and not re.search(r"\d", name):
                return name
    return None


def _create_customer_voice_reply(services: "Services", session_id: str, transcript: str,
                                 language_code: Optional[str], customer_name: str,
                                 want_audio: bool) -> VoiceTurnResponse:
    \"\"\"Create only after explicit user wording; never create for an ordinary transaction request.\"\"\"
    client = services.adapter._client
    lookup = client.lookup_customer(customer_name)
    if lookup.status == "EXACT_MATCH" and lookup.customer is not None:
        spoken = f"{lookup.customer.name} pehle se customer list mein hai."
        kind = "CUSTOMER_ALREADY_EXISTS"
    elif lookup.status == "AMBIGUOUS_MATCH":
        spoken = lookup.clarification_prompt or f"{customer_name} naam ke kai customers mile. Kripya poora naam batayein."
        kind = "CUSTOMER_NEEDS_CLARIFICATION"
    elif lookup.status == "NOT_FOUND":
        created = client.create_customer(customer_name)
        services.adapter.invalidate_customers()
        spoken = f"{created.name} naya customer successfully add ho gaya."
        kind = "CUSTOMER_CREATED"
    else:
        raise RuntimeError("Unexpected customer lookup status")
    return VoiceTurnResponse(
        status="ok", session_id=session_id,
        transcript=Transcript(text=transcript, language_code=language_code),
        reply=Reply(text=spoken, speak=[spoken], kind=kind),
        dialogue=Dialogue(state="IDLE", awaiting=None, pending=None),
        ledger=None, duplicate=False, audio=_speak(services, [spoken], want_audio))


"""
    s = s.replace(anchor, "\n" + helper + anchor, 1)

old = """        with use_ledger_authorization(merchant_token):
            known_customers = services.adapter.known_customers()
            result = services.manager.process_text(
                session_id, stt.text, known_customers=known_customers, today=date.today(),
                message_id=client_msg_id)
"""
new = """        with use_ledger_authorization(merchant_token):
            create_name = _voice_customer_create_name(stt.text)
            if create_name:
                return _create_customer_voice_reply(
                    services, session_id, stt.text, stt.language_code, create_name, want_audio)
            known_customers = services.adapter.known_customers()
            result = services.manager.process_text(
                session_id, stt.text, known_customers=known_customers, today=date.today(),
                message_id=client_msg_id)
"""
if old in s:
    s = s.replace(old, new, 1)
elif "create_name = _voice_customer_create_name(stt.text)" not in s:
    raise SystemExit("STOP: expected merchant-authorized dialogue block not found; app.py unchanged.")

s = s.replace('HTTP_STATUS = {"AUTH_REQUIRED": 401,', 'HTTP_STATUS = {"MERCHANT_AUTH_REQUIRED": 401, "AUTH_REQUIRED": 401,', 1)
s = s.replace('    "AUTH_REQUIRED": "Pehle awaaz se verify karein.",',
              '    "MERCHANT_AUTH_REQUIRED": "Pehle app mein login karein.",\n    "AUTH_REQUIRED": "Pehle awaaz se verify karein.",', 1)

path.write_text(s)
print("Patched voice_gateway/app.py")
