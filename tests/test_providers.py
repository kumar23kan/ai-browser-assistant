import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "companion"))

import egress
import providers
from providers import ClaudeProvider, OpenAICompatProvider, ProviderError


class _Stub(BaseHTTPRequestHandler):
    seen: list = []
    reply: tuple = (200, {})

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Stub.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        status, payload = _Stub.reply
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def stub():
    _Stub.seen = []
    server = HTTPServer(("127.0.0.1", 0), _Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", _Stub
    server.shutdown()


def test_claude_sends_key_and_prompt_and_returns_text(stub):
    url, s = stub
    s.reply = (200, {"content": [{"type": "text", "text": "hello"}]})
    out = ClaudeProvider("sk-ant-test", base_url=url).generate("PROMPT")
    path, headers, body = s.seen[0]
    assert (path, out) == ("/v1/messages", "hello")
    assert headers["x-api-key"] == "sk-ant-test"
    assert body["messages"][0]["content"] == "PROMPT"
    assert body["max_tokens"] == providers.MAX_OUTPUT_TOKENS


def test_claude_without_key_fails_before_any_request(stub):
    url, s = stub
    with pytest.raises(ProviderError, match="API key"):
        ClaudeProvider(None, base_url=url).generate("x")
    assert s.seen == []


def test_http_error_is_reported_without_leaking_the_key(stub):
    url, s = stub
    s.reply = (401, {"error": "bad key"})
    with pytest.raises(ProviderError) as exc:
        ClaudeProvider("sk-ant-secret-value", base_url=url).generate("x")
    assert "401" in str(exc.value) and "sk-ant-secret-value" not in str(exc.value)


def test_openai_compat_parses_chat_completion_and_rejects_bad_shape(stub):
    url, s = stub
    s.reply = (200, {"choices": [{"message": {"content": "hi"}}]})
    p = OpenAICompatProvider("k", base_url=url)
    assert p.generate("x") == "hi"
    assert s.seen[0][0] == "/chat/completions"
    assert s.seen[0][1]["authorization"] == "Bearer k"
    s.reply = (200, {"oops": 1})
    with pytest.raises(ProviderError, match="Unexpected response"):
        p.generate("x")


def test_unreachable_server_is_a_provider_error():
    with pytest.raises(ProviderError, match="Could not reach"):
        OpenAICompatProvider("k", base_url="http://127.0.0.1:1").generate("x", timeout=2)


def test_loopback_openai_compat_is_not_cloud_and_needs_no_key():
    local = OpenAICompatProvider(None, base_url="http://localhost:1234/v1")
    remote = OpenAICompatProvider(None, base_url="https://api.openai.com/v1")
    assert not local.is_cloud and providers.is_configured(local)
    assert remote.is_cloud and not providers.is_configured(remote)


def test_claude_is_always_cloud_even_with_loopback_base_url():
    assert ClaudeProvider("k", base_url="http://127.0.0.1:9").is_cloud


def test_registry_reads_keys_from_env_and_status_hides_them():
    reg = providers.build_registry({"ANTHROPIC_API_KEY": "sk-ant-abc", "OPENAI_COMPAT_MODEL": "m1"})
    status = {s["name"]: s for s in providers.provider_status(reg)}
    assert status["ollama"]["configured"] and not status["ollama"]["is_cloud"]
    assert status["claude"]["configured"] and status["claude"]["is_cloud"]
    assert not status["openai_compat"]["configured"] and status["openai_compat"]["model"] == "m1"
    assert "sk-ant-abc" not in json.dumps(status)


def test_secrets_file_parsing_and_permission_warning(tmp_path):
    f = tmp_path / "secrets.env"
    f.write_text('# c\nANTHROPIC_API_KEY="abc"\nOPENAI_COMPAT_API_KEY=xyz\n')
    f.chmod(0o644)
    values, warning = providers.load_secrets_file(f)
    assert values == {"ANTHROPIC_API_KEY": "abc", "OPENAI_COMPAT_API_KEY": "xyz"} and "chmod 600" in warning
    f.chmod(0o600)
    assert providers.load_secrets_file(f)[1] is None
    assert providers.load_secrets_file(tmp_path / "missing.env") == ({}, None)


# ---------------------------------------------------------------- egress
def test_secret_scan_flags_common_credentials_but_not_plain_text():
    assert egress.scan_for_secrets("the weather is nice") == []
    assert "AWS access key ID" in egress.scan_for_secrets("key AKIAABCDEFGHIJKLMNOP here")
    assert "private key block" in egress.scan_for_secrets("-----BEGIN RSA PRIVATE KEY-----")
    assert "password assignment" in egress.scan_for_secrets("password = hunter2hunter2")


def test_preview_is_single_use_and_bound_to_provider():
    store = egress.PreviewStore()
    p = store.create("claude", "PROMPT", {})
    assert store.take(p.id, "openai_compat") is None  # wrong provider — and not consumed...
    assert store.take(p.id, "claude").prompt == "PROMPT"
    assert store.take(p.id, "claude") is None  # ...but consumed once used


def test_preview_expires_and_rejects_non_string_ids():
    now = [0.0]
    store = egress.PreviewStore(ttl=10, clock=lambda: now[0])
    p = store.create("claude", "x", {})
    assert store.take(["not", "a", "string"], "claude") is None
    now[0] = 11
    assert store.take(p.id, "claude") is None


def test_pending_previews_are_capped():
    store = egress.PreviewStore()
    first = store.create("claude", "x", {})
    for _ in range(egress.MAX_PENDING_PREVIEWS):
        store.create("claude", "x", {})
    assert store.take(first.id, "claude") is None


def test_peek_does_not_consume():
    store = egress.PreviewStore()
    p = store.create("claude", "x", {})
    assert store.peek(p.id, "claude") is p and store.peek(p.id, "claude") is p
    assert store.take(p.id, "claude") is p
