from __future__ import annotations

import hashlib
import json
from pathlib import Path

from voice_gateway import server as gateway_server

CONTRACT = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "voice-contract.json").read_text()
)


def test_session_cookie_name_matches_contract() -> None:
    assert gateway_server.SESSION_COOKIE == CONTRACT["session_cookie"]["name"]


def test_session_cookie_suffix_matches_contract() -> None:
    assert gateway_server._SESSION_COOKIE_SUFFIX == CONTRACT["session_cookie"]["derivation_suffix"]


def test_golden_cookie_vectors_match_gateway_derivation() -> None:
    cookie = CONTRACT["session_cookie"]
    suffix = cookie["derivation_suffix"]
    vectors = cookie["golden_vectors"]
    assert len(vectors) >= 2
    for vector in vectors:
        token = vector["token"]
        expected = vector["digest"]
        assert hashlib.sha256(f"{token}:{suffix}".encode()).hexdigest() == expected
        assert gateway_server.session_cookie_value(token) == expected
