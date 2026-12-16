import io
import json

import pytest

from catlog.ai import AnthropicProvider, OllamaProvider, build_prompt, describe_project, parse_response, project_listing
from conftest import pid


class FakeProvider:
    def __init__(self, text):
        self.text, self.prompts = text, []

    def complete(self, prompt):
        self.prompts.append(prompt)
        return self.text


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_opener(payload, seen):
    def opener(req, timeout=None):
        seen.append((req.full_url, dict(req.header_items()), json.loads(req.data)))
        return FakeResp(json.dumps(payload).encode())
    return opener


def test_parse_response_handles_fences_and_clamps():
    out = parse_response('Sure!\n```json\n{"name":"X","description":"d","importance":7,"outputs":["a","b"]}\n```')
    assert out == {"name": "X", "description": "d", "importance": 1.0, "outputs": ["a", "b"]}
    assert parse_response('{"importance":"high"}')["importance"] == 0.0
    with pytest.raises(ValueError):
        parse_response("no json here")


def test_listing_has_files_and_readme_but_no_binary_content(catalog):
    text = project_listing(catalog.db, pid(catalog, "DDoS_Detect"))
    assert "report_final.pdf" in text and "model.h5" in text
    assert "README start:" in text
    assert "importance" in build_prompt(text)


def test_describe_project_stores_result_and_rescoring_uses_it(catalog):
    p = pid(catalog, "Brochure")
    prov = FakeProvider('{"name":"Brochure","description":"A print brochure.","importance":0.9,"outputs":["brochure_final.pdf"]}')
    res = catalog.describe(p, prov)
    assert res["importance"] == 0.9 and prov.prompts
    proj = catalog.project(p)
    assert proj["description"] == "A print brochure." and json.loads(proj["ai_json"])["importance"] == 0.9
    prov2 = FakeProvider('{"description":"other","importance":0.1}')
    describe_project(catalog.db, p, prov2)
    assert catalog.project(p)["description"] == "A print brochure."     # a description already there is not overwritten


def test_ollama_provider_request_shape():
    seen = []
    prov = OllamaProvider(opener=fake_opener({"response": "hi"}, seen))
    assert prov.complete("p") == "hi"
    url, _, body = seen[0]
    assert url.endswith("/api/generate") and body["model"] == "gemma3:4b" and body["stream"] is False


def test_anthropic_provider_request_shape_and_key_check(monkeypatch):
    seen = []
    prov = AnthropicProvider(api_key="k", opener=fake_opener({"content": [{"type": "text", "text": "ok"}]}, seen))
    assert prov.complete("p") == "ok"
    url, headers, body = seen[0]
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["X-api-key"] == "k" and body["messages"][0]["content"] == "p"
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        AnthropicProvider()
