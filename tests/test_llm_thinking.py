"""Acceptance gate for `[llm] thinking` — telling a reasoning endpoint whether to think.

Contract, not implementation: `Config.llm_thinking` (default `"auto"`) saved as
`thinking = "off" | "on" | "auto"` inside the `[llm]` block of `.sigil/config.toml`; `off` and `on`
add `chat_template_kwargs: {"enable_thinking": <bool>}` to the request body and `auto` adds
nothing; anything else is a loud `ValueError` naming `llm.thinking`.

Why this exists: on a reasoning model the answer is a few hundred tokens but the thinking is
thousands. Measured on Qwen4-35B-A3B through Strata, one 3.2 K-token reflection chunk emitted
5,979 tokens in 47.9 s; with `enable_thinking: false` the same shape of request answered in
under half a second with `reasoning_tokens: 0`.

Deterministic: tmp vaults only, `urlopen` is replaced, nothing hits the network.
"""

import json
import urllib.request

import pytest

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # Python 3.10: the parser load() itself uses
    tomllib = None

from sigil import config as config_mod
from sigil.cli import _provider, build_parser

DEAD_ENDPOINT = "http://127.0.0.1:9/v1"


class _FakeResponse:
    """Enough of an HTTP response for HttpProvider.complete: read() and a context manager."""

    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _capture_body(monkeypatch) -> list[dict]:
    """Replace urlopen; return the list that receives each parsed request body."""
    seen: list[dict] = []

    def fake_urlopen(req, *_a, **_k):
        seen.append(json.loads(req.data))
        return _FakeResponse({"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return seen


def test_a_fresh_vault_leaves_the_endpoint_alone(tmp_path):
    """`auto` must send nothing, so a cloud endpoint sees exactly today's request."""
    cfg = config_mod.load(tmp_path / "vault", create=True)
    assert cfg.llm_thinking == "auto"


def test_thinking_round_trips_through_the_config_file(tmp_path):
    vault = tmp_path / "vault"
    cfg = config_mod.load(vault, create=True)
    cfg.llm_thinking = "off"
    cfg.save()

    text = (vault / ".sigil" / "config.toml").read_text(encoding="utf-8")
    data = tomllib.loads(text) if tomllib else config_mod._mini_toml(text)
    assert data["llm"]["thinking"] == "off", f"the raw [llm] block must carry the setting:\n{text}"
    assert config_mod.load(vault).llm_thinking == "off"


@pytest.mark.parametrize("bad,literal", [("yes", '"yes"'), ("", '""'), ("false", '"false"'),
                                          (1, "1"), (True, "true")])
def test_a_bad_thinking_value_is_refused_by_name(tmp_path, bad, literal):
    vault = tmp_path / "vault"
    config_mod.load(vault, create=True)
    path = vault / ".sigil" / "config.toml"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            'thinking = "auto"', f"thinking = {literal}"
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as caught:
        config_mod.load(vault)
    assert "llm.thinking" in str(caught.value)


def test_off_asks_the_endpoint_not_to_think(monkeypatch):
    from sigil.promote import HttpProvider

    seen = _capture_body(monkeypatch)
    HttpProvider(DEAD_ENDPOINT, "m", thinking="off").complete("hello")
    assert seen[0]["chat_template_kwargs"] == {"enable_thinking": False}


def test_auto_sends_no_thinking_field_at_all(monkeypatch):
    """An unknown field is a 400 on some cloud endpoints, so `auto` must stay byte-identical."""
    from sigil.promote import HttpProvider

    seen = _capture_body(monkeypatch)
    HttpProvider(DEAD_ENDPOINT, "m").complete("hello")
    HttpProvider(DEAD_ENDPOINT, "m", thinking="auto").complete("hello")
    assert all("chat_template_kwargs" not in body for body in seen)


def test_the_config_value_reaches_the_provider(tmp_path):
    """_provider is the only wiring point for reflect/hook; a dropped value is a silent default."""
    vault = tmp_path / "vault"
    cfg = config_mod.load(vault, create=True)
    cfg.llm_thinking = "off"
    cfg.save()
    args = build_parser().parse_args(["--vault", str(vault), "reflect", "/dev/null"])
    provider = _provider(args, config_mod.load(vault))
    assert provider.thinking == "off"
