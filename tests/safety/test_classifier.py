import httpx
import pytest

from agent.llm import ConfigError

from safety import classifier


def test_adaption_label_is_bounded_redacted_and_tool_free(monkeypatch):
    monkeypatch.setenv("ADAPTION_API_KEY", "test-key")
    monkeypatch.setenv("ADAPTION_MODEL", "stack/test")
    monkeypatch.setenv("ADAPTION_ORGANIZATION_ID", "test-org")

    def post(url, *, headers, timeout, json):
        assert url == classifier.ADAPTION_RESPONSES
        assert headers == {"Authorization": "Bearer test-key", "X-Organization-Id": "test-org"}
        assert json["model"] == "stack/test"
        assert json["input"] == "Caller: I am [NAME]. I am dizzy. My email is [EMAIL]"
        assert json["tool_choice"] == "none"
        assert json["store"] is False and json["agentic_memory"] is False and json["self_improvement"] is False
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "status": "completed", "output": [{"type": "message", "role": "assistant",
                                              "content": [{"type": "output_text", "text": "URGENT"}]}],
        })

    monkeypatch.setattr(classifier.httpx, "post", post)
    assert classifier.assess("I am Example Person. I am dizzy. My email is test@example.org", {"Example Person"}) == "URGENT"


def test_incomplete_adaption_output_abstains(monkeypatch):
    monkeypatch.setenv("ADAPTION_API_KEY", "test-key")
    monkeypatch.setenv("ADAPTION_MODEL", "test")
    monkeypatch.setattr(classifier.httpx, "post", lambda url, **kwargs: httpx.Response(
        200, request=httpx.Request("POST", url), json={"status": "incomplete", "output_text": "EMERGENCY"},
    ))
    assert classifier.assess("A test phrase", set()) is None


def test_disconnect_abstains(monkeypatch):
    monkeypatch.setenv("ADAPTION_API_KEY", "test-key")
    monkeypatch.setenv("ADAPTION_MODEL", "test")

    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("test")

    monkeypatch.setattr(classifier.httpx, "post", timeout)
    assert classifier.assess("A test phrase", set()) is None


def test_local_adaption_has_priority_and_sends_only_redacted_text(monkeypatch):
    monkeypatch.setenv("ADAPTION_LOCAL_URL", "http://127.0.0.1:8185")
    monkeypatch.setenv("ADAPTION_MODEL", "stack/cloud")

    def request(text, endpoint):
        assert endpoint == "http://127.0.0.1:8185"
        assert text == "[NAME] needs help"
        return "EMERGENCY"

    monkeypatch.setattr(classifier, "local_label", request)
    assert classifier.source() == "adaption-local"
    assert classifier.assess("Example Person needs help", {"Example Person"}) == "EMERGENCY"


def test_local_adaption_refuses_a_non_loopback_endpoint(monkeypatch):
    monkeypatch.setenv("ADAPTION_LOCAL_URL", "https://example.test")
    with pytest.raises(ConfigError, match="loopback"):
        classifier.local_label("A sample call", "https://example.test")
    assert classifier.assess("A sample call", set()) is None
