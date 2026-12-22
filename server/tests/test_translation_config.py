import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import translation_config as cfg  # noqa: E402


def test_build_translation_instructions():
    instructions = cfg.build_translation_instructions("French")
    assert isinstance(instructions, str)
    assert "French" in instructions
    assert "only the translation" in instructions.lower()


def _start_wire_body(monkeypatch, **start_kwargs):
    """Start the real Agent with the SDK transport mocked; return the session request body."""
    import asyncio
    import json

    import httpx

    bodies = []

    async def send(self, request, **kwargs):
        if request.method == "POST" and request.url.path.endswith("/sessions/ephemeral"):
            bodies.append(json.loads(request.content))
        return httpx.Response(
            201, json={"agent_session_id": "session-id", "create_ts": 1, "status": "starting"}, request=request
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    sys.modules.pop("agent", None)
    import agent

    instance = agent.Agent()
    asyncio.run(instance.start("ch", 111, 222, **start_kwargs))
    (body,) = bodies
    return instance, body


def test_default_source_language_is_es(fake_env, monkeypatch):
    for key in ("SOURCE_LANG", "TARGET_LANG", "TTS_VOICE"):
        monkeypatch.delenv(key, raising=False)
    _, body = _start_wire_body(monkeypatch)
    pipeline = body["agent"]["pipeline"]
    assert pipeline["asr"]["language"] == "es"
    assert body["agent"]["instructions"] == cfg.build_translation_instructions("English")


def test_languages_map_to_v3_fields(fake_env, monkeypatch):
    """SOURCE_LANG → pipeline.asr.language; TARGET_LANG → agent instructions; TTS_VOICE → voice_id."""
    monkeypatch.setenv("SOURCE_LANG", "fr")
    monkeypatch.setenv("TARGET_LANG", "German")
    monkeypatch.setenv("TTS_VOICE", "English_Graceful_Lady")
    _, body = _start_wire_body(monkeypatch)
    pipeline = body["agent"]["pipeline"]
    assert pipeline["asr"] == {"credential": {"mode": "managed"}, "model": "nova-3", "vendor": "deepgram", "language": "fr"}
    assert "German" in body["agent"]["instructions"]
    assert pipeline["tts"]["params"]["voice_setting"]["voice_id"] == "English_Graceful_Lady"
    assert pipeline["llm"]["params"]["temperature"] == 0.3
