
from pathlib import Path

# 1. Ledger client: forward the current request's Authorization header.
p = Path("ledger_api/client.py")
s = p.read_text()

s = s.replace(
    "import json\n",
    "import json\nfrom contextvars import ContextVar\nfrom contextlib import contextmanager\n",
    1
)

marker = 'log = logging.getLogger("vaada.ledger_api")\n'
addition = marker + '''
# Per-request authorization. ContextVar prevents one merchant's token
# from leaking into another concurrent request.
_ledger_authorization = ContextVar("ledger_authorization", default=None)


@contextmanager
def use_ledger_authorization(value):
    token = _ledger_authorization.set(value)
    try:
        yield
    finally:
        _ledger_authorization.reset(token)

'''
assert marker in s
s = s.replace(marker, addition, 1)

old = '''    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
'''
new = '''    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    authorization = _ledger_authorization.get()
    if authorization:
        headers["Authorization"] = authorization
'''
assert old in s
s = s.replace(old, new, 1)
p.write_text(s)


# 2. Voice gateway: require merchant bearer token and scope it to
# the complete dialogue/ledger operation.
p = Path("voice_gateway/app.py")
s = p.read_text()

s = s.replace("import base64\n", "import base64\nimport hashlib\n", 1)

s = s.replace(
    "from ledger_api import LedgerAPIClient, LedgerAPIConfig\n",
    "from ledger_api import LedgerAPIClient, LedgerAPIConfig\n"
    "from ledger_api.client import use_ledger_authorization\n",
    1
)

s = s.replace(
    '    "AUTH_REQUIRED": "Pehle awaaz se verify karein.",',
    '    "AUTH_REQUIRED": "Pehle awaaz se verify karein.",\n'
    '    "MERCHANT_AUTH_REQUIRED": "Pehle merchant account mein login karein.",',
    1
)

s = s.replace(
    'HTTP_STATUS = {"AUTH_REQUIRED": 401,',
    'HTTP_STATUS = {"MERCHANT_AUTH_REQUIRED": 401, "AUTH_REQUIRED": 401,',
    1
)

marker = '_session_account: "OrderedDict[str, str]" = OrderedDict()'
assert marker in s
s = s.replace(
    marker,
    marker + '\n_session_merchant: "OrderedDict[str, str]" = OrderedDict()',
    1
)

# Add Authorization header parameter to voice_turn.
old = '''    x_voice_auth_token: Optional[str] = Header(None, description="Voice-authentication token from POST /v1/auth/verify. "
                                                                  "Only checked when the gateway runs with "
                                                                  "VAADA_VOICE_AUTH_MODE=enforce; ignored otherwise."),
    services: Services = Depends(get_services),
'''
new = '''    x_voice_auth_token: Optional[str] = Header(None, description="Voice-authentication token from POST /v1/auth/verify. "
                                                                  "Only checked when the gateway runs with "
                                                                  "VAADA_VOICE_AUTH_MODE=enforce; ignored otherwise."),
    authorization: Optional[str] = Header(None, description="Merchant login token from POST /auth/login or /auth/register. "
                                                            "Forwarded to the ledger backend."),
    services: Services = Depends(get_services),
'''
assert old in s
s = s.replace(old, new, 1)

# Validate and bind the conversation to the merchant before processing audio.
old = '''    if not SESSION_RE.match(session_id or ""):
        raise GatewayError("BAD_REQUEST", "session_id must be 1-64 chars of A-Z a-z 0-9 _ -")
    if auth.enforcing:
'''
new = '''    if not SESSION_RE.match(session_id or ""):
        raise GatewayError("BAD_REQUEST", "session_id must be 1-64 chars of A-Z a-z 0-9 _ -")

    if not authorization or not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise GatewayError("MERCHANT_AUTH_REQUIRED", "merchant login required")

    merchant_fingerprint = hashlib.sha256(authorization.encode("utf-8")).hexdigest()
    previous_merchant = _session_merchant.get(session_id)
    if previous_merchant is not None and previous_merchant != merchant_fingerprint:
        services.manager.end_session(session_id)
    _session_merchant[session_id] = merchant_fingerprint
    _session_merchant.move_to_end(session_id)
    while len(_session_merchant) > 10_000:
        _session_merchant.popitem(last=False)

    if auth.enforcing:
'''
assert old in s
s = s.replace(old, new, 1)

# Keep customer lookup and all dialogue ledger calls inside the token scope.
old = '''        result = services.manager.process_text(
            session_id, stt.text, known_customers=services.adapter.known_customers(), today=date.today(),
            message_id=client_msg_id)
'''
new = '''        with use_ledger_authorization(authorization):
            result = services.manager.process_text(
                session_id, stt.text, known_customers=services.adapter.known_customers(), today=date.today(),
                message_id=client_msg_id)
'''
assert old in s
s = s.replace(old, new, 1)

p.write_text(s)

print("Patched ledger token forwarding and merchant session isolation.")

